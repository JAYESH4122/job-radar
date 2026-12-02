"""Orchestrator: collect -> dedup -> prefilter -> score -> notify.

Usage:
    python -m src.main --dry-run   # print digest, send nothing, don't touch seen_jobs.json
    python -m src.main             # send to Telegram and update seen_jobs.json
"""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Callable

from . import dedup, job_log, notifier, scorer
from .config import SEEN_JOBS_PATH, Settings, load_settings
from .models import Job
from .sources import freelancer, remoteok, reddit_rss

log = logging.getLogger("job-radar")

SOURCES: list[tuple[str, Callable[[Settings], list[Job]]]] = [
    ("freelancer", freelancer.fetch_jobs),
    ("remoteok", remoteok.fetch_jobs),
    ("reddit", reddit_rss.fetch_jobs),
]


def collect(settings: Settings) -> list[Job]:
    """Run every collector; a failing source is logged and skipped."""
    jobs: list[Job] = []
    for name, fn in SOURCES:
        try:
            jobs.extend(fn(settings))
        except Exception as exc:
            log.warning("source %s unavailable: %s: %s", name, type(exc).__name__, exc)
    return jobs


def run(dry_run: bool, settings: Settings | None = None) -> int:
    settings = settings or load_settings()

    if not dry_run:
        missing = [
            n
            for n, v in [
                ("GEMINI_API_KEY", settings.gemini_api_key),
                ("TELEGRAM_BOT_TOKEN", settings.telegram_bot_token),
                ("TELEGRAM_CHAT_ID", settings.telegram_chat_id),
            ]
            if not v
        ]
        if missing:
            log.error("Missing required env vars: %s", ", ".join(missing))
            return 1

    all_jobs = collect(settings)
    seen = dedup.load_seen(SEEN_JOBS_PATH)
    fresh = dedup.filter_new(all_jobs, seen)
    candidates = scorer.prefilter(fresh, settings)
    log.info(
        "collected=%d new=%d candidates=%d (cap %d)",
        len(all_jobs), len(fresh), len(candidates), settings.max_candidates,
    )

    if not candidates:
        print("No new candidate jobs today.")
        if not dry_run:
            notifier.send_heartbeat(settings, len(all_jobs), len(fresh), 0, 0)
        return 0

    if not settings.gemini_api_key:
        # Only reachable in --dry-run (non-dry-run exits above).
        print(f"GEMINI_API_KEY not set: scoring skipped. {len(candidates)} candidate(s) after filters:\n")
        for j in candidates:
            print(f"- [{j.source}] {j.title}\n  budget: {j.budget_text()}  |  {j.url}")
        return 0

    scored, analysed = scorer.score_jobs(candidates, settings)
    top = scorer.select_top(scored, settings.min_score, settings.max_results)
    if not dry_run:
        try:
            added = job_log.append_scored(scored)
            log.info("job log: %d new entr%s", added, "y" if added == 1 else "ies")
        except Exception as exc:  # logging must never break the daily run
            log.warning("could not update job log: %s: %s", type(exc).__name__, exc)
    log.info("analysed=%d kept=%d (score >= %d)", len(analysed), len(top), settings.min_score)

    if dry_run:
        print(notifier.format_digest(top))
        return 0

    if not top:
        notifier.send_heartbeat(settings, len(all_jobs), len(fresh), len(candidates), len(analysed))
    sent = notifier.send_all(settings, top)
    if len(sent) < len(top):
        log.error("%d of %d messages failed to send", len(top) - len(sent), len(top))

    # Mark as seen: everything analysed (so low scorers don't burn quota again tomorrow),
    # except matches whose Telegram delivery failed (retry them next run).
    failed = {sj.job.key for sj in top} - {sj.job.key for sj in sent}
    new_keys = [j.key for j in analysed if j.key not in failed]
    dedup.update_seen(new_keys, SEEN_JOBS_PATH, settings.seen_limit)
    print(f"Sent {len(sent)} job(s) to Telegram; recorded {len(new_keys)} as seen.")
    return 0 if len(sent) == len(top) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="job-radar-bot", description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="print digest only; no Telegram, no state changes")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # ₹ and · on Windows consoles
        except Exception:
            pass
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # httpx logs full request URLs at INFO, which would include the Telegram bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    return run(args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
