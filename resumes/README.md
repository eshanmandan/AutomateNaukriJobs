# Resumes Directory

Place your resume file (`.pdf`, `.doc`, `.docx`, or `.rtf`) in this folder.

All resume files inside `resumes/` are **gitignored** so your personal documents are never committed.

## How the Bot Uses It

When Naukri's screening chatbot asks **"Please upload your resume."**:

- Set the `answer` column in `questions.csv` to:
  - `Upload Resume` — automatically uploads the **most recently modified** resume in `resumes/` (or the file passed via `--resume`).
  - `<filename.pdf>` (e.g., `data_engineer.pdf`) — uploads that specific file from `resumes/`.
  - `I'll do it later` — skips uploading and clicks *I'll do it later*.
  - `SKIP` — skips the job cleanly.

You can also override the default resume from the CLI:

```bash
venv/bin/python AutomateNaukri.py --retry-pending --resume resumes/data_engineer.pdf
```
