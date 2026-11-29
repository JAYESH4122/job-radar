"""Freelancer.com official REST API collector (active fixed-price projects).

Docs: https://developers.freelancer.com/docs/projects/projects
The OAuth token is optional; when set it is sent as ``freelancer-oauth-v1``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from ..config import FREELANCER_QUERIES, Settings
from ..models import Job
from .base import http_get, strip_html

log = logging.getLogger(__name__)

API_URL = "https://www.freelancer.com/api/projects/0.1/projects/active/"
SITE_URL = "https://www.freelancer.com/projects/"


def parse_project(p: dict) -> Job | None:
    """Convert one API project dict into a Job (None if unusable)."""
    pid = p.get("id")
    title = (p.get("title") or "").strip()
    if not pid or not title:
        return None

    budget = p.get("budget") or {}
    currency = (p.get("currency") or {}).get("code")
    stats = p.get("bid_stats") or {}
    bid_count = stats.get("bid_count")
    avg_bid = stats.get("bid_avg")

    posted = p.get("time_submitted") or p.get("submitdate")
    posted_at = None
    if isinstance(posted, (int, float)):
        posted_at = datetime.fromtimestamp(posted, tz=timezone.utc)

    seo = p.get("seo_url")
    url = f"{SITE_URL}{seo}" if seo else f"{SITE_URL}{pid}"
    desc = p.get("description") or p.get("preview_description") or ""

    return Job(
        id=f"freelancer:{pid}",
        source="freelancer",
        title=title,
        description=strip_html(desc),
        url=url,
        budget_min=budget.get("minimum"),
        budget_max=budget.get("maximum"),
        currency=currency,
        bid_count=int(bid_count) if bid_count is not None else None,
        avg_bid=float(avg_bid) if avg_bid else None,
        posted_at=posted_at,
    )


def fetch_jobs(settings: Settings) -> list[Job]:
    headers = {"Accept": "application/json"}
    if settings.freelancer_oauth_token:
        headers["freelancer-oauth-v1"] = settings.freelancer_oauth_token

    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.max_age_days)
    jobs: dict[str, Job] = {}
    failures = 0

    for query in FREELANCER_QUERIES:
        params = {
            "query": query,
            "limit": 25,
            "full_description": "true",
            "project_types[]": "fixed",
            "sort_field": "time_updated",
            "reverse_sort": "true",
        }
        try:
            resp = http_get(API_URL, settings, params=params, headers=headers)
            projects = (resp.json().get("result") or {}).get("projects") or []
        except Exception as exc:  # network, HTTP status, bad JSON: never abort the run
            failures += 1
            log.warning("freelancer query %r failed: %s", query, type(exc).__name__)
            continue
        for raw in projects:
            job = parse_project(raw)
            if job is None or job.id in jobs:
                continue
            if job.posted_at and job.posted_at < cutoff:
                continue
            jobs[job.id] = job

    if failures == len(FREELANCER_QUERIES):
        raise RuntimeError("all Freelancer queries failed")
    log.info("freelancer: %d jobs", len(jobs))
    return list(jobs.values())
