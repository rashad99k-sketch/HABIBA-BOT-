"""Process-local OHLCV request coordination.

Coalesces concurrent requests for the same market-data key (single-flight) and
keeps bounded, thread-safe request telemetry. Exchange pacing/backoff remains
owned by ggpbot.safe_api_call so every market-data worker shares one gate.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict
from typing import Any, Callable, Dict


class OHLCVRequestCoordinator:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._inflight: Dict[str, Dict[str, Any]] = {}
        self._counts = defaultdict(lambda: {
            "network_requests": 0, "api_attempts": 0, "coalesced_waiters": 0,
            "successful_requests": 0, "failed_requests": 0,
        })

    def fetch(self, key: str, fetcher: Callable[[], Any]) -> Any:
        """Run one fetch per key concurrently; waiters receive the same result.

        Exceptions are re-raised to every waiter. A None result is also shared,
        but is not cached after the in-flight operation completes.
        """
        key = str(key)
        with self._lock:
            flight = self._inflight.get(key)
            if flight is None:
                flight = {"event": threading.Event(), "result": None, "error": None}
                self._inflight[key] = flight
                self._counts[key]["network_requests"] += 1
                owner = True
            else:
                self._counts[key]["coalesced_waiters"] += 1
                owner = False

        if not owner:
            flight["event"].wait()
            if flight["error"] is not None:
                raise flight["error"]
            return flight["result"]

        try:
            result = fetcher()
            flight["result"] = result
            with self._lock:
                if result is None:
                    self._counts[key]["failed_requests"] += 1
                else:
                    self._counts[key]["successful_requests"] += 1
            return result
        except BaseException as exc:
            flight["error"] = exc
            with self._lock:
                self._counts[key]["failed_requests"] += 1
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
                flight["event"].set()

    def record_api_attempt(self, key: str) -> None:
        """Count an actual exchange API invocation, including retries."""
        with self._lock:
            self._counts[str(key)]["api_attempts"] += 1

    def snapshot(self) -> Dict[str, Dict[str, int]]:
        with self._lock:
            return {key: dict(values) for key, values in self._counts.items()}

    def reset(self) -> None:
        with self._lock:
            if self._inflight:
                raise RuntimeError("cannot reset while OHLCV requests are in flight")
            self._counts.clear()
