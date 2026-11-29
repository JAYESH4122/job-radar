"""Tests for dedup, notifier formatting and collector parsing (offline)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from src import dedup
from src.models import Job, ScoredJob
from src.notifier import TELEGRAM_LIMIT, format_message
from src.sources.base import parse_budget, strip_html
from src.sources.freelancer import parse_project
from src.sources.reddit_rss import parse_entry
from src.sources.remoteok import parse_item
from tests.test_scorer import analysis_json, make_job
from src.scorer import parse_analysis


# ---- dedup ------------------------------------------------------------------- #
def test_dedup_roundtrip_limit_and_filter(tmp_path):
    p = tmp_path / "seen.json"
    assert dedup.load_seen(p) == []
    dedup.update_seen([f"k{i}" for i in range(600)], p, limit=500)
    seen = dedup.load_seen(p)
    assert len(seen) == 500 and seen[-1] == "k599" and seen[0] == "k100"

    jobs = [make_job(id="k599"), make_job(id="new:1"), make_job(id="new:1")]
    assert [j.id for j in dedup.filter_new(jobs, seen)] == ["new:1"]


def test_merge_moves_repeats_to_end():
    assert dedup.merge_seen(["a", "b", "c"], ["a"], 10) == ["b", "c", "a"]


def test_corrupt_seen_file_is_tolerated(tmp_path):
    p = tmp_path / "seen.json"
    p.write_text("{not json", encoding="utf-8")
    assert dedup.load_seen(p) == []


# ---- notifier ---------------------------------------------------------------- #
def _sj(**job_kw) -> ScoredJob:
    return ScoredJob(job=make_job(**job_kw), analysis=parse_analysis(analysis_json()), suggested_bid="USD 90")


def test_message_escapes_html():
    msg = format_message(_sj(title="Fix <script>alert(1)</script> & more"))
    assert "<script>" not in msg
    assert "&lt;script&gt;" in msg and "&amp; more" in msg


def test_message_respects_telegram_limit():
    long_plan = ["step " + "x" * 3000] * 3
    sj = ScoredJob(
        job=make_job(),
        analysis=parse_analysis(analysis_json(plan=long_plan)),
        suggested_bid="USD 90",
    )
    msg = format_message(sj)
    assert len(msg) <= TELEGRAM_LIMIT
    assert msg.rstrip().endswith("</pre>")  # still well-formed after truncation


# ---- collectors ---------------------------------------------------------------- #
def test_parse_budget_variants():
    assert parse_budget("Budget: $50-$100 fixed") == (50, 100, "USD")
    assert parse_budget("paying ₹5,000") == (5000, 5000, "INR")
    assert parse_budget("around 80 USD") == (80, 80, "USD")
    assert parse_budget("$1.5k") == (1500, 1500, "USD")
    assert parse_budget("users 500 and years") == (None, None, None)


def test_strip_html():
    assert strip_html("<p>Hello&nbsp;<b>world</b></p><br>Bye") == "Hello world\nBye"


def test_parse_freelancer_project():
    job = parse_project(
        {
            "id": 42,
            "title": "n8n expert",
            "description": "<p>Build flow</p>",
            "seo_url": "n8n/expert",
            "budget": {"minimum": 30, "maximum": 80},
            "currency": {"code": "USD"},
            "bid_stats": {"bid_count": 7, "bid_avg": 55.5},
            "time_submitted": 1_700_000_000,
        }
    )
    assert job.id == "freelancer:42" and job.url.endswith("/n8n/expert")
    assert (job.bid_count, job.avg_bid, job.currency) == (7, 55.5, "USD")
    assert parse_project({"id": 1}) is None


def test_parse_remoteok_skips_legal_row():
    assert parse_item({"legal": "see terms"}) is None
    job = parse_item({"id": "9", "position": "React dev", "company": "Acme", "url": "https://remoteok.com/x", "tags": ["react"], "epoch": 1_700_000_000})
    assert job.title == "React dev @ Acme" and job.id == "remoteok:9"


def test_reddit_only_hiring_posts():
    entry = {"title": "[HIRING] Need n8n help $50", "link": "https://reddit.com/r/forhire/1", "summary": "<p>Python script</p>", "id": "t3_1"}
    job = parse_entry(entry, "forhire")
    assert job and job.budget_min == 50 and job.currency == "USD"
    assert parse_entry({**entry, "title": "[FOR HIRE] me"}, "forhire") is None
