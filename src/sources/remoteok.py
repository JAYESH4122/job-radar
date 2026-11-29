"""RemoteOK public JSON feed collector (https://remoteok.com/api).

RemoteOK's terms ask consumers to link back to the listing and credit RemoteOK; every
message links to the original job URL. Note: listings are mostly salaried roles, so
salary is shown in the description rather than treated as a project budget.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from ..config import Settings, match_keywords
from ..models import Job
from .base import http_get, strip_html

log = logging.getLogger(__name__)

API_URL = "https://remoteok.com/api"


def parse_item(item: dict) -> Job | None:
    """Convert one feed entry into a Job (None for the legal-notice row or junk)."""
    jid = item.get("id")
    title = (item.get("position") or "").strip()
    url = item.get("url") or item.get("apply_url")
    if not jid or not title or not url:
        return None

    tags = ", ".join(item.get("tags") or [])
    desc = strip_html(item.get("description") or "")
    extras = []
    if item.get("company"):
        extras.append(f"Company: {item['company']}")
    if tags:
        extras.append(f"Tags: {tags}")
    lo, hi = item.get("salary_min"), item.get("salary_max")
    if lo or hi:
        extras.append(f"Listed annual salary (USD): {lo or '?'}-{hi or '?'}")
    description = "\n".join([*extras, desc]).strip()

    posted_at = None
    epoch = item.get("epoch")
    if isinstance(epoch, (int, float)):
        posted_at = datetime.fromtimestamp(epoch, tz=timezone.utc)
    elif item.get("date"):
        try:
            posted_at = datetime.fromisoformat(str(item["date"]).replace("Z", "+00:00"))
        except ValueError:
            pass

    return Job(
        id=f"remoteok:{jid}",
        source="remoteok",
        title=f"{title} @ {item['company']}" if item.get("company") else title,
        description=description,
        url=url,
        posted_at=posted_at,
    )


def fetch_jobs(settings: Settings) -> list[Job]:
    resp = http_get(API_URL, settings, headers={"Accept": "application/json"})
    data = resp.json()
    if not isinstance(data, list):
        raise RuntimeError("unexpected RemoteOK payload")

    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.max_age_days)
    jobs: list[Job] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        job = parse_item(item)
        if job is None:
            continue
        if job.posted_at and job.posted_at < cutoff:
            continue
        tags = " ".join(item.get("tags") or [])
        if not match_keywords(f"{job.title} {tags} {job.description}"):
            continue
        jobs.append(job)
    log.info("remoteok: %d jobs", len(jobs))
    return jobs
