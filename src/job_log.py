"""Append-only market-demand log (data/job_log.jsonl): one JSON line per scored job."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import JOB_LOG_LIMIT, JOB_LOG_PATH
from .models import ScoredJob

log = logging.getLogger(__name__)


def entry_from_scored(sj: ScoredJob, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    return {
        "logged_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "job_key": sj.job.key,
        "source": sj.job.source,
        "title": sj.job.title,
        "url": sj.job.url,
        "budget_text": sj.job.budget_text(),
        "suggested_bid": sj.suggested_bid,
        "score": sj.overall,
        "summary": sj.analysis.summary,
        "skills_to_review": list(sj.analysis.skills_to_review),
    }


def _read_lines(path: Path) -> list[dict]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        log.warning("Could not read %s (%s)", path, exc)
        return []
    entries: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("job_key"):
            entries.append(obj)
    return entries


def append_scored(
    scored: list[ScoredJob],
    path: Path = JOB_LOG_PATH,
    limit: int = JOB_LOG_LIMIT,
    now: datetime | None = None,
) -> int:
    """Append unseen jobs (deduped by job_key), keep the newest ``limit`` lines. Returns #added."""
    path = Path(path)
    existing = _read_lines(path)
    known = {e["job_key"] for e in existing}
    added: list[dict] = []
    for sj in scored:
        if sj.job.key in known:
            continue
        known.add(sj.job.key)
        added.append(entry_from_scored(sj, now))
    if not added:
        return 0

    entries = (existing + added)[-limit:]
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            for e in entries:
                fh.write(json.dumps(e, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return len(added)


def load_entries(path: Path = JOB_LOG_PATH, days: int = 7, now: datetime | None = None) -> list[dict]:
    """Entries logged within the last ``days`` days (bad lines/timestamps are skipped)."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    out: list[dict] = []
    for e in _read_lines(path):
        try:
            ts = datetime.fromisoformat(str(e.get("logged_at")))
        except ValueError:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts >= cutoff:
            out.append(e)
    return out
