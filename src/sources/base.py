"""Shared helpers for collectors: polite HTTP with retries, HTML cleanup, budget parsing."""

from __future__ import annotations

import html
import logging
import re
import time

import httpx

from ..config import Settings

log = logging.getLogger(__name__)

_RETRY_STATUS = {429, 500, 502, 503, 504}


def http_get(
    url: str,
    settings: Settings,
    *,
    params: dict | list | None = None,
    headers: dict[str, str] | None = None,
    retries: int = 3,
) -> httpx.Response:
    """GET with timeout, polite User-Agent and retry/backoff on transient errors."""
    hdrs = {"User-Agent": settings.user_agent, "Accept": "*/*"}
    hdrs.update(headers or {})
    last_exc: Exception | None = None
    with httpx.Client(timeout=settings.request_timeout, follow_redirects=True) as client:
        for attempt in range(1, retries + 1):
            delay = settings.retry_backoff * attempt
            try:
                resp = client.get(url, params=params, headers=hdrs)
                if resp.status_code in _RETRY_STATUS:
                    retry_after = resp.headers.get("Retry-After", "")
                    if retry_after.isdigit():
                        delay = min(float(retry_after), 30.0)
                    last_exc = httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}", request=resp.request, response=resp
                    )
                else:
                    resp.raise_for_status()  # other 4xx: not retryable, raises
                    return resp
            except httpx.HTTPStatusError:
                raise
            except httpx.TransportError as exc:
                last_exc = exc
            if attempt < retries:
                time.sleep(delay)
    assert last_exc is not None
    raise last_exc


_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<\s*(?:br\s*/?|/p|/li|/div)\s*>", re.IGNORECASE)
_WS_RE = re.compile(r"[ \t\r\f\v\xa0]+")
_NL_RE = re.compile(r"\n{2,}")


def strip_html(raw: str, max_len: int = 3000) -> str:
    """Turn HTML into compact plain text."""
    text = _BR_RE.sub("\n", raw or "")
    text = html.unescape(_TAG_RE.sub(" ", text))
    text = _WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    text = _NL_RE.sub("\n", text).strip()
    return text[:max_len]


# --------------------------------------------------------------------------- #
# Free-text budget parsing (Reddit posts)
# --------------------------------------------------------------------------- #
_CUR_MAP = {
    "$": "USD", "us$": "USD", "usd": "USD",
    "₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR",
    "€": "EUR", "eur": "EUR",
    "£": "GBP", "gbp": "GBP",
}
_CUR = r"(?:us\$|\$|₹|€|£|(?<![a-z])(?:rs\.?|inr|usd|eur|gbp)(?![a-z]))"
_NUM = r"\d[\d,]*(?:\.\d+)?"
_PREFIX_RE = re.compile(
    rf"(?P<cur>{_CUR})\s*(?P<a>{_NUM})\s*(?P<ak>k)?"
    rf"(?:\s*(?:-|–|—|to)\s*(?:{_CUR})?\s*(?P<b>{_NUM})\s*(?P<bk>k)?)?",
    re.IGNORECASE,
)
_SUFFIX_RE = re.compile(
    rf"(?<![\w.,])(?P<a>{_NUM})\s*(?P<ak>k)?"
    rf"(?:\s*(?:-|–|—|to)\s*(?P<b>{_NUM})\s*(?P<bk>k)?)?\s*(?P<cur>usd|inr|eur|gbp)\b",
    re.IGNORECASE,
)


def _num(s: str, k: str | None) -> float:
    v = float(s.replace(",", ""))
    return v * 1000 if k else v


def parse_budget(text: str) -> tuple[float | None, float | None, str | None]:
    """Best-effort extraction of (min, max, currency) from free text; first match wins."""
    for rx in (_PREFIX_RE, _SUFFIX_RE):
        m = rx.search(text or "")
        if not m:
            continue
        cur = _CUR_MAP.get(m.group("cur").lower())
        try:
            a = _num(m.group("a"), m.group("ak"))
            b = _num(m.group("b"), m.group("bk")) if m.group("b") else a
        except ValueError:
            continue
        lo, hi = min(a, b), max(a, b)
        return lo, hi, cur
    return None, None, None
