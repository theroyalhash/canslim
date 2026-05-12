"""Tests for the rate-limiting + retry primitives in `canslim._http`."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from canslim._http import (
    ConcurrencyLimiter,
    HTTPClientError,
    HTTPServerError,
    TokenBucketRateLimiter,
    _parse_retry_after,
    request_with_retry,
)


@pytest.mark.asyncio
async def test_concurrency_limiter_caps_parallelism() -> None:
    cap = 3
    limiter = ConcurrencyLimiter(cap)
    in_flight = 0
    peak = 0

    async def task() -> None:
        nonlocal in_flight, peak
        async with limiter:
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1

    await asyncio.gather(*(task() for _ in range(20)))
    assert peak <= cap


@pytest.mark.asyncio
async def test_token_bucket_caps_sustained_rate() -> None:
    # 5 req/sec, burst 5 -> 10 requests should take ~1 second (5 burst + 5 paced).
    limiter = TokenBucketRateLimiter(rate_per_sec=5.0, burst=5)
    started = time.monotonic()

    async def task() -> None:
        async with limiter:
            pass

    await asyncio.gather(*(task() for _ in range(10)))
    elapsed = time.monotonic() - started
    # At 5/s sustained with burst 5: first 5 free, next 5 paced -> >= 0.8s.
    assert elapsed >= 0.8, f"expected >= 0.8s for 10 req at 5/s burst 5; got {elapsed:.2f}"
    # Sanity ceiling so the test fails loudly if the limiter is broken open.
    assert elapsed < 5.0


@pytest.mark.asyncio
async def test_token_bucket_zero_rate_disabled() -> None:
    # rate_per_sec=0 -> no limiting; rapid acquires must complete quickly.
    limiter = TokenBucketRateLimiter(rate_per_sec=0.0, burst=1)
    started = time.monotonic()
    for _ in range(100):
        async with limiter:
            pass
    assert time.monotonic() - started < 0.1


def test_parse_retry_after_seconds() -> None:
    req = httpx.Request("GET", "https://x/")
    resp = httpx.Response(429, headers={"Retry-After": "2"}, request=req)
    assert _parse_retry_after(resp) == 2.0


def test_parse_retry_after_missing() -> None:
    req = httpx.Request("GET", "https://x/")
    resp = httpx.Response(429, request=req)
    assert _parse_retry_after(resp) is None


def test_parse_retry_after_invalid_value() -> None:
    req = httpx.Request("GET", "https://x/")
    resp = httpx.Response(429, headers={"Retry-After": "garbage"}, request=req)
    assert _parse_retry_after(resp) is None


def test_parse_retry_after_capped() -> None:
    req = httpx.Request("GET", "https://x/")
    resp = httpx.Response(429, headers={"Retry-After": "999999"}, request=req)
    # Capped at RETRY_AFTER_MAX_SECONDS = 120.
    parsed = _parse_retry_after(resp)
    assert parsed is not None
    assert parsed <= 120


@pytest.mark.asyncio
async def test_request_with_retry_succeeds_first_try() -> None:
    req = httpx.Request("GET", "https://x/")

    async def op() -> httpx.Response:
        return httpx.Response(200, content=b"ok", request=req)

    resp = await request_with_retry(op)
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_request_with_retry_raises_client_error_on_404() -> None:
    req = httpx.Request("GET", "https://x/")

    async def op() -> httpx.Response:
        return httpx.Response(404, content=b"nope", request=req)

    with pytest.raises(HTTPClientError) as exc:
        await request_with_retry(op)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_request_with_retry_exhausts_on_persistent_5xx() -> None:
    req = httpx.Request("GET", "https://x/")
    calls = 0

    async def op() -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, content=b"boom", request=req)

    with pytest.raises(HTTPServerError):
        await request_with_retry(op, max_attempts=3, initial_wait=0.0, max_wait=0.01)
    # 3 attempts max.
    assert calls == 3
