"""Conservative multi-step screening chatbot handler wired to questions.csv."""

from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    NoSuchElementException,
    StaleElementReferenceException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webelement import WebElement

from naukri_bot.browser import human_delay
from naukri_bot.questions import (
    QuestionStore,
    normalize_question,
    validate_option_match,
)
from naukri_bot.resumes import RESUMES_DIR, resolve_resume_path

DRAWER_SELECTORS = [
    "div.chatbot_Drawer",
    "div[class*='chatbot_Drawer']",
    "div[class*='chatbot']",
    "div[id*='chatbot']",
    "div[class*='apply-dialog']",
    "div.drawer-wrapper",
]

PROMPT_SELECTORS = [
    "li.botItem div.botMsg span",
    "li.botItem span",
    "div[class*='botMsg'] span",
    "div[class*='botItem'] span",
    "div[class*='msg'] p",
    "li.botItem",
    "div[class*='botMsg']",
    "div[class*='question']",
    "label",
]

ACTION_LABELS = {"save", "next", "submit", "apply", "continue", "done", "confirm"}
IGNORE_BUTTON_LABELS = ACTION_LABELS | {"skip", "cancel", "close", "×", "x"}
IGNORE_OPTION_LABELS = {"skip this question", "skip"}


@dataclass
class ExtractedQuestion:
    raw_question: str
    input_type: str  # text | number | radio | checkbox | chip | select | unknown
    options: list[str] = field(default_factory=list)
    option_elements: list[WebElement] = field(default_factory=list)
    input_element: Optional[WebElement] = None
    drawer_element: Optional[WebElement] = None


def _visible(elements: list[WebElement]) -> list[WebElement]:
    out: list[WebElement] = []
    for el in elements:
        try:
            if el.is_displayed():
                out.append(el)
        except (StaleElementReferenceException, WebDriverException):
            continue
    return out


def _has_interactive_controls(drawer: WebElement) -> bool:
    """True only when a drawer actually asks for user input (avoids false positives)."""
    control_selectors = [
        "label.ssrc__label",
        "input[type='text']",
        "input[type='number']",
        "input[type='tel']",
        "input[type='radio']",
        "input[type='checkbox']",
        "textarea",
        "select",
        "div.textArea[contenteditable='true']",
        "[contenteditable='true']",
        "div.chatbot_Chip",
        "div.chipItem",
        "button[class*='chip']",
    ]
    for sel in control_selectors:
        try:
            if _visible(drawer.find_elements(By.CSS_SELECTOR, sel)):
                return True
        except (NoSuchElementException, StaleElementReferenceException):
            continue
    return False


def find_interactive_drawer(driver: webdriver.Chrome) -> Optional[WebElement]:
    """Return the visible chatbot/apply drawer if it has interactive controls."""
    for sel in DRAWER_SELECTORS:
        try:
            for el in driver.find_elements(By.CSS_SELECTOR, sel):
                try:
                    if el.is_displayed() and _has_interactive_controls(el):
                        return el
                except (StaleElementReferenceException, WebDriverException):
                    continue
        except (NoSuchElementException, StaleElementReferenceException):
            continue
    return None


def _find_action_button(drawer: WebElement) -> Optional[WebElement]:
    try:
        candidates = drawer.find_elements(
            By.CSS_SELECTOR, "div.sendMsg, button, div[class*='saveBtn']"
        )
    except (NoSuchElementException, StaleElementReferenceException):
        return None
    for el in _visible(candidates):
        try:
            label = re.sub(r"\s+", " ", (el.text or "").strip().lower())
        except StaleElementReferenceException:
            continue
        if label in ACTION_LABELS:
            return el
    return None


def _is_action_enabled(btn: WebElement) -> bool:
    try:
        classes = (btn.get_attribute("class") or "").lower()
        if "disabled" in classes:
            return False
        if btn.get_attribute("disabled") is not None:
            return False
        parent = btn.find_element(By.XPATH, "./..")
        parent_classes = (parent.get_attribute("class") or "").lower()
        if "disabled" in parent_classes:
            return False
    except (NoSuchElementException, StaleElementReferenceException, WebDriverException):
        pass
    return True


