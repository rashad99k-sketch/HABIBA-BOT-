from ggp_market_intelligence import _classify_zone_lifecycle


def _c(ts, *, high, low, close, open_=None):
    return {
        "timestamp": ts, "open": close if open_ is None else open_,
        "high": high, "low": low, "close": close,
    }


def test_resistance_flips_to_support_only_after_acceptance_and_retest():
    rows = [
        _c(200, high=102.0, low=101.2, close=101.7),
        _c(300, high=102.4, low=101.5, close=102.1),
        _c(400, high=102.2, low=100.8, close=101.4),
    ]
    result = _classify_zone_lifecycle(rows, low=100.5, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "SUPPORT"
    assert result["status"] == "FLIPPED_CONFIRMED"
    assert result["event"] == "RESISTANCE_TURNED_SUPPORT"
    assert result["flip_from"] == "RESISTANCE"
    assert result["flip_to"] == "SUPPORT"


def test_support_flips_to_resistance_only_after_acceptance_and_retest():
    rows = [
        _c(200, high=99.0, low=97.8, close=98.4),
        _c(300, high=98.5, low=97.2, close=97.7),
        _c(400, high=99.2, low=97.5, close=98.4),
    ]
    result = _classify_zone_lifecycle(rows, low=99.0, high=99.5,
        original_kind="SUPPORT", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "RESISTANCE"
    assert result["status"] == "FLIPPED_CONFIRMED"
    assert result["event"] == "SUPPORT_TURNED_RESISTANCE"


def test_failed_resistance_breakout_requires_reentry_and_follow_through():
    rows = [
        _c(200, high=102.0, low=100.8, close=101.4),
        _c(300, high=101.2, low=99.8, close=100.7),
        _c(400, high=101.0, low=100.1, close=100.6),
    ]
    result = _classify_zone_lifecycle(rows, low=100.0, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "RESISTANCE"
    assert result["status"] == "FAILED_BREAKOUT_CONFIRMED"
    assert result["event"] == "RESISTANCE_REJECTION"
    assert result["event_confirmed"] is True


def test_single_close_beyond_zone_does_not_confirm_a_role_flip():
    rows = [_c(200, high=102.0, low=101.1, close=101.5)]
    result = _classify_zone_lifecycle(rows, low=100.0, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "RESISTANCE"
    assert result["status"] == "BREAKOUT_PENDING_CONFIRMATION"
    assert result["event_confirmed"] is False


def test_accepted_breakout_waits_for_retest_before_flipping_zone_role():
    rows = [
        _c(200, high=102.0, low=101.2, close=101.5),
        _c(300, high=102.3, low=101.4, close=102.0),
    ]
    result = _classify_zone_lifecycle(rows, low=100.0, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "RESISTANCE"
    assert result["status"] == "BREAKOUT_ACCEPTED"
    assert result["event"] == "BREAKOUT_ACCEPTED_RETEST_PENDING"

def test_confirmation_candle_is_counted_for_zone_acceptance():
    rows = [
        _c(200, high=102.0, low=101.2, close=101.7),
        _c(300, high=102.4, low=101.5, close=102.1),
        _c(400, high=102.2, low=100.8, close=101.4),
    ]
    result = _classify_zone_lifecycle(rows, low=100.5, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=200, atr=1.0)
    assert result["status"] == "FLIPPED_CONFIRMED"
    assert result["role"] == "SUPPORT"


def test_invalid_or_duplicate_candles_do_not_create_false_role_flip():
    rows = [
        _c(200, high=102.0, low=101.2, close=101.7),
        _c(200, high=102.1, low=101.1, close=101.8),
        _c(300, high=100.9, low=99.9, close=100.5),
        _c(400, high=102.2, low=100.8, close=101.4),
    ]
    result = _classify_zone_lifecycle(rows, low=100.5, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "RESISTANCE"
    assert result["status"] != "FLIPPED_CONFIRMED"


def test_two_closes_beyond_without_retest_remain_accepted_pending():
    rows = [
        _c(200, high=102.0, low=101.2, close=101.7),
        _c(300, high=102.4, low=101.5, close=102.1),
    ]
    result = _classify_zone_lifecycle(rows, low=100.5, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "RESISTANCE"
    assert result["status"] == "BREAKOUT_ACCEPTED"
    assert result["event_confirmed"] is False


def test_retest_that_closes_back_inside_starts_failed_breakout_confirmation():
    rows = [
        _c(200, high=102.0, low=101.2, close=101.7),
        _c(300, high=102.4, low=101.5, close=102.1),
        _c(400, high=102.2, low=100.8, close=100.9),
    ]
    result = _classify_zone_lifecycle(rows, low=100.5, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "RESISTANCE"
    assert result["status"] == "FAILED_BREAKOUT_PENDING_CONFIRMATION"
    assert result["event_confirmed"] is False


# Regression: a post-breakout retest failure needs a separate confirming close.
def test_retest_failure_is_confirmed_only_after_next_closed_candle_holds_inside():
    rows = [
        _c(200, high=102.0, low=101.2, close=101.7),
        _c(300, high=102.4, low=101.5, close=102.1),
        _c(400, high=102.2, low=100.8, close=100.9),
        _c(500, high=101.0, low=100.2, close=100.7),
    ]
    result = _classify_zone_lifecycle(rows, low=100.5, high=101.0,
        original_kind="RESISTANCE", confirmed_at_timestamp=100, atr=1.0)
    assert result["role"] == "RESISTANCE"
    assert result["status"] == "FAILED_BREAKOUT_CONFIRMED"
    assert result["event_confirmed"] is True
