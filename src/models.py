"""Pydantic v2 schemas shared across collectors, scorer and notifier."""

from __future__ import annotations

import math
import re
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

_NUM_PREFIX = re.compile(r"^\s*(?:step\s*)?\d+\s*[.):\-]\s*", re.IGNORECASE)


def _fmt_amount(x: float) -> str:
    return f"{x:,.0f}" if float(x).is_integer() or abs(x) >= 100 else f"{x:,.2f}"


class Job(BaseModel):
    """A normalised job posting from any source."""

    id: str  # globally unique, source-prefixed, e.g. "freelancer:12345"
    source: str  # "freelancer" | "remoteok" | "reddit"
    title: str
    description: str = ""
    url: str
    budget_min: float | None = None
    budget_max: float | None = None
    currency: str | None = None
    bid_count: int | None = None
    avg_bid: float | None = None
    posted_at: datetime | None = None

    @property
    def key(self) -> str:
        """Dedup key stored in data/seen_jobs.json."""
        return self.id

    def budget_text(self) -> str:
        lo, hi, cur = self.budget_min, self.budget_max, self.currency or ""
        if lo is None and hi is None:
            return "Not listed"
        if lo is None or hi is None or lo == hi:
            return f"{cur} {_fmt_amount(lo if lo is not None else hi)}".strip()
        return f"{cur} {_fmt_amount(lo)}–{_fmt_amount(hi)}".strip()


class ScoreResult(BaseModel):
    """1-10 scores for a job. Out-of-range model output is clamped, not rejected."""

    skill_fit: int = Field(description="1-10: how well the job matches the candidate's skills")
    budget_fit: int = Field(description="1-10: fit with a small, quick-win budget (USD 15-150)")
    clarity: int = Field(description="1-10: how clearly the client describes the outcome")
    reasoning: str = Field(description="One short sentence justifying the scores")

    @field_validator("skill_fit", "budget_fit", "clarity")
    @classmethod
    def _clamp(cls, v: int) -> int:
        return max(1, min(10, v))

    @property
    def overall(self) -> int:
        return int(math.floor((self.skill_fit + self.budget_fit + self.clarity) / 3 + 0.5))


class DraftProposal(BaseModel):
    """Client-first proposal in a fixed 4-part structure."""

    hook: str = Field(description="One line mirroring the client's exact desired outcome")
    build_plan: list[str] = Field(
        description="Exactly 3 numbered steps; one includes a practical edge-case detail"
    )
    deliverables: str = Field(description="One line: deliverables and handover")
    questions: list[str] = Field(description="1-2 short clarifying questions")

    @field_validator("build_plan")
    @classmethod
    def _plan(cls, v: list[str]) -> list[str]:
        steps = [_NUM_PREFIX.sub("", s).strip() for s in v if s and s.strip()]
        if len(steps) < 3:
            raise ValueError("build_plan needs 3 steps")
        return steps[:3]

    @field_validator("questions")
    @classmethod
    def _questions(cls, v: list[str]) -> list[str]:
        qs = [_NUM_PREFIX.sub("", q).strip() for q in v if q and q.strip()]
        if not qs:
            raise ValueError("at least 1 question required")
        return qs[:2]

    @field_validator("hook", "deliverables")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    def render(self) -> str:
        """Copy-pasteable proposal text."""
        plan = "\n".join(f"{i}. {s}" for i, s in enumerate(self.build_plan, 1))
        if len(self.questions) == 1:
            qs = self.questions[0]
        else:
            qs = "\n".join(f"{i}. {q}" for i, q in enumerate(self.questions, 1))
        return (
            f"{self.hook}\n\n"
            f"Plan:\n{plan}\n\n"
            f"{self.deliverables}\n\n"
            f"Quick question{'s' if len(self.questions) > 1 else ''}:\n{qs}"
        )


class JobAnalysis(BaseModel):
    """Structured output requested from Gemini for a single job."""

    score: ScoreResult
    summary: str = Field(description="Exactly 2 plain-English sentences on what the client wants")
    skills_to_review: list[str] = Field(description="2-3 exact skills/topics to review first")
    proposal: DraftProposal

    @field_validator("skills_to_review")
    @classmethod
    def _skills(cls, v: list[str]) -> list[str]:
        items = [s.strip() for s in v if s and s.strip()]
        if not items:
            raise ValueError("skills_to_review must not be empty")
        return items[:3]


class ScoredJob(BaseModel):
    """A job plus its analysis and deterministic bid suggestion."""

    job: Job
    analysis: JobAnalysis
    suggested_bid: str

    @property
    def overall(self) -> int:
        return self.analysis.score.overall