def _is_typing(drawer: WebElement) -> bool:
    """True while Naukri's chatbot is still showing the typing loader dots."""
    for sel in ("li.botItem.loader", "#typing", "div[id='typing']"):
        try:
            if _visible(drawer.find_elements(By.CSS_SELECTOR, sel)):
                return True
        except (NoSuchElementException, StaleElementReferenceException, WebDriverException):
            continue
    return False


def wait_until_ready(driver: webdriver.Chrome, timeout: float = 7.0) -> Optional[WebElement]:
    """Wait until the active chatbot drawer finishes its typing indicator."""
    deadline = time.monotonic() + timeout
    last_drawer: Optional[WebElement] = None
    while time.monotonic() < deadline:
        drawer = find_interactive_drawer(driver)
        if drawer is None:
            return None
        last_drawer = drawer
        if not _is_typing(drawer):
            return drawer
        time.sleep(0.35)
    return last_drawer


def is_greeting_message(text: str) -> bool:
    """Filter out Naukri's non-question intro/greeting bubbles."""
    norm = normalize_question(text)
    if not norm:
        return True
    greeting_phrases = (
        "thank you for showing interest",
        "kindly answer all the recruiter's questions",
        "take a couple of minutes to update your profile",
        "please answer the following questions",
    )
    return any(p in norm for p in greeting_phrases)


def _extract_prompt_text(drawer: WebElement) -> str:
    for sel in PROMPT_SELECTORS:
        try:
            els = _visible(drawer.find_elements(By.CSS_SELECTOR, sel))
        except (NoSuchElementException, StaleElementReferenceException):
            continue
        texts: list[str] = []
        for el in els:
            try:
                t = re.sub(r"\s+", " ", (el.text or "").strip())
            except StaleElementReferenceException:
                continue
            if not t or len(t) < 4:
                continue
            if t.lower() in IGNORE_BUTTON_LABELS:
                continue
            texts.append(t)
        if texts:
            non_greetings = [t for t in texts if not is_greeting_message(t)]
            return non_greetings[-1] if non_greetings else texts[-1]
    return ""


def _label_for_input(drawer: WebElement, inp: WebElement) -> str:
    try:
        inp_id = (inp.get_attribute("id") or "").strip()
        if inp_id:
            labels = drawer.find_elements(By.CSS_SELECTOR, f"label[for='{inp_id}']")
            for lbl in labels:
                txt = (lbl.text or "").strip()
                if txt:
                    return txt
        parent = inp.find_element(By.XPATH, "./..")
        txt = (parent.text or "").strip()
        if txt:
            return txt
        val = (inp.get_attribute("value") or "").strip()
        return val
    except (NoSuchElementException, StaleElementReferenceException, WebDriverException):
        return ""


