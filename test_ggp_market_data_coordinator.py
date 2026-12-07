import threading
import time

import pytest

from ggp_market_data_coordinator import OHLCVRequestCoordinator


def test_same_key_concurrent_calls_are_single_flight():
    coordinator = OHLCVRequestCoordinator()
    calls = []
    barrier = threading.Barrier(8)
    results = []

    def fetcher():
        calls.append(time.monotonic())
        time.sleep(0.08)
        return {"candles": [1, 2, 3]}

    def worker():
        barrier.wait()
        results.append(coordinator.fetch("BTC/USDT:USDT|15m|150", fetcher))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)

    assert all(not thread.is_alive() for thread in threads)
    assert len(calls) == 1
    assert len(results) == 8
    stats = coordinator.snapshot()["BTC/USDT:USDT|15m|150"]
    assert stats["network_requests"] == 1
    assert stats["coalesced_waiters"] == 7
    assert stats["successful_requests"] == 1


def test_different_keys_can_fetch_independently():
    coordinator = OHLCVRequestCoordinator()
    entered = []
    gate = threading.Event()

    def fetcher(key):
        entered.append(key)
        gate.wait(timeout=1)
        return key

    results = {}
    threads = [
        threading.Thread(target=lambda k=k: results.setdefault(k, coordinator.fetch(k, lambda: fetcher(k))))
        for k in ("BTC|15m|150", "ETH|15m|150")
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 1
    while len(entered) < 2 and time.monotonic() < deadline:
        time.sleep(0.005)
    gate.set()
    for thread in threads:
        thread.join(timeout=2)

    assert set(entered) == {"BTC|15m|150", "ETH|15m|150"}
    assert results == {"BTC|15m|150": "BTC|15m|150", "ETH|15m|150": "ETH|15m|150"}


def test_failed_result_is_shared_but_next_call_can_retry():
    coordinator = OHLCVRequestCoordinator()
    calls = {"n": 0}

    def failed():
        calls["n"] += 1
        return None

    assert coordinator.fetch("SOL|15m|120", failed) is None
    assert coordinator.fetch("SOL|15m|120", lambda: "recovered") == "recovered"
    assert calls["n"] == 1
    stats = coordinator.snapshot()["SOL|15m|120"]
    assert stats["network_requests"] == 2
    assert stats["failed_requests"] == 1
    assert stats["successful_requests"] == 1


def test_exception_reaches_waiters_and_does_not_leave_stuck_flight():
    coordinator = OHLCVRequestCoordinator()
    started = threading.Event()
    release = threading.Event()
    errors = []

    def boom():
        started.set()
        release.wait(timeout=1)
        raise RuntimeError("exchange unavailable")

    def worker():
        try:
            coordinator.fetch("XRP|15m|120", boom)
        except Exception as exc:
            errors.append(str(exc))

    first = threading.Thread(target=worker)
    second = threading.Thread(target=worker)
    first.start()
    assert started.wait(timeout=1)
    second.start()
    time.sleep(0.03)
    release.set()
    first.join(timeout=2)
    second.join(timeout=2)

    assert errors == ["exchange unavailable", "exchange unavailable"]
    assert coordinator.fetch("XRP|15m|120", lambda: "ok") == "ok"



def test_api_attempt_counter_records_retries_separately():
    coordinator = OHLCVRequestCoordinator()
    key = "ADA/USDT:USDT|15m|150"
    coordinator.record_api_attempt(key)
    coordinator.record_api_attempt(key)
    stats = coordinator.snapshot()[key]
    assert stats["api_attempts"] == 2
    assert stats["network_requests"] == 0
