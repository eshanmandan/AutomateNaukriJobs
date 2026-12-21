"""Easy Apply - Naukri Job Application Bot.

Replicates the workflow of eshanmandan/AutomateHandshakeJobs for Naukri.com:
- Accepts a filtered Naukri job search URL
- Supports persistent Chrome profile login (manual or email/password)
- Paginates through search results and deduplicates against jobs.csv
- Opens each new job listing, extracts metadata, and attempts 1-click Apply
- Logs status (Applied, Already Applied, External Application,
  Requires Questionnaire, Daily Quota Reached, Failed or Other Reasons)
- Saves progress incrementally to jobs.csv
"""

from __future__ import annotations

import random
import re
import time
from getpass import getpass
from pathlib import Path
from typing import Optional

import pandas as pd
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

BASE_DIR = Path(__file__).resolve().parent
JOBS_CSV_PATH = BASE_DIR / "jobs.csv"
CHROME_PROFILE_DIR = BASE_DIR / ".chrome_profile"

JOBS_COLUMNS = [
    "job_id",
    "job_link",
    "job_status",
    "job_role",
    "company",
    "experience",
    "salary",
    "location",
    "posted_date",
    "notes",
]

JOB_ID_PATTERN = re.compile(r"(?:-|/)(\d{9,15})(?:\?|$|/)")


def prompt_non_empty(message: str) -> str:
    while True:
        value = input(message).strip()
        if value:
            return value
        print("This field cannot be blank. Please try again.")


def prompt_naukri_url() -> str:
    while True:
        url = input(
            "Please enter the filtered Naukri jobs search URL:\n"
        ).strip()
        if not url:
            print("This field cannot be blank.")
            continue
        if (url.startswith("https://") or url.startswith("http://")) and (
            "naukri.com" in url.lower()
        ):
            return url
        print("Please provide a valid URL from naukri.com.")


def prompt_yes_no(message: str, default: str = "N") -> bool:
    suffix = " (Y/n): " if default.upper() == "Y" else " (y/N): "
    while True:
        raw = input(message + suffix).strip().upper()
        if not raw:
            return default.upper() == "Y"
        if raw in ("Y", "YES"):
            return True
        if raw in ("N", "NO"):
            return False
        print("Please enter Y or N.")


def prompt_positive_int(message: str, default: int) -> int:
    while True:
        raw = input(f"{message} [{default}]: ").strip()
        if not raw:
            return default
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
        print("Please enter a positive whole number.")


def human_delay(min_sec: float = 2.0, max_sec: float = 4.5) -> None:
    time.sleep(random.uniform(min_sec, max_sec))


def extract_job_id(url: str) -> str:
    match = JOB_ID_PATTERN.search(url)
    if match:
        return match.group(1)
    # Fallback: last long digit sequence in the URL path
    path_only = url.split("?", 1)[0]
    digits = re.findall(r"\d+", path_only)
    if digits:
        return digits[-1]
    return ""


def load_jobs_df() -> pd.DataFrame:
    if JOBS_CSV_PATH.exists():
        try:
            df = pd.read_csv(JOBS_CSV_PATH, dtype=str).fillna("")
            for col in JOBS_COLUMNS:
                if col not in df.columns:
                    df[col] = ""
            return df[JOBS_COLUMNS]
        except pd.errors.EmptyDataError:
            pass
    return pd.DataFrame(columns=JOBS_COLUMNS)


def save_jobs_df(df: pd.DataFrame) -> None:
    df.to_csv(JOBS_CSV_PATH, index=False)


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

    job_links: list[str] = []
    seen_links: set[str] = set()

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
            if href and "naukri.com" in href.lower() and href not in seen_links:
                seen_links.add(href)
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

        # Avoid clicking 'Previous' if matched accidentally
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


def detect_status_after_click(driver: webdriver.Chrome) -> tuple[str, str]:
    human_delay(2.0, 3.5)

    # Check if daily quota reached
    body_text = ""
    try:
        body_text = driver.find_element(By.TAG_NAME, "body").text.lower()
    except (NoSuchElementException, StaleElementReferenceException):
        pass

    if "daily quota" in body_text or "application limit" in body_text:
        return "Daily Quota Reached", "Naukri daily apply limit reached."

    # Check if screening chatbot / questionnaire drawer appeared
    chatbot = first_visible(
        driver,
        [
            "div[class*='chatbot']",
            "div[class*='apply-dialog']",
            "div.drawer-wrapper",
            "div[id*='chatbot']",
        ],
    )
    if chatbot is not None:
        return (
            "Requires Questionnaire",
            "Screening chatbot/questions opened; complete manually.",
        )

    # Check explicit applied confirmation
    applied_el = first_visible(
        driver,
        [
            "span.apply-message",
            "div[class*='apply-message']",
            "button#already-applied",
            "span[class*='applied-text']",
        ],
    )
    if applied_el is not None:
        text = applied_el.text.strip()
        if "applied" in text.lower():
            return "Applied", text

    # Fallback: check button text changed to Applied
    try:
        applied_xpath = driver.find_elements(
            By.XPATH,
            "//button[contains(translate(., 'APPLIED', 'applied'), 'applied')] | "
            "//span[contains(translate(., 'APPLIED', 'applied'), 'applied')]",
        )
        for el in applied_xpath:
            if el.is_displayed():
                txt = el.text.strip()
                if txt and ("applied" in txt.lower() or "you have applied" in txt.lower()):
                    return "Applied", txt
    except (NoSuchElementException, StaleElementReferenceException):
        pass

    # If redirected to another domain
    current_url = (driver.current_url or "").lower()
    if "naukri.com" not in current_url:
        return "External Application", f"Redirected to {driver.current_url}"

    return (
        "Failed or Other Reasons",
        "Could not confirm application status after clicking Apply.",
    )