def extract_current_question(drawer: WebElement) -> Optional[ExtractedQuestion]:
    """Extract the currently active screening question and widget metadata."""
    raw_q = _extract_prompt_text(drawer)

    # 1) Naukri single-select radio buttons (hidden <input>, visible <label.ssrc__label>)
    ssrc_labels = _visible(
        drawer.find_elements(By.CSS_SELECTOR, "div.ssrc__radio-btn-container label.ssrc__label")
    )
    if ssrc_labels and raw_q:
        opts: list[str] = []
        elems: list[WebElement] = []
        for lbl in ssrc_labels:
            try:
                txt = re.sub(r"\s+", " ", (lbl.text or "").strip())
            except StaleElementReferenceException:
                continue
            if txt:
                opts.append(txt)
                elems.append(lbl)
        if opts:
            return ExtractedQuestion(raw_q, "radio", opts, elems, None, drawer)

    # 2) Standard visible radio inputs
    radios = _visible(drawer.find_elements(By.CSS_SELECTOR, "input[type='radio']"))
    if radios:
        opts = []
        elems = []
        for r in radios:
            lbl = _label_for_input(drawer, r)
            if lbl:
                opts.append(lbl)
                elems.append(r)
        if opts and raw_q:
            return ExtractedQuestion(raw_q, "radio", opts, elems, None, drawer)

    # 3) Checkbox inputs
    checkboxes = _visible(drawer.find_elements(By.CSS_SELECTOR, "input[type='checkbox']"))
    if checkboxes:
        opts = []
        elems = []
        for cb in checkboxes:
            lbl = _label_for_input(drawer, cb)
            if lbl:
                opts.append(lbl)
                elems.append(cb)
        if opts and raw_q:
            return ExtractedQuestion(raw_q, "checkbox", opts, elems, None, drawer)

    # 4) Select dropdown
    selects = _visible(drawer.find_elements(By.CSS_SELECTOR, "select"))
    if selects and raw_q:
        sel_el = selects[-1]
        opts = []
        for opt_el in sel_el.find_elements(By.TAG_NAME, "option"):
            txt = (opt_el.text or "").strip()
            if txt and "select" not in txt.lower():
                opts.append(txt)
        return ExtractedQuestion(raw_q, "select", opts, [], sel_el, drawer)

    # 5) Text / number / textarea / contenteditable (Naukri hides inactive box with .d-none)
    text_inputs = _visible(
        drawer.find_elements(
            By.CSS_SELECTOR,
            "input[type='text'], input[type='number'], input[type='tel'], "
            "textarea, div.textArea[contenteditable='true'], div[contenteditable='true']",
        )
    )
    if text_inputs and raw_q:
        inp = text_inputs[-1]
        inp_attr = (inp.get_attribute("type") or "").lower()
        q_type = "number" if inp_attr == "number" else "text"
        return ExtractedQuestion(raw_q, q_type, [], [], inp, drawer)

    # 6) Individual clickable chip options (exclude wrapper containers and Skip chips)
    chips = _visible(
        drawer.find_elements(
            By.CSS_SELECTOR,
            "div.chatbot_Chip, div.chipItem, button[class*='chip']",
        )
    )
    chip_opts: list[str] = []
    chip_elems: list[WebElement] = []
    for ch in chips:
        try:
            txt = re.sub(r"\s+", " ", (ch.text or "").strip())
        except StaleElementReferenceException:
            continue
        if (
            txt
            and txt.lower() not in IGNORE_BUTTON_LABELS
            and txt.lower() not in IGNORE_OPTION_LABELS
        ):
            chip_opts.append(txt)
            chip_elems.append(ch)
    if chip_opts and raw_q:
        return ExtractedQuestion(raw_q, "chip", chip_opts, chip_elems, None, drawer)

    if raw_q:
        return ExtractedQuestion(raw_q, "unknown", [], [], None, drawer)
    return None


def _safe_click(driver: webdriver.Chrome, el: WebElement) -> None:
    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        el.click()
    except (ElementClickInterceptedException, WebDriverException):
        driver.execute_script("arguments[0].click();", el)


def _apply_answer_to_widget(
    driver: webdriver.Chrome,
    question: ExtractedQuestion,
    answer: str,
    matched_options: list[str],
) -> None:
    if question.input_type in {"text", "number"} and question.input_element is not None:
        inp = question.input_element
        _safe_click(driver, inp)
        is_contenteditable = (inp.get_attribute("contenteditable") or "").lower() == "true"
        if is_contenteditable:
            select_all = Keys.COMMAND if sys.platform == "darwin" else Keys.CONTROL
            inp.send_keys(select_all, "a")
            inp.send_keys(Keys.BACKSPACE)
            inp.send_keys(answer)
        else:
            inp.clear()
            inp.send_keys(answer)
        return

    if question.input_type == "select" and question.input_element is not None:
        from selenium.webdriver.support.ui import Select

        Select(question.input_element).select_by_visible_text(matched_options[0])
        return

    if question.input_type in {"radio", "chip"}:
        target = matched_options[0].strip().lower()
        for opt_text, el in zip(question.options, question.option_elements):
            if opt_text.strip().lower() == target:
                _safe_click(driver, el)
                return

    if question.input_type == "checkbox":
        wanted = {m.strip().lower() for m in matched_options}
        for opt_text, el in zip(question.options, question.option_elements):
            if opt_text.strip().lower() in wanted:
                try:
                    if not el.is_selected():
                        _safe_click(driver, el)
                except WebDriverException:
                    _safe_click(driver, el)


