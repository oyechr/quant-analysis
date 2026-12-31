"""
Tests for performance against an index fund (src/portfolio/performance.py).
Ledgers, tickers and prices are made up; real holdings never go in tests.
"""

import json
from datetime import date

import pandas as pd
import pytest

from src.portfolio.performance import (
    BUY,
    DEPOSIT,
    DIVIDEND,
    FEE,
    SELL,
    WITHDRAWAL,
    Transaction,
    annualised,
    business_days,
    external_flows,
    holdings_by_day,
    measure,
    measure_accounts,
    money_weighted,
    price_mismatches,
    shadow_values,
    time_weighted,
    trade_prices,
    with_trade_prices,
)


def _prices(points: dict[str, list[tuple[str, float]]]) -> pd.DataFrame:
    """Step prices: each ticker's price from a date until the next one."""
    columns = {
        ticker: pd.Series({pd.Timestamp(d): p for d, p in steps})
        for ticker, steps in points.items()
    }
    return pd.DataFrame(columns).sort_index()


def _series(steps: list[tuple[str, float]]) -> pd.Series:
    return pd.Series({pd.Timestamp(d): p for d, p in steps}).sort_index()


D = date


class TestTransaction:
    def test_an_unknown_kind_is_refused(self):
        with pytest.raises(ValueError, match="unknown transaction kind"):
            Transaction(D(2026, 1, 5), "ASK", "transfer", 100.0)

    def test_shares_need_a_ticker(self):
        with pytest.raises(ValueError, match="without a ticker"):
            Transaction(D(2026, 1, 5), "ASK", BUY, -100.0, shares=1.0)


class TestBuildingBlocks:
    def test_a_weekend_transaction_counts_on_monday(self):
        days = business_days(D(2026, 1, 2), D(2026, 1, 6))  # Fri, Mon, Tue
        flows = external_flows([Transaction(D(2026, 1, 3), "ASK", DEPOSIT, 500.0)], days)
        assert list(flows) == [0.0, 500.0, 0.0]

    def test_holdings_and_cash_accumulate(self):
        days = business_days(D(2026, 1, 5), D(2026, 1, 7))
        shares, cash = holdings_by_day(
            [
                Transaction(D(2026, 1, 5), "ASK", DEPOSIT, 1000.0),
                Transaction(D(2026, 1, 6), "ASK", BUY, -800.0, "AAA", 8.0),
                Transaction(D(2026, 1, 7), "ASK", SELL, 300.0, "AAA", -3.0),
            ],
            days,
        )
        assert list(shares["AAA"]) == [0.0, 8.0, 5.0]
        assert list(cash) == [1000.0, 200.0, 500.0]

    def test_twr_ignores_the_timing_of_deposits(self):
        # 100 in, +10%; then 1,000 more in, -10%: the investments returned 1.1 x 0.9 - 1
        days = business_days(D(2026, 1, 5), D(2026, 1, 7))
        values = pd.Series([100.0, 110.0, 999.0], index=days)
        flows = pd.Series([100.0, 0.0, 1000.0], index=days)
        assert time_weighted(values, flows).iloc[-1] == pytest.approx(1.1 * 0.9 - 1)

    def test_mwr_solves_the_flows(self):
        days = business_days(D(2024, 1, 1), D(2026, 1, 1))
        flows = pd.Series(0.0, index=days)
        flows.iloc[0] = 1000.0
        rate = money_weighted(flows, 1210.0)
        years = (days[-1] - days[0]).days / 365.25
        assert 1000.0 * (1 + rate) ** years == pytest.approx(1210.0, rel=1e-6)

    def test_mwr_needs_money_in_and_out(self):
        days = business_days(D(2026, 1, 5), D(2026, 1, 9))
        assert money_weighted(pd.Series(0.0, index=days), 100.0) is None

    def test_the_shadow_fund_buys_on_deposit_and_sells_on_withdrawal(self):
        days = business_days(D(2026, 1, 5), D(2026, 1, 7))
        flows = pd.Series([1000.0, -500.0, 0.0], index=days)
        fund = _series([("2026-01-01", 10.0), ("2026-01-06", 20.0), ("2026-01-07", 30.0)])
        # 100 units, sell 25 at 20 -> 75 units at 30
        assert list(shadow_values(flows, fund)) == [1000.0, 1500.0, 2250.0]

    def test_a_benchmark_without_history_at_the_first_flow_is_refused(self):
        days = business_days(D(2026, 1, 5), D(2026, 1, 6))
        with pytest.raises(ValueError, match="no price on 2026-01-05"):
            shadow_values(pd.Series([100.0, 0.0], index=days), _series([("2026-01-06", 1.0)]))

    def test_annualised_only_from_a_year(self):
        assert annualised(0.21, 2.0) == pytest.approx(0.1)
        assert annualised(0.05, 0.5) is None


