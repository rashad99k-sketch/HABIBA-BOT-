import json
from pathlib import Path

from ggp_watchlist_persistence import (
    WATCHLIST_STATE_KEY,
    build_watchlist_snapshot,
    load_watchlist_snapshot,
    restore_watchlist_snapshot,
    save_watchlist_snapshot,
)


class MemoryJournal:
    def __init__(self):
        self.state = {}

    def set_runtime_state(self, key, value):
        # Exercise the same JSON serialization boundary as TradeJournal.
        self.state[key] = json.loads(json.dumps(value, allow_nan=False))

    def get_runtime_state(self, key, default=None):
        return self.state.get(key, default)


def test_snapshot_is_bounded_and_excludes_runtime_objects():
    watchlist = {
        "BTC/USDT:USDT": {
            "symbol": "BTC/USDT:USDT",
            "side": "BUY",
            "decision_state": "ENTRY_READY",
            "score": 8.5,
            "evidence": ["closed_mss", "post_mss_retest"],
            "raw_response": object(),
            "dataframe": object(),
            "debug_nan": float("nan"),
        }
    }

    snapshot = build_watchlist_snapshot(watchlist, now=1000)
    encoded = json.dumps(snapshot, allow_nan=False)

    assert snapshot["schema_version"] == 1
    assert "BTC/USDT:USDT" in snapshot["items"]
    assert "raw_response" not in encoded
    assert "dataframe" not in encoded
    assert "debug_nan" not in snapshot["items"]["BTC/USDT:USDT"]


def test_restore_marks_candidates_for_fresh_revalidation():
    snapshot = build_watchlist_snapshot(
        {
            "ETH/USDT:USDT": {
                "symbol": "ETH/USDT:USDT",
                "side": "SELL",
                "decision_state": "ENTRY_READY",
                "event_id": "event-123",
                "last_update": 950,
            }
        },
        now=1000,
    )

    restored = restore_watchlist_snapshot(snapshot, now=1100)

    row = restored["ETH/USDT:USDT"]
    assert row["decision_state"] == "ENTRY_READY"
    assert row["event_id"] == "event-123"
    assert row["restored_from_persistence"] is True
    assert row["fresh_revalidation_required"] is True
    assert row["data_quality"] == "PERSISTED_REQUIRES_FRESH_REVALIDATION"


def test_expired_or_future_corrupt_snapshots_are_rejected():
    old = build_watchlist_snapshot(
        {"BTC": {"symbol": "BTC", "side": "BUY"}}, now=100
    )
    future = build_watchlist_snapshot(
        {"BTC": {"symbol": "BTC", "side": "BUY"}}, now=10_000
    )

    assert restore_watchlist_snapshot(old, now=100 + 6 * 60 * 60 + 1) == {}
    assert restore_watchlist_snapshot(future, now=100) == {}
    assert restore_watchlist_snapshot({"schema_version": 99, "saved_at": 100, "items": {}}, now=100) == {}


def test_trade_journal_runtime_state_round_trip():
    journal = MemoryJournal()
    watchlist = {
        "SOL/USDT:USDT": {
            "symbol": "SOL/USDT:USDT",
            "side": "BUY",
            "decision_state": "WAITING_FOR_RETEST",
            "entry_behavior": "PULLBACK",
            "last_update": 1000,
        }
    }

    assert save_watchlist_snapshot(journal, watchlist, now=1000)
    restored = load_watchlist_snapshot(journal, now=1200)

    assert WATCHLIST_STATE_KEY in journal.state
    assert restored["SOL/USDT:USDT"]["decision_state"] == "WAITING_FOR_RETEST"
    assert restored["SOL/USDT:USDT"]["fresh_revalidation_required"] is True


def test_snapshot_limit_is_enforced():
    watchlist = {
        f"COIN{i}": {"symbol": f"COIN{i}", "side": "BUY", "last_update": i}
        for i in range(150)
    }
    snapshot = build_watchlist_snapshot(watchlist, now=1000, max_items=40)
    assert len(snapshot["items"]) == 40
    assert "COIN149" in snapshot["items"]


def test_existing_trade_journal_sqlite_runtime_state_round_trip(tmp_path):
    from roro_trade_journal import TradeJournal

    journal = TradeJournal(str(tmp_path / "watchlist-journal.sqlite3"))
    watchlist = {
        "BTC/USDT:USDT": {
            "symbol": "BTC/USDT:USDT",
            "side": "BUY",
            "decision_state": "ENTRY_READY",
            "event_id": "btc-event-1",
            "market_intelligence": {"mode": "TREND", "confidence": 0.82},
            "last_update": 5000,
        }
    }

    assert save_watchlist_snapshot(journal, watchlist, now=5000)
    restored = load_watchlist_snapshot(journal, now=5100)

    assert restored["BTC/USDT:USDT"]["event_id"] == "btc-event-1"
    assert restored["BTC/USDT:USDT"]["market_intelligence"]["mode"] == "TREND"
    assert restored["BTC/USDT:USDT"]["fresh_revalidation_required"] is True


def test_ggpbot_routes_restored_candidates_through_fresh_analysis():
    source = (Path(__file__).resolve().parent / "ggpbot.py").read_text(encoding="utf-8")

    assert 'or item.get("fresh_revalidation_required")' in source
    assert 'item["fresh_revalidation_required"] = False' in source
    assert 'fresh.update(_enrich_with_existing_gpp_engines(closed_df, fresh.get("side"), fresh))' in source
