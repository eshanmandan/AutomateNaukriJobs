"""Unit tests for the hardened apply state machine (single-tab navigation)."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from selenium.common.exceptions import NoSuchElementException
from selenium.webdriver.common.by import By

from naukri_bot.applier import apply_to_job


class _FakeElement:
    """Minimal DOM element stub."""

    def __init__(self, text: str = "") -> None:
        self.text = text

    def is_displayed(self) -> bool:
        return True

    def get_attribute(self, name: str):
        return None

    def click(self) -> None:
        return None


class _FakeSwitchTo:
    def __init__(self) -> None:
        self.window_calls: list = []

    def window(self, handle):
        self.window_calls.append(handle)
        return self


class _FakeDriver:
    """In-process driver stub that stays on a single tab (no window.open)."""

    def __init__(self, job_url: str) -> None:
        self.job_url = job_url
        self.get_calls: list[str] = []
        self.execute_script_calls: list = []
        self.close_calls: list = []
        self.switch_to = _FakeSwitchTo()

    @property
    def current_url(self) -> str:
        return self.job_url

    @property
    def current_window_handle(self) -> str:
        return "handle-main"

    @property
    def window_handles(self) -> list[str]:
        return ["handle-main"]

    def get(self, url: str) -> None:
        self.get_calls.append(url)
        self.job_url = url

    def execute_script(self, script: str, *args) -> None:
        self.execute_script_calls.append((script, args))

    def close(self) -> None:
        self.close_calls.append(True)

    def find_element(self, by, value):
        if by == By.TAG_NAME and value == "body":
            return _FakeElement("")
        raise NoSuchElementException("no such element")

    def find_elements(self, by, value):
        return []


class _FakeWait:
    def __init__(self, driver) -> None:
        self.driver = driver

    def until(self, method, message=""):
        return method(self.driver)


class TestApplySingleTab(unittest.TestCase):
    def setUp(self) -> None:
        self.job_url = "https://www.naukri.com/job-listings-data-engineer-acme-041226013294"
        self.driver = _FakeDriver(self.job_url)
        self.wait = _FakeWait(self.driver)
        self.question_store = MagicMock()

    def test_navigates_in_same_tab_without_opening_new_window(self) -> None:
        # Empty page body: no gate, not expired, not already applied, no
        # apply button -> early return before any click/chatbot path.
        with patch("naukri_bot.applier.human_delay", return_value=None):
            record = apply_to_job(
                driver=self.driver,
                wait=self.wait,
                job_url=self.job_url,
                question_store=self.question_store,
                inspect=False,
                ask_interactively=False,
                resume_path=None,
            )

        # Navigation happened in the current tab via driver.get(...).
        self.assertEqual(self.driver.get_calls, [self.job_url])

        # No new tab opened, no window handle switching, no tab close.
        self.assertEqual(self.driver.execute_script_calls, [])
        self.assertEqual(self.driver.switch_to.window_calls, [])
        self.assertEqual(self.driver.close_calls, [])

        # Still on a single tab; original handle unchanged.
        self.assertEqual(len(self.driver.window_handles), 1)
        self.assertEqual(self.driver.current_window_handle, "handle-main")

        # Early-return path recorded a failure because no apply button existed.
        self.assertEqual(record["job_status"], "Failed or Other Reasons")
        self.assertEqual(record["apply_path"], "unknown")
        self.assertEqual(record["job_link"], self.job_url)

    def test_apply_button_not_found_records_failure(self) -> None:
        with patch("naukri_bot.applier.human_delay", return_value=None):
            record = apply_to_job(
                driver=self.driver,
                wait=self.wait,
                job_url=self.job_url,
                question_store=self.question_store,
                inspect=False,
                ask_interactively=False,
                resume_path=None,
            )
        self.assertEqual(record["notes"], "Apply button not found.")


if __name__ == "__main__":
    unittest.main()
