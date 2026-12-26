"""Unit tests for run-resumption logic in AutomateNaukri.

Covers the case where a run is interrupted (e.g. laptop sleep): completed
jobs are skipped, previously-failed jobs are retried up to ``--max-attempts``,
and brand-new links are always included.
"""

from __future__ import annotations

import pandas as pd
import unittest

from AutomateNaukri import (
    MAX_ATTEMPTS,
    TERMINAL_STATUSES,
    _candidate_links_for_resume,
)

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
    "channel_code",
    "posted_id_date",
    "predicted_channel",
    "apply_path",
    "captured_questions",
    "attempt_count",
    "last_updated",
]


def _df(rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=JOBS_COLUMNS)


LINKS = [
    "https://www.naukri.com/job-listings-a-041226013294",
    "https://www.naukri.com/job-listings-b-041226013295",
    "https://www.naukri.com/job-listings-c-041226013296",
    "https://www.naukri.com/job-listings-d-041226013297",
    "https://www.naukri.com/job-listings-e-041226013298",
]


class TestResumeFilter(unittest.TestCase):
    def test_skips_terminal_and_retries_failed_within_attempts(self) -> None:
        df = _df(
            [
                {"job_link": LINKS[0], "job_status": "Applied", "attempt_count": "1"},
                {"job_link": LINKS[1], "job_status": "Failed or Other Reasons", "attempt_count": "1"},
                {"job_link": LINKS[2], "job_status": "Failed or Other Reasons", "attempt_count": "3"},
                {"job_link": LINKS[3], "job_status": "Already Applied", "attempt_count": "1"},
            ]
        )
        candidates, info = _candidate_links_for_resume(df, LINKS, MAX_ATTEMPTS)

        # LINKS[0] Applied (terminal) -> skipped
        # LINKS[1] Failed, attempt 1 < 3 -> retried
        # LINKS[2] Failed, attempt 3 not < 3 -> skipped
        # LINKS[3] Already Applied (terminal) -> skipped
        # LINKS[4] new -> included
        self.assertEqual(candidates, [LINKS[1], LINKS[4]])
        self.assertEqual(info["new"], 1)
        self.assertEqual(info["retry"], 1)
        self.assertEqual(info["skipped"], 3)

    def test_all_new_links_included(self) -> None:
        df = _df([])
        candidates, info = _candidate_links_for_resume(df, LINKS[:3], MAX_ATTEMPTS)
        self.assertEqual(candidates, LINKS[:3])
        self.assertEqual(info["new"], 3)
        self.assertEqual(info["retry"], 0)
        self.assertEqual(info["skipped"], 0)

    def test_max_attempts_bounds_retry(self) -> None:
        df = _df(
            [
                {"job_link": LINKS[0], "job_status": "Failed or Other Reasons", "attempt_count": "1"},
                {"job_link": LINKS[1], "job_status": "Failed or Other Reasons", "attempt_count": "2"},
            ]
        )
        candidates, _ = _candidate_links_for_resume(df, LINKS[:2], max_attempts=2)
        # attempt 1 < 2 retried; attempt 2 not < 2 skipped
        self.assertEqual(candidates, [LINKS[0]])

    def test_every_terminal_status_is_skipped(self) -> None:
        for status in TERMINAL_STATUSES:
            df = _df(
                [{"job_link": LINKS[0], "job_status": status, "attempt_count": "1"}]
            )
            # Only collect LINKS[0] (the terminal one); nothing new to include.
            candidates, info = _candidate_links_for_resume(df, [LINKS[0]], MAX_ATTEMPTS)
            self.assertEqual(candidates, [], msg=status)
            self.assertEqual(info["skipped"], 1, msg=status)


if __name__ == "__main__":
    unittest.main()
