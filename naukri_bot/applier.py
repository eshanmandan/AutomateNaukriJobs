"""Hardened on-platform Naukri apply state machine and debug snapshot helper."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from selenium import webdriver
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from naukri_bot.browser import (
    detect_auth_or_captcha_gate,
    first_visible,
    human_delay,
    safe_text,
)
from naukri_bot.chatbot import find_interactive_drawer, handle_chatbot_flow
from naukri_bot.questions import QuestionStore
from naukri_bot.storage import STATUS_TO_APPLY_PATH, empty_job_record, utc_now_iso

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG_SNAPSHOTS_DIR = BASE_DIR / "debug_snapshots"


def extract_job_metadata(driver: webdriver.Chrome) -> dict[str, str]:
    return {
        "job_role": safe_text(
            driver,
            [
                "h1.styles_jd-header-title__rZwM1",
                "h1[class*='jd-header-title']",
                "h1",
            ],
        ),
        "company": safe_text(
            driver,
            [
                "div.styles_jd-header-comp-name__MvqAI a",
                "div[class*='jd-header-comp-name'] a",
                "a[class*='comp-name']",
                "div[class*='jd-header-comp-name']",
            ],
        ),
        "experience": safe_text(
            driver,
            [
                "div.styles_jhc__exp__k_giM span",
                "div[class*='jhc__exp'] span",
                "span[class*='exp-wrap']",
            ],
        ),
        "salary": safe_text(
            driver,
            [
                "div.styles_jhc__salary__jdfEC span",
                "div[class*='jhc__salary'] span",
                "span[class*='sal-wrap']",
            ],
        ),
        "location": safe_text(
            driver,
            [
                "span.styles_jhc__location__W_pVs a",
                "div[class*='jhc__loc'] a",
                "span[class*='jhc__location']",
                "span[class*='loc-wrap']",
            ],
        ),
        "posted_date": safe_text(
            driver,
            [
                "span.styles_jhc__stat__PgY67 span",
                "div[class*='jhc__jd-stats'] span",
            ],
        ),
    }


def save_debug_snapshot(
    driver: webdriver.Chrome,
    job_id: str,
    tag: str,
    drawer_el: Optional[WebElement] = None,
) -> Optional[Path]:
    """Save sanitized page text, HTML snippet, and screenshot for selector tuning."""
    folder = DEBUG_SNAPSHOTS_DIR / (job_id or "unknown_job") / tag
    try:
        folder.mkdir(parents=True, exist_ok=True)
        body_text = ""
        try:
            body_text = driver.find_element(By.TAG_NAME, "body").text[:8000]
        except WebDriverException:
            pass
        (folder / "page_info.txt").write_text(
            f"timestamp={utc_now_iso()}\ntag={tag}\nurl={driver.current_url}\n\n{body_text}",
            encoding="utf-8",
        )
        html_src = ""
        if drawer_el is not None:
            try:
                html_src = drawer_el.get_attribute("outerHTML") or ""
            except WebDriverException:
                html_src = ""
        if not html_src:
            try:
                html_src = driver.page_source[:40000]
            except WebDriverException:
                html_src = ""
        if html_src:
            (folder / "drawer.html").write_text(html_src[:40000], encoding="utf-8")
        try:
            driver.save_screenshot(str(folder / "screenshot.png"))
        except WebDriverException:
            pass
        return folder
    except OSError:
        return None


def _body_text_lower(driver: webdriver.Chrome) -> str:
    try:
        return driver.find_element(By.TAG_NAME, "body").text.lower()
    except (NoSuchElementException, StaleElementReferenceException, WebDriverException):
        return ""


def is_daily_quota_reached(driver: webdriver.Chrome) -> bool:
    text = _body_text_lower(driver)
    phrases = (
        "daily quota",
        "daily application limit",
        "maximum applications for today",
        "apply limit reached",
        "application limit",
    )
    return any(p in text for p in phrases)


def is_expired_or_closed(driver: webdriver.Chrome) -> bool:
    text = _body_text_lower(driver)
    phrases = (
        "no longer accepting applications",
        "this job has expired",
        "job you are looking for is not available",
        "this job is closed",
        "job expired",
    )
    return any(p in text for p in phrases)


def is_explicit_applied(driver: webdriver.Chrome) -> bool:
    """Strict applied check anchored to apply CTA/message elements (no applicant counts)."""
    try:
        current_url = (driver.current_url or "").lower()
        if "myapply/saveapply" in current_url or "applysuccess" in current_url:
            return True
    except WebDriverException:
        pass

    el = first_visible(
        driver,
        [
            "button#already-applied",
            "span#already-applied",
            "button[class*='already-applied']",
            "span.apply-message",
            "div[class*='apply-message']",
            "span[class*='applied-text']",
            "div.apply-status-header",
        ],
    )
    if el is not None:
        try:
            txt = el.text.strip().lower()
            if "applied" in txt:
                return True
        except StaleElementReferenceException:
            pass

    body = _body_text_lower(driver)
    if any(
        phrase in body
        for phrase in (
            "you have successfully applied",
            "applied successfully",
            "successfully applied to",
        )
    ):
        return True

    try:
        for btn in driver.find_elements(By.TAG_NAME, "button"):
            if not btn.is_displayed():
                continue
            label = btn.text.strip().lower()
            if label in {"applied", "already applied"}:
                return True
    except (NoSuchElementException, StaleElementReferenceException):
        pass
    return False


def poll_post_click_state(
    driver: webdriver.Chrome, timeout: float = 8.0
) -> tuple[str, Optional[WebElement]]:
    """Poll DOM after clicking Apply in priority order.

    Returns (state, optional_drawer) where state is one of:
    quota | external_redirect | chatbot | applied | unknown
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_daily_quota_reached(driver):
            return "quota", None

        current_url = (driver.current_url or "").lower()
        if current_url and "naukri.com" not in current_url:
            return "external_redirect", None

        drawer = find_interactive_drawer(driver)
        if drawer is not None:
            return "chatbot", drawer

        if is_explicit_applied(driver):
            return "applied", None

        time.sleep(0.4)

    return "unknown", None


