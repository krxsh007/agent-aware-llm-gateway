"""Pre-first-byte retry policy with full-jitter exponential backoff."""

from __future__ import annotations

import random

import httpx

RETRYABLE_STATUS_CODES = frozenset({502, 503, 504})
RETRYABLE_EXCEPTIONS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.PoolTimeout,
)


def is_retryable_status(status_code: int) -> bool:
    """Return True if an upstream HTTP status warrants fallback retry pre-first-byte."""
    return status_code in RETRYABLE_STATUS_CODES


def compute_backoff_delay(attempt: int, base_delay_sec: float, max_delay_sec: float) -> float:
    """Compute full-jitter exponential backoff delay in seconds for retry attempt >= 0."""
    ceiling = min(max_delay_sec, base_delay_sec * (2**attempt))
    if ceiling <= 0.0:
        return 0.0
    return random.uniform(0.0, ceiling)
