"""Backward-compatible atomic CSV persistence for jobs.csv."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from naukri_bot.classifier import classify_job_url

BASE_DIR = Path(__file__).resolve().parent.parent
JOBS_CSV_PATH = BASE_DIR / "jobs.csv"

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

STATUS_TO_APPLY_PATH = {
    "Applied": "direct_1click",
    "Applied (Chatbot)": "chatbot",
    "Already Applied": "already_applied",
    "External Application": "company_site",
    "Skipped - External": "skipped_external",
    "Requires Questionnaire": "chatbot",
    "Pending User Answer": "chatbot",
    "Expired / Closed": "expired",
    "Daily Quota Reached": "unknown",
    "Failed or Other Reasons": "unknown",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def atomic_write_csv(df: pd.DataFrame, path: Path) -> None:
    """Write DataFrame atomically via temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    df.to_csv(tmp_path, index=False)
    os.replace(tmp_path, path)


def load_jobs_df(path: Path = JOBS_CSV_PATH) -> pd.DataFrame:
    """Load jobs CSV with all columns preserved as strings (keeps leading zeros)."""
    if path.exists():
        try:
            df = pd.read_csv(path, dtype=str).fillna("")
            for col in JOBS_COLUMNS:
                if col not in df.columns:
                    df[col] = ""
            return df[JOBS_COLUMNS]
        except pd.errors.EmptyDataError:
            pass
    return pd.DataFrame(columns=JOBS_COLUMNS)


def save_jobs_df(df: pd.DataFrame, path: Path = JOBS_CSV_PATH) -> None:
    for col in JOBS_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    atomic_write_csv(df[JOBS_COLUMNS], path)


def empty_job_record(job_url: str) -> dict[str, str]:
    classification = classify_job_url(job_url)
    record = {col: "" for col in JOBS_COLUMNS}
    record["job_id"] = classification["job_id"]
    record["job_link"] = job_url
    record["channel_code"] = classification["channel_code"]
    record["posted_id_date"] = classification["posted_id_date"]
    record["predicted_channel"] = classification["predicted_channel"]
    return record


def upsert_job_record(df: pd.DataFrame, record: dict[str, str]) -> pd.DataFrame:
    """Insert or update a job row matched by job_id (preferred) or job_link."""
    for col in JOBS_COLUMNS:
        if col not in df.columns:
            df[col] = ""

    normalized = {col: str(record.get(col, "") or "") for col in JOBS_COLUMNS}
    if normalized["job_link"] and not normalized["channel_code"]:
        cls = classify_job_url(normalized["job_link"])
        normalized["job_id"] = normalized["job_id"] or cls["job_id"]
        normalized["channel_code"] = cls["channel_code"]
        normalized["posted_id_date"] = cls["posted_id_date"]
        normalized["predicted_channel"] = cls["predicted_channel"]

    normalized["last_updated"] = utc_now_iso()

    mask = pd.Series(False, index=df.index)
    if normalized["job_id"]:
        mask = df["job_id"].astype(str) == normalized["job_id"]
    if not mask.any() and normalized["job_link"]:
        mask = df["job_link"].astype(str) == normalized["job_link"]

    if mask.any():
        idx = df.index[mask][0]
        prev_attempts = str(df.at[idx, "attempt_count"]).strip()
        attempts = int(prev_attempts) + 1 if prev_attempts.isdigit() else 2
        normalized["attempt_count"] = str(attempts)
        for col in JOBS_COLUMNS:
            # Keep previously captured metadata if the new attempt left it empty
            if col in {"job_status", "notes", "apply_path", "last_updated", "attempt_count"}:
                df.at[idx, col] = normalized[col]
            elif normalized[col]:
                df.at[idx, col] = normalized[col]
        return df

    if not normalized["attempt_count"]:
        normalized["attempt_count"] = "1"
    return pd.concat([df, pd.DataFrame([normalized])], ignore_index=True)


def backfill_and_segregate_csv(path: Path = JOBS_CSV_PATH) -> dict[str, Any]:
    """Enrich existing jobs.csv rows with classification columns and summarize."""
    df = load_jobs_df(path)
    now = utc_now_iso()

    for idx in df.index:
        url = str(df.at[idx, "job_link"])
        cls = classify_job_url(url)
        if not df.at[idx, "job_id"]:
            df.at[idx, "job_id"] = cls["job_id"]
        df.at[idx, "channel_code"] = cls["channel_code"]
        df.at[idx, "posted_id_date"] = cls["posted_id_date"]
        df.at[idx, "predicted_channel"] = cls["predicted_channel"]
        if not df.at[idx, "apply_path"]:
            status = str(df.at[idx, "job_status"])
            df.at[idx, "apply_path"] = STATUS_TO_APPLY_PATH.get(status, "unknown")
        if not df.at[idx, "attempt_count"]:
            df.at[idx, "attempt_count"] = "1"
        if not df.at[idx, "last_updated"]:
            df.at[idx, "last_updated"] = now

    if len(df) > 0:
        save_jobs_df(df, path)

    channel_counts = (
        df["predicted_channel"].value_counts().to_dict() if len(df) else {}
    )
    status_counts = df["job_status"].value_counts().to_dict() if len(df) else {}
    code_by_status = (
        pd.crosstab(df["channel_code"], df["job_status"]).to_dict()
        if len(df)
        else {}
    )
    path_counts = df["apply_path"].value_counts().to_dict() if len(df) else {}

    return {
        "total_rows": len(df),
        "predicted_channel_counts": channel_counts,
        "status_counts": status_counts,
        "apply_path_counts": path_counts,
        "code_by_status": code_by_status,
    }
