"""Tracks already-processed jobs in data/seen_jobs.json (last N keys)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Iterable

from .config import SEEN_JOBS_PATH
from .models import Job

log = logging.getLogger(__name__)


def load_seen(path: Path = SEEN_JOBS_PATH) -> list[str]:
    """Load seen keys (oldest first). A missing or corrupt file yields an empty list."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Could not read %s (%s); starting with empty history", path, exc)
        return []
    if not isinstance(data, list):
        return []
    return [str(x) for x in data if isinstance(x, (str, int))]


def filter_new(jobs: Iterable[Job], seen: Iterable[str]) -> list[Job]:
    """Drop jobs seen in earlier runs and duplicates within this run."""
    known = set(seen)
    fresh: list[Job] = []
    for job in jobs:
        if job.key in known:
            continue
        known.add(job.key)
        fresh.append(job)
    return fresh


def merge_seen(existing: Iterable[str], new_keys: Iterable[str], limit: int = 500) -> list[str]:
    """Append ``new_keys`` (moving repeats to the end) and keep only the last ``limit``."""
    merged: list[str] = []
    positions: dict[str, int] = {}
    for key in [*existing, *new_keys]:
        if key in positions:
            merged[positions[key]] = ""  # tombstone the older occurrence
        positions[key] = len(merged)
        merged.append(key)
    return [k for k in merged if k][-limit:]


def save_seen(keys: list[str], path: Path = SEEN_JOBS_PATH) -> None:
    """Atomically write the seen list."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(keys, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def update_seen(new_keys: Iterable[str], path: Path = SEEN_JOBS_PATH, limit: int = 500) -> list[str]:
    merged = merge_seen(load_seen(path), new_keys, limit)
    save_seen(merged, path)
    return merged
