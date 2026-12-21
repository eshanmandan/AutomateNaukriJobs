# Easy Apply - Naukri Job Application Bot

A Python + Selenium replication of [`eshanmandan/AutomateHandshakeJobs`](https://github.com/eshanmandan/AutomateHandshakeJobs), adapted for **Naukri.com**.

## Features

- Accepts any filtered Naukri job search URL.
- Reuses a persistent Chrome profile (`.chrome_profile/`) so you only need to log in once (supports manual login for OTP/verification or email/password prompts).
- Paginates through search results with configurable limits (`max_pages`, `max_applications`).
- Deduplicates listings against `jobs.csv` by both `job_link` and `job_id`.
- Saves progress incrementally after every job to `jobs.csv`.
- Tracks clear statuses:
  - `Applied`
  - `Already Applied`
  - `External Application` (e.g., *Apply on company site*)
  - `Requires Questionnaire` (when Naukri opens a screening chatbot/drawer)
  - `Daily Quota Reached`
  - `Failed or Other Reasons`

## Differences from `AutomateHandshakeJobs`

| Feature | `AutomateHandshakeJobs` | `AutomateNaukriJobs` |
| --- | --- | --- |
| Login | University SSO + Duo 2FA | Persistent Chrome session + optional email/password |
| Resume/Transcript | Per-application document selection | Uses your default uploaded Naukri profile resume |
| Screening questions | N/A | Detects Naukri's chatbot drawer and marks `Requires Questionnaire` |
| CSV saving | Writes once at end (could duplicate rows) | Properly deduplicated and saved after every job |
| Safety limits | Scans all pages | Prompts for `max_pages`, `max_applications`, and adds random delays |

## Requirements

- Python 3.9+
- Google Chrome installed

## Installation

```bash
cd AutomateNaukriJobs
pip install -r requirements.txt
```

## Usage

1. Log in to [Naukri.com](https://www.naukri.com/), search and apply your desired filters (role, location, experience, freshness, etc.), and copy the resulting search URL.
2. Run the script:
   ```bash
   python3 AutomateNaukri.py
   ```
3. Follow the prompts:
   - Paste your filtered Naukri search URL.
   - Choose whether to enter credentials now or log in manually in Chrome (recommended for your first run so your session is saved in `.chrome_profile/`).
   - Set max pages, max applications per run, and headless preference.
4. Review your results in `jobs.csv`.

## Notes & Troubleshooting

- **First run:** Keep headless mode set to `N` so you can complete any OTP/verification prompt in the visible browser window. Later runs can reuse `.chrome_profile/`.
- **Selectors:** Naukri occasionally updates its React/Next.js CSS class names. If selectors stop matching, update the selector lists in `AutomateNaukri.py` (`collect_job_links`, `extract_job_metadata`, and `apply_to_job`).
- **Terms of Service & Limits:** Automated applications may violate Naukri's Terms of Service and can trigger daily application limits or account restrictions. Keep `max_applications` reasonable and use at your own discretion.
