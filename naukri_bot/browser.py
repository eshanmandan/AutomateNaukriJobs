"""Selenium driver, session login, and search-results pagination helpers."""

from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Optional

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

from naukri_bot.classifier import extract_job_id

BASE_DIR = Path(__file__).resolve().parent.parent
CHROME_PROFILE_DIR = BASE_DIR / ".chrome_profile"


def human_delay(min_sec: float = 2.0, max_sec: float = 4.5) -> None:
    time.sleep(random.uniform(min_sec, max_sec))


def build_driver(headless: bool = False) -> webdriver.Chrome:
    chrome_options = Options()
    CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    chrome_options.add_argument(f"--user-data-dir={CHROME_PROFILE_DIR}")
    chrome_options.add_argument("--start-maximized")
    chrome_options.add_argument("--disable-notifications")
    if headless:
        chrome_options.add_argument("--headless=new")
    service = ChromeService(ChromeDriverManager().install())
    return webdriver.Chrome(service=service, options=chrome_options)


def safe_text(driver: webdriver.Chrome, selectors: list[str]) -> str:
    for selector in selectors:
        try:
            elements = driver.find_elements(By.CSS_SELECTOR, selector)
            for el in elements:
                text = el.text.strip()
                if text:
                    return text
        except (NoSuchElementException, StaleElementReferenceException):
            continue
    return ""


def first_visible(
    driver: webdriver.Chrome, selectors: list[str]
) -> Optional[webdriver.remote.webelement.WebElement]:
    for selector in selectors:
        try:
            for el in driver.find_elements(By.CSS_SELECTOR, selector):
                if el.is_displayed():
                    return el
        except (NoSuchElementException, StaleElementReferenceException):
            continue
    return None


def is_logged_in(driver: webdriver.Chrome) -> bool:
    logged_in_selectors = [
        "div.nI-gNb-drawer__bars",
        "div.nI-gNb-info__heading",
        "a[href*='mnjuser/profile']",
        "a[href*='mnjuser/homepage']",
        "img.nI-gNb-icon-img",
    ]
    return first_visible(driver, logged_in_selectors) is not None


def detect_auth_or_captcha_gate(driver: webdriver.Chrome) -> Optional[str]:
    """Detect if Naukri redirected to login or presented a CAPTCHA gate."""
    current_url = (driver.current_url or "").lower()
    if "nlogin/login" in current_url:
        return "Redirected to Naukri login page."
    try:
        body_text = driver.find_element(By.TAG_NAME, "body").text.lower()
    except (NoSuchElementException, StaleElementReferenceException, WebDriverException):
        return None

    gate_phrases = (
        "verify you are human",
        "unusual traffic",
        "enter the characters",
        "access denied",
    )
    for phrase in gate_phrases:
        if phrase in body_text:
            return f"Verification/CAPTCHA gate detected ({phrase})."
    return None


def login_to_naukri(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    headless: bool,
    email: str = "",
    password: str = "",
) -> None:
    driver.get("https://www.naukri.com/nlogin/login")
    human_delay(2.5, 4.0)

    if is_logged_in(driver):
        print("Reusing existing logged-in Naukri session.")
        return

    if email and password:
        try:
            email_input = wait.until(
                EC.visibility_of_element_located(
                    (
                        By.CSS_SELECTOR,
                        "input#usernameField, input[placeholder*='Email' i], input[placeholder*='Username' i]",
                    )
                )
            )
            password_input = wait.until(
                EC.visibility_of_element_located(
                    (
                        By.CSS_SELECTOR,
                        "input#passwordField, input[type='password']",
                    )
                )
            )
            email_input.clear()
            email_input.send_keys(email)
            password_input.clear()
            password_input.send_keys(password)

            login_btn = wait.until(
                EC.element_to_be_clickable(
                    (
                        By.CSS_SELECTOR,
                        "button[type='submit'], button.blue-btn",
                    )
                )
            )
            login_btn.click()
            human_delay(3.0, 5.0)
        except TimeoutException:
            print("Could not locate standard login form fields.")

    if is_logged_in(driver):
        print("Logged in to Naukri successfully.")
        return

    if headless:
        raise RuntimeError(
            "Login could not be completed in headless mode (OTP/CAPTCHA or "
            "changed login form). Run once with headless=N to sign in and "
            "save your session in .chrome_profile/."
        )

    print(
        "\nAction required: Please complete Naukri login (including any OTP or "
        "verification prompt) in the open Chrome window."
    )
    input("Once you are logged in, press Enter here to continue...")


def collect_job_links(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    search_url: str,
    max_pages: int,
) -> list[str]:
    print(f"\nOpening filtered search URL: {search_url}")
    driver.get(search_url)
    human_delay(3.0, 5.0)

    gate = detect_auth_or_captcha_gate(driver)
    if gate:
        raise RuntimeError(gate)

    job_links: list[str] = []
    seen_keys: set[str] = set()

    for page_num in range(1, max_pages + 1):
        try:
            wait.until(
                EC.presence_of_all_elements_located(
                    (
                        By.CSS_SELECTOR,
                        "div.srp-jobtuple-wrapper a.title, "
                        "article.jobTuple a.title, "
                        "a.title",
                    )
                )
            )
        except TimeoutException:
            print(f"Timed out waiting for job cards on page {page_num}.")
            break

        driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
        human_delay(1.0, 2.0)

        cards = driver.find_elements(
            By.CSS_SELECTOR,
            "div.srp-jobtuple-wrapper a.title, "
            "article.jobTuple a.title, "
            "a.title",
        )
        added_on_page = 0
        for link_el in cards:
            try:
                href = (link_el.get_attribute("href") or "").strip()
            except StaleElementReferenceException:
                continue
            if not href or "naukri.com" not in href.lower():
                continue
            dedup_key = extract_job_id(href) or href
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            job_links.append(href)
            added_on_page += 1

        print(
            f"Page {page_num}: found {added_on_page} new job link(s) "
            f"(total collected: {len(job_links)})."
        )

        if page_num >= max_pages:
            break

        next_btn = None
        try:
            xpath_candidates = driver.find_elements(
                By.XPATH,
                "//a[contains(normalize-space(.), 'Next')] | "
                "//button[contains(normalize-space(.), 'Next')]",
            )
            for candidate in xpath_candidates:
                if candidate.is_displayed():
                    classes = (candidate.get_attribute("class") or "").lower()
                    disabled = candidate.get_attribute("disabled")
                    if "disabled" not in classes and not disabled:
                        next_btn = candidate
                        break
        except (NoSuchElementException, StaleElementReferenceException):
            pass

        if next_btn is None:
            next_btn = first_visible(
                driver,
                [
                    "a.styles_btn-secondary__2AsIP:last-of-type",
                    "a.fright",
                ],
            )

        if next_btn is None:
            print("No further 'Next' page button found. Stopping pagination.")
            break

        btn_text = (next_btn.text or "").strip().lower()
        if "prev" in btn_text:
            print("Reached end of pagination.")
            break

        try:
            driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", next_btn
            )
            human_delay(0.8, 1.5)
            next_btn.click()
            human_delay(3.0, 5.0)
        except (ElementClickInterceptedException, WebDriverException):
            print("Could not click 'Next' page button. Stopping pagination.")
            break

    return job_links
