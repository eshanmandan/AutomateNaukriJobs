"""Unit tests for resume directory resolution and upload prompt detection."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from naukri_bot.chatbot import _wants_resume_upload, is_resume_upload_question
from naukri_bot.resumes import list_resumes, resolve_resume_path


class TestResumes(unittest.TestCase):
    def test_upload_prompt_detection_and_intent(self) -> None:
        self.assertTrue(
            is_resume_upload_question("Please upload your resume.", ["Upload Resume", "I'll do it later"])
        )
        self.assertTrue(
            is_resume_upload_question("Attach document", ["Upload Resume", "I'll do it later"])
        )
        self.assertFalse(
            is_resume_upload_question("What is your notice period?", ["0-15 Days", "30 Days"])
        )

        self.assertTrue(_wants_resume_upload("Upload Resume"))
        self.assertTrue(_wants_resume_upload("data_engineer.pdf"))
        self.assertFalse(_wants_resume_upload("I'll do it later"))
        self.assertFalse(_wants_resume_upload("SKIP"))
        self.assertFalse(_wants_resume_upload(""))

    def test_resolve_resume_path_priority_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rdir = Path(tmp)
            self.assertIsNone(resolve_resume_path("Upload Resume", resumes_dir=rdir))

            # Unsupported / empty files ignored
            (rdir / "notes.txt").write_text("ignore me", encoding="utf-8")
            (rdir / "empty.pdf").write_bytes(b"")
            self.assertEqual(list_resumes(rdir), [])

            older = rdir / "old_resume.pdf"
            newer = rdir / "new_resume.docx"
            older.write_bytes(b"%PDF-1.4 fake old")
            newer.write_bytes(b"PK fake new")
            now = time.time()
            os.utime(older, (now - 100, now - 100))
            os.utime(newer, (now, now))

            # Default auto-picks newest valid file
            self.assertEqual(resolve_resume_path("Upload Resume", resumes_dir=rdir), newer.resolve())

            # Explicit CLI filename overrides newest
            self.assertEqual(
                resolve_resume_path("Upload Resume", explicit_resume="old_resume.pdf", resumes_dir=rdir),
                older.resolve(),
            )

            # Explicit CSV filename overrides CLI flag
            self.assertEqual(
                resolve_resume_path("old_resume.pdf", explicit_resume="new_resume.docx", resumes_dir=rdir),
                older.resolve(),
            )

            # Missing explicit filename returns None instead of silently uploading wrong file
            self.assertIsNone(resolve_resume_path("missing.pdf", resumes_dir=rdir))


if __name__ == "__main__":
    unittest.main()
