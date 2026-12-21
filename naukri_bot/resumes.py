"""Helpers for resolving and validating resume files inside resumes/."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent.parent
RESUMES_DIR = BASE_DIR / "resumes"
ALLOWED_RESUME_EXTENSIONS = frozenset({".pdf", ".doc", ".docx", ".rtf"})


def is_valid_resume_file(path: Path) -> bool:
    return (
        path.exists()
        and path.is_file()
        and path.suffix.lower() in ALLOWED_RESUME_EXTENSIONS
        and path.stat().st_size > 0
    )


def list_resumes(resumes_dir: Path = RESUMES_DIR) -> list[Path]:
    """Return valid resume files sorted newest-modified first."""
    if not resumes_dir.exists() or not resumes_dir.is_dir():
        return []
    files = [p for p in resumes_dir.iterdir() if is_valid_resume_file(p)]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def resolve_resume_path(
    csv_answer: str = "",
    explicit_resume: Optional[str] = None,
    resumes_dir: Path = RESUMES_DIR,
) -> Optional[Path]:
    """Resolve which resume file to upload.

    Priority:
    1. Explicit filename/path in `csv_answer` (when it is not just "Upload Resume").
    2. Explicit CLI `--resume` path (absolute/relative or filename inside `resumes/`).
    3. Most recently modified valid file inside `resumes/`.
    """
    ans = (csv_answer or "").strip()
    if ans and ans.lower() not in {"upload resume", "upload", "yes"}:
        cand = Path(ans).expanduser()
        if is_valid_resume_file(cand):
            return cand.resolve()
        in_dir = resumes_dir / ans
        if is_valid_resume_file(in_dir):
            return in_dir.resolve()
        # If the user explicitly typed a filename/path that doesn't exist, do not guess another file
        return None

    if explicit_resume:
        cand = Path(explicit_resume).expanduser()
        if is_valid_resume_file(cand):
            return cand.resolve()
        in_dir = resumes_dir / explicit_resume
        if is_valid_resume_file(in_dir):
            return in_dir.resolve()
        return None

    available = list_resumes(resumes_dir)
    if available:
        return available[0].resolve()
    return None
