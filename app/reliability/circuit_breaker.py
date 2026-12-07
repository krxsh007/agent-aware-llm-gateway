"""Per-upstream Closed/Open/Half-Open circuit breaker state machine."""

from __future__ import annotations

import time
from collections import deque
from enum import IntEnum


class CircuitState(IntEnum):
    """Numeric states matching Prometheus gauge values."""

    CLOSED = 0
    OPEN = 1
    HALF_OPEN = 2


class CircuitBreaker:
    """Rolling-window and consecutive-failure circuit breaker for one upstream."""

    def __init__(
        self,
        upstream_id: str,
        *,
        failure_threshold: int = 5,
        error_rate_threshold: float = 0.5,
        window_size: int = 20,
        open_timeout_sec: float = 15.0,
    ) -> None:
        self.upstream_id = upstream_id
        self._failure_threshold = failure_threshold
        self._error_rate_threshold = error_rate_threshold
        self._window_size = window_size
        self._open_timeout_sec = open_timeout_sec

        self._state = CircuitState.CLOSED
        self._opened_at = 0.0
        self._consecutive_failures = 0
        self._window: deque[bool] = deque(maxlen=window_size)
        self._half_open_probe_in_flight = False

    @property
    def state(self) -> CircuitState:
        """Current state, promoting OPEN -> HALF_OPEN after cooldown."""
        if (
            self._state == CircuitState.OPEN
            and (time.monotonic() - self._opened_at) >= self._open_timeout_sec
        ):
            self._state = CircuitState.HALF_OPEN
            self._half_open_probe_in_flight = False
        return self._state

    def is_available(self) -> bool:
        """Read-only availability check without consuming a HALF_OPEN probe slot."""
        current = self.state
        if current == CircuitState.CLOSED:
            return True
        if current == CircuitState.OPEN:
            return False
        return not self._half_open_probe_in_flight

    def try_acquire(self) -> bool:
        """Return True if a request may be dispatched to this upstream."""
        current = self.state
        if current == CircuitState.CLOSED:
            return True
        if current == CircuitState.OPEN:
            return False
        # HALF_OPEN: permit only 1 concurrent probe
        if not self._half_open_probe_in_flight:
            self._half_open_probe_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        """Record a successful upstream outcome."""
        current = self.state
        self._consecutive_failures = 0
        if current == CircuitState.HALF_OPEN:
            self._state = CircuitState.CLOSED
            self._half_open_probe_in_flight = False
            self._window.clear()
        self._window.append(True)

    def record_failure(self) -> None:
        """Record a transport or 5xx failure and trip circuit if threshold exceeded."""
        current = self.state
        if current == CircuitState.HALF_OPEN:
            self._trip_open()
            return

        self._consecutive_failures += 1
        self._window.append(False)

        if self._consecutive_failures >= self._failure_threshold:
            self._trip_open()
            return

        if len(self._window) >= self._window_size:
            failures = sum(1 for ok in self._window if not ok)
            if (failures / len(self._window)) >= self._error_rate_threshold:
                self._trip_open()

    def _trip_open(self) -> None:
        self._state = CircuitState.OPEN
        self._opened_at = time.monotonic()
        self._half_open_probe_in_flight = False


class CircuitBreakerRegistry:
    """Registry managing CircuitBreaker instances across all configured upstreams."""

    def __init__(
        self,
        upstream_ids: list[str],
        *,
        failure_threshold: int = 5,
        error_rate_threshold: float = 0.5,
        window_size: int = 20,
        open_timeout_sec: float = 15.0,
    ) -> None:
        self._breakers: dict[str, CircuitBreaker] = {
            uid: CircuitBreaker(
                uid,
                failure_threshold=failure_threshold,
                error_rate_threshold=error_rate_threshold,
                window_size=window_size,
                open_timeout_sec=open_timeout_sec,
            )
            for uid in upstream_ids
        }

    def get(self, upstream_id: str) -> CircuitBreaker | None:
        return self._breakers.get(upstream_id)

    def is_available(self, upstream_id: str) -> bool:
        breaker = self._breakers.get(upstream_id)
        return breaker.is_available() if breaker is not None else True

    def try_acquire(self, upstream_id: str) -> bool:
        breaker = self._breakers.get(upstream_id)
        return breaker.try_acquire() if breaker is not None else True

    def record_success(self, upstream_id: str) -> None:
        breaker = self._breakers.get(upstream_id)
        if breaker is not None:
            breaker.record_success()

    def record_failure(self, upstream_id: str) -> None:
        breaker = self._breakers.get(upstream_id)
        if breaker is not None:
            breaker.record_failure()

    def all_states(self) -> dict[str, CircuitState]:
        return {uid: br.state for uid, br in self._breakers.items()}
