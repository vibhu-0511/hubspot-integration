"""Shared async HTTP layer with retry + Retry-After awareness.

Why this lives outside hubspot/: every provider that hits a REST API
benefits from the same retry/backoff/Retry-After plumbing. Keeping the
client provider-agnostic means we don't reimplement it per provider.

Key behaviors:
  * 429 honors `Retry-After` (seconds or HTTP-date) exactly — sleep that
    long, retry once. HubSpot OAuth apps have a 110 req / 10s ceiling;
    most code that ignores the header gets banned.
  * 5xx retries with exponential backoff + jitter (5 attempts max).
  * 4xx (other than 429) raises APIError immediately — no point retrying.
"""

import asyncio
import random
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

import httpx


class APIError(Exception):
    """Non-retryable upstream error (4xx other than 429)."""

    def __init__(self, status: int, body: str):
        super().__init__(f"[{status}] {body}")
        self.status = status
        self.body = body


# Alias kept for backward compat with code that imported HubSpotAPIError.
HubSpotAPIError = APIError


_MAX_ATTEMPTS = 5
_BASE_BACKOFF = 0.5  # seconds
_MAX_BACKOFF = 8.0


async def request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    **kwargs,
) -> httpx.Response:
    """Perform an HTTP request with retry + Retry-After + jitter.

    Caller owns the AsyncClient — that lets the caller share a Bearer
    header across calls without restating it each time.
    """
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        resp = await client.request(method, url, **kwargs)
        if resp.status_code < 400:
            return resp

        # 429 — honor Retry-After exactly, then retry once.
        if resp.status_code == 429:
            wait = _parse_retry_after(resp.headers.get("Retry-After")) or _backoff(attempt)
            await asyncio.sleep(wait)
            continue

        # 5xx — retry with backoff. 4xx (other than 429) — give up immediately.
        if resp.status_code >= 500 and attempt < _MAX_ATTEMPTS:
            await asyncio.sleep(_backoff(attempt))
            continue

        raise APIError(resp.status_code, resp.text)

    raise APIError(resp.status_code, resp.text)


def _backoff(attempt: int) -> float:
    """Exponential backoff with jitter — 0.5s, 1s, 2s, 4s, 8s ± 30%."""
    base = min(_BASE_BACKOFF * (2 ** (attempt - 1)), _MAX_BACKOFF)
    return base * (1 + random.random() * 0.3)


def _parse_retry_after(header: str | None) -> float | None:
    """Retry-After can be a delta-seconds integer or an HTTP-date."""
    if not header:
        return None
    try:
        return float(header)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(header)
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None
