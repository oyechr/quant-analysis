"""
Tests for the two-stage DCF, the reverse DCF, WACC, and the Monte Carlo DCF.
"""

import pandas as pd
import pytest

from src.analysis.valuation import (
    DDM_MAX_GROWTH,
    GROWTH_BOUNDS,
    ValuationAnalyzer,
    dcf_enterprise_value,
    implied_growth,
)
from src.vetting import fair_value_range, render_text


def _statements(fcf=(100.0, 100.0, 100.0), debt=200.0, cash=50.0, interest=10.0, tax=0.25):
    years = [pd.Timestamp(f"{2025 - i}-12-31") for i in range(len(fcf))]
    cash_flow = pd.DataFrame({d: {"Free Cash Flow": v} for d, v in zip(years, fcf, strict=True)})
    balance = pd.DataFrame(
        {
            years[0]: {
                "Total Debt": debt,
                "Cash Cash Equivalents And Short Term Investments": cash,
            }
        }
    )
    income = pd.DataFrame({years[0]: {"Interest Expense": interest, "Tax Rate For Calcs": tax}})
    return {
        "cash_flow_annual": cash_flow,
        "balance_sheet_annual": balance,
        "income_stmt_annual": income,
    }


def _analyzer(beta=1.0, market_cap=1800.0, price=18.0, **statements):
    info = {"beta": beta, "market_cap": market_cap, "shares_outstanding": 100.0}
    prices = pd.DataFrame({"Close": [price]})
    return ValuationAnalyzer("T", info, price_data=prices, fundamentals=_statements(**statements))


class TestDcfCore:
    def test_zero_growth_is_a_perpetuity(self):
        # FCF 100 forever at 10% is worth 1000
        assert dcf_enterprise_value(100.0, 0.0, 10.0, 0.0)[0] == pytest.approx(1000.0)

    def test_growth_fades_to_terminal(self):
        # Starting at the terminal rate is a plain growing perpetuity: 100 x 1.02 / (0.1 - 0.02)
        value = dcf_enterprise_value(100.0, 2.0, 10.0, 2.0)[0]
        assert value == pytest.approx(100 * 1.02 / 0.08)

    def test_vectorized_rows_match_scalar_calls(self):
        rows = dcf_enterprise_value(100.0, [0.0, 5.0], [10.0, 9.0], [2.0, 2.5])
        assert rows[1] == pytest.approx(dcf_enterprise_value(100.0, 5.0, 9.0, 2.5)[0])

    def test_implied_growth_round_trip(self):
        equity = dcf_enterprise_value(100.0, 12.0, 9.0, 2.5)[0] - 300.0
        growth = implied_growth(equity, 100.0, 9.0, 2.5, net_debt=300.0)
        assert growth == pytest.approx(12.0, abs=1e-6)

    def test_implied_growth_out_of_bounds(self):
        assert implied_growth(1e12, 100.0, 9.0, 2.5) is None


class TestDiscountRate:
    def test_blume_adjusted_beta_and_default_premium(self):
        cost, details = _analyzer(beta=1.6)._cost_of_equity()
        assert details["beta_adjusted"] == pytest.approx(0.67 * 1.6 + 0.33)
        assert cost == pytest.approx(4.0 + details["beta_adjusted"] * 5.0)

    def test_negative_beta_falls_back_to_market(self):
        _, details = _analyzer(beta=-0.73)._cost_of_equity()
        assert details["beta_adjusted"] == 1.0

    def test_wacc_weights_after_tax_debt(self):
        # E 1800, D 200: 0.9 x 9% + 0.1 x max(10/200 = 5%, rf 4%) x (1 - 0.25)
        wacc, details = _analyzer()._estimate_wacc_details()
        assert details["debt_weight"] == pytest.approx(0.1)
        assert wacc == pytest.approx(0.9 * 9.0 + 0.1 * 5.0 * 0.75)


class TestDcfValuation:
    def test_net_debt_comes_from_the_balance_sheet(self):
        dcf = _analyzer().calculate_dcf_valuation()
        assert dcf["assumptions"]["net_debt"] == 150.0
        assert dcf["equity_value"] == pytest.approx(dcf["enterprise_value"] - 150.0)

    def test_collapsing_fcf_is_clamped(self):
        dcf = _analyzer(fcf=(20.0, 50.0, 100.0)).calculate_dcf_valuation()
        assert dcf["assumptions"]["growth_rate_historical"] < -50
        assert dcf["growth_rate_used"] == GROWTH_BOUNDS[0]

    def test_price_implies_growth(self):
        dcf = _analyzer().calculate_dcf_valuation()
        # Repricing the DCF at the implied growth gives back the market cap
        equity = (
            dcf_enterprise_value(100.0, dcf["implied_growth_pct"], dcf["wacc_used"], 2.5)[0] - 150.0
        )
        assert equity == pytest.approx(1800.0, rel=1e-6)

    def test_negative_fcf_is_not_valued(self):
        dcf = _analyzer(fcf=(-10.0, 50.0)).calculate_dcf_valuation()
        assert dcf["intrinsic_value_per_share"] is None
        assert "Negative" in dcf["error"]

    def test_monte_carlo_centres_on_the_dcf(self):
        analyzer = _analyzer()
        dcf = analyzer.calculate_dcf_valuation()["intrinsic_value_per_share"]
        mc = analyzer.calculate_monte_carlo_valuation(n_simulations=4000)
        assert mc["confidence_intervals"]["ci_10"] < dcf < mc["confidence_intervals"]["ci_90"]
        assert 0.0 <= mc["probability_undervalued"] <= 1.0

    def test_ddm_uses_cost_of_equity(self):
        analyzer = _analyzer()
        analyzer.dividends_data = pd.Series(
            [1.0] * 8, index=pd.date_range(end=pd.Timestamp.now(), periods=8, freq="91D")
        )
        ddm = analyzer.calculate_ddm_valuation(growth_rate=3.0)
        assert ddm["required_return_used"] == pytest.approx(9.0)


