"""Shared HTTP utilities: retry policy, rate + concurrency limiting, errors.

Two distinct guards live here and they solve different problems:

  - ConcurrencyLimiter (semaphore) — caps simultaneous in-flight requests so we
    do not open 1000 sockets at once. Was previously called `RateLimiter`,
    which was a misnomer that hid Bug 3.
  - TokenBucketRateLimiter (aiolimiter) — caps the long-run requests-per-second
    rate independently of concurrency. Required for FMP/Alpaca compliance.

A 429 response is honoured via the `Retry-After` header when present;
otherwise we fall back to exponential backoff with jitter.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx
from aiolimiter import AsyncLimiter
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

T = TypeVar("T")

HTTP_BAD_REQUEST = 400
HTTP_NOT_FOUND = 404
HTTP_FORBIDDEN = 403
HTTP_TOO_MANY_REQUESTS = 429
HTTP_INTERNAL_SERVER_ERROR = 500

# Retry-After header upper bound. FMP/Alpaca rarely ask more than 60s.
RETRY_AFTER_MAX_SECONDS = 120.0


class HTTPClientError(Exception):
    """Raised on non-retryable client errors (4xx except 429)."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class HTTPServerError(Exception):
    """Raised when retries are exhausted on server-side failures (5xx / 429)."""


class ConcurrencyLimiter:
    """Cap simultaneous in-flight requests.

    This is NOT a rate limiter — it bounds parallelism. For requests-per-second
    use `TokenBucketRateLimiter`. Stacking both is normal and correct.
    """

    def __init__(self, max_concurrent: int) -> None:
        if max_concurrent <= 0:
            raise ValueError("max_concurrent must be positive")
        self._sem = asyncio.Semaphore(max_concurrent)

    async def __aenter__(self) -> None:
        await self._sem.acquire()

    async def __aexit__(self, *_: object) -> None:
        self._sem.release()


# Back-compat alias. Previously `RateLimiter` was a semaphore (Bug 3); the
# alias keeps existing imports working while making intent obvious.
RateLimiter = ConcurrencyLimiter


class TokenBucketRateLimiter:
    """Token-bucket sustained-rate + burst limiter.

    `rate_per_sec` = long-run requests/second.
    `burst` = bucket capacity. Short bursts up to `burst` are allowed; the
    average over any 1-second window converges to `rate_per_sec`.

    `rate_per_sec=0` disables limiting (returns immediately on acquire).
    """

    def __init__(self, *, rate_per_sec: float, burst: int) -> None:
        if rate_per_sec < 0:
            raise ValueError("rate_per_sec must be >= 0")
        if burst <= 0:
            raise ValueError("burst must be positive")
        self._enabled = rate_per_sec > 0
        if self._enabled:
            # aiolimiter takes (max_rate, time_period); rate_per_sec*1 == per second.
            self._limiter = AsyncLimiter(max_rate=float(burst), time_period=burst / rate_per_sec)

    async def __aenter__(self) -> None:
        if self._enabled:
            await self._limiter.__aenter__()

    async def __aexit__(self, *_: object) -> None:
        if self._enabled:
            # aiolimiter expects (exc_type, exc, tb). Forward None values; the
            # bucket release doesn't actually inspect them.
            await self._limiter.__aexit__(None, None, None)


def _parse_retry_after(resp: httpx.Response) -> float | None:
    """Parse `Retry-After` header (seconds form only; we don't honour HTTP-date)."""
    raw = resp.headers.get("Retry-After")
    if not raw:
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    return min(seconds, RETRY_AFTER_MAX_SECONDS)


def _is_retryable(exc: BaseException) -> bool:
    """Retry on transport errors, 429, and 5xx."""
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code == HTTP_TOO_MANY_REQUESTS or code >= HTTP_INTERNAL_SERVER_ERROR
    return False


async def request_with_retry(
    op: Callable[[], Awaitable[httpx.Response]],
    *,
    max_attempts: int = 5,
    initial_wait: float = 0.5,
    max_wait: float = 30.0,
) -> httpx.Response:
    """Run `op()` with exponential backoff on retryable failures.

    On 429 we honour `Retry-After` if present (capped at 120s), else fall back
    to exponential backoff with jitter. Non-retryable 4xx (401, 403, 404, ...)
    raise `HTTPClientError` immediately. Exhausted retries raise `HTTPServerError`.
    """
    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=initial_wait, max=max_wait),
            retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
            reraise=True,
        ):
            with attempt:
                resp = await op()
                if resp.status_code < HTTP_BAD_REQUEST:
                    return resp
                if resp.status_code == HTTP_TOO_MANY_REQUESTS:
                    # Prefer server-supplied Retry-After; else add jitter on top
                    # of tenacity's exponential wait.
                    retry_after = _parse_retry_after(resp)
                    if retry_after is not None:
                        await asyncio.sleep(retry_after)
                    else:
                        await asyncio.sleep(random.uniform(0.0, 1.0))  # noqa: S311
                    raise httpx.HTTPStatusError(
                        f"429 too many requests",  # noqa: F541
                        request=resp.request,
                        response=resp,
                    )
                if resp.status_code >= HTTP_INTERNAL_SERVER_ERROR:
                    raise httpx.HTTPStatusError(
                        f"retryable status {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                # Non-retryable 4xx: surface immediately as a client error.
                raise HTTPClientError(
                    f"client error {resp.status_code}: {resp.text[:200]}",
                    status_code=resp.status_code,
                )
    except RetryError as e:
        raise HTTPServerError(f"retries exhausted: {e}") from e
    except httpx.HTTPStatusError as e:
        raise HTTPServerError(f"retries exhausted on status {e.response.status_code}") from e
    # Unreachable: AsyncRetrying with reraise=True either returns or raises.
    raise HTTPServerError("retry loop exited without response")  # pragma: no cover