def _prompt_user_for_answer(question: ExtractedQuestion) -> str:
    print(f"\n[New Screening Question] ({question.input_type}): {question.raw_question}")
    if question.options:
        print(f"  Options: {' | '.join(question.options)}")
    print("  (Enter answer, type SKIP to skip this question/job, or leave blank to defer to questions.csv)")
    return input("  Your answer: ").strip()


def is_resume_upload_question(raw_question: str, options: list[str]) -> bool:
    norm = normalize_question(raw_question)
    if "upload" in norm and "resume" in norm:
        return True
    return any(opt.strip().lower() == "upload resume" for opt in options)


def _find_file_uploader(drawer: WebElement) -> Optional[WebElement]:
    """Locate hidden <input type='file'> inside Naukri's chatbot drawer."""
    for sel in ("input.chatbot_Uploader[type='file']", "input[type='file']"):
        try:
            els = drawer.find_elements(By.CSS_SELECTOR, sel)
            if els:
                return els[-1]
        except (NoSuchElementException, StaleElementReferenceException):
            continue
    return None


def _wants_resume_upload(answer: str) -> bool:
    cleaned = (answer or "").strip().lower()
    if not cleaned:
        return False
    if cleaned in {"i'll do it later", "ill do it later", "later", "no", "skip"}:
        return False
    return True