class TestMeasure:
    def test_a_stock_that_doubles_against_a_flat_fund(self):
        tx = [
            Transaction(D(2025, 1, 6), "ASK", DEPOSIT, 1000.0),
            Transaction(D(2025, 1, 6), "ASK", BUY, -1000.0, "AAA", 10.0),
            Transaction(D(2025, 6, 2), "ASK", FEE, -10.0),
        ]
        prices = _prices({"AAA": [("2025-01-01", 100.0), ("2026-01-05", 200.0)]})
        fund = _series([("2025-01-01", 50.0)])
        p = measure(tx, prices, {"Fund": fund}, D(2026, 1, 9), label="ASK")
        assert p.end_value == pytest.approx(1990.0)  # 10 x 200, less the fee
        assert p.twr == pytest.approx(0.99)
        assert p.mwr is not None and p.mwr > 0.9
        (b,) = p.benchmarks
        assert (b.end_value, b.twr) == (pytest.approx(1000.0), pytest.approx(0.0))
        data = p.to_dict()
        assert data["benchmarks"][0]["difference"] == pytest.approx(990.0)
        assert data["twr_annual"] is not None  # just over a year
        json.dumps(data)

    def test_a_portfolio_of_only_the_fund_matches_its_shadow(self):
        fund = _series([("2025-01-01", 10.0), ("2025-03-03", 12.0), ("2025-09-01", 9.0)])
        tx = [
            Transaction(D(2025, 1, 6), "ASK", DEPOSIT, 1000.0),
            Transaction(D(2025, 1, 6), "ASK", BUY, -1000.0, "FUND", 100.0),
            Transaction(D(2025, 5, 5), "ASK", DEPOSIT, 600.0),
            Transaction(D(2025, 5, 5), "ASK", BUY, -600.0, "FUND", 50.0),
        ]
        prices = pd.DataFrame({"FUND": fund})
        p = measure(tx, prices, {"Fund": fund}, D(2025, 12, 31))
        (b,) = p.benchmarks
        assert p.end_value == pytest.approx(b.end_value) == pytest.approx(150 * 9.0)
        assert p.twr == pytest.approx(b.twr) == pytest.approx(9.0 / 10.0 - 1)
        assert p.mwr == pytest.approx(b.mwr)

    def test_dividends_count_and_a_missing_price_is_named(self):
        tx = [
            Transaction(D(2025, 1, 6), "AF", DEPOSIT, 1000.0),
            Transaction(D(2025, 1, 6), "AF", BUY, -500.0, "AAA", 5.0),
            Transaction(D(2025, 1, 6), "AF", BUY, -500.0, "GONE", 5.0),
            Transaction(D(2025, 3, 3), "AF", DIVIDEND, 20.0, "AAA"),
        ]
        prices = _prices({"AAA": [("2025-01-01", 100.0)]})
        p = measure(tx, prices, {}, D(2025, 3, 31), label="AF")
        assert p.missing_prices == ["GONE"]
        assert p.end_value == pytest.approx(500.0 + 20.0)  # GONE valued at zero

    def test_a_transfer_between_accounts_nets_out_in_the_total(self):
        tx = [
            Transaction(D(2025, 1, 6), "AF", DEPOSIT, 1000.0),
            Transaction(D(2025, 2, 3), "AF", WITHDRAWAL, -400.0),
            Transaction(D(2025, 2, 3), "ASK", DEPOSIT, 400.0),
        ]
        fund = _series([("2025-01-01", 10.0), ("2025-02-10", 11.0)])
        found = measure_accounts(tx, pd.DataFrame(), {"Fund": fund}, D(2025, 3, 3))
        assert [p.label for p in found] == ["AF", "ASK", "Total"]
        total = found[-1]
        assert (total.deposits, total.withdrawals) == (1000.0, 0.0)
        assert total.twr == pytest.approx(0.0)  # cash only
        assert total.benchmarks[0].end_value == pytest.approx(1100.0)


