"""Telegram notifier: one HTML-formatted message per matched job (<= 4096 chars)."""

from __future__ import annotations

import html
import logging
import re
import time

import httpx

from .config import Settings
from .models import ScoredJob

log = logging.getLogger(__name__)

TELEGRAM_LIMIT = 4096
_SAFE_LIMIT = 4000  # margin below the hard limit
_PLATFORM = {"freelancer": "Freelancer.com", "remoteok": "RemoteOK", "reddit": "Reddit"}


def _esc(s: str) -> str:
    return html.escape(s, quote=False)


def _clip(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def format_message(sj: ScoredJob, limit: int = _SAFE_LIMIT) -> str:
    """Build the Telegram HTML message, truncating the proposal if it would exceed ``limit``."""
    job, a = sj.job, sj.analysis
    sc = a.score
    skills = "\n".join(f"• {_esc(_clip(s, 120))}" for s in a.skills_to_review)
    url = html.escape(job.url, quote=True)

    def build(proposal: str) -> str:
        return (
            f"<b>{_esc(_clip(job.title, 200))}</b>\n"
            f"<b>Platform:</b> {_esc(_PLATFORM.get(job.source, job.source))}\n"
            f"<b>Budget:</b> {_esc(job.budget_text())}\n"
            f"<b>Suggested bid:</b> {_esc(_clip(sj.suggested_bid, 200))}\n"
            f"<b>Score:</b> {sj.overall}/10 "
            f"(skill {sc.skill_fit} · budget {sc.budget_fit} · clarity {sc.clarity})\n\n"
            f"{_esc(_clip(a.summary, 600))}\n\n"
            f"<b>Review before starting</b>\n{skills}\n\n"
            f'<a href="{url}">Open job</a>\n\n'
            f"<b>Draft proposal</b> (tap to copy)\n<pre>{_esc(proposal)}</pre>"
        )

    proposal = a.proposal.render()
    msg = build(proposal)
    while len(msg) > limit and len(proposal) > 40:
        over = len(msg) - limit
        proposal = proposal[: max(40, len(proposal) - over - 12)].rstrip() + "…"
        msg = build(proposal)
    return msg


def format_plain(sj: ScoredJob) -> str:
    """Plain-text digest entry (used for --dry-run output and as Telegram fallback)."""
    job, a = sj.job, sj.analysis
    sc = a.score
    skills = "\n".join(f"  - {s}" for s in a.skills_to_review)
    return (
        f"{job.title}\n"
        f"Platform: {_PLATFORM.get(job.source, job.source)}\n"
        f"Budget: {job.budget_text()}\n"
        f"Suggested bid: {sj.suggested_bid}\n"
        f"Score: {sj.overall}/10 (skill {sc.skill_fit}, budget {sc.budget_fit}, clarity {sc.clarity})\n\n"
        f"{a.summary}\n\n"
        f"Review before starting:\n{skills}\n\n"
        f"Link: {job.url}\n\n"
        f"--- Draft proposal ---\n{a.proposal.render()}\n"
    )


def format_digest(items: list[ScoredJob]) -> str:
    if not items:
        return "No new matching jobs scored >= threshold.\n"
    sep = "\n" + "=" * 72 + "\n"
    return sep.join(format_plain(sj) for sj in items)


def _post(settings: Settings, payload: dict) -> httpx.Response:
    # The token is part of the URL: never log the URL or let httpx errors print it.
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    return httpx.post(url, json=payload, timeout=settings.request_timeout)


def send_message(settings: Settings, sj: ScoredJob) -> bool:
    """Send one job to Telegram. Returns True on success."""
    payload = {
        "chat_id": settings.telegram_chat_id,
        "text": format_message(sj),
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    plain_payload = {
        "chat_id": settings.telegram_chat_id,
        "text": _clip_plain(format_plain(sj)),
        "disable_web_page_preview": True,
    }
    for attempt in range(1, 4):
        try:
            resp = _post(settings, payload)
        except httpx.HTTPError as exc:
            log.warning("telegram send error (%s), attempt %d", type(exc).__name__, attempt)
            time.sleep(2 * attempt)
            continue
        if resp.status_code == 200:
            return True
        if resp.status_code == 429:
            try:
                wait = float(resp.json().get("parameters", {}).get("retry_after", 5))
            except Exception:
                wait = 5.0
            time.sleep(min(wait + 1, 60))
            continue
        if resp.status_code == 400 and "parse" in resp.text.lower() and payload is not plain_payload:
            log.warning("telegram rejected HTML for %s; falling back to plain text", sj.job.id)
            payload = plain_payload
            continue
        log.error("telegram send failed for %s: HTTP %d", sj.job.id, resp.status_code)
        return False
    return False


def _clip_plain(text: str) -> str:
    return text if len(text) <= _SAFE_LIMIT else text[: _SAFE_LIMIT - 1] + "…"


def send_heartbeat(settings: Settings, collected: int, new: int, candidates: int, analysed: int) -> bool:
    """Short 'ran fine, nothing matched' message so a quiet day differs from a broken run."""
    text = (
        "📡 <b>Job radar ran: no matches today.</b>\n"
        f"Collected {collected} · new {new} · candidates {candidates} · scored {analysed} "
        f"(none reached {settings.min_score}/10)."
    )
    payload = {
        "chat_id": settings.telegram_chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        return _post(settings, payload).status_code == 200
    except httpx.HTTPError as exc:
        log.warning("telegram heartbeat error (%s)", type(exc).__name__)
        return False


def send_text(settings: Settings, text: str, html_mode: bool = True) -> bool:
    """Send an arbitrary text message (used by the weekly summary). Never logs the URL/token."""
    text = text if len(text) <= _SAFE_LIMIT else text[: _SAFE_LIMIT - 1] + "…"
    payload = {"chat_id": settings.telegram_chat_id, "text": text, "disable_web_page_preview": True}
    if html_mode:
        payload["parse_mode"] = "HTML"
    for attempt in range(1, 4):
        try:
            resp = _post(settings, payload)
        except httpx.HTTPError as exc:
            log.warning("telegram send error (%s), attempt %d", type(exc).__name__, attempt)
            time.sleep(2 * attempt)
            continue
        if resp.status_code == 200:
            return True
        if resp.status_code == 429:
            time.sleep(5)
            continue
        log.error("telegram send failed: HTTP %d", resp.status_code)
        return False
    return False


def send_all(settings: Settings, items: list[ScoredJob]) -> list[ScoredJob]:
    """Send each job; returns those that were delivered."""
    sent: list[ScoredJob] = []
    for i, sj in enumerate(items):
        if i:
            time.sleep(1.1)  # Telegram: ~1 msg/sec per chat
        if send_message(settings, sj):
            sent.append(sj)
    return sent