def handle_chatbot_flow(
    driver: webdriver.Chrome,
    question_store: QuestionStore,
    job_id: str,
    job_link: str,
    is_applied_fn: Callable[[webdriver.Chrome], bool],
    ask_interactively: bool = False,
    snapshot_cb: Optional[Callable[[str, Optional[WebElement]], None]] = None,
    resume_path: Optional[str] = None,
    max_turns: int = 12,
) -> tuple[str, str, list[str]]:
    """Run the conservative Q&A feedback loop on an open Naukri chatbot drawer.

    Returns (job_status, notes, captured_questions).
    """
    captured: list[str] = []
    last_norm = ""

    for _turn in range(max_turns):
        drawer = wait_until_ready(driver, timeout=7.0)
        if drawer is None:
            # Give Naukri a few seconds after closing the drawer to render confirmation / redirect
            for _ in range(8):
                if is_applied_fn(driver):
                    return (
                        "Applied (Chatbot)",
                        "Completed screening chatbot and confirmed Applied.",
                        captured,
                    )
                human_delay(0.4, 0.6)
            if snapshot_cb:
                snapshot_cb("chatbot_closed_unconfirmed", None)
            return (
                "Requires Questionnaire",
                "Chatbot drawer closed without confirming Applied.",
                captured,
            )

        question = extract_current_question(drawer)
        # If only a greeting bubble is visible, wait briefly once more for the real question
        if question is not None and is_greeting_message(question.raw_question):
            human_delay(1.8, 2.5)
            refreshed = wait_until_ready(driver, timeout=4.0)
            if refreshed is not None:
                drawer = refreshed
                question = extract_current_question(drawer)
        if question is None or question.input_type == "unknown" or is_greeting_message(question.raw_question):
            if snapshot_cb:
                snapshot_cb("chatbot_unrecognized", drawer)
            if question and question.raw_question and not is_greeting_message(question.raw_question):
                captured.append(question.raw_question)
                question_store.record_question(
                    raw_question=question.raw_question,
                    input_type="unknown",
                    options=question.options,
                    job_id=job_id,
                    job_link=job_link,
                )
                return (
                    "Pending User Answer",
                    f"Captured question with unknown widget: {question.raw_question}",
                    captured,
                )
            return (
                "Requires Questionnaire",
                "Interactive drawer opened but only greeting or unrecognized prompt appeared.",
                captured,
            )

        raw_q = question.raw_question
        norm_q = normalize_question(raw_q)
        if raw_q not in captured:
            captured.append(raw_q)

        if norm_q == last_norm:
            if snapshot_cb:
                snapshot_cb("chatbot_stuck", drawer)
            return (
                "Pending User Answer",
                f"Chatbot did not advance past question: {raw_q}",
                captured,
            )

        state, answer, _row = question_store.lookup(raw_q)

        if state in {"NEW", "PENDING"} and ask_interactively:
            user_input = _prompt_user_for_answer(question)
            if user_input.upper() == "SKIP":
                question_store.record_question(
                    raw_q,
                    input_type=question.input_type,
                    options=question.options,
                    job_id=job_id,
                    job_link=job_link,
                    status="SKIP",
                )
                return (
                    "Pending User Answer",
                    f"Marked SKIP in questions.csv: {raw_q}",
                    captured,
                )
            if user_input:
                question_store.record_question(
                    raw_q,
                    input_type=question.input_type,
                    options=question.options,
                    job_id=job_id,
                    job_link=job_link,
                    answer=user_input,
                    status="ANSWERED",
                )
                state, answer = "ANSWERED", user_input

        if state == "SKIP":
            return (
                "Pending User Answer",
                f"Skipped per questions.csv (SKIP): {raw_q}",
                captured,
            )

        if state in {"NEW", "PENDING"}:
            question_store.record_question(
                raw_q,
                input_type=question.input_type,
                options=question.options,
                job_id=job_id,
                job_link=job_link,
            )
            if snapshot_cb:
                snapshot_cb("chatbot_pending", drawer)
            return (
                "Pending User Answer",
                f"Saved to questions.csv (PENDING): {raw_q}",
                captured,
            )

        # Special handling for resume upload prompts (send file directly to hidden <input type='file'>)
        if is_resume_upload_question(raw_q, question.options) and _wants_resume_upload(answer):
            resolved = resolve_resume_path(
                csv_answer=answer,
                explicit_resume=resume_path,
                resumes_dir=RESUMES_DIR,
            )
            if resolved is None:
                if snapshot_cb:
                    snapshot_cb("chatbot_missing_resume", drawer)
                return (
                    "Pending User Answer",
                    f"No valid resume found in {RESUMES_DIR.name}/ for answer '{answer}'. "
                    "Add a PDF/DOCX to resumes/ or set answer to \"I'll do it later\".",
                    captured,
                )
            uploader = _find_file_uploader(drawer)
            if uploader is None:
                if snapshot_cb:
                    snapshot_cb("chatbot_no_uploader", drawer)
                return (
                    "Requires Questionnaire",
                    "Resume upload requested, but hidden <input type='file'> was not found.",
                    captured,
                )
            try:
                print(f"    [resume] uploading {resolved.name} via Naukri chatbot uploader...")
                # Click "Upload Resume" chip first so Naukri's JS initializes the uploader
                # (suppressing the native OS file picker dialog on input[type='file'].click()).
                upload_chip = None
                for opt_text, el in zip(question.options, question.option_elements):
                    if opt_text.strip().lower() == "upload resume":
                        upload_chip = el
                        break
                if upload_chip is not None:
                    driver.execute_script(
                        "if (!window.__origFileClick) {"
                        "  window.__origFileClick = HTMLInputElement.prototype.click;"
                        "  HTMLInputElement.prototype.click = function() {"
                        "    if (this.type === 'file') { window.__fileClickSuppressed = true; return; }"
                        "    return window.__origFileClick.apply(this, arguments);"
                        "  };"
                        "}"
                    )
                    try:
                        _safe_click(driver, upload_chip)
                        human_delay(0.4, 0.7)
                    finally:
                        driver.execute_script(
                            "if (window.__origFileClick) {"
                            "  HTMLInputElement.prototype.click = window.__origFileClick;"
                            "  delete window.__origFileClick;"
                            "}"
                        )
                    uploader = _find_file_uploader(drawer) or uploader
                accept_attr = (uploader.get_attribute("accept") or "").strip()
                if accept_attr:
                    print(f"    [resume] uploader accept={accept_attr}")
                uploader.send_keys(str(resolved))
                if state == "ANSWER_MISMATCH":
                    question_store.record_question(
                        raw_q,
                        input_type=question.input_type,
                        options=question.options,
                        job_id=job_id,
                        job_link=job_link,
                        answer=answer,
                        status="ANSWERED",
                    )
                human_delay(2.5, 4.0)
                active_drawer = find_interactive_drawer(driver)
                if active_drawer is not None:
                    drawer_text = (active_drawer.text or "").lower()
                    if "file upload was unsuccessful" in drawer_text:
                        if snapshot_cb:
                            snapshot_cb("chatbot_upload_failed", active_drawer)
                        return (
                            "Pending User Answer",
                            f"Naukri rejected upload of '{resolved.name}': File upload was unsuccessful.",
                            captured,
                        )
                    next_q = extract_current_question(active_drawer)
                    if next_q is None or normalize_question(next_q.raw_question) == norm_q:
                        action_btn = _find_action_button(active_drawer)
                        if action_btn is not None and _is_action_enabled(action_btn):
                            _safe_click(driver, action_btn)
            except WebDriverException as exc:
                if snapshot_cb:
                    snapshot_cb("chatbot_upload_error", drawer)
                return (
                    "Failed or Other Reasons",
                    f"Error uploading resume ({type(exc).__name__})",
                    captured,
                )
            last_norm = norm_q
            human_delay(1.5, 2.5)
            if is_applied_fn(driver) and find_interactive_drawer(driver) is None:
                return (
                    "Applied (Chatbot)",
                    f"Uploaded {resolved.name} and confirmed Applied.",
                    captured,
                )
            continue

        # state is ANSWERED or ANSWER_MISMATCH (re-validate against live options)
        matched_opts, valid = validate_option_match(
            answer,
            question.options,
            multi=(question.input_type == "checkbox"),
        )
        if not valid:
            question_store.mark_mismatch(raw_q, options=question.options)
            if snapshot_cb:
                snapshot_cb("chatbot_mismatch", drawer)
            return (
                "Pending User Answer",
                f"Answer '{answer}' did not match options for: {raw_q}",
                captured,
            )

        if state == "ANSWER_MISMATCH":
            question_store.record_question(
                raw_q,
                input_type=question.input_type,
                options=question.options,
                job_id=job_id,
                job_link=job_link,
                answer=answer,
                status="ANSWERED",
            )

        try:
            _apply_answer_to_widget(driver, question, answer, matched_opts)
            human_delay(0.5, 1.0)
            # Chips often auto-submit on click; only click Save if drawer/question is still waiting
            need_save = True
            if question.input_type == "chip":
                active_drawer = find_interactive_drawer(driver)
                if active_drawer is None:
                    need_save = False
                else:
                    next_q = extract_current_question(active_drawer)
                    if next_q is not None and normalize_question(next_q.raw_question) != norm_q:
                        need_save = False

            if need_save:
                action_btn = _find_action_button(drawer)
                if action_btn is not None:
                    # Wait briefly for Naukri's `.send.disabled` wrapper to activate
                    for _ in range(5):
                        if _is_action_enabled(action_btn):
                            break
                        human_delay(0.25, 0.35)
                    if _is_action_enabled(action_btn) or question.input_type != "chip":
                        _safe_click(driver, action_btn)
                elif question.input_element is not None and question.input_type in {"text", "number"}:
                    question.input_element.send_keys(Keys.ENTER)
                else:
                    if snapshot_cb:
                        snapshot_cb("chatbot_no_submit", drawer)
                    return (
                        "Requires Questionnaire",
                        f"Answered '{raw_q}' but could not find Save/Next/Submit button.",
                        captured,
                    )
        except WebDriverException as exc:
            if snapshot_cb:
                snapshot_cb("chatbot_error", drawer)
            return (
                "Failed or Other Reasons",
                f"Error interacting with chatbot ({type(exc).__name__})",
                captured,
            )

        last_norm = norm_q
        human_delay(1.5, 2.5)

        if is_applied_fn(driver) and find_interactive_drawer(driver) is None:
            return (
                "Applied (Chatbot)",
                "Completed screening chatbot and confirmed Applied.",
                captured,
            )

    if snapshot_cb:
        snapshot_cb("chatbot_max_turns", find_interactive_drawer(driver))
    return (
        "Requires Questionnaire",
        f"Exceeded max chatbot turns ({max_turns}).",
        captured,
    )
