"""Human-in-the-loop CSV Q&A store for Naukri screening chatbot questions.

Workflow:
1. Bot encounters a new question -> saves row to questions.csv with status=PENDING.
2. User opens questions.csv and fills in the `answer` column (status auto-promotes
   to ANSWERED on next run, or user can set status=SKIP).
3. Next run autofills matching questions automatically and tracks times_seen.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from naukri_bot.storage import atomic_write_csv, utc_now_iso

BASE_DIR = Path(__file__).resolve().parent.parent
QUESTIONS_CSV_PATH = BASE_DIR / "questions.csv"

QUESTIONS_COLUMNS = [
    "question_id",
    "normalized_question",
    "raw_question",
    "input_type",
    "options",
    "answer",
    "status",
    "times_seen",
    "sample_job_id",
    "sample_job_link",
    "last_seen",
]

OPTION_SEP = "|"


def normalize_question(text: str) -> str:
    """Normalize a screening question for stable deduplication and matching."""
    cleaned = (text or "").strip().lower()
    cleaned = re.sub(r"^[•*\-–—]+\s*", "", cleaned)
    cleaned = re.sub(r"[\u2018\u2019\u201c\u201d]", "'", cleaned)
    cleaned = re.sub(r"[?!.,:;]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def make_question_id(normalized: str) -> str:
    digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:8]
    return f"q_{digest}"


def _merge_options(existing: str, new_options: Optional[list[str]]) -> str:
    items: list[str] = []
    seen: set[str] = set()
    for part in (existing or "").split(OPTION_SEP):
        val = part.strip()
        if val and val.lower() not in seen:
            seen.add(val.lower())
            items.append(val)
    for opt in new_options or []:
        val = str(opt).strip()
        if val and val.lower() not in seen:
            seen.add(val.lower())
            items.append(val)
    return OPTION_SEP.join(items)


def split_options(options_str: str) -> list[str]:
    return [part.strip() for part in (options_str or "").split(OPTION_SEP) if part.strip()]


def validate_option_match(
    answer: str,
    available_options: list[str],
    multi: bool = False,
) -> tuple[list[str], bool]:
    """Match user's CSV answer against live DOM option labels (case-insensitive).

    Returns (matched_labels, is_valid).
    """
    if not available_options:
        return ([answer.strip()] if answer.strip() else []), bool(answer.strip())

    def _norm(val: str) -> str:
        s = re.sub(r"[\u2018\u2019\u201c\u201d]", "'", val.strip().lower())
        return re.sub(r"\s+", " ", s)

    option_map = {_norm(opt): opt for opt in available_options}
    wanted = split_options(answer) if multi else [answer.strip()]
    wanted = [w for w in wanted if w]
    if not wanted:
        return [], False

    matched: list[str] = []
    for item in wanted:
        key = _norm(item)
        if key not in option_map:
            return [], False
        matched.append(option_map[key])
    return matched, True


class QuestionStore:
    """Manages reading, matching, recording, and atomically saving questions.csv."""

    def __init__(self, path: Path = QUESTIONS_CSV_PATH) -> None:
        self.path = path
        self.df = self._load()
        self.newly_added: list[str] = []

    def _load(self) -> pd.DataFrame:
        if self.path.exists():
            try:
                df = pd.read_csv(self.path, dtype=str).fillna("")
                for col in QUESTIONS_COLUMNS:
                    if col not in df.columns:
                        df[col] = ""
                return df[QUESTIONS_COLUMNS]
            except pd.errors.EmptyDataError:
                pass
        return pd.DataFrame(columns=QUESTIONS_COLUMNS)

    def save(self) -> None:
        for col in QUESTIONS_COLUMNS:
            if col not in self.df.columns:
                self.df[col] = ""
        atomic_write_csv(self.df[QUESTIONS_COLUMNS], self.path)

    def _find_index(self, normalized: str) -> Optional[int]:
        if not normalized or self.df.empty:
            return None
        matches = self.df.index[self.df["normalized_question"].astype(str) == normalized]
        if len(matches) == 0:
            return None
        return int(matches[0])

    def lookup(self, raw_question: str) -> tuple[str, str, Optional[dict[str, str]]]:
        """Look up a question.

        Returns (state, answer, row_dict) where state is one of:
        - "NEW": never seen before
        - "PENDING": seen before, awaiting user answer
        - "ANSWERED": has a non-empty answer (auto-promotes blank/PENDING status)
        - "SKIP": user explicitly marked SKIP
        - "ANSWER_MISMATCH": previous answer did not match DOM options
        """
        norm = normalize_question(raw_question)
        idx = self._find_index(norm)
        if idx is None:
            return "NEW", "", None

        status = str(self.df.at[idx, "status"]).strip().upper()
        answer = str(self.df.at[idx, "answer"]).strip()

        if status == "SKIP":
            return "SKIP", "", self.df.loc[idx].to_dict()

        if status == "ANSWER_MISMATCH":
            return "ANSWER_MISMATCH", answer, self.df.loc[idx].to_dict()

        if answer:
            if status != "ANSWERED":
                self.df.at[idx, "status"] = "ANSWERED"
                self.save()
            return "ANSWERED", answer, self.df.loc[idx].to_dict()

        return "PENDING", "", self.df.loc[idx].to_dict()

    def record_question(
        self,
        raw_question: str,
        input_type: str = "unknown",
        options: Optional[list[str]] = None,
        job_id: str = "",
        job_link: str = "",
        answer: str = "",
        status: Optional[str] = None,
    ) -> dict[str, str]:
        """Insert a new question or update metadata/times_seen for an existing one."""
        norm = normalize_question(raw_question)
        if not norm:
            return {}

        now = utc_now_iso()
        idx = self._find_index(norm)
        if idx is not None:
            prev_seen = str(self.df.at[idx, "times_seen"]).strip()
            count = int(prev_seen) + 1 if prev_seen.isdigit() else 1
            self.df.at[idx, "times_seen"] = str(count)
            self.df.at[idx, "last_seen"] = now
            if input_type and (
                not self.df.at[idx, "input_type"]
                or self.df.at[idx, "input_type"] == "unknown"
            ):
                self.df.at[idx, "input_type"] = input_type
            merged_opts = _merge_options(str(self.df.at[idx, "options"]), options)
            if merged_opts:
                self.df.at[idx, "options"] = merged_opts
            if answer.strip():
                self.df.at[idx, "answer"] = answer.strip()
                self.df.at[idx, "status"] = status or "ANSWERED"
            elif status:
                self.df.at[idx, "status"] = status
            if not self.df.at[idx, "sample_job_id"] and job_id:
                self.df.at[idx, "sample_job_id"] = job_id
            if not self.df.at[idx, "sample_job_link"] and job_link:
                self.df.at[idx, "sample_job_link"] = job_link
            self.save()
            return self.df.loc[idx].to_dict()

        resolved_status = status or ("ANSWERED" if answer.strip() else "PENDING")
        row = {
            "question_id": make_question_id(norm),
            "normalized_question": norm,
            "raw_question": raw_question.strip(),
            "input_type": input_type or "unknown",
            "options": _merge_options("", options),
            "answer": answer.strip(),
            "status": resolved_status,
            "times_seen": "1",
            "sample_job_id": job_id,
            "sample_job_link": job_link,
            "last_seen": now,
        }
        self.df = pd.concat([self.df, pd.DataFrame([row])], ignore_index=True)
        self.save()
        if resolved_status == "PENDING":
            self.newly_added.append(row["raw_question"])
        return row

    def mark_mismatch(
        self,
        raw_question: str,
        options: Optional[list[str]] = None,
    ) -> None:
        norm = normalize_question(raw_question)
        idx = self._find_index(norm)
        if idx is None:
            return
        self.df.at[idx, "status"] = "ANSWER_MISMATCH"
        if options:
            self.df.at[idx, "options"] = _merge_options(
                str(self.df.at[idx, "options"]), options
            )
        self.df.at[idx, "last_seen"] = utc_now_iso()
        self.save()

    def summary(self) -> dict[str, Any]:
        counts = self.df["status"].str.upper().value_counts().to_dict() if not self.df.empty else {}
        pending_rows = []
        if not self.df.empty:
            mask = self.df["status"].str.upper().isin(["PENDING", "ANSWER_MISMATCH"])
            pending_rows = self.df.loc[mask, ["question_id", "raw_question", "input_type", "options", "status"]].to_dict(orient="records")
        return {
            "total": len(self.df),
            "counts": counts,
            "newly_added_this_run": len(self.newly_added),
            "pending_rows": pending_rows,
            "path": str(self.path),
        }
