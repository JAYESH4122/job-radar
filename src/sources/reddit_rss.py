"""Public Reddit RSS collector for [Hiring] posts (no login, no scraping of HTML pages)."""

from __future__ import annotations

import calendar
import logging
from datetime import datetime, timedelta, timezone

import feedparser

from ..config import Settings, match_keywords
from ..models import Job
from .base import http_get, parse_budget, strip_html

log = logging.getLogger(__name__)

SUBREDDITS = ["forhire", "hiring", "freelance_forhire"]
FEED_URL = "https://www.reddit.com/r/{sub}/new/.rss?limit=50"


def parse_entry(entry, sub: str) -> Job | None:
    """Convert one feedparser entry into a Job (None unless titled [Hiring])."""
    title = (entry.get("title") or "").strip()
    link = entry.get("link")
    if not title or not link or "[hiring]" not in title.lower():
        return None

    body = strip_html(entry.get("summary") or "")
    lo, hi, cur = parse_budget(f"{title}\n{body}")

    posted_at = None
    parsed = entry.get("updated_parsed") or entry.get("published_parsed")
    if parsed:
        posted_at = datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)

    uid = entry.get("id") or link
    return Job(
        id=f"reddit:{uid}",
        source="reddit",
        title=title,
        description=body,
        url=link,
        budget_min=lo,
        budget_max=hi,
        currency=cur,
        posted_at=posted_at,
    )


def fetch_jobs(settings: Settings) -> list[Job]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.max_age_days)
    jobs: dict[str, Job] = {}
    failures = 0

    for sub in SUBREDDITS:
        try:
            resp = http_get(
                FEED_URL.format(sub=sub),
                settings,
                headers={"Accept": "application/atom+xml, application/rss+xml, */*"},
            )
            feed = feedparser.parse(resp.content)
        except Exception as exc:
            failures += 1
            log.warning("reddit r/%s failed: %s", sub, type(exc).__name__)
            continue
        for entry in feed.entries:
            job = parse_entry(entry, sub)
            if job is None or job.id in jobs:
                continue
            if job.posted_at and job.posted_at < cutoff:
                continue
            if not match_keywords(f"{job.title} {job.description}"):
                continue
            jobs[job.id] = job

    if failures == len(SUBREDDITS):
        raise RuntimeError("all Reddit feeds failed")
    log.info("reddit: %d jobs", len(jobs))
    return list(jobs.values())