def test_the_picks_without_the_core_fund():
    from src.portfolio.performance import without

    tx = [
        Transaction(D(2025, 1, 6), "ASK", DEPOSIT, 2000.0),
        Transaction(D(2025, 1, 6), "ASK", BUY, -1000.0, "AAA", 10.0),
        Transaction(D(2025, 1, 6), "ASK", BUY, -1000.0, "CORE", 100.0),
        Transaction(D(2025, 2, 3), "ASK", DIVIDEND, 50.0, "CORE"),
        Transaction(D(2025, 3, 3), "ASK", SELL, 500.0, "CORE", -50.0),
    ]
    picks = without(tx, "CORE")
    assert [(t.kind, t.amount) for t in picks] == [
        (DEPOSIT, 2000.0),
        (BUY, -1000.0),
        (WITHDRAWAL, -1000.0),
        (DEPOSIT, 500.0),
    ]
    prices = _prices({"AAA": [("2025-01-01", 100.0), ("2025-04-01", 120.0)]})
    p = measure(picks, prices, {}, D(2025, 4, 30))
    # AAA rises 20% in April, when the picks hold 1,000 in AAA and the 500 the fund
    # sale brought in as cash: 1,700 / 1,500 - 1
    assert p.twr == pytest.approx(1700 / 1500 - 1)
    assert p.end_value == pytest.approx(1200.0 + 500.0)


class TestPricesFromTrades:
    LEDGER = (
        Transaction(D(2026, 1, 5), "ASK", DEPOSIT, 2000.0),
        Transaction(D(2026, 1, 5), "ASK", BUY, -1000.0, "GONE", 10.0),
        Transaction(D(2026, 1, 5), "ASK", BUY, -500.0, "ODD", 5.0),
        Transaction(D(2026, 2, 2), "ASK", BUY, 0.0, "GONE", 1.0),  # no cash: not a price
        Transaction(D(2026, 3, 2), "ASK", SELL, 1650.0, "GONE", -11.0),
    )

    def test_the_price_is_the_cash_over_the_shares(self):
        trades = trade_prices(self.LEDGER)
        assert trades["GONE"].tolist() == [100.0, 150.0]
        assert trades["ODD"].tolist() == [100.0]

    def test_yahoo_prices_far_from_the_trades_are_flagged(self):
        trades = trade_prices(self.LEDGER)
        prices = _prices({"ODD": [("2026-01-02", 190.0)], "GONE": [("2026-01-02", 110.0)]})
        assert price_mismatches(prices, trades) == {"ODD": pytest.approx(1.9)}

    def test_trade_prices_stand_in_and_carry_forward(self):
        trades = trade_prices(self.LEDGER)
        prices = _prices({"ODD": [("2026-01-02", 190.0)]})
        fixed = with_trade_prices(prices, trades, ["ODD", "GONE"])
        result = measure(self.LEDGER, fixed, {}, D(2026, 3, 31))
        assert result.missing_prices == []
        # 1000 + 500 bought at cost, GONE sold at 1650 (+150 on the 1 free share)
        assert result.end_value == pytest.approx(2000 - 1500 + 1650 + 500)


def test_shares_received_a_day_before_the_first_close_take_it():
    ledger = [
        Transaction(D(2026, 1, 5), "ASK", DEPOSIT, 100.0),
        Transaction(D(2026, 1, 5), "ASK", BUY, 0.0, "NEW", 2.0),  # from a takeover
    ]
    prices = _prices({"NEW": [("2026-01-06", 50.0)]})
    result = measure(ledger, prices, {}, D(2026, 1, 9))
    assert result.missing_prices == []
    late = _prices({"NEW": [("2026-02-02", 50.0)]})  # weeks later: still missing
    assert measure(ledger, late, {}, D(2026, 2, 6)).missing_prices == ["NEW"]


def test_the_headline_says_which_side_is_ahead():
    from src.portfolio.render import performance_headline

    def data(difference):
        bench = {"name": "Fund", "twr": 0.1, "end_value": 900.0, "difference": difference}
        result = {
            "label": "Total",
            "twr": 0.2,
            "start": "2026-01-02",
            "years": 1.0,
            "end_value": 1000.0,
            "benchmarks": [bench],
        }
        return {"base_currency": "NOK", "results": [result]}

    assert performance_headline(data(100.0)).endswith("100 less than yours")
    assert performance_headline(data(-50.0)).endswith("50 more than yours")