def _quarterly_dividends(per_year: dict) -> pd.Series:
    """
    Quarterly payments; per_year maps a year to (payments made, amount each).
    A payment dated after today is left out, so the current year can be given
    in full whatever day the test runs.
    """
    today = pd.Timestamp.now().normalize()
    dates, amounts = [], []
    for year, (count, amount) in per_year.items():
        for quarter in range(count):
            when = pd.Timestamp(year=year, month=2 + 3 * quarter, day=15)
            if when <= today:
                dates.append(when)
                amounts.append(amount)
    return pd.Series(amounts, index=pd.DatetimeIndex(dates))


class TestDividends:
    def test_growth_ignores_the_unfinished_year(self):
        this_year = pd.Timestamp.now().year
        analyzer = _analyzer()
        # 1.00 a quarter, then 1.10: 10% growth. The current year has paid once so far.
        analyzer.dividends_data = _quarterly_dividends(
            {this_year - 2: (4, 1.0), this_year - 1: (4, 1.1), this_year: (1, 1.1)}
        )
        assert analyzer._estimate_dividend_growth_rate() == pytest.approx(10.0)

    def test_ddm_caps_perpetual_growth(self):
        this_year = pd.Timestamp.now().year
        analyzer = _analyzer()
        # The current year keeps paying: without it, nothing falls in the last
        # 12 months once 15 November has passed, and there is no DDM at all
        analyzer.dividends_data = _quarterly_dividends(
            {this_year - 2: (4, 1.0), this_year - 1: (4, 1.5), this_year: (4, 1.5)}
        )
        ddm = analyzer.calculate_ddm_valuation()
        assert ddm["assumptions"]["growth_rate_historical"] == pytest.approx(50.0)
        assert ddm["growth_rate_used"] == DDM_MAX_GROWTH
        assert ddm["intrinsic_value_per_share"] is not None

    def test_yield_is_ttm_dividends_over_price(self):
        analyzer = _analyzer(price=50.0)
        analyzer.info["dividend_yield"] = 0.31  # Yahoo's percent: 0.31%, not 31%
        # 0.50 a quarter for the last year: 2.00 / 50 = 4%
        analyzer.dividends_data = pd.Series(
            0.5, index=pd.date_range(end=pd.Timestamp.now(), periods=4, freq="90D")
        )
        assert analyzer.analyze_dividends()["dividend_yield"] == pytest.approx(4.0)

    def test_a_suspended_dividend_has_no_yield_ddm_or_credit(self):
        # Paid quarterly for 12 years, then stopped about 5 years ago
        this_year = pd.Timestamp.now().year
        analyzer = _analyzer(price=50.0)
        analyzer.info["payoutRatio"] = 0.0
        analyzer.dividends_data = _quarterly_dividends(
            dict.fromkeys(range(this_year - 17, this_year - 5), (4, 0.5))
        )
        dividends = analyzer.analyze_dividends()
        assert dividends.get("dividend_yield") is None
        assert dividends["annual_dividend"] == 0.0
        assert dividends["suspended"] is True and dividends["consecutive_years"] == 0
        assert dividends["sustainability_score"] == 0
        assert analyzer.calculate_ddm_valuation()["intrinsic_value_per_share"] is None

    def test_an_annual_payer_a_little_late_still_counts(self):
        last = pd.Timestamp.now() - pd.DateOffset(months=13)
        index = pd.DatetimeIndex([last - pd.DateOffset(years=k) for k in (2, 1, 0)])
        analyzer = _analyzer(price=50.0)
        analyzer.dividends_data = pd.Series([2.0, 2.0, 2.5], index=index)
        dividends = analyzer.analyze_dividends()
        assert dividends["annual_dividend"] == pytest.approx(2.5)
        assert dividends["dividend_yield"] == pytest.approx(5.0)
        assert not dividends.get("suspended")

    def test_a_quarterly_payer_silent_for_a_year_is_suspended(self):
        last = pd.Timestamp.now() - pd.DateOffset(months=14)
        index = pd.date_range(end=last, periods=12, freq="91D")
        analyzer = _analyzer(price=50.0)
        analyzer.dividends_data = pd.Series(0.5, index=index)
        assert analyzer.analyze_dividends()["annual_dividend"] == 0.0

    def test_recent_cut_outweighs_long_run_growth(self):
        this_year = pd.Timestamp.now().year
        analyzer = _analyzer()
        # 1 -> 2 -> 3 a quarter, then cut to 1.8: +21%/yr over 3 years, -40% last year
        analyzer.dividends_data = _quarterly_dividends(
            {this_year - 4: (4, 1.0), this_year - 3: (4, 2.0), this_year - 2: (4, 3.0)}
            | {this_year - 1: (4, 1.8), this_year: (4, 1.8)}
        )
        dividends = analyzer.analyze_dividends()
        assert dividends["dividend_growth_rate"] > 20
        assert dividends["dividend_growth_1y"] == pytest.approx(-40.0)
        assert analyzer._calculate_dividend_sustainability_score(dividends) == (
            analyzer._calculate_dividend_sustainability_score(
                {**dividends, "dividend_growth_rate": None, "dividend_growth_1y": -40.0}
            )
        )

    def test_flat_dividends_have_zero_growth(self):
        this_year = pd.Timestamp.now().year
        analyzer = _analyzer()
        analyzer.dividends_data = _quarterly_dividends(
            {this_year - 2: (4, 1.0), this_year - 1: (4, 1.0)}
        )
        assert analyzer._estimate_dividend_growth_rate() == pytest.approx(0.0)

    def test_yahoo_yield_is_already_percent(self):
        analyzer = _analyzer()
        analyzer.info["dividend_yield"] = 0.31
        assert analyzer.analyze_dividends()["dividend_yield"] == pytest.approx(0.31)


