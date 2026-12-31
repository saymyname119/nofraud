"""Single-process breaker for unusually frequent holds or high scoring volume."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Literal

from app.config import get_circuit_breaker_cfg

logger = logging.getLogger(__name__)

BreakerState = Literal["CLOSED", "OPEN"]


@dataclass
class CircuitBreakerStatus:
    state: BreakerState
    hold_rate: float
    window_size: int
    opened_at: float | None  # Unix seconds for dashboard clients
    reason: str
    decisions_last_minute: int = 0


class CircuitBreaker:
    """Count all live requests reaching the breaker, but only scored holds."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self._window: deque[tuple[float, bool]] = deque()
        self._holds = 0
        self._minute: deque[float] = deque()
        self._opened_at: float | None = None  # Monotonic clock for elapsed time
        self._opened_at_unix: float | None = None

    def _refresh(self, now: float) -> CircuitBreakerStatus:
        cfg = get_circuit_breaker_cfg()
        cutoff = now - cfg["hold_rate_window_seconds"]
        while self._window and self._window[0][0] <= cutoff:
            _, was_hold = self._window.popleft()
            self._holds -= int(was_hold)
        while self._minute and self._minute[0] <= now - 60:
            self._minute.popleft()

        size = len(self._window)
        rate = self._holds / size if size else 0.0
        volume_limit = cfg.get("max_decisions_per_minute")
        volume_high = volume_limit is not None and len(self._minute) >= volume_limit
        holds_high = size >= cfg["minimum_sample"] and rate > cfg["hold_rate_threshold"]
        if volume_high or holds_high:
            reason = "High decision volume" if volume_high else "High hold rate"
            if self._opened_at is None:
                self._opened_at = now
                self._opened_at_unix = time.time()
                logger.warning("Circuit breaker opened (%s). Routing to manual review.", reason)
        elif self._opened_at is not None and now - self._opened_at < cfg["hysteresis_seconds"]:
            reason = "Recovery cooldown"
        else:
            if self._opened_at is not None:
                logger.info("Circuit breaker closed after recovery")
            self._opened_at = None
            self._opened_at_unix = None
            reason = "Normal"

        return CircuitBreakerStatus(
            state="OPEN" if self._opened_at is not None else "CLOSED",
            hold_rate=rate,
            window_size=size,
            opened_at=self._opened_at_unix,
            reason=reason,
            decisions_last_minute=len(self._minute),
        )

    async def record(self, is_hold: bool | None) -> None:
        """Record committed traffic. None marks a breaker bypass without a score."""
        async with self._lock:
            now = time.monotonic()
            if is_hold is not None:
                self._window.append((now, is_hold))
                self._holds += int(is_hold)
            self._minute.append(now)
            self._refresh(now)

    async def status(self) -> CircuitBreakerStatus:
        async with self._lock:
            return self._refresh(time.monotonic())

    async def is_open(self) -> bool:
        return (await self.status()).state == "OPEN"


_breaker: CircuitBreaker | None = None


def get_breaker() -> CircuitBreaker:
    global _breaker
    if _breaker is None:
        _breaker = CircuitBreaker()
    return _breaker
