"""Conservative multi-step screening chatbot handler wired to questions.csv."""

from __future__ import annotations

import re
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

DRAWER_SELECTORS = [
    "div.chatbot_Drawer",
    "div[class*='chatbot_Drawer']",
    "div[class*='chatbot']",
    "div[id*='chatbot']",
    "div[class*='apply-dialog']",
    "div.drawer-wrapper",
]

PROMPT_SELECTORS = [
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
        "input[type='text']",
        "input[type='number']",
        "input[type='tel']",
        "input[type='radio']",
        "input[type='checkbox']",
        "textarea",
        "select",
        "[contenteditable='true']",
        "div[class*='ssrc__radio-btn']",
        "div[class*='chip']",
        "button[class*='chip']",
        "div[class*='textArea']",
        "div[id*='userInput']",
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
            By.CSS_SELECTOR, "button, div.sendMsg, div[class*='saveBtn']"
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
            return texts[-1]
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

    # 1) Radio inputs
    radios = _visible(drawer.find_elements(By.CSS_SELECTOR, "input[type='radio']"))
    if radios:
        opts: list[str] = []
        elems: list[WebElement] = []
        for r in radios:
            lbl = _label_for_input(drawer, r)
            if lbl:
                opts.append(lbl)
                elems.append(r)
        if opts and raw_q:
            return ExtractedQuestion(raw_q, "radio", opts, elems, None, drawer)

    # 2) Checkbox inputs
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

    # 3) Select dropdown
    selects = _visible(drawer.find_elements(By.CSS_SELECTOR, "select"))
    if selects and raw_q:
        sel_el = selects[-1]
        opts = []
        for opt_el in sel_el.find_elements(By.TAG_NAME, "option"):
            txt = (opt_el.text or "").strip()
            if txt and "select" not in txt.lower():
                opts.append(txt)
        return ExtractedQuestion(raw_q, "select", opts, [], sel_el, drawer)

    # 4) Text / number / textarea / contenteditable
    text_inputs = _visible(
        drawer.find_elements(
            By.CSS_SELECTOR,
            "input[type='text'], input[type='number'], input[type='tel'], "
            "textarea, div[contenteditable='true']",
        )
    )
    if text_inputs and raw_q:
        inp = text_inputs[-1]
        inp_attr = (inp.get_attribute("type") or "").lower()
        q_type = "number" if inp_attr == "number" else "text"
        return ExtractedQuestion(raw_q, q_type, [], [], inp, drawer)

    # 5) Clickable chip/option buttons
    chips = _visible(
        drawer.find_elements(
            By.CSS_SELECTOR,
            "div[class*='chip'], button[class*='chip'], div[class*='ssrc__radio-btn']",
        )
    )
    chip_opts: list[str] = []
    chip_elems: list[WebElement] = []
    for ch in chips:
        try:
            txt = re.sub(r"\s+", " ", (ch.text or "").strip())
        except StaleElementReferenceException:
            continue
        if txt and txt.lower() not in IGNORE_BUTTON_LABELS:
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
            inp.send_keys(Keys.COMMAND, "a")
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


def handle_chatbot_flow(
    driver: webdriver.Chrome,
    question_store: QuestionStore,
    job_id: str,
    job_link: str,
    is_applied_fn: Callable[[webdriver.Chrome], bool],
    ask_interactively: bool = False,
    snapshot_cb: Optional[Callable[[str, Optional[WebElement]], None]] = None,
    max_turns: int = 12,
) -> tuple[str, str, list[str]]:
    """Run the conservative Q&A feedback loop on an open Naukri chatbot drawer.

    Returns (job_status, notes, captured_questions).
    """
    captured: list[str] = []
    last_norm = ""

    for _turn in range(max_turns):
        drawer = find_interactive_drawer(driver)
        if drawer is None:
            if is_applied_fn(driver):
                return (
                    "Applied (Chatbot)",
                    "Completed screening chatbot and confirmed Applied.",
                    captured,
                )
            return (
                "Requires Questionnaire",
                "Chatbot drawer closed without confirming Applied.",
                captured,
            )

        question = extract_current_question(drawer)
        if question is None or question.input_type == "unknown":
            if snapshot_cb:
                snapshot_cb("chatbot_unrecognized", drawer)
            if question and question.raw_question:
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
                "Interactive drawer opened but question format was unrecognized.",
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
            action_btn = _find_action_button(drawer)
            if action_btn is not None:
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
