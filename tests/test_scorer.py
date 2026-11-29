"""Unit tests with sample jobs. No network or Gemini calls."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from src.config import Settings
from src.models import Job, ScoredJob
from src.scorer import (
    GeminiScorer,
    budget_ok,
    parse_analysis,
    prefilter,
    score_jobs,
    select_top,
    suggest_bid,
)

SETTINGS = Settings(max_candidates=5, gemini_interval=0.0)


def make_job(**kw) -> Job:
    base = dict(
        id="freelancer:1",
        source="freelancer",
        title="Automate Google Sheets with n8n",
        description="Need an n8n workflow that pushes form leads into Google Sheets.",
        url="https://example.com/1",
        budget_min=50,
        budget_max=120,
        currency="USD",
    )
    base.update(kw)
    return Job(**base)


def analysis_json(skill=9, budget=8, clarity=7, plan=None, questions=None) -> str:
    return json.dumps(
        {
            "score": {"skill_fit": skill, "budget_fit": budget, "clarity": clarity, "reasoning": "Good fit."},
            "summary": "Client wants leads pushed to Sheets. They need it automated.",
            "skills_to_review": ["n8n Google Sheets node", "Webhook triggers"],
            "proposal": {
                "hook": "You want every form lead in Google Sheets without manual copying.",
                "build_plan": plan
                or [
                    "1. Webhook trigger in n8n",
                    "2. Append row with dedup on email to avoid duplicates",
                    "3. Error branch that retries and alerts you",
                ],
                "deliverables": "Exported workflow JSON plus a short README.",
                "questions": (
                    questions
                    if questions is not None
                    else ["Which form tool do you use?", "Is there an existing sheet layout?"]
                ),
            },
        }
    )


# ---- prefilter ------------------------------------------------------------- #
def test_budget_ok_usd_window():
    assert budget_ok(make_job())
    assert not budget_ok(make_job(budget_min=500, budget_max=2000))
    assert not budget_ok(make_job(budget_min=1, budget_max=5))
    assert budget_ok(make_job(budget_min=None, budget_max=None, currency=None))


def test_budget_ok_inr_and_foreign_currency():
    assert budget_ok(make_job(budget_min=1000, budget_max=8000, currency="INR"))
    assert not budget_ok(make_job(budget_min=50000, budget_max=90000, currency="INR"))
    assert not budget_ok(make_job(budget_min=800, budget_max=900, currency="GBP"))
    assert budget_ok(make_job(budget_min=50, budget_max=90, currency="XYZ"))  # unknown -> LLM decides


def test_prefilter_drops_off_topic_excluded_and_expensive():
    good = make_job()
    offtopic = make_job(id="x:2", title="Wedding photographer", description="Need photos.")
    excluded = make_job(id="x:3", title="Python dev", description="Needs GPU model training, 5+ years.")
    pricey = make_job(id="x:4", budget_min=1000, budget_max=5000)
    out = prefilter([offtopic, excluded, pricey, good], SETTINGS)
    assert [j.id for j in out] == [good.id]


def test_prefilter_caps_candidates():
    jobs = [make_job(id=f"x:{i}", url=f"https://e.com/{i}") for i in range(10)]
    assert len(prefilter(jobs, SETTINGS)) == SETTINGS.max_candidates


# ---- bid suggestion ---------------------------------------------------------- #
def test_suggest_bid_uses_competing_average():
    bid = suggest_bid(make_job(bid_count=12, avg_bid=100))
    assert bid.startswith("USD 90")  # 92% of 100, rounded to 5
    assert "avg of 12 bids" in bid


def test_suggest_bid_without_bids_stays_in_budget():
    bid = suggest_bid(make_job(budget_min=50, budget_max=100))
    amount = int(bid.split()[1].replace(",", ""))
    assert 50 <= amount <= 100


def test_suggest_bid_clamped_and_inr_and_unlisted():
    assert suggest_bid(make_job(bid_count=5, avg_bid=1000)).startswith("USD 120")  # clamped to max
    assert suggest_bid(make_job(budget_min=1000, budget_max=5000, currency="INR")).startswith("INR ")
    assert "No budget listed" in suggest_bid(make_job(budget_min=None, budget_max=None, currency=None))


# ---- structured output validation ------------------------------------------- #
def test_parse_analysis_valid_and_numbering_stripped():
    a = parse_analysis(analysis_json())
    assert a.score.overall == 8
    assert a.proposal.build_plan[0] == "Webhook trigger in n8n"
    assert a.proposal.render().count("\n1. ") >= 1


def test_scores_are_clamped():
    a = parse_analysis(analysis_json(skill=15, budget=0, clarity=7))
    assert (a.score.skill_fit, a.score.budget_fit) == (10, 1)


def test_invalid_output_rejected():
    with pytest.raises(ValidationError):
        parse_analysis(analysis_json(plan=["only one step"]))
    with pytest.raises(ValidationError):
        parse_analysis("not json")
    with pytest.raises(ValidationError):
        parse_analysis(analysis_json(questions=[]))


def test_extra_steps_and_questions_trimmed():
    a = parse_analysis(analysis_json(plan=["a", "b", "c", "d"], questions=["q1", "q2", "q3"]))
    assert len(a.proposal.build_plan) == 3 and len(a.proposal.questions) == 2


# ---- selection & scoring loop ------------------------------------------------ #
def _scored(job_id: str, skill: int, budget: int, clarity: int) -> ScoredJob:
    return ScoredJob(
        job=make_job(id=job_id, url=f"https://e.com/{job_id}"),
        analysis=parse_analysis(analysis_json(skill, budget, clarity)),
        suggested_bid="USD 80",
    )


def test_select_top_threshold_order_and_cap():
    items = [
        _scored("a", 9, 9, 9),
        _scored("b", 6, 6, 6),  # below threshold
        _scored("c", 8, 7, 7),
        _scored("d", 7, 7, 7),
        _scored("e", 8, 8, 8),
        _scored("f", 7, 8, 7),
        _scored("g", 9, 8, 8),
    ]
    top = select_top(items, min_score=7, max_n=5)
    assert len(top) == 5
    assert all(s.overall >= 7 for s in top)
    assert [s.overall for s in top] == sorted((s.overall for s in top), reverse=True)
    assert "b" not in [s.job.id for s in top]


class _Resp:
    def __init__(self, text):
        self.text = text


class FakeClient:
    """Mimics client.models.generate_content; scripted responses, records calls."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0
        self.models = self

    def generate_content(self, **kwargs):
        self.calls += 1
        r = self._responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return _Resp(r)