def test_vet_shows_the_reverse_dcf():
    analyzer = _analyzer()
    report = {
        "ticker": "T",
        "info": {"current_price": 18.0, "currency": "USD"},
        "valuation_analysis": {"dcf_valuation": analyzer.calculate_dcf_valuation()},
    }
    data = {"ticker": "T", "header": {}, "fair_value": fair_value_range(report)}

    text = render_text(data)

    assert "the price implies" in text
    assert "fading to 2.5% over 10y" in text


def test_current_price_reads_the_normalized_info():
    # data_fetcher's info has current_price (not Yahoo's currentPrice); the
    # last close is only the fallback
    prices = pd.DataFrame({"Close": [18.0]})
    assert ValuationAnalyzer("T", {"current_price": 19.5}, price_data=prices).current_price == 19.5
    assert ValuationAnalyzer("T", {"currentPrice": 19.0}, price_data=prices).current_price == 19.0
    assert ValuationAnalyzer("T", {}, price_data=prices).current_price == 18.0


def test_growth_periods_are_the_span_not_the_values_found():
    import math

    # FCF [100, NaN, 81]: two years from 81 to 100 is 11.1%/yr, not 23.5% over one
    analyzer = _analyzer(fcf=(100.0, math.nan, 81.0))
    assert analyzer._estimate_fcf_growth_rate() == pytest.approx(11.1, abs=0.05)

    # Dividends 1.00 then a skipped year then 1.21: 10%/yr over two years, not 21%
    this_year = pd.Timestamp.now().year
    analyzer.dividends_data = _quarterly_dividends(
        {this_year - 3: (4, 1.0), this_year - 1: (4, 1.21)}
    )
    assert analyzer._estimate_dividend_growth_rate() == pytest.approx(10.0)


def test_a_missing_surprise_is_left_out_of_the_beat_rate():
    # It used to count as a 0% surprise: neither a beat nor a miss, but in
    # the denominator, so two beats of three known read as a 50% beat rate.
    # A missing quarter's EPS also left TTM EPS one quarter short
    history = pd.DataFrame(
        {
            "quarter": ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"],
            "epsActual": [1.0, None, 1.2, 1.3],
            "epsEstimate": [0.9, 1.0, 1.1, 1.4],
            "surprisePercent": [0.11, None, 0.09, -0.07],
        }
    )
    analyzer = ValuationAnalyzer("T", {}, earnings_data={"earnings_history": history})
    earnings = analyzer.analyze_earnings()
    stats = earnings["surprise_stats"]
    assert stats["beat_rate"] == pytest.approx(200 / 3)
    assert stats["positive_surprises"] == 2 and stats["negative_surprises"] == 1
    missing = earnings["recent_surprises"][1]
    assert missing["eps_actual"] is None and missing["surprise_pct"] is None
    assert earnings["current_eps"] is None

    # The table shows N/A, not $0.0000 and +0.0%
    history["epsActual"] = [1.0, 1.1, 1.2, 1.3]
    history["epsEstimate"] = [0.9, None, 1.1, 1.4]
    analyzer = ValuationAnalyzer("T", {}, earnings_data={"earnings_history": history})
    assert analyzer.analyze_earnings()["current_eps"] == pytest.approx(4.6)
    assert "| 2025-06-30 | $1.1000 | N/A | N/A |" in analyzer.format_markdown()