def apply_to_job(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    job_url: str,
) -> dict[str, str]:
    record = {col: "" for col in JOBS_COLUMNS}
    record["job_id"] = extract_job_id(job_url)
    record["job_link"] = job_url

    original_window = driver.current_window_handle
    try:
        driver.execute_script("window.open(arguments[0], '_blank');", job_url)
        wait.until(lambda d: len(d.window_handles) > 1)
        new_window = [h for h in driver.window_handles if h != original_window][-1]
        driver.switch_to.window(new_window)

        human_delay(3.0, 5.0)
        wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))

        metadata = extract_job_metadata(driver)
        record.update(metadata)

        # Already applied check
        already_applied = first_visible(
            driver,
            [
                "button#already-applied",
                "span#already-applied",
                "button[class*='already-applied']",
            ],
        )
        if already_applied is not None:
            record["job_status"] = "Already Applied"
            record["notes"] = already_applied.text.strip()
            return record

        # External application check ("Apply on company site")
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
            record["notes"] = company_site_btn.text.strip() or "Apply on company site"
            return record

        # Direct internal Apply button
        apply_btn = first_visible(
            driver,
            [
                "button#apply-button",
                "button.apply-button",
                "button[id*='apply-button']",
            ],
        )
        if apply_btn is None:
            # Fallback by visible button text
            for candidate in driver.find_elements(By.TAG_NAME, "button"):
                try:
                    if not candidate.is_displayed():
                        continue
                    label = candidate.text.strip().lower()
                except StaleElementReferenceException:
                    continue
                if label == "applied" or "already applied" in label:
                    record["job_status"] = "Already Applied"
                    record["notes"] = candidate.text.strip()
                    return record
                if "company site" in label:
                    record["job_status"] = "External Application"
                    record["notes"] = candidate.text.strip()
                    return record
                if label == "apply":
                    apply_btn = candidate
                    break

        if apply_btn is None:
            record["job_status"] = "Failed or Other Reasons"
            record["notes"] = "Apply button not found."
            return record

        driver.execute_script(
            "arguments[0].scrollIntoView({block: 'center'});", apply_btn
        )
        human_delay(0.8, 1.5)
        apply_btn.click()

        status, notes = detect_status_after_click(driver)
        record["job_status"] = status
        record["notes"] = notes
        return record

    except (TimeoutException, WebDriverException) as exc:
        record["job_status"] = "Failed or Other Reasons"
        record["notes"] = f"Error: {type(exc).__name__}"
        return record
    finally:
        # Close job tab and return cleanly to the main window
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


def main() -> None:
    print("=== Easy Apply - Naukri Job Application Bot ===\n")

    search_url = prompt_naukri_url()
    use_creds = prompt_yes_no(
        "Enter Naukri email/password now? (Choose N to reuse saved session or log in manually)",
        default="N",
    )
    email = ""
    password = ""
    if use_creds:
        email = prompt_non_empty("Naukri email/username: ")
        password = getpass("Naukri password: ")

    max_pages = prompt_positive_int(
        "Maximum number of search pages to scan", default=3
    )
    max_applications = prompt_positive_int(
        "Maximum number of new jobs to process in this run", default=25
    )
    headless = prompt_yes_no(
        "Run Chrome in the background (headless mode)?", default="N"
    )

    jobs_df = load_jobs_df()
    existing_links = set(jobs_df["job_link"].astype(str).tolist())
    existing_ids = {
        jid for jid in jobs_df["job_id"].astype(str).tolist() if jid
    }

    driver = build_driver(headless=headless)
    wait = WebDriverWait(driver, 20)

    try:
        login_to_naukri(
            driver,
            wait,
            headless=headless,
            email=email,
            password=password,
        )

        collected_links = collect_job_links(driver, wait, search_url, max_pages)

        new_links: list[str] = []
        for link in collected_links:
            jid = extract_job_id(link)
            if link in existing_links or (jid and jid in existing_ids):
                continue
            new_links.append(link)

        print(
            f"\nCollected {len(collected_links)} total link(s); "
            f"{len(new_links)} are new (not in jobs.csv)."
        )

        if not new_links:
            print("No new jobs to apply to. Exiting.")
            return

        to_process = new_links[:max_applications]
        print(f"Processing up to {len(to_process)} job(s)...\n")

        applied_count = 0
        for idx, job_url in enumerate(to_process, start=1):
            print(f"[{idx}/{len(to_process)}] Opening: {job_url}")
            record = apply_to_job(driver, wait, job_url)
            status = record["job_status"]
            print(
                f"    -> {status}"
                + (f" ({record['job_role']} @ {record['company']})" if record["job_role"] else "")
            )

            jobs_df = pd.concat(
                [jobs_df, pd.DataFrame([record])], ignore_index=True
            )
            save_jobs_df(jobs_df)

            if record["job_link"]:
                existing_links.add(record["job_link"])
            if record["job_id"]:
                existing_ids.add(record["job_id"])

            if status == "Applied":
                applied_count += 1
            elif status == "Daily Quota Reached":
                print("\nStopping early because Naukri's daily apply quota was reached.")
                break

            human_delay(2.5, 5.5)

        print(
            f"\nDone! Applied to {applied_count} job(s). "
            f"All results saved to {JOBS_CSV_PATH}."
        )
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
