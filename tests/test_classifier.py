"""Unit tests for URL/job-ID classification and atomic CSV storage."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from naukri_bot.classifier import (
    classify_job_url,
    extract_job_id,
    has_multi_city_slug,
    parse_id_date,
)
from naukri_bot.storage import (
    JOBS_CSV_PATH,
    empty_job_record,
    load_jobs_df,
    save_jobs_df,
    upsert_job_record,
)


class TestClassifier(unittest.TestCase):
    def test_extract_job_id_preserves_leading_zero(self) -> None:
        url = "https://www.naukri.com/job-listings-data-engineer-acme-mumbai-010525502789"
        self.assertEqual(extract_job_id(url), "010525502789")

    def test_parse_id_date_valid_and_invalid(self) -> None:
        self.assertEqual(parse_id_date("201226005157"), "2026-12-20")
        self.assertEqual(parse_id_date("010525502789"), "2025-05-01")
        self.assertEqual(parse_id_date("999999501234"), "")
        self.assertEqual(parse_id_date("12345"), "")

    def test_classify_external_channel_50(self) -> None:
        url = (
            "https://www.naukri.com/job-listings-data-engineer-infosys-logicplanet-it-services-"
            "kolkata-mumbai-new-delhi-hyderabad-pune-chennai-bengaluru-4-to-6-years-200226504845"
        )
        cls = classify_job_url(url)
        self.assertEqual(cls["job_id"], "200226504845")
        self.assertEqual(cls["channel_code"], "50")
        self.assertEqual(cls["posted_id_date"], "2026-02-20")
        self.assertEqual(cls["predicted_channel"], "likely_external")
        self.assertEqual(cls["has_multi_city_slug"], "true")

    def test_classify_internal_channels(self) -> None:
        for url, code in [
            ("https://www.naukri.com/job-listings-data-engineer-x-201226005157", "00"),
            ("https://www.naukri.com/job-listings-data-engineer-x-041226013294", "01"),
            ("https://www.naukri.com/job-listings-data-engineer-x-161226030761", "03"),
        ]:
            cls = classify_job_url(url)
            self.assertEqual(cls["channel_code"], code)
            self.assertEqual(cls["predicted_channel"], "likely_internal")
            self.assertFalse(has_multi_city_slug(url))

    def test_classify_unknown_url(self) -> None:
        cls = classify_job_url("https://www.naukri.com/data-engineer-jobs")
        self.assertEqual(cls["predicted_channel"], "unknown")
        self.assertEqual(cls["job_id"], "")

    def test_existing_jobs_csv_segregation_regression(self) -> None:
        if not JOBS_CSV_PATH.exists():
            self.skipTest("jobs.csv not present")
        df = load_jobs_df(JOBS_CSV_PATH)
        if len(df) == 0:
            self.skipTest("jobs.csv is empty")
        external = df[df["job_status"] == "External Application"]
        internal = df[df["job_status"] == "Requires Questionnaire"]
        if len(external) == 14 and len(internal) == 11:
            for url in external["job_link"]:
                self.assertEqual(classify_job_url(url)["predicted_channel"], "likely_external")
            for url in internal["job_link"]:
                self.assertEqual(classify_job_url(url)["predicted_channel"], "likely_internal")


class TestStorage(unittest.TestCase):
    def test_atomic_save_preserves_leading_zeros_and_upsert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "jobs.csv"
            df = load_jobs_df(csv_path)
            url = "https://www.naukri.com/job-listings-data-engineer-acme-041226013294"

            rec1 = empty_job_record(url)
            rec1["job_status"] = "Pending User Answer"
            rec1["job_role"] = "Data Engineer"
            rec1["company"] = "Acme"
            rec1["apply_path"] = "chatbot"
            df = upsert_job_record(df, rec1)
            save_jobs_df(df, csv_path)

            reloaded = load_jobs_df(csv_path)
            self.assertEqual(len(reloaded), 1)
            self.assertEqual(reloaded.at[0, "job_id"], "041226013294")
            self.assertEqual(reloaded.at[0, "attempt_count"], "1")

            # Retry updates in place, keeps metadata, increments attempt_count
            rec2 = empty_job_record(url)
            rec2["job_status"] = "Applied (Chatbot)"
            rec2["apply_path"] = "chatbot"
            rec2["notes"] = "Completed screening chatbot."
            reloaded = upsert_job_record(reloaded, rec2)
            save_jobs_df(reloaded, csv_path)

            final = load_jobs_df(csv_path)
            self.assertEqual(len(final), 1)
            self.assertEqual(final.at[0, "job_status"], "Applied (Chatbot)")
            self.assertEqual(final.at[0, "job_role"], "Data Engineer")
            self.assertEqual(final.at[0, "company"], "Acme")
            self.assertEqual(final.at[0, "attempt_count"], "2")


if __name__ == "__main__":
    unittest.main()
