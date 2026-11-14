"""
Trade levels: the thresholds that decide each level, tested on both sides.

Rules under test (src/scoring/trade_levels.py): pivot levels within 0.5% of
the price are dropped; two entry candidates under 5% of the price apart form a
zone; a target must clear the price by 2% (else the furthest candidate); the
stop is ATR beyond support/resistance, else ATR from the entry, else the
second level; the report's period high/low count only beyond 2%.
"""

import math

import pandas as pd
import pytest

from src.scoring.trade_levels import (
    calculate_support_resistance,
    calculate_trade_levels,
    compute_trade_levels_from_report,
)

# ==================== calculate_trade_levels ====================


@pytest.mark.parametrize(
    "price, kwargs",
    [
        (0.0, {"atr": 2.0}),
        (-1.0, {"atr": 2.0}),
        (math.nan, {"atr": 2.0}),
        (100.0, {}),  # no ATR and no levels: nothing to anchor a stop or entry to
    ],
)
def test_no_levels_without_a_price_or_an_anchor(price, kwargs):
    assert calculate_trade_levels(current_price=price, **kwargs) is None


def test_atr_alone_enters_at_the_price_with_an_atr_stop():
    result = calculate_trade_levels(current_price=100.0, atr=2.0)

    assert result is not None and result.bullish is not None
    bull = result.bullish
    assert (bull.entry_low, bull.entry_high, bull.entry_basis) == (100.0, 100.0, "current price")
    assert (bull.stop_loss, bull.stop_basis) == (96.0, "2.0x ATR below entry")
    assert bull.target is None and bull.reward_risk_ratio is None


@pytest.mark.parametrize(
    "sma_50, zone",
    [
        (90.5, (90.5, 95.0, "nearest support / SMA 50")),  # 4.5% apart: one zone
        (90.0, (95.0, 95.0, "nearest support")),  # exactly 5%: not a zone
    ],
)
def test_bullish_entry_zone_needs_candidates_under_5pct_apart(sma_50, zone):
    result = calculate_trade_levels(
        current_price=100.0, atr=2.0, support_levels=[95.0], sma_50=sma_50
    )

    assert result is not None and result.bullish is not None
    bull = result.bullish
    assert (bull.entry_low, bull.entry_high, bull.entry_basis) == zone


@pytest.mark.parametrize(
    "resistances, fair_value, target",
    [
        ([103.0], 110.0, (103.0, "resistance")),  # the nearest that clears 2%
        ([101.5], 110.0, (110.0, "DCF")),  # resistance under 2% away is skipped
        ([101.5], None, (101.5, "resistance")),  # none clears 2%: the highest
        ([], 90.0, (None, "")),  # fair value below the price isn't an upside target
    ],
)
def test_bullish_target_must_clear_the_price_by_2pct(resistances, fair_value, target):
    result = calculate_trade_levels(
        current_price=100.0, atr=2.0, resistance_levels=resistances, fair_value=fair_value
    )

    assert result is not None and result.bullish is not None
    assert (result.bullish.target, result.bullish.target_basis) == target


@pytest.mark.parametrize(
    "atr, multiplier, supports, stop",
    [
        (2.0, 2.0, [95.0, 90.0], (93.0, "below support - 1.0x ATR")),
        (2.0, 3.0, [95.0, 90.0], (92.0, "below support - 1.5x ATR")),
        (None, 2.0, [95.0, 90.0], (90.0, "second support level")),
        (None, 2.0, [95.0], (None, "")),  # one support and no ATR: no stop
    ],
)
def test_bullish_stop_order(atr, multiplier, supports, stop):
    result = calculate_trade_levels(
        current_price=100.0, atr=atr, support_levels=supports, atr_multiplier=multiplier
    )

    assert result is not None and result.bullish is not None
    assert (result.bullish.stop_loss, result.bullish.stop_basis) == stop
    if stop[0] is None:
        assert result.bullish.reward_risk_ratio is None


