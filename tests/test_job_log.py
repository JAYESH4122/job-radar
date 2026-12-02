"""Tests for the append-only job log and its wiring into main.run. Offline."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src import job_log, main
from src.config import Settings
from src.models import JobAnalysis, ScoredJob
from tests.test_scorer import analysis_json, make_job

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def scored(i: int) -> ScoredJob:
    job = make_job(id=f"freelancer:{i}", url=f"https://e.com/{i}")
    return ScoredJob(job=job, analysis=JobAnalysis.model_validate_json(analysis_json()), suggested_bid="USD 80")


def lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_append_writes_expected_fields(tmp_path):
    p = tmp_path / "log.jsonl"
    assert job_log.append_scored([scored(1)], p, now=NOW) == 1
    (e,) = lines(p)
    assert set(e) == {
        "logged_at", "job_key", "source", "title", "url", "budget_text",
        "suggested_bid", "score", "summary", "skills_to_review",
    }
    assert e["job_key"] == "freelancer:1"
    assert e["logged_at"].startswith("2026-12-01T12:00:00")
    assert e["skills_to_review"]


def test_dedup_across_calls_and_within_batch(tmp_path):
    p = tmp_path / "log.jsonl"
    assert job_log.append_scored([scored(1), scored(1), scored(2)], p) == 2
    assert job_log.append_scored([scored(2), scored(3)], p) == 1
    assert [e["job_key"] for e in lines(p)] == ["freelancer:1", "freelancer:2", "freelancer:3"]


def test_no_new_entries_does_not_create_file(tmp_path):
    p = tmp_path / "log.jsonl"
    assert job_log.append_scored([], p) == 0
    assert not p.exists()


def test_trims_to_last_limit_lines(tmp_path):
    p = tmp_path / "log.jsonl"
    job_log.append_scored([scored(i) for i in range(5)], p, limit=3)
    job_log.append_scored([scored(5)], p, limit=3)
    assert [e["job_key"] for e in lines(p)] == ["freelancer:3", "freelancer:4", "freelancer:5"]


def test_tolerates_malformed_lines(tmp_path):
    p = tmp_path / "log.jsonl"
    p.write_text('not json\n{"job_key": "freelancer:1", "logged_at": "2026-12-01T00:00:00+00:00"}\n\n', encoding="utf-8")
    assert job_log.append_scored([scored(1), scored(2)], p, now=NOW) == 1
    assert [e["job_key"] for e in lines(p)] == ["freelancer:1", "freelancer:2"]


def test_load_entries_filters_by_date(tmp_path):
    p = tmp_path / "log.jsonl"
    rows = [
        {"job_key": "old", "logged_at": (NOW - timedelta(days=8)).isoformat()},
        {"job_key": "edge", "logged_at": (NOW - timedelta(days=7)).isoformat()},
        {"job_key": "new", "logged_at": (NOW - timedelta(days=1)).isoformat()},
        {"job_key": "naive", "logged_at": "2026-11-30T00:00:00"},
        {"job_key": "bad", "logged_at": "yesterday"},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    keys = [e["job_key"] for e in job_log.load_entries(p, 7, NOW)]
    assert keys == ["edge", "new", "naive"]
    assert [e["job_key"] for e in job_log.load_entries(p, 2, NOW)] == ["new", "naive"]
    assert job_log.load_entries(tmp_path / "missing.jsonl", 7, NOW) == []


def _patch_pipeline(monkeypatch, tmp_path):
    items = [scored(1), scored(2)]
    log_path = tmp_path / "job_log.jsonl"
    monkeypatch.setattr(main, "collect", lambda s: [sj.job for sj in items])
    monkeypatch.setattr(main.dedup, "load_seen", lambda p: [])
    monkeypatch.setattr(main.scorer, "prefilter", lambda jobs, s: jobs)
    monkeypatch.setattr(main.scorer, "score_jobs", lambda c, s: (items, [sj.job for sj in items]))
    monkeypatch.setattr(main.dedup, "update_seen", lambda *a, **k: [])
    monkeypatch.setattr(main.notifier, "send_all", lambda s, top: top)
    monkeypatch.setattr(main.notifier, "send_heartbeat", lambda *a, **k: True)
    real = job_log.append_scored
    monkeypatch.setattr(job_log, "append_scored", lambda sc: real(sc, log_path))
    return log_path


def test_dry_run_never_touches_log(monkeypatch, tmp_path):
    log_path = _patch_pipeline(monkeypatch, tmp_path)
    log_path.write_text('{"job_key": "keep", "logged_at": "2026-12-01T00:00:00+00:00"}\n', encoding="utf-8")
    before = log_path.read_bytes()
    assert main.run(True, Settings(gemini_api_key="k")) == 0
    assert log_path.read_bytes() == before


def test_dry_run_does_not_create_log(monkeypatch, tmp_path):
    log_path = _patch_pipeline(monkeypatch, tmp_path)
    assert main.run(True, Settings(gemini_api_key="k")) == 0
    assert not log_path.exists()


def test_real_run_logs_all_scored_even_below_threshold(monkeypatch, tmp_path):
    log_path = _patch_pipeline(monkeypatch, tmp_path)
    s = Settings(gemini_api_key="k", telegram_bot_token="t", telegram_chat_id="c", min_score=10)
    assert main.run(False, s) == 0
    assert len(lines(log_path)) == 2  # nothing reached min_score, still logged


def test_log_failure_does_not_break_run(monkeypatch, tmp_path):
    _patch_pipeline(monkeypatch, tmp_path)

    def boom(sc):
        raise OSError("disk full")

    monkeypatch.setattr(job_log, "append_scored", boom)
    s = Settings(gemini_api_key="k", telegram_bot_token="t", telegram_chat_id="c")
    assert main.run(False, s) == 0
