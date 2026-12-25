from types import SimpleNamespace
import pytest

from bingx_market_constraints import floor_and_validate_market_amount


def _market(*, precision=2, minimum="0.01", tick_info=None, contract_size=1):
    return {
        "symbol": "ETH/USDT:USDT",
        "contractSize": contract_size,
        "precision": {"amount": precision},
        "limits": {"amount": {"min": minimum}, "cost": {"min": None}},
        "info": tick_info or {"tradeMinQuantity": minimum, "tradeMinUSDT": "5"},
    }


def test_eth_quantity_below_minimum_is_rejected_without_rounding_up():
    ex = SimpleNamespace(precisionMode=2)
    with pytest.raises(ValueError, match="BELOW_MINIMUM_AFTER_RISK_SIZING"):
        floor_and_validate_market_amount(ex, "ETH/USDT:USDT", _market(),
                                          "0.009999")


def test_eth_exact_minimum_is_accepted_if_minimum_notional_is_met():
    ex = SimpleNamespace(precisionMode=2)
    result = floor_and_validate_market_amount(
        ex, "ETH/USDT:USDT", _market(), "0.0109", price="3000")
    assert result["quantity"] == pytest.approx(0.01)
    assert result["minimum_quantity"] == pytest.approx(0.01)
    assert result["rounded_down"] is True


def test_tick_size_precision_is_used_as_step_not_decimal_places():
    ex = SimpleNamespace(precisionMode=4)
    market = _market(precision="0.005", minimum="0.005")
    result = floor_and_validate_market_amount(ex, "X/USDT:USDT", market,
                                              "0.018", price="1000")
    assert result["quantity"] == pytest.approx(0.015)


def test_raw_bingx_minimum_overrides_lower_ccxt_minimum():
    ex = SimpleNamespace(precisionMode=2)
    market = _market(minimum="0.001", precision=3,
                     tick_info={"tradeMinQuantity": "0.01", "tradeMinUSDT": "5"})
    with pytest.raises(ValueError, match="minimum=0.01"):
        floor_and_validate_market_amount(ex, "ETH/USDT:USDT", market, "0.0099")


def test_contract_size_is_included_in_minimum_notional():
    ex = SimpleNamespace(precisionMode=2)
    market = _market(contract_size="0.1")
    with pytest.raises(ValueError, match="BELOW_MINIMUM_NOTIONAL"):
        floor_and_validate_market_amount(ex, "ETH/USDT:USDT", market,
                                          "0.01", price="100")


def test_missing_minimum_metadata_fails_closed():
    ex = SimpleNamespace(precisionMode=2)
    market = _market()
    market["limits"]["amount"]["min"] = None
    market["info"] = {}
    with pytest.raises(ValueError, match="MINIMUM_AMOUNT_METADATA_UNAVAILABLE"):
        floor_and_validate_market_amount(ex, "ETH/USDT:USDT", market, "0.02")


def test_decimal_places_are_floored_not_rounded_to_nearest():
    ex = SimpleNamespace(precisionMode=2)
    result = floor_and_validate_market_amount(
        ex, "ETH/USDT:USDT", _market(), "0.0199", price="3000")
    assert result["quantity"] == pytest.approx(0.01)
