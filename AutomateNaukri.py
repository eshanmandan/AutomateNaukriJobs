"""Easy Apply - On-Platform Naukri Job Application Bot.

Modular CLI supporting:
- URL/job-ID segregation (`--segregate-csv`) before opening tabs
- Default skipping of external company-site listings (`channel_code == 50`)
- Hardened on-platform apply state machine with `--inspect` DOM snapshots
- Human-in-the-loop `questions.csv` feedback loop (`--retry-pending`, `--ask-questions`)
- Safe dry-run mode (`--dry-run`) and atomic CSV writes
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from getpass import getpass
from typing import Optional

import pandas as pd

from selenium.webdriver.support.ui import WebDriverWait

from naukri_bot.applier import apply_to_job
from naukri_bot.browser import build_driver, collect_job_links, human_delay, login_to_naukri
from naukri_bot.classifier import classify_job_url, extract_job_id
from naukri_bot.questions import QUESTIONS_CSV_PATH, QuestionStore
from naukri_bot.storage import (
    JOBS_CSV_PATH,
    backfill_and_segregate_csv,
    empty_job_record,
    load_jobs_df,
    save_jobs_df,
    upsert_job_record,
)

RETRYABLE_STATUSES = {"Requires Questionnaire", "Pending User Answer"}
STOP_STATUSES = {"Daily Quota Reached", "Blocked - Auth / CAPTCHA"}

# Statuses considered final for a job — once recorded they are skipped on a
# subsequent run, so an interrupted batch resumes cleanly without re-doing
# completed work.
TERMINAL_STATUSES = {
    "Applied",
    "Already Applied",
    "Expired / Closed",
    "External Application",
    "Skipped - External",
    "Daily Quota Reached",
    "Blocked - Auth / CAPTCHA",
}

# Maximum times a previously-failed job will be retried on resume before it
# is left alone, so a flaky job cannot be re-attempted forever.
MAX_ATTEMPTS = 3


def prompt_non_empty(message: str) -> str:
    while True:
        value = input(message).strip()
        if value:
            return value
        print("This field cannot be blank. Please try again.")


def prompt_naukri_url() -> str:
    while True:
        url = input("Please enter the filtered Naukri jobs search URL:\n").strip()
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


def print_segregation_report(summary: dict) -> None:
    print(f"=== Segregation Report for {JOBS_CSV_PATH.name} ===")
    print(f"Total rows: {summary['total_rows']}")
    print("\nPredicted channel (from URL / job_id[6:8]):")
    for k, v in sorted(summary["predicted_channel_counts"].items()):
        print(f"  - {k or 'unknown'}: {v}")
    print("\nActual job_status:")
    for k, v in sorted(summary["status_counts"].items()):
        print(f"  - {k or 'unknown'}: {v}")
    print("\nApply path:")
    for k, v in sorted(summary["apply_path_counts"].items()):
        print(f"  - {k or 'unknown'}: {v}")


def print_questions_summary(store: QuestionStore) -> None:
    summary = store.summary()
    if summary["total"] == 0:
        return
    print(f"\n=== Screening Questions Feedback Loop ({QUESTIONS_CSV_PATH.name}) ===")
    print(
        f"Total tracked: {summary['total']} | "
        f"New this run: {summary['newly_added_this_run']} | "
        f"Counts: {summary['counts']}"
    )
    pending = summary["pending_rows"]
    if pending:
        print(
            f"\nAction needed: {len(pending)} question(s) need your input in {summary['path']}:"
        )
        for row in pending[:10]:
            opts = f" [options: {row['options']}]" if row["options"] else ""
            print(f"  - ({row['status']}, {row['input_type']}) {row['raw_question']}{opts}")
        if len(pending) > 10:
            print(f"  ... and {len(pending) - 10} more.")
        print(
            "\nAfter filling the `answer` column in questions.csv, run:\n"
            "  python3 AutomateNaukri.py --retry-pending --max-apply 10"
        )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="On-platform Naukri.com job application bot with questions.csv feedback loop."
    )
    parser.add_argument("--url", help="Filtered Naukri search URL.")
    parser.add_argument(
        "--segregate-csv",
        action="store_true",
        help="Enrich and summarize existing jobs.csv by channel/path without opening Chrome.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scan and classify search results without opening job tabs or modifying jobs.csv.",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Save sanitized HTML/text/screenshot snapshots for chatbot drawers & unknown states.",
    )
    parser.add_argument(
        "--retry-pending",
        action="store_true",
        help="Re-open existing Requires Questionnaire / Pending User Answer rows from jobs.csv.",
    )
    parser.add_argument(
        "--ask-questions",
        action="store_true",
        help="Prompt in terminal for new chatbot questions and save answers to questions.csv.",
    )
    parser.add_argument(
        "--verify-external",
        action="store_true",
        help="Open likely_external (job_id[6:8] == '50') tabs instead of skipping them.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=3,
        help="Maximum search result pages to scan (default: 3).",
    )
    parser.add_argument(
        "--max-apply",
        type=int,
        default=15,
        help="Maximum on-platform jobs to process in this run (default: 15).",
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=3,
        help="Maximum times a previously-failed job is retried on resume (default: 3).",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Chrome in headless mode (requires existing saved session).",
    )
    parser.add_argument(
        "--use-creds",
        action="store_true",
        help="Prompt for Naukri email/password if saved session is expired.",
    )
    parser.add_argument(
        "--resume",
        help="Resume file path or filename inside resumes/ to use for upload prompts.",
    )
    return parser.parse_args(argv)


def _validate_naukri_url(url: str) -> str:
    cleaned = url.strip()
    if (cleaned.startswith("https://") or cleaned.startswith("http://")) and (
        "naukri.com" in cleaned.lower()
    ):
        return cleaned
    raise ValueError(f"Invalid Naukri URL: {url}")


def _candidate_links_for_resume(
    jobs_df: pd.DataFrame, collected_links: list[str], max_attempts: int
) -> tuple[list[str], dict[str, int]]:
    """Build the list of job links to process, honoring prior run state.

    Links already in a terminal state are skipped. Links previously marked
    "Failed or Other Reasons" are retried if they have not exhausted
    ``max_attempts`` — this is what lets a run interrupted by laptop sleep
    continue where it left off instead of starting over. Brand-new links are
    always included.

    Returns (candidate_links, info) where info holds new/retry/skipped counts.
    """
    existing_links = set(jobs_df["job_link"].astype(str).tolist())
    existing_ids = {jid for jid in jobs_df["job_id"].astype(str).tolist() if jid}

    terminal_links: set[str] = set()
    retryable_links: set[str] = set()
    for _, row in jobs_df.iterrows():
        status = str(row["job_status"]).strip()
        link = str(row["job_link"])
        if not link:
            continue
        if status in TERMINAL_STATUSES:
            terminal_links.add(link)
        elif status == "Failed or Other Reasons":
            attempts = str(row.get("attempt_count", "1") or "1")
            if attempts.isdigit() and int(attempts) < max_attempts:
                retryable_links.add(link)

    candidate_links: list[str] = []
    new_count = 0
    retry_count = 0
    skipped_count = 0
    for link in collected_links:
        jid = extract_job_id(link)
        if link in terminal_links:
            skipped_count += 1
            continue
        already_known = link in existing_links or (jid and jid in existing_ids)
        if already_known:
            if link in retryable_links:
                candidate_links.append(link)
                retry_count += 1
            else:
                skipped_count += 1
            continue
        candidate_links.append(link)
        new_count += 1

    info = {
        "total_collected": len(collected_links),
        "new": new_count,
        "retry": retry_count,
        "skipped": skipped_count,
    }
    return candidate_links, info


def main(argv: Optional[list[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parse_args(raw_argv)

    if args.segregate_csv:
        summary = backfill_and_segregate_csv(JOBS_CSV_PATH)
        print_segregation_report(summary)
        return 0

    print("=== Easy Apply - Naukri Job Application Bot (On-Platform) ===\n")

    interactive = len(raw_argv) == 0
    search_url = ""
    email = ""
    password = ""
    max_pages = max(1, args.max_pages)
    max_apply = max(1, args.max_apply)
    max_attempts = max(1, args.max_attempts)
    headless = args.headless

    if not args.retry_pending:
        if args.url:
            search_url = _validate_naukri_url(args.url)
        else:
            search_url = prompt_naukri_url()

    if interactive:
        if prompt_yes_no(
            "Enter Naukri email/password now? (Choose N to reuse saved session or log in manually)",
            default="N",
        ):
            email = prompt_non_empty("Naukri email/username: ")
            password = getpass("Naukri password: ")
        max_pages = prompt_positive_int("Maximum number of search pages to scan", default=3)
        max_apply = prompt_positive_int(
            "Maximum number of on-platform jobs to process in this run", default=15
        )
        headless = prompt_yes_no("Run Chrome in the background (headless mode)?", default="N")
    elif args.use_creds:
        email = prompt_non_empty("Naukri email/username: ")
        password = getpass("Naukri password: ")

    jobs_df = load_jobs_df(JOBS_CSV_PATH)
    question_store = QuestionStore(QUESTIONS_CSV_PATH)

    driver = build_driver(headless=headless)
    wait = WebDriverWait(driver, 20)
    status_tally: Counter[str] = Counter()

    try:
        login_to_naukri(driver, wait, headless=headless, email=email, password=password)

        if args.retry_pending:
            mask = jobs_df["job_status"].isin(RETRYABLE_STATUSES)
            candidate_links = jobs_df.loc[mask, "job_link"].astype(str).tolist()
            print(f"\nFound {len(candidate_links)} retryable job(s) in {JOBS_CSV_PATH.name}.")
        else:
            collected_links = collect_job_links(driver, wait, search_url, max_pages)
            candidate_links, resume_info = _candidate_links_for_resume(
                jobs_df, collected_links, max_attempts
            )
            print(
                "\nCollected {total} total link(s): {new} new, {retry} to resume "
                "after an interrupted run, {skipped} already complete (skipped).".format(
                    total=resume_info["total_collected"],
                    new=resume_info["new"],
                    retry=resume_info["retry"],
                    skipped=resume_info["skipped"],
                )
            )

        if not candidate_links:
            print("No matching jobs to process. Exiting.")
            return 0

        internal_queue: list[str] = []
        external_skipped: list[tuple[str, dict[str, str]]] = []
        for link in candidate_links:
            cls = classify_job_url(link)
            if cls["predicted_channel"] == "likely_external" and not args.verify_external:
                external_skipped.append((link, cls))
            else:
                internal_queue.append(link)

        print(
            f"Segregation: {len(internal_queue)} likely on-platform | "
            f"{len(external_skipped)} likely external "
            f"({'will verify' if args.verify_external else 'skipping tabs'})."
        )

        if args.dry_run:
            print("\n[dry-run] Would skip external listings:")
            for link, cls in external_skipped[:10]:
                print(f"  - [{cls['job_id']}] ({cls['prediction_reason']}) {link}")
            if len(external_skipped) > 10:
                print(f"  ... and {len(external_skipped) - 10} more.")
            print("\n[dry-run] Would inspect/apply on-platform listings:")
            for link in internal_queue[:max_apply]:
                cls = classify_job_url(link)
                print(f"  - [{cls['job_id']}] ({cls['prediction_reason']}) {link}")
            print("\n[dry-run] Complete. No tabs opened and jobs.csv was not modified.")
            return 0

        # Persist skipped external rows (without opening tabs) for tracking
        for link, cls in external_skipped:
            rec = empty_job_record(link)
            rec["job_status"] = "Skipped - External"
            rec["apply_path"] = "skipped_external"
            rec["notes"] = f"Skipped external heuristic ({cls['prediction_reason']})"
            jobs_df = upsert_job_record(jobs_df, rec)
            status_tally["Skipped - External"] += 1
        if external_skipped:
            save_jobs_df(jobs_df, JOBS_CSV_PATH)

        to_process = internal_queue[:max_apply]
        if not to_process:
            print("No on-platform jobs left to process after skipping external listings.")
            print_questions_summary(question_store)
            return 0

        print(f"Processing up to {len(to_process)} on-platform job(s)...\n")

        for idx, job_url in enumerate(to_process, start=1):
            print(f"[{idx}/{len(to_process)}] Opening: {job_url}")
            try:
                record = apply_to_job(
                    driver=driver,
                    wait=wait,
                    job_url=job_url,
                    question_store=question_store,
                    inspect=args.inspect,
                    ask_interactively=args.ask_questions,
                    resume_path=args.resume,
                )
            except Exception as exc:  # one bad job must not kill the whole batch
                record = empty_job_record(job_url)
                record["job_status"] = "Failed or Other Reasons"
                record["apply_path"] = "unknown"
                record["notes"] = f"Unexpected error: {type(exc).__name__}"
            status = record["job_status"]
            status_tally[status] += 1
            meta_label = (
                f" ({record['job_role']} @ {record['company']})"
                if record["job_role"]
                else ""
            )
            print(f"    -> {status}{meta_label} | {record['notes']}")

            jobs_df = upsert_job_record(jobs_df, record)
            save_jobs_df(jobs_df, JOBS_CSV_PATH)

            if status in STOP_STATUSES:
                print(f"\nStopping early: {record['notes']}")
                break

            human_delay(2.5, 5.0)

        print("\n=== Run Summary ===")
        for k, v in sorted(status_tally.items()):
            print(f"  - {k}: {v}")
        print(f"Results saved atomically to {JOBS_CSV_PATH}.")
        print_questions_summary(question_store)
        return 0
    finally:
        driver.quit()


if __name__ == "__main__":
    raise SystemExit(main())