def apply_to_job(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    job_url: str,
    question_store: QuestionStore,
    inspect: bool = False,
    ask_interactively: bool = False,
    resume_path: Optional[str] = None,
) -> dict[str, str]:
    record = empty_job_record(job_url)
    original_window = driver.current_window_handle

    def _snap(tag: str, drawer: Optional[WebElement] = None) -> None:
        if inspect:
            saved = save_debug_snapshot(driver, record["job_id"], tag, drawer)
            if saved:
                print(f"    [inspect] saved snapshot -> {saved}")

    try:
        driver.execute_script("window.open(arguments[0], '_blank');", job_url)
        wait.until(lambda d: len(d.window_handles) > 1)
        new_window = [h for h in driver.window_handles if h != original_window][-1]
        driver.switch_to.window(new_window)

        human_delay(2.5, 4.5)
        wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))

        gate = detect_auth_or_captcha_gate(driver)
        if gate:
            _snap("auth_or_captcha_gate")
            record["job_status"] = "Blocked - Auth / CAPTCHA"
            record["apply_path"] = "unknown"
            record["notes"] = gate
            return record

        metadata = extract_job_metadata(driver)
        record.update({k: v for k, v in metadata.items() if v})

        if is_expired_or_closed(driver):
            record["job_status"] = "Expired / Closed"
            record["apply_path"] = "expired"
            record["notes"] = "Listing is expired or no longer accepting applications."
            return record

        if is_explicit_applied(driver):
            record["job_status"] = "Already Applied"
            record["apply_path"] = "already_applied"
            record["notes"] = "Already applied on Naukri."
            return record

        company_site_btn = first_visible(
            driver,
            [
                "button#company-site-button",
                "button[id*='company-site']",
                "a[id*='company-site']",
            ],
        )
        if company_site_btn is not None:
            record["job_status"] = "External Application"
            record["apply_path"] = "company_site"
            record["notes"] = company_site_btn.text.strip() or "Apply on company site"
            return record

        apply_btn = first_visible(
            driver,
            [
                "button#apply-button",
                "button.apply-button",
                "button[id*='apply-button']",
            ],
        )
        if apply_btn is None:
            for candidate in driver.find_elements(By.TAG_NAME, "button"):
                try:
                    if not candidate.is_displayed():
                        continue
                    label = candidate.text.strip().lower()
                except StaleElementReferenceException:
                    continue
                if label in {"applied", "already applied"}:
                    record["job_status"] = "Already Applied"
                    record["apply_path"] = "already_applied"
                    record["notes"] = candidate.text.strip()
                    return record
                if "company site" in label:
                    record["job_status"] = "External Application"
                    record["apply_path"] = "company_site"
                    record["notes"] = candidate.text.strip()
                    return record
                if label == "apply":
                    apply_btn = candidate
                    break

        if apply_btn is None:
            _snap("no_apply_button")
            record["job_status"] = "Failed or Other Reasons"
            record["apply_path"] = "unknown"
            record["notes"] = "Apply button not found."
            return record

        driver.execute_script(
            "arguments[0].scrollIntoView({block: 'center'});", apply_btn
        )
        human_delay(0.8, 1.4)
        apply_btn.click()

        post_state, drawer = poll_post_click_state(driver, timeout=8.0)

        if post_state == "quota":
            record["job_status"] = "Daily Quota Reached"
            record["apply_path"] = "unknown"
            record["notes"] = "Naukri daily apply limit reached."
            return record

        if post_state == "external_redirect":
            record["job_status"] = "External Application"
            record["apply_path"] = "company_site"
            record["notes"] = f"Redirected to {driver.current_url}"
            return record

        if post_state == "applied":
            record["job_status"] = "Applied"
            record["apply_path"] = "direct_1click"
            record["notes"] = "Confirmed Applied directly (1-click)."
            return record

        if post_state == "chatbot":
            _snap("chatbot_opened", drawer)
            status, notes, captured_qs = handle_chatbot_flow(
                driver=driver,
                question_store=question_store,
                job_id=record["job_id"],
                job_link=job_url,
                is_applied_fn=is_explicit_applied,
                ask_interactively=ask_interactively,
                snapshot_cb=_snap,
                resume_path=resume_path,
            )
            record["job_status"] = status
            record["apply_path"] = "chatbot"
            record["notes"] = notes
            if captured_qs:
                record["captured_questions"] = json.dumps(captured_qs)
            return record

        _snap("unknown_post_click")
        record["job_status"] = "Failed or Other Reasons"
        record["apply_path"] = STATUS_TO_APPLY_PATH["Failed or Other Reasons"]
        record["notes"] = "Could not confirm application status after clicking Apply."
        return record

    except (TimeoutException, WebDriverException) as exc:
        _snap("webdriver_error")
        record["job_status"] = "Failed or Other Reasons"
        record["apply_path"] = "unknown"
        record["notes"] = f"Error: {type(exc).__name__}"
        return record
    finally:
        if len(driver.window_handles) > 1:
            try:
                driver.close()
            except WebDriverException:
                pass
        try:
            driver.switch_to.window(original_window)
        except WebDriverException:
            if driver.window_handles:
                driver.switch_to.window(driver.window_handles[0])
