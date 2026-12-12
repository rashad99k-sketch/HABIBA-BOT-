from institutional_zone_retest_gate import evaluate_institutional_zone_retest


def _frame(ts=3000, side="BUY"):
    if side == "BUY":
        return [{"timestamp": ts, "open": 100.0, "high": 101.0, "low": 99.5, "close": 100.8}]
    return [{"timestamp": ts, "open": 100.8, "high": 101.0, "low": 99.5, "close": 99.7}]


def _ob(**overrides):
    zone = {"low": 99.5, "high": 100.5, "strength": 8, "direction": "BULLISH",
            "timestamp": 1000, "status": "VALID", "valid": True,
            "validation": {"valid": True, "status": "VALID"}}
    zone.update(overrides)
    return zone


def test_buy_requires_closed_candle_retest_and_price_still_at_order_block():
    result = evaluate_institutional_zone_retest("BUY", _frame(), 100.4, 1.0, order_block=_ob())
    assert result["allowed"] is True
    assert result["zone_kind"] == "ORDER_BLOCK"


def test_no_entry_when_price_has_run_away_from_order_block():
    result = evaluate_institutional_zone_retest("BUY", _frame(), 102.0, 1.0, order_block=_ob())
    assert result["allowed"] is False
    assert result["reason"] == "WAITING_FOR_ZONE_RETEST_AND_REJECTION"


def test_no_entry_on_touch_without_directional_rejection_close():
    candle = {"timestamp": 3000, "open": 100.0, "high": 101.0, "low": 99.5, "close": 99.8}
    result = evaluate_institutional_zone_retest("BUY", [candle], 100.2, 1.0, order_block=_ob())
    assert result["allowed"] is False


def test_no_entry_without_any_qualified_zone():
    result = evaluate_institutional_zone_retest("BUY", _frame(), 100.2, 1.0)
    assert result["allowed"] is False
    assert result["reason"] == "NO_QUALIFIED_ALIGNED_ZONE"


def test_sell_requires_bearish_rejection_from_resistance():
    ob = _ob(direction="BEARISH")
    result = evaluate_institutional_zone_retest("SELL", _frame(side="SELL"), 100.2, 1.0, order_block=ob)
    assert result["allowed"] is True


def test_zone_created_after_retest_candle_is_rejected():
    result = evaluate_institutional_zone_retest("BUY", _frame(), 100.2, 1.0, order_block=_ob(timestamp=4000))
    assert result["allowed"] is False


def test_consumed_or_invalidated_zone_is_rejected():
    result = evaluate_institutional_zone_retest("BUY", _frame(), 100.2, 1.0, order_block=_ob(status="MITIGATED"))
    assert result["allowed"] is False