def test_falls_back_to_second_model_when_primary_fails():
    models_used = []

    class Client(FakeClient):
        def generate_content(self, **kwargs):
            models_used.append(kwargs["model"])
            return super().generate_content(**kwargs)

    client = Client([RuntimeError("503"), RuntimeError("503"), analysis_json()])
    settings = Settings(gemini_model="main-model", gemini_fallback_model="lite-model", gemini_interval=0.0)
    scorer = GeminiScorer(settings, client=client, sleep=lambda s: None)
    assert scorer.analyze(make_job(), "USD 80") is not None
    assert models_used == ["main-model", "main-model", "lite-model"]


class QuotaError(Exception):
    code = 429


def test_quota_exhausted_model_is_skipped_for_rest_of_run():
    models_used = []

    class Client(FakeClient):
        def generate_content(self, **kwargs):
            models_used.append(kwargs["model"])
            return super().generate_content(**kwargs)

    client = Client([QuotaError("quota"), analysis_json(), analysis_json()])
    settings = Settings(gemini_model="main-model", gemini_fallback_model="lite-model", gemini_interval=0.0)
    scorer = GeminiScorer(settings, client=client, sleep=lambda s: None)
    assert scorer.analyze(make_job(), "x") is not None
    assert scorer.analyze(make_job(id="x:2"), "x") is not None
    assert models_used == ["main-model", "lite-model", "lite-model"]


def test_score_jobs_retries_then_succeeds_and_skips_failures():
    client = FakeClient([RuntimeError("429"), analysis_json(), "garbage", "garbage", "garbage", "garbage"])
    scorer = GeminiScorer(SETTINGS, client=client, sleep=lambda s: None)
    jobs = [make_job(id="x:1", url="https://e.com/1"), make_job(id="x:2", url="https://e.com/2")]
    scored, analysed = score_jobs(jobs, SETTINGS, scorer)
    assert [s.job.id for s in scored] == ["x:1"]  # second job never validated
    assert [j.id for j in analysed] == ["x:1"]
    assert client.calls == 6  # 2 for job 1, 4 attempts for job 2
