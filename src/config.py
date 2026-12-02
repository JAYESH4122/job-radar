"""Central configuration: env vars, skill profile, budget limits and keyword rules."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
SEEN_JOBS_PATH = ROOT / "data" / "seen_jobs.json"
JOB_LOG_PATH = ROOT / "data" / "job_log.jsonl"
JOB_LOG_LIMIT = 1000

load_dotenv(ROOT / ".env")

# --------------------------------------------------------------------------- #
# Budget rules (small, quick-win jobs only)
# --------------------------------------------------------------------------- #
BUDGET_USD = (15.0, 150.0)
BUDGET_INR = (600.0, 12_500.0)

# Rough FX rates -> USD. Only used to sanity-filter budgets, not for billing.
FX_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "INR": 0.012,
    "EUR": 1.08,
    "GBP": 1.27,
    "CAD": 0.73,
    "AUD": 0.65,
    "NZD": 0.60,
    "SGD": 0.74,
    "HKD": 0.128,
}

# --------------------------------------------------------------------------- #
# Skill profile (fed to the LLM) and keyword matching
# --------------------------------------------------------------------------- #
SKILL_PROFILE = """\
Core stack: JavaScript, React, Next.js, Tailwind CSS, Python scripting,
CSV / Google Sheets automation, n8n / Make workflows, AI chatbots built on the
Claude / OpenAI / Gemini APIs, and MCP (Model Context Protocol) servers.
Constraints: works on an 8 GB RAM laptop, so NO heavy local 3D rendering, local
GPU / LLM training, or senior (5+ years) enterprise builds.
Target: small, quick-win fixed-price jobs of roughly USD 15-150 (INR 600-12,500).
Skip anything $500+ or multi-month."""

# Queries sent to the Freelancer.com API (one request each).
FREELANCER_QUERIES = [
    "n8n",
    "google sheets",
    "chatbot",
    "python automation",
    "mcp",
    "next.js",
]

# A job must mention at least one of these (whole-word, case-insensitive).
MATCH_KEYWORDS = [
    "n8n",
    "make.com",
    "integromat",
    "zapier",
    "google sheets",
    "google sheet",
    "apps script",
    "spreadsheet",
    "csv",
    "chatbot",
    "chat bot",
    "ai agent",
    "openai",
    "chatgpt",
    "gpt",
    "claude",
    "anthropic",
    "gemini",
    "llm",
    "mcp",
    "model context protocol",
    "python",
    "automation",
    "web scraping",
    "scraper",
    "next.js",
    "nextjs",
    "react",
    "tailwind",
    "javascript",
    "typescript",
    "landing page",
]

# Jobs mentioning any of these are dropped before spending an LLM call.
EXCLUDE_KEYWORDS = [
    "unity",
    "unreal",
    "blender",
    "3d render",
    "3d rendering",
    "gpu",
    "cuda",
    "model training",
    "train a model",
    "train an llm",
    "fine-tuning",
    "finetuning",
    "enterprise architect",
    "10+ years",
    "8+ years",
    "7+ years",
    "5+ years",
    "senior architect",
    "senior",
    "principal",
    "staff engineer",
]


def _compile(words: list[str]) -> re.Pattern[str]:
    parts = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{parts})(?![a-z0-9])", re.IGNORECASE)


_MATCH_RE = _compile(MATCH_KEYWORDS)
_EXCLUDE_RE = _compile(EXCLUDE_KEYWORDS)


def match_keywords(text: str) -> list[str]:
    """Return the distinct skill keywords found in ``text`` (lower-cased)."""
    return sorted({m.lower() for m in _MATCH_RE.findall(text or "")})


def find_excluded(text: str) -> list[str]:
    """Return the distinct exclusion keywords found in ``text``."""
    return sorted({m.lower() for m in _EXCLUDE_RE.findall(text or "")})


def to_usd(amount: float, currency: str | None) -> float | None:
    """Convert ``amount`` to USD, or None when the currency is unknown."""
    rate = FX_TO_USD.get((currency or "").upper())
    return None if rate is None else amount * rate


# --------------------------------------------------------------------------- #
# Runtime settings (read from the environment at call time)
# --------------------------------------------------------------------------- #
def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    gemini_fallback_model: str = "gemini-3.5-flash-lite"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    freelancer_oauth_token: str = ""  # optional
    user_agent: str = "job-radar-bot/1.0 (personal, human-in-the-loop job alerts; low volume)"
    request_timeout: float = 20.0
    retry_backoff: float = 1.5
    max_age_days: int = 7
    min_score: int = 7
    max_results: int = 5
    max_candidates: int = 12  # cap on LLM calls per run (free-tier friendly)
    seen_limit: int = 500
    gemini_interval: float = 6.5  # seconds between Gemini calls (free tier ~10 RPM)


def load_settings() -> Settings:
    d = Settings()
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "").strip() or d.gemini_model,
        gemini_fallback_model=os.getenv("GEMINI_FALLBACK_MODEL", "").strip() or d.gemini_fallback_model,
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        freelancer_oauth_token=os.getenv("FREELANCER_OAUTH_TOKEN", "").strip(),
        user_agent=os.getenv("USER_AGENT", "").strip() or d.user_agent,
        request_timeout=_float("REQUEST_TIMEOUT", d.request_timeout),
        max_age_days=_int("MAX_AGE_DAYS", d.max_age_days),
        min_score=_int("MIN_SCORE", d.min_score),
        max_results=max(1, min(_int("MAX_RESULTS", d.max_results), 5)),
        max_candidates=_int("MAX_CANDIDATES", d.max_candidates),
        gemini_interval=_float("GEMINI_INTERVAL", d.gemini_interval),
    )
