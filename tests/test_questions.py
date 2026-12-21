"""Unit tests for the questions.csv Q&A feedback loop."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from naukri_bot.questions import (
    QuestionStore,
    normalize_question,
    validate_option_match,
)


class TestQuestions(unittest.TestCase):
    def test_normalize_question_stability(self) -> None:
        a = normalize_question("• What is your Notice Period? ")
        b = normalize_question("what is your notice   period:")
        self.assertEqual(a, b)
        self.assertEqual(a, "what is your notice period")

    def test_feedback_loop_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            q_path = Path(tmp) / "questions.csv"
            store = QuestionStore(q_path)

            q_text = "What is your notice period?"
            state, ans, row = store.lookup(q_text)
            self.assertEqual(state, "NEW")
            self.assertEqual(ans, "")
            self.assertIsNone(row)

            # First encounter -> PENDING
            store.record_question(
                q_text,
                input_type="radio",
                options=["0-15 Days", "15-30 Days"],
                job_id="201226005157",
                job_link="https://www.naukri.com/job-listings-x-201226005157",
            )
            state, _, _ = store.lookup(q_text)
            self.assertEqual(state, "PENDING")

            # Repeat encounter merges options and increments times_seen
            store.record_question(
                "what is your notice period",
                input_type="radio",
                options=["15-30 Days", "30-60 Days"],
            )
            self.assertEqual(len(store.df), 1)
            self.assertEqual(store.df.at[0, "times_seen"], "2")
            self.assertEqual(
                store.df.at[0, "options"], "0-15 Days|15-30 Days|30-60 Days"
            )

            # User edits CSV to fill `answer` (even leaving `status` as PENDING)
            store.df.at[0, "answer"] = "15-30 Days"
            store.save()

            # Reload in next run -> auto-promotes to ANSWERED
            store_next = QuestionStore(q_path)
            state, ans, _ = store_next.lookup(q_text)
            self.assertEqual(state, "ANSWERED")
            self.assertEqual(ans, "15-30 Days")
            self.assertEqual(store_next.df.at[0, "status"], "ANSWERED")

    def test_skip_and_mismatch_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            q_path = Path(tmp) / "questions.csv"
            store = QuestionStore(q_path)

            store.record_question("Are you willing to work night shifts?", status="SKIP")
            state, ans, _ = store.lookup("Are you willing to work night shifts?")
            self.assertEqual(state, "SKIP")
            self.assertEqual(ans, "")

            store.record_question(
                "Current location?",
                input_type="radio",
                options=["Bengaluru", "Mumbai"],
                answer="Pune",
            )
            store.mark_mismatch("Current location?", options=["Bengaluru", "Mumbai", "Delhi"])
            state, ans, _ = store.lookup("Current location?")
            self.assertEqual(state, "ANSWER_MISMATCH")
            self.assertEqual(ans, "Pune")

    def test_validate_option_match(self) -> None:
        opts = ["0-15 Days", "15-30 Days", "Immediate"]
        matched, ok = validate_option_match("  15-30 days ", opts)
        self.assertTrue(ok)
        self.assertEqual(matched, ["15-30 Days"])

        matched, ok = validate_option_match("90 Days", opts)
        self.assertFalse(ok)
        self.assertEqual(matched, [])

        matched, ok = validate_option_match("Immediate|0-15 days", opts, multi=True)
        self.assertTrue(ok)
        self.assertEqual(matched, ["Immediate", "0-15 Days"])

        # Smart apostrophe vs straight apostrophe
        matched, ok = validate_option_match(
            "I don't have a disability",
            ["I have a disability", "I don’t have a disability"],
        )
        self.assertTrue(ok)
        self.assertEqual(matched, ["I don’t have a disability"])


if __name__ == "__main__":
    unittest.main()
