"""
linkedin_dropbox.py — Save the day's LinkedIn post to Dropbox as a Markdown note.

Off unless LINKEDIN_DROPBOX_ENABLED is true (only the `patrick` instance sets it).
Writes /LinkedIn/YYYY-MM-DD.md (New York date) in the plzfixai app folder, which is
Applications/plzfixai/LinkedIn/ in Dropbox. Reuses shared.dropbox_store and its
DROPBOX_APP_KEY / DROPBOX_APP_SECRET / DROPBOX_REFRESH_TOKEN credentials.

It only reads what the LinkedIn step already produced: nothing is selected,
ranked or written again, and no extra Claude call is made. It never raises.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime

log = logging.getLogger(__name__)

FOLDER = "/LinkedIn"


def enabled() -> bool:
    return os.environ.get("LINKEDIN_DROPBOX_ENABLED", "").strip().lower() in ("true", "1", "yes")


def _labels(code: str) -> str:
    """'3B' -> 'Fintech & Insurtech, Funding' from the instance's own categories."""
    try:
        from config import get_categories, get_subcategories
        parts = [get_categories().get(code[:1], ""), get_subcategories().get(code[1:2], "")]
        return ", ".join(p for p in parts if p)
    except Exception:
        return ""


def _why(result: dict) -> str:
    selected = result.get("selected_stories") or []
    code = str(result.get("sub_category", "")).strip()
    grades = sorted({int(s.get("grade", 0)) for s in selected})
    grade = f"{grades[0]}" if len(grades) == 1 else f"{grades[0]} to {grades[-1]}"
    min_grade = os.environ.get("MIN_LINKEDIN_GRADE", "9")
    label = _labels(code)
    n = len(selected)
    return (
        f"Sub-category {code}{f' ({label})' if label else ''} had the most stories graded "
        f"{min_grade} or more today: {n} {'story' if n == 1 else 'stories'}, graded {grade}. "
        f"The post draws on {'it' if n == 1 else 'all of them'}."
    )


def _source_lines(selected: list[dict]) -> list[str]:
    lines, seen = [], set()
    for s in selected:
        url = str(s.get("source", "")).strip()
        if not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        title = " ".join(str(s.get("subject") or s.get("title") or url).split())
        lines.append(f"- {title}: {url}")
    return lines


def build_note(result: dict | None) -> str:
    """The Markdown for one day: a story, or just `status: no story`."""
    if not result or not (result.get("linkedin_post") or "").strip():
        return "status: no story\n"
    selected = result.get("selected_stories") or []
    title = (result.get("title") or "").strip()
    if not title and selected:
        title = str(selected[0].get("subject", "")).strip()
    return "\n".join([
        f"# Story: {title}",
        "status: story",
        "## Why this story",
        _why(result),
        "## Sources",
        *_source_lines(selected),
        "## Draft post",
        result["linkedin_post"].strip(),
        "",
    ])


def save_linkedin_note(linkedin_results: list[dict], now: datetime, uploader=None) -> str:
    """Upload the note; return 'off', 'saved <path>' or 'FAILED: <reason>'. Never raises."""
    if not enabled():
        return "off"
    path = f"{FOLDER}/{now.strftime('%Y-%m-%d')}.md"
    try:
        note = build_note(linkedin_results[0] if linkedin_results else None)
        if uploader is None:
            from shared.dropbox_store import upload as uploader
        uploader(path, note.encode("utf-8"), overwrite=True)
        return f"saved {path}"
    except Exception as exc:  # never block the briefing or Buffer
        log.error(f"LinkedIn Dropbox save failed ({path}): {exc}", exc_info=True)
        return f"FAILED: {str(exc)[:200]}"


# ─── Clean-up: delete day files older than 7 days ─────────────────────────────
# Only files directly in /LinkedIn named exactly YYYY-MM-DD.md, judged by the date
# in the name (New York date), never the Dropbox modified date. Uses files/delete_v2,
# which moves them to Dropbox's deleted files (restorable), not permanently_delete.

import json as _json
import re as _re
import urllib.error as _uerr
import urllib.request as _ureq
from datetime import date as _date

KEEP_DAYS = 7
_DAY_FILE = _re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.md$")
_RPC = "https://api.dropboxapi.com/2"


def _rpc(endpoint: str, body: dict) -> dict:
    from shared.dropbox_store import DropboxError, get_access_token
    req = _ureq.Request(f"{_RPC}/{endpoint}", data=_json.dumps(body).encode(), method="POST",
                        headers={"Authorization": f"Bearer {get_access_token()}",
                                 "Content-Type": "application/json"})
    try:
        with _ureq.urlopen(req, timeout=30) as resp:
            return _json.loads(resp.read() or b"{}")
    except _uerr.HTTPError as exc:
        raise DropboxError(f"{exc.code} {exc.reason}: {exc.read().decode('utf-8', 'replace')[:300]}") from None


def _list_folder() -> list[dict]:
    """Entries directly in /LinkedIn (not recursive)."""
    page = _rpc("files/list_folder", {"path": FOLDER, "recursive": False})
    entries = list(page.get("entries", []))
    while page.get("has_more"):
        page = _rpc("files/list_folder/continue", {"cursor": page["cursor"]})
        entries += page.get("entries", [])
    return entries


def _delete(path: str) -> None:
    _rpc("files/delete_v2", {"path": path})


def old_day_files(entries: list[dict], today: _date) -> list[str]:
    """Paths of /LinkedIn/YYYY-MM-DD.md files whose name date is more than KEEP_DAYS before today."""
    old = []
    for e in entries:
        name = e.get("name", "")
        m = _DAY_FILE.match(name)
        if e.get(".tag") != "file" or not m:
            continue
        path = e.get("path_display") or e.get("path_lower") or ""
        if path.lower() != f"{FOLDER}/{name}".lower():      # directly in /LinkedIn only
            continue
        try:
            day = _date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:                                  # e.g. 2026-13-40.md
            continue
        if (today - day).days > KEEP_DAYS:
            old.append(path)
    return sorted(old)


def clean_old_notes(now: datetime, dry_run: bool = False, lister=None, deleter=None) -> str:
    """Delete (or with dry_run, list) old day files. Returns a status line. Never raises."""
    if not enabled():
        return "off"
    try:
        paths = old_day_files((lister or _list_folder)(), now.date())
    except Exception as exc:
        log.error(f"LinkedIn Dropbox clean-up: listing failed: {exc}")
        return f"FAILED: listing {str(exc)[:150]}"
    if dry_run:
        return f"dry run, would delete {len(paths)}: {', '.join(paths) or 'nothing'}"
    deleted, failed = [], []
    for path in paths:
        try:
            (deleter or _delete)(path)
            deleted.append(path)
        except Exception as exc:
            log.error(f"LinkedIn Dropbox clean-up: could not delete {path}: {exc}")
            failed.append(path)
    status = f"deleted {len(deleted)}" + (f": {', '.join(deleted)}" if deleted else "")
    return status + (f"; FAILED {len(failed)}: {', '.join(failed)}" if failed else "")
