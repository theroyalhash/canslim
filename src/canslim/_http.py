"""Shared HTTP utilities: retry policy, rate limiting, error types.

Centralised so Alpaca and FMP clients use identical semantics:
  - exponential backoff on 429 and 5xx
  - structured error types
  - bounded concurrency via asyncio.Semaphore (rate limit guard)
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx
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


class HTTPClientError(Exception):
    """Raised on non-retryable client errors (4xx except 429)."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class HTTPServerError(Exception):
    """Raised when retries are exhausted on server-side failures (5xx / 429)."""


class RateLimiter:
    """Token-bucket-ish concurrency limiter.

    For Alpaca's 200 req/min the effective rate is honoured by combining a
    semaphore (concurrency cap) with the retry policy on 429.
    """

    def __init__(self, max_concurrent: int) -> None:
        if max_concurrent <= 0:
            raise ValueError("max_concurrent must be positive")
        self._sem = asyncio.Semaphore(max_concurrent)

    async def __aenter__(self) -> None:
        await self._sem.acquire()

    async def __aexit__(self, *_: object) -> None:
        self._sem.release()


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

    Non-retryable 4xx (e.g. 401, 404) raise HTTPClientError immediately.
    Exhausted retries raise HTTPServerError.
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
                if (
                    resp.status_code >= HTTP_INTERNAL_SERVER_ERROR
                    or resp.status_code == HTTP_TOO_MANY_REQUESTS
                ):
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
        # Final attempt failed with retryable status -> bubble as server error.
        raise HTTPServerError(f"retries exhausted on status {e.response.status_code}") from e
    # Unreachable: AsyncRetrying with reraise=True either returns or raises.
    raise HTTPServerError("retry loop exited without response")  # pragma: no cover
