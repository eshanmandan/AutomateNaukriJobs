# Easy Apply - Naukri Job Application Bot (On-Platform)

A modular Python + Selenium automation tool for **on-platform Naukri.com job applications**, starting from a filtered Naukri search URL.

## Key Features

- **Pre-click segregation:** Classifies job URLs using Naukri's 12-digit `job_id` (`DDMMYY` + `CC` + `SSSS`). Observed across `jobs.csv`: channel code `50` maps to external company-site listings (skipped by default during testing), while `00`/`01`/`03` map to on-platform applications.
- **Hardened apply state machine:** Checks expired/closed, already applied, external CTA, and native `#apply-button`, then polls post-click state with strict `Applied` confirmation (avoiding false matches on applicant counts or empty widgets).
- **Human-in-the-loop `questions.csv` feedback loop:**
  1. New screening question opens -> saved to `questions.csv` (`status=PENDING`, input type, pipe-separated options, sample job link) -> bot stops that job safely without guessing.
  2. You fill the `answer` column in `questions.csv` (or set `status=SKIP`).
  3. Next run (`--retry-pending` or a normal search run) autofills matching answers, validates options, and submits.
- **Atomic CSV persistence:** Preserves leading zeros in `job_id` and writes `jobs.csv` / `questions.csv` atomically via temp file + `os.replace`.
- **Debug snapshots (`--inspect`):** Saves sanitized text, drawer HTML, and screenshots to `debug_snapshots/<job_id>/` (gitignored) so chatbot selectors can be tuned against live pages.
- **Safety defaults:** Persistent `.chrome_profile/` session, conservative `--max-apply 15`, jittered delays, early stop on daily quota or auth/CAPTCHA gates.

## Project Structure

- `AutomateNaukri.py` — Thin CLI entrypoint
- `naukri_bot/classifier.py` — URL/job-ID parsing and channel prediction (pure Python)
- `naukri_bot/storage.py` — Atomic `jobs.csv` load/save, upsert, and `--segregate-csv` backfill
- `naukri_bot/questions.py` — `questions.csv` Q&A store, normalization, option validation
- `naukri_bot/browser.py` — Chrome profile setup, login, SRP pagination, gate detection
- `naukri_bot/applier.py` — Pre/post-click apply state machine + `--inspect` snapshots
- `naukri_bot/chatbot.py` — Conservative multi-step screening chatbot handler
- `questions.example.csv` — Template showing the `questions.csv` schema
- `resumes/` — Drop your `.pdf`/`.doc`/`.docx`/`.rtf` resume here (gitignored) for chatbot upload prompts
- `tests/` — Unit tests (`unittest`)

## Setup

Requires Python 3.9+ and Google Chrome.

```bash
python3 -m venv venv
# macOS / Linux:
source venv/bin/activate
# Windows (PowerShell):
# venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Usage

### 1. Segregate and summarize existing `jobs.csv` (no browser)

```bash
python3 AutomateNaukri.py --segregate-csv
```

### 2. Dry-run classification on a search URL

```bash
python3 AutomateNaukri.py \
  --url "https://www.naukri.com/data-engineer-jobs?k=data%20engineer" \
  --max-pages 1 --dry-run
```

### 3. Retry pending questionnaire jobs & capture real drawer HTML

```bash
python3 AutomateNaukri.py --retry-pending --max-apply 3 --inspect
```

Review any new `PENDING` rows in `questions.csv`, fill in the `answer` column (or set `status=SKIP`), then re-run:

```bash
python3 AutomateNaukri.py --retry-pending --max-apply 5
```

### 4. Interactive Q&A mode (optional)

Answer new questions right in the terminal (and persist them to `questions.csv` immediately):

```bash
python3 AutomateNaukri.py --url "<search_url>" --max-apply 10 --ask-questions
```

### Useful Flags

| Flag | Purpose |
| --- | --- |
| `--url <url>` | Filtered Naukri search URL |
| `--segregate-csv` | Enrich & summarize `jobs.csv` without launching Chrome |
| `--dry-run` | Scan & classify links without opening job tabs or modifying `jobs.csv` |
| `--inspect` | Save sanitized text/HTML/screenshot for drawers & unknown states |
| `--retry-pending` | Re-attempt `Requires Questionnaire` / `Pending User Answer` rows in place |
| `--ask-questions` | Prompt in terminal for new screening questions and save to `questions.csv` |
| `--verify-external` | Open `likely_external` (`job_id[6:8] == "50"`) tabs to audit the heuristic |
| `--max-pages N` | Max search result pages to scan (default: `3`) |
| `--max-apply N` | Max on-platform jobs to process (default: `15`) |
| `--max-attempts N` | Max times a previously-failed job is retried on resume (default: `3`) |
| `--resume <file>` | Resume path or filename inside `resumes/` for chatbot upload prompts |
| `--headless` | Run Chrome headless (requires existing `.chrome_profile/` session) |

## Resume after an interrupted run

Each job result is written to `jobs.csv` atomically as soon as it finishes, so
completed jobs survive a laptop sleep / crash. Re-running the bot automatically
resumes where it left off:

- Jobs already in a terminal state (`Applied`, `Already Applied`, `Expired /
  Closed`, `External Application`, `Skipped - External`, `Daily Quota
  Reached`, `Blocked - Auth / CAPTCHA`) are skipped.
- Jobs previously marked `Failed or Other Reasons` — including ones cut short
  by sleep — are retried, up to `--max-attempts` times (default: `3`).
- Brand-new links are always processed.

So if the run closed due to sleep, just run the same command again and it will
pick up the remaining jobs. One failing job no longer aborts the whole batch;
it is recorded as failed and the next job continues.

## Safety & Privacy

- `.chrome_profile/`, `jobs.csv`, `questions.csv`, and `debug_snapshots/` are gitignored.
- Automated applications may violate Naukri's Terms of Service and can trigger daily limits or account restrictions. Keep batch sizes conservative and use at your own discretion.
