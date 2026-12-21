"""URL and job-ID classification helpers (no Selenium dependency)."""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

JOB_ID_PATTERN = re.compile(r"(?:-|/)(\d{9,15})(?:\?|$|/)")

# Observed across jobs.csv: 14/14 External Application rows have channel code "50",
# while 11/11 internal on-platform rows have codes "00", "01", or "03".
EXTERNAL_CHANNEL_CODES = frozenset({"50"})
MULTI_CITY_SLUG = "kolkata-mumbai-new-delhi-hyderabad-pune-chennai-bengaluru"


def extract_job_id(url: str) -> str:
    """Extract numeric Naukri job ID from a listing URL."""
    if not url:
        return ""
    match = JOB_ID_PATTERN.search(url)
    if match:
        return match.group(1)
    path_only = url.split("?", 1)[0]
    digits = re.findall(r"\d+", path_only)
    if digits:
        return digits[-1]
    return ""


def parse_id_date(job_id: str) -> str:
    """Parse the leading DDMMYY posting date from a 12-digit Naukri job ID."""
    if len(job_id) != 12 or not job_id.isdigit():
        return ""
    raw_date = job_id[:6]
    try:
        dt = datetime.strptime(raw_date, "%d%m%y")
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return ""


def has_multi_city_slug(url: str) -> bool:
    """Return True if the URL path contains Naukri's 7-city aggregator slug."""
    if not url:
        return False
    path = urlparse(url).path.lower()
    return MULTI_CITY_SLUG in path


def classify_job_url(url: str) -> dict[str, str]:
    """Classify a Naukri listing URL as likely_internal, likely_external, or unknown."""
    job_id = extract_job_id(url)
    channel_code = job_id[6:8] if len(job_id) == 12 and job_id.isdigit() else ""
    posted_id_date = parse_id_date(job_id)
    multi_city = has_multi_city_slug(url)

    if channel_code in EXTERNAL_CHANNEL_CODES:
        predicted_channel = "likely_external"
        prediction_reason = f"channel_code={channel_code}"
    elif channel_code:
        predicted_channel = "likely_internal"
        prediction_reason = f"channel_code={channel_code}"
    else:
        predicted_channel = "unknown"
        prediction_reason = "unrecognized_job_id_format"

    return {
        "job_id": job_id,
        "channel_code": channel_code,
        "posted_id_date": posted_id_date,
        "predicted_channel": predicted_channel,
        "prediction_reason": prediction_reason,
        "has_multi_city_slug": "true" if multi_city else "false",
    }