def test_reward_risk_on_both_sides():
    result = calculate_trade_levels(
        current_price=100.0, atr=2.0, support_levels=[95.0], resistance_levels=[110.0]
    )

    assert result is not None and result.bullish is not None and result.bearish is not None
    bull, bear = result.bullish, result.bearish
    # Long: enter at support 95, target resistance 110, stop 95 - 1x ATR
    assert (bull.entry_low, bull.target, bull.stop_loss) == (95.0, 110.0, 93.0)
    assert bull.reward_risk_ratio == pytest.approx((110 - 95) / (95 - 93))
    # Short: resistance is 10% away, so enter at the price; target support, stop 110 + 1x ATR
    assert (bear.entry_low, bear.entry_high, bear.entry_basis) == (100.0, 100.0, "current price")
    assert (bear.target, bear.target_basis) == (95.0, "support")
    assert (bear.stop_loss, bear.stop_basis) == (112.0, "above resistance + 1.0x ATR")
    assert bear.reward_risk_ratio == pytest.approx((100 - 95) / (112 - 100))


def test_bearish_entry_zone_from_the_price_to_nearby_resistance():
    result = calculate_trade_levels(current_price=100.0, atr=2.0, resistance_levels=[103.0])

    assert result is not None and result.bearish is not None
    bear = result.bearish
    assert (bear.entry_low, bear.entry_high) == (100.0, 103.0)
    assert bear.entry_basis == "current price / resistance"


def test_bearish_target_must_be_2pct_below():
    # Support at 98.5 is under 2% below, so the next level down is the target
    result = calculate_trade_levels(
        current_price=100.0, atr=2.0, support_levels=[98.5], bb_lower=97.0
    )

    assert result is not None and result.bearish is not None
    assert (result.bearish.target, result.bearish.target_basis) == (97.0, "BB lower")


# ==================== calculate_support_resistance ====================


def _pivot_prices(dip: float) -> pd.DataFrame:
    """Flat highs at 106 and lows at 103 with one dip, closing at 100."""
    lows = [103.0] * 12
    lows[5] = dip
    closes = [104.0] * 11 + [100.0]
    return pd.DataFrame({"High": [106.0] * 12, "Low": lows, "Close": closes})


@pytest.mark.parametrize("dip, support", [(99.4, [99.4]), (99.6, [])])
def test_support_must_be_more_than_half_a_percent_below(dip, support):
    supports, resistances = calculate_support_resistance(_pivot_prices(dip), window=2)

    assert supports == pytest.approx(support)
    assert resistances == [106.0]  # the 103 lows are above the price, so not support


def test_support_resistance_needs_two_windows_of_bars():
    data = _pivot_prices(99.4).iloc[:7]  # 7 bars < 2 x window of 4
    assert calculate_support_resistance(data, window=4) == ([], [])


# ==================== compute_trade_levels_from_report ====================


def _report(low: float, high: float, valuation: dict | None = None) -> dict:
    return {
        "info": {"current_price": 100.0},
        "technical_analysis": {
            "latest_values": {"indicators": {"ATR": 2.0}},
            "statistics": {"price": {"low": low, "high": high}},
        },
        "valuation_analysis": valuation,
    }


@pytest.mark.parametrize(
    "low, high, supports, resistances",
    [
        (97.9, 102.1, [97.9], [102.1]),  # beyond 2%: used as levels
        (98.1, 101.9, [], []),  # within 2%: left out
    ],
)
def test_period_high_and_low_count_beyond_2pct(low, high, supports, resistances):
    result = compute_trade_levels_from_report(_report(low, high))

    assert result is not None
    assert result.support_levels == supports
    assert result.resistance_levels == resistances


@pytest.mark.parametrize(
    "valuation, source",
    [
        (
            {
                "dcf_valuation": {"intrinsic_value_per_share": 120.0},
                "ddm_valuation": {"intrinsic_value_per_share": 130.0},
            },
            "DCF",
        ),
        (
            {
                "dcf_valuation": {"intrinsic_value_per_share": -5.0},
                "ddm_valuation": {"intrinsic_value_per_share": 120.0},
            },
            "DDM",
        ),
        (
            {
                "dcf_valuation": {"intrinsic_value_per_share": None},
                "monte_carlo_valuation": {"intrinsic_value_median": 120.0},
            },
            "Monte Carlo",
        ),
    ],
)
def test_fair_value_prefers_dcf_then_ddm_then_monte_carlo(valuation, source):
    # The only level above the price is the fair value, so it becomes the target
    result = compute_trade_levels_from_report(_report(99.0, 101.0, valuation))

    assert result is not None and result.bullish is not None
    assert (result.bullish.target, result.bullish.target_basis) == (120.0, source)
