"""
Tests for Phase 8b: the fundamentals backtest. Offline: synthetic prices and
SEC filings, the fake_market fixture, and a stand-in for the facts store.
"""

import json
from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd
import pytest
from click.testing import CliRunner

from src.backtest import (
    fundamentals_to_dict,
    monthly_ic,
    past_universe,
    rank_ic,
    render_markdown,
    render_text,
    run_fundamentals_backtest,
)
from src.backtest.decision import (
    CONFIRMED,
    CONTRADICTED,
    NO_DATA,
    NOT_CONFIRMED,
    action,
    flag_rows,
    flat_share,
    half_means,
    outcome,
    summarize_fundamentals,
)
from src.backtest.engine import LOOKBACK_BARS, analyze_window, month_end_positions
from src.backtest.fundamentals import (
    add_factor_composite,
    company_observations,
    coverage_by_year,
    members_without_filings,
)
from src.backtest.point_in_time import (
    MEASURES,
    FiledHistory,
    check_market_cap,
    fundamental_signals,
)
from src.cli import cli
from src.data_fetcher import DataFetcher, adjusted_bars
from src.edgar import FactsStore, split_events
from src.scoring import StockScorer
from src.screening import (
    BUILTIN_INDEXES,
    INDEXES_WITH_HISTORY,
    IndexChange,
    IndexHistory,
    load_index_history,
)
from src.screening.universe import IndexSource, parse_index_changes
from tests.helpers import company, make_prices, steady_company, stock

TODAY = date(2026, 10, 22)
END = pd.Timestamp("2026-10-21")
SHARES = 2.5e9
BY_KEY = {measure.key: measure for measure in MEASURES}


def raw_bars(symbol: str, days: int = 700, seed: int = 0, end: pd.Timestamp = END) -> pd.DataFrame:
    """Bars as Yahoo serves them with auto_adjust=False: the quoted close, and Adj Close."""
    prices = make_prices(symbol, days=days, end=end, seed=seed)
    # Dividends paid along the way: the adjusted close is lower the further back
    prices["Adj Close"] = prices["Close"] * np.linspace(0.9, 1.0, days)
    return prices


def filings(last: int = 2025, **kwargs) -> dict:
    return steady_company(first=last - 6, last=last, **kwargs)


# ==================== The index as it was ====================

SMALL_INDEX = IndexSource(
    name="small",
    description="test index",
    url="https://example.test/index",
    column_candidates=("Symbol", "Ticker"),
    min_expected=25,
)


def _constituents(symbols: list[str]) -> str:
    rows = "".join(f"<tr><td>{s}</td><td>Co {s}</td></tr>" for s in symbols)
    return f"<table><tr><th>Symbol</th><th>Security</th></tr>{rows}</table>"


def _change_log(rows: list[tuple[str, str, str]]) -> str:
    body = "".join(
        f"<tr><td>{when}</td><td>{added}</td><td>Co</td><td>{removed}</td><td>Co</td>"
        "<td>Market cap change</td></tr>"
        for when, added, removed in rows
    )
    return (
        "<table><thead><tr><th rowspan='2'>Effective Date</th><th colspan='2'>Added</th>"
        "<th colspan='2'>Removed</th><th rowspan='2'>Reason</th></tr>"
        "<tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr></thead>"
        f"<tbody>{body}</tbody></table>"
    )


class TestIndexHistory:
    def test_change_log_is_parsed_newest_first(self):
        html = _constituents([f"T{i}" for i in range(30)]) + _change_log(
            [
                ("March 18, 2024[5]", "SMCI |", "WHR"),  # stray table markup in the cell
                ("June 24, 2024", "KKR", "RHI"),
                ("2023-12-18", "BRK.B", ""),  # an addition with nobody leaving
                ("pending", "ZZZ", "YYY"),  # no readable date
                ("2023-10-03", "", "DXC"),
            ]
        )

        changes = parse_index_changes(html, SMALL_INDEX)

        assert changes == [
            IndexChange(date(2024, 6, 24), ("KKR",), ("RHI",)),
            IndexChange(date(2024, 3, 18), ("SMCI",), ("WHR",)),
            IndexChange(date(2023, 12, 18), ("BRK-B",), ()),
            IndexChange(date(2023, 10, 3), (), ("DXC",)),
        ]

    def test_a_page_without_a_change_log_is_an_error(self):
        with pytest.raises(ValueError, match="change table"):
            parse_index_changes(_constituents(["A", "B"]), SMALL_INDEX)

    def _history(self) -> IndexHistory:
        return IndexHistory(
            "small",
            ["A", "B", "C"],
            [
                IndexChange(date(2025, 6, 2), ("C",), ("X",)),
                IndexChange(date(2024, 3, 1), ("B",), ("Y",)),
            ],
        )

    def test_members_follow_by_undoing_later_changes(self):
        history = self._history()

        assert history.members_at(date(2026, 1, 1)) == {"A", "B", "C"}
        assert history.members_at(date(2025, 6, 2)) == {"A", "B", "C"}  # from its effective date
        assert history.members_at(date(2025, 6, 1)) == {"A", "B", "X"}
        assert history.members_at(date(2024, 2, 29)) == {"A", "X", "Y"}
        assert history.first_change == date(2024, 3, 1)
        assert history.unmatched == 0
        assert history.changes_per_year() == {2024: 1, 2025: 1}

    def test_members_by_month_are_those_at_the_month_end(self):
        months = [pd.Period("2025-05", "M"), pd.Period("2025-06", "M")]

        members = self._history().members_by_month(months)

        assert members[months[0]] == {"A", "B", "X"}
        assert members[months[1]] == {"A", "B", "C"}

    def test_a_renamed_ticker_is_counted_and_stays_a_member(self):
        # Added as FB; today's list has it as META
        history = IndexHistory(
            "small", ["A", "META"], [IndexChange(date(2013, 12, 23), ("FB",), ("OLD",))]
        )

        assert history.unmatched == 1
        assert history.unmatched_steps() == ["2013-12-23 +FB"]
        assert history.unmatched_steps(since=date(2014, 1, 1)) == []
        assert history.members_at(date(2013, 1, 1)) == {"A", "META", "OLD"}

    def test_a_known_rename_is_read_with_todays_ticker(self):
        html = _change_log([("2013-12-23", "FB", "OLD"), ("2018-02-27", "PCLN", "")])

        changes = parse_index_changes(html, BUILTIN_INDEXES["sp500"])
        history = IndexHistory("sp500", ["A", "META", "BKNG"], changes)

        assert [change.added for change in changes] == [("BKNG",), ("META",)]
        assert history.unmatched == 0
        assert history.members_at(date(2013, 1, 1)) == {"A", "OLD"}

    def test_a_later_change_leaves_earlier_members_as_they_were(self):
        before = self._history()
        # One more change after the others: D replaces A, so today's list differs
        after = IndexHistory(
            "small",
            ["B", "C", "D"],
            [IndexChange(date(2026, 2, 2), ("D",), ("A",)), *before.changes],
        )

        for when in (date(2024, 1, 31), date(2025, 1, 31), date(2025, 12, 31)):
            assert after.members_at(when) == before.members_at(when)

    def test_history_is_cached_and_survives_a_failed_refresh(self, default_config, tmp_path):
        html = _constituents([f"T{i}" for i in range(30)]) + _change_log(
            [("2025-06-02", "T29", "GONE")]
        )
        fetched: list[str] = []

        def fetch(url: str) -> str:
            fetched.append(url)
            return html

        def offline(url: str) -> str:
            raise ConnectionError("offline")

        first = load_index_history(SMALL_INDEX, str(tmp_path), fetch_text=fetch)
        again = load_index_history(SMALL_INDEX, str(tmp_path), fetch_text=fetch)
        stale = load_index_history(SMALL_INDEX, str(tmp_path), use_cache=False, fetch_text=offline)

        assert len(fetched) == 1
        assert len(first.tickers) == 30
        assert first.members_at(date(2025, 1, 1)) == {*first.tickers, "GONE"} - {"T29"}
        for other in (again, stale):
            assert (other.tickers, other.changes) == (first.tickers, first.changes)

    def test_a_change_log_on_its_own_page_is_fetched_from_there(self, default_config, tmp_path):
        source = replace(SMALL_INDEX, changes_url="https://example.test/history")
        pages = {
            source.url: _constituents([f"T{i}" for i in range(30)]),
            source.changes_url: _change_log([("2025-06-02", "T29", "GONE")]),
        }

        history = load_index_history(source, str(tmp_path), fetch_text=pages.__getitem__)

        assert len(history.tickers) == 30
        assert history.changes == [IndexChange(date(2025, 6, 2), ("T29",), ("GONE",))]

    def test_the_sp500_has_a_change_log(self):
        assert INDEXES_WITH_HISTORY == ("sp500",)
        assert BUILTIN_INDEXES["sp500"].changes_url != BUILTIN_INDEXES["sp500"].url

    def test_no_page_and_no_cache_is_an_error(self, default_config, tmp_path):
        def offline(url: str) -> str:
            raise ConnectionError("offline")

        with pytest.raises(ValueError, match="change log"):
            load_index_history(SMALL_INDEX, str(tmp_path), fetch_text=offline)


# ==================== Prices as quoted ====================


class TestRawPrices:
    def test_raw_bars_keep_the_quoted_close_in_their_own_cache_file(self, fake_market, tmp_path):
        source = raw_bars("DIV", days=300)
        fake_market.price_overrides["DIV"] = source
        fetcher = DataFetcher(cache_dir=str(tmp_path))

        raw = fetcher.fetch_ticker("DIV", period="1y", auto_adjust=False)
        adjusted = fetcher.fetch_ticker("DIV", period="1y")
        cached = fetcher.fetch_ticker("DIV", period="1y", auto_adjust=False)

        assert "Adj Close" in raw and "Adj Close" not in adjusted
        np.testing.assert_allclose(raw["Close"], source["Close"])
        np.testing.assert_allclose(adjusted["Close"], source["Adj Close"])
        columns = ["Open", "High", "Low", "Close"]
        np.testing.assert_allclose(adjusted_bars(raw)[columns], adjusted[columns])
        np.testing.assert_allclose(cached["Adj Close"], source["Adj Close"])
        assert fake_market.calls[("history", "DIV")] == 2  # the third came from the cache
        files = sorted(p.name for p in (tmp_path / "DIV" / "cache").glob("prices_*"))
        assert files == ["prices_1y_1d.csv", "prices_1y_1d_raw.csv"]

    def test_bars_without_an_adjusted_close_are_left_alone(self):
        prices = make_prices("T", days=5)
        assert adjusted_bars(prices) is prices


# ==================== What was known on a date ====================


class TestFiledHistory:
    def test_a_report_counts_from_the_day_after_it_is_filed(self):
        history = FiledHistory(steady_company())  # the 2020 report: filed 2021-02-15

        on_the_day = history.statements(date(2021, 2, 15))
        next_day = history.statements(date(2021, 2, 16))

        assert on_the_day.fiscal_year_ends[0] == date(2019, 12, 31)
        assert next_day.fiscal_year_ends[0] == date(2020, 12, 31)

    def test_nothing_before_the_first_report_or_long_after_the_last(self):
        history = FiledHistory(steady_company(last=2018))

        assert history.statements(date(2016, 6, 30)) is None
        assert history.statements(date(2020, 6, 30)) is not None  # 547 days after the year-end
        assert history.statements(date(2020, 7, 5)) is None  # 552: the company stopped filing

    def test_statements_are_rebuilt_only_for_a_new_report_or_split(self):
        history = FiledHistory(steady_company(), [(date(2021, 5, 3), 2.0)])

        march = history.statements(date(2021, 3, 31))

        assert history.statements(date(2021, 4, 30)) is march
        assert history.statements(date(2021, 5, 31)) is not march

    def test_share_figures_are_on_the_share_basis_of_the_date(self):
        history = FiledHistory(steady_company(), [(date(2021, 3, 1), 2.0)])
        net_income = 100e9 * 1.08**4 * 0.2

        for when in (date(2021, 2, 26), date(2021, 3, 1), date(2021, 6, 30)):
            factor = 1.0 if when < date(2021, 3, 1) else 2.0
            income = history.statements(when).statements["income_stmt_annual"]
            assert income.loc["Diluted Average Shares"].iloc[0] == SHARES * factor
            assert income.loc["Diluted EPS"].iloc[0] == pytest.approx(net_income / SHARES / factor)
            assert history.shares(when) == SHARES * factor

    def test_market_cap_is_the_same_whatever_splits_came_later(self):
        facts = company(
            {}, dei={"EntityCommonStockSharesOutstanding": [stock("2019-10-18", 1e9, "2019-10-31")]}
        )
        newest_bar = date(2021, 6, 30)
        unsplit = FiledHistory(facts)
        split = FiledHistory(facts, [(date(2020, 8, 31), 4.0)])

        # Quoted at 100 on the day; Yahoo shows 25 once the 4-for-1 split has happened
        assert unsplit.market_cap(date(2019, 12, 31), 100.0, newest_bar) == 100e9
        assert split.market_cap(date(2019, 12, 31), 25.0, newest_bar) == 100e9
        # After the split the count on file is still the old one: 4 billion shares now
        assert split.shares(date(2020, 9, 30)) == 4e9
        assert split.market_cap(date(2020, 9, 30), 26.0, newest_bar) == 104e9

    def test_no_market_cap_without_a_price_or_a_recent_share_count(self):
        history = FiledHistory(steady_company(last=2018))

        assert history.market_cap(date(2019, 6, 28), None, date(2021, 1, 4)) is None
        assert history.market_cap(date(2019, 6, 28), 0.0, date(2021, 1, 4)) is None
        assert history.market_cap(date(2021, 1, 4), 100.0, date(2021, 1, 4)) is None  # stale count

    def test_an_old_share_count_gives_way_to_the_reports_diluted_average(self):
        # Several share classes: the cover-page count stopped in 2017, the reports went on
        facts = steady_company()
        del facts["facts"]["us-gaap"]["CommonStockSharesOutstanding"]
        facts["facts"]["dei"]["EntityCommonStockSharesOutstanding"] = {
            "shares": [stock("2017-01-31", 1e9, "2017-02-15")]
        }
        history = FiledHistory(facts, [(date(2021, 3, 1), 2.0)])

        assert history.shares(date(2017, 6, 30)) == 1e9  # the count, while it is recent
        assert history.shares(date(2020, 6, 30)) == SHARES  # the 2019 report's average
        assert history.shares(date(2021, 6, 30)) == SHARES * 2  # on the basis of the date

    def test_market_cap_check(self):
        assert check_market_cap(110.0, 100.0) == ("ok", pytest.approx(1.1))
        assert check_market_cap(50.0, 100.0)[0] == "mismatch"  # one share class of two
        assert check_market_cap(120.0, 100.0)[0] == "mismatch"
        assert check_market_cap(100.0, None) == ("unchecked", None)
        assert check_market_cap(None, 100.0) == ("no share count", None)


class TestSignals:
    WHEN = date(2021, 6, 30)

    def _row(self, facts=None, sector="Technology", cap: float | None = 250e9, **kwargs):
        history = FiledHistory(facts or steady_company(), sector=sector)
        filed = history.statements(self.WHEN)
        return fundamental_signals(
            filed, self.WHEN, sector, cap, history.shares(self.WHEN), StockScorer(), **kwargs
        )

    def test_measures_of_a_steady_company(self):
        row = self._row()
        revenue = 100e9 * 1.08**4
        net_income = revenue * 0.2

        assert row["fiscal_year_end"] == "2020-12-31"
        assert row["gross_margin"] == pytest.approx(45.0)
        assert row["operating_margin"] == pytest.approx(28.0)
        assert row["roe"] == pytest.approx(0.2 / 0.7 * 100)
        assert row["revenue_growth_1y"] == pytest.approx(8.0)
        assert row["revenue_growth_3y"] == pytest.approx(8.0)
        assert row["asset_growth"] == pytest.approx(8.0)
        assert row["net_issuance"] == pytest.approx(0.0)
        assert row["gross_profitability"] == pytest.approx(0.45 / 1.5)
        assert row["earnings_yield"] == pytest.approx(net_income / 250e9)
        assert row["book_to_market"] == pytest.approx(revenue * 0.7 / 250e9)
        assert row["fcf_yield"] == pytest.approx((net_income * 1.3 - revenue * 0.05) / 250e9 * 100)
        assert row["pe_ratio"] == pytest.approx(250e9 / net_income)
        assert row["s_pe_input"] == pytest.approx(row["pe_ratio"])
        assert 0 <= row["fundamental"] <= 100 and 0 <= row["valuation"] <= 100
        assert row["fundamental_coverage"] == 1.0
        assert not row["flag_any"] and not row["flag_high"]
        assert "composite" not in row  # no price analyses given

    def test_without_a_market_cap_everything_built_on_it_is_left_out(self):
        row = self._row(cap=None)

        for key in ("earnings_yield", "book_to_market", "fcf_yield", "pe_ratio", "valuation"):
            assert row.get(key) is None, key
        assert row.get("s_pe") is None and row.get("s_fcf_yield") is None
        assert row["gross_margin"] == pytest.approx(45.0)
        assert row["fundamental"] is not None

    def test_a_bank_is_measured_without_cash_flow_or_altman(self):
        row = self._row(sector="Financial Services")

        for key in ("fcf_yield", "altman_z", "accruals"):
            assert row[key] is None, key
        assert row["roe"] is not None and row["earnings_yield"] is not None

    def test_dilution_and_cash_burn_raise_their_flags(self):
        facts = steady_company()
        for tag in (
            "CommonStockSharesOutstanding",
            "WeightedAverageNumberOfDilutedSharesOutstanding",
        ):
            for entry in facts["facts"]["us-gaap"][tag]["shares"]:
                entry["val"] = SHARES * 1.2 ** (int(entry["end"][:4]) - 2016)
        for entry in facts["facts"]["us-gaap"]["NetCashProvidedByUsedInOperatingActivities"]["USD"]:
            entry["val"] = -abs(entry["val"])

        row = self._row(facts)

        assert row["flag_dilution"] and row["flag_negative_fcf"]
        assert row["flag_any"] and row["flag_high"]
        assert not row["flag_altman"]
        assert row["net_issuance"] == pytest.approx(20.0)

    def test_price_analyses_add_the_composite_of_all_four_dimensions(self):
        window = make_prices("T", days=LOOKBACK_BARS, seed=1)
        benchmark = make_prices("^SP500TR", days=LOOKBACK_BARS, seed=2)
        technical, risk = analyze_window(window, benchmark, "^SP500TR")

        row = self._row(technical=technical, risk=risk)

        assert 0 <= row["technical"] <= 100 and 0 <= row["risk"] <= 100
        assert 0 <= row["composite"] <= 100
        assert row["signal"] in {"Strong Buy", "Buy", "Hold", "Sell", "Strong Sell"}


# ==================== The universe and one company's rows ====================


class TestPastUniverse:
    def test_a_ticker_list_is_in_every_month(self):
        universe = past_universe("custom", 1, tickers=["b", "A", "B"], today=TODAY)

        assert [str(m) for m in (universe.months[0], universe.months[-1])] == ["2025-10", "2026-09"]
        assert all(members == {"A", "B"} for members in universe.members.values())
        assert universe.tickers == ["A", "B"] and not universe.as_it_was

    def test_an_index_history_gives_each_months_members(self):
        history = IndexHistory(
            "sp500",
            ["A", "B", "C"],
            [
                IndexChange(date(2026, 3, 16), ("C",), ("X",)),
                IndexChange(date(2025, 12, 22), ("B",), ("Y",)),
            ],
        )

        universe = past_universe("sp500", 1, index_history=history, today=TODAY)

        # Who was in before the first change on record is unknown
        assert str(universe.months[0]) == "2025-12" and len(universe.months) == 10
        assert "2 earlier months" in universe.notes[0]
        assert universe.members[pd.Period("2026-02", "M")] == {"A", "B", "X"}
        assert universe.members[pd.Period("2026-03", "M")] == {"A", "B", "C"}
        assert universe.tickers == ["A", "B", "C", "X"]  # the former member too
        assert universe.as_it_was and universe.changes_per_year == {2025: 1, 2026: 1}
        assert universe.unmatched_changes == []


BENCHMARK = make_prices("^SP500TR", days=700, end=END, seed=99)
SIGNAL_KEYS_EXCLUDED = ("ret_", "excess_", "alpha_")


def _observe(raw, facts, months, member_months=None, yahoo_cap=None, **kwargs):
    history = FiledHistory(facts, split_events(raw), "Technology")
    return company_observations(
        "T",
        raw,
        BENCHMARK,
        "^SP500TR",
        history,
        yahoo_cap,
        months,
        set(months) if member_months is None else member_months,
        (1, 3),
        StockScorer(),
        **kwargs,
    )


def _signals(row: dict) -> dict:
    return {k: v for k, v in row.items() if not k.startswith(SIGNAL_KEYS_EXCLUDED)}


class TestCompanyObservations:
    MONTHS = past_universe("x", 1, today=TODAY).months

    def test_a_row_per_member_month_from_filings_and_both_closes(self):
        raw = raw_bars("T", seed=3)
        june, july = pd.Period("2026-06", "M"), pd.Period("2026-07", "M")

        rows, check = _observe(raw, filings(), self.MONTHS, member_months={june, july})

        assert [row["month"] for row in rows] == ["2026-06", "2026-07"]
        row = rows[0]
        ends = month_end_positions(pd.DatetimeIndex(raw.index))
        quoted, adjusted = raw["Close"], raw["Adj Close"]
        assert row["market_cap"] == pytest.approx(quoted.iloc[ends[june]] * SHARES)
        assert row["ret_1m"] == pytest.approx(
            adjusted.iloc[ends[july]] / adjusted.iloc[ends[june]] - 1
        )
        assert row["fiscal_year_end"] == "2025-12-31" and row["sector"] == "Technology"
        assert row["momentum"] is not None and row["beta"] is not None
        assert row["alpha_1m"] is not None and row["excess_3m"] is not None
        assert "technical" not in row
        assert check == ("unchecked", None)

    def test_later_filings_and_prices_change_nothing_earlier(self):
        raw = raw_bars("T", seed=3)
        facts = filings()
        months = [pd.Period("2026-03", "M"), pd.Period("2026-09", "M")]
        before = _observe(raw, facts, months)[0][0]

        later = filings()
        revenue = later["facts"]["us-gaap"]["Revenues"]["USD"]
        revenue.append({**revenue[-1], "val": 1.0, "filed": "2026-05-04", "form": "10-K/A"})
        crashed = raw.copy()
        after_march = crashed.index > pd.Timestamp("2026-04-01", tz=crashed.index.tz)
        crashed.loc[after_march, ["Open", "High", "Low", "Close", "Adj Close"]] *= 0.5
        after_rows = _observe(crashed, later, months)[0]

        assert _signals(after_rows[0]) == _signals(before)
        assert after_rows[0]["ret_1m"] < before["ret_1m"]
        assert after_rows[1]["revenue_growth_1y"] != before["revenue_growth_1y"]  # known by then

    def test_a_later_split_changes_nothing_earlier(self):
        raw = raw_bars("T", seed=3)
        months = [pd.Period("2026-03", "M")]
        before = _observe(raw, filings(), months)[0][0]

        # A 4-for-1 split in June: Yahoo divides every earlier price by four
        split = raw.copy()
        split_day = pd.Timestamp("2026-06-15", tz=split.index.tz)
        split.loc[split.index < split_day, ["Open", "High", "Low", "Close", "Adj Close"]] /= 4.0
        split.loc[split_day, "Stock Splits"] = 4.0
        after = _observe(split, filings(), months)[0][0]

        assert after["market_cap"] == pytest.approx(before["market_cap"])
        for key in ("earnings_yield", "book_to_market", "net_issuance", "fundamental", "ret_1m"):
            assert after[key] == pytest.approx(before[key]), key

    def test_a_share_count_that_misses_yahoos_cap_drops_the_value_measures(self):
        raw = raw_bars("T", seed=3)
        computed = float(raw["Close"].iloc[-1]) * SHARES

        rows, check = _observe(raw, filings(), self.MONTHS, yahoo_cap=computed * 2)
        matching = _observe(raw, filings(), self.MONTHS, yahoo_cap=computed * 1.05)

        assert check == ("mismatch", pytest.approx(0.5))
        assert all(row["market_cap"] is None and row["earnings_yield"] is None for row in rows)
        assert all(row["gross_margin"] is not None for row in rows)
        assert matching[1][0] == "ok" and matching[0][0]["earnings_yield"] is not None

    def test_price_scores_need_no_filings(self):
        raw = raw_bars("T", seed=3)
        months = [pd.Period("2026-08", "M")]

        with_filings = _observe(raw, filings(), months, price_scores=True)[0][0]
        without = _observe(raw, company({}), months, price_scores=True)[0][0]

        assert with_filings["composite"] is not None and with_filings["signal"]
        assert without["technical"] == with_filings["technical"]
        assert without["risk"] == with_filings["risk"]
        assert "composite" not in without and "fundamental" not in without

    def test_no_row_without_filings_or_a_year_of_prices(self):
        raw = raw_bars("T", days=200, seed=3)

        assert _observe(raw, company({}), self.MONTHS)[0] == []
        rows = _observe(raw, filings(), self.MONTHS)[0]
        assert rows and all("momentum" not in row for row in rows)


class TestFactorComposite:
    def test_members_are_ranked_within_their_month(self):
        def row(month, ticker, rank):  # rank 0 is the best on every factor
            return {
                "month": month,
                "ticker": ticker,
                "pe_ratio": 10.0 * 2**rank,
                "price_to_book": 1.0 * 2**rank,
                "roe": 30.0 - 10.0 * rank,
                "debt_to_equity": 100.0 * rank,
                "momentum": 0.3 - 0.1 * rank,
                "low_vol": 5.0 - rank,
            }

        obs = pd.DataFrame(
            [
                row("2026-01", "A", 0),
                row("2026-01", "B", 1),
                row("2026-01", "C", 2),
                {"month": "2026-01", "ticker": "D"},  # nothing to rank it on
                row("2026-02", "A", 1),
                row("2026-02", "B", 0),
            ]
        )

        ranked = add_factor_composite(obs).set_index(["month", "ticker"])

        for column in ("factor_composite", "factor_value", "factor_quality"):
            assert ranked.loc["2026-01", column].tolist()[:3] == [100.0, 50.0, 0.0], column
            assert ranked.loc["2026-02", column].tolist() == [0.0, 100.0], column
        assert np.isnan(ranked.loc[("2026-01", "D"), "factor_composite"])

    def test_empty_observations_stay_empty(self):
        assert add_factor_composite(pd.DataFrame()).empty


def test_coverage_counts_members_with_prices_filings_and_missing():
    months = [pd.Period("2025-12", "M"), pd.Period("2026-01", "M")]
    members = {months[0]: frozenset("ABC"), months[1]: frozenset("ABD")}
    obs = pd.DataFrame(
        [
            {"month": "2025-12", "ticker": "A", "fiscal_year_end": "2024-12-31"},
            {"month": "2025-12", "ticker": "B", "fiscal_year_end": None},
            {"month": "2026-01", "ticker": "A", "fiscal_year_end": "2024-12-31"},
        ]
    )

    assert coverage_by_year(months, members, obs) == [
        {"year": 2025, "members": 3, "with_prices": 2, "with_filings": 1, "missing": 1},
        {"year": 2026, "members": 3, "with_prices": 1, "with_filings": 1, "missing": 2},
    ]
    assert coverage_by_year(months, members, pd.DataFrame())[0]["missing"] == 3


def test_members_with_prices_and_no_filings_are_named():
    def rows(ticker: str, filed: int, unfiled: int) -> list[dict]:
        return [
            {"ticker": ticker, "fiscal_year_end": "2024-12-31" if i < filed else None}
            for i in range(filed + unfiled)
        ]

    obs = pd.DataFrame(
        rows("OK", 24, 0) + rows("LATE", 10, 14) + rows("NEVER", 0, 30) + rows("FEW", 20, 3)
    )

    assert members_without_filings(obs) == {"NEVER": 30, "LATE": 14}
    assert members_without_filings(pd.DataFrame()) == {}


# ==================== Statistics and the rule ====================


def _sector(month: str, name: str, signal, returns) -> list[dict]:
    return [
        {"month": month, "sector": name, "ticker": f"{name}{k}", "x": s, "ret_1m": r}
        for k, (s, r) in enumerate(zip(signal, returns, strict=True))
    ]


class TestRankIC:
    def test_without_sectors_it_is_the_monthly_spearman(self):
        rng = np.random.default_rng(1)
        obs = pd.DataFrame(
            {
                "month": np.repeat(["2026-01", "2026-02", "2026-03"], 30),
                "x": rng.normal(size=90),
                "ret_1m": rng.normal(size=90),
            }
        )
        obs.loc[5, "x"] = np.nan

        np.testing.assert_allclose(
            rank_ic(obs, "x", "ret_1m"), monthly_ic(obs, "x", "ret_1m"), atol=1e-12
        )

    def test_a_measure_that_only_sorts_sectors_has_no_ic_within_them(self):
        k = np.arange(12)
        # Sector B has the higher measure and the higher return; inside the
        # sectors the measure is right in A and wrong in B
        obs = pd.DataFrame(
            _sector("2026-01", "A", k, 0.01 * k) + _sector("2026-01", "B", 100 + k, 1 - 0.01 * k)
        )

        assert rank_ic(obs, "x", "ret_1m", within_sector=True).iloc[0] == pytest.approx(0.0)
        assert rank_ic(obs, "x", "ret_1m").iloc[0] > 0.4

    def test_small_sectors_and_tickers_without_a_sector_are_left_out(self):
        k = np.arange(12)
        obs = pd.DataFrame(
            _sector("2026-01", "A", k, -0.01 * k)
            + _sector("2026-01", "C", np.arange(9), 0.01 * np.arange(9))  # under ten
            + _sector("2026-01", None, k, 0.01 * k)
            + _sector("2026-02", "C", np.arange(9), 0.01 * np.arange(9))
        )

        ic = rank_ic(obs, "x", "ret_1m", within_sector=True)

        assert ic["2026-01"] == pytest.approx(-1.0)
        assert np.isnan(ic["2026-02"])

    def test_a_constant_measure_has_no_ic(self):
        obs = pd.DataFrame(_sector("2026-01", "A", np.ones(12), 0.01 * np.arange(12)))

        assert np.isnan(rank_ic(obs, "x", "ret_1m", within_sector=True).iloc[0])


def _ci(low: float, high: float) -> dict:
    return {"mean": (low + high) / 2, "low": low, "high": high, "t": None, "n": 100}


def _panel(months: int = 24) -> pd.DataFrame:
    """Two sectors of twelve; `k` is each ticker's rank in its sector, and its return."""
    rows = []
    for m in range(months):
        for sector in ("S1", "S2"):
            for k in range(12):
                ret = 0.01 * k
                rows.append(
                    {
                        "month": str(pd.Period("2024-01", "M") + m),
                        "sector": sector,
                        "ticker": f"{sector}-{k}",
                        "k": float(k),
                        "flip": float(k if m % 2 == 0 else -k),  # right one month, wrong the next
                        "ret_1m": ret,
                        "excess_1m": ret,
                        "alpha_1m": ret,
                    }
                )
    return pd.DataFrame(rows)


class TestDecision:
    def test_outcome(self):
        assert outcome(_ci(0.01, 0.05), 0.02, 0.04) == CONFIRMED
        assert outcome(_ci(0.01, 0.05), 0.07, -0.01) == NOT_CONFIRMED  # one half carried it
        assert outcome(_ci(0.01, 0.05), None, 0.03) == NOT_CONFIRMED
        assert outcome(_ci(-0.01, 0.05), 0.02, 0.02) == NOT_CONFIRMED
        assert outcome(_ci(-0.05, -0.01), -0.03, -0.03) == CONTRADICTED
        assert outcome(_ci(-0.05, -0.01), 0.01, -0.07) == CONTRADICTED
        assert outcome(None, None, None) == NO_DATA

    def test_what_the_rule_says_happens(self):
        supported, unsupported = BY_KEY["gross_margin"], BY_KEY["revenue_growth_1y"]
        candidate, dimension, curve = (
            BY_KEY["net_issuance"],
            BY_KEY["fundamental"],
            BY_KEY["s_roe"],
        )

        assert action(supported, CONFIRMED) == "keeps its weight"
        assert action(supported, NOT_CONFIRMED) == "keeps its weight (not confirmed in our sample)"
        assert action(supported, CONTRADICTED) == "weight zero"
        assert action(unsupported, CONFIRMED) == "keeps its weight (in our sample only)"
        assert action(unsupported, NOT_CONFIRMED) == "weight zero (no published support)"
        assert action(unsupported, CONTRADICTED) == "weight zero"
        assert action(candidate, CONFIRMED) == "added in Phase 9"
        assert action(candidate, NOT_CONFIRMED) == "added in Phase 9 (not confirmed in our sample)"
        assert action(candidate, CONTRADICTED) == "not added"
        for measure in (dimension, curve):
            assert action(measure, CONTRADICTED) == ""
        assert action(supported, NO_DATA) == ""

    def test_half_means(self):
        monthly = pd.Series(
            [0.1, 0.3, np.nan, -0.2], index=["2024-02", "2024-01", "2024-03", "2024-04"]
        )

        assert half_means(monthly) == (pytest.approx(0.2), pytest.approx(-0.2))
        assert half_means(pd.Series([np.nan, 0.1], index=["a", "b"])) == (None, pytest.approx(0.1))

    def test_measures_are_judged_on_the_ic_within_sectors(self):
        panel = _panel()
        obs = panel.assign(
            accruals=-panel["k"],  # low is good: the IC is of minus the value
            gross_margin=-panel["k"],
            roe=panel["flip"],
            revenue_growth_1y=panel["flip"],
            earnings_growth_1y=panel["k"],
            net_issuance=-panel["k"],
            asset_growth=panel["flip"],
            fundamental=-panel["k"],
            valuation=-panel["k"],
        )

        summary = summarize_fundamentals(obs, (1,))
        rows = {row["key"]: row for row in summary["measures"]}

        expected = {
            "accruals": (CONFIRMED, "keeps its weight"),
            "gross_margin": (CONTRADICTED, "weight zero"),
            "roe": (NOT_CONFIRMED, "keeps its weight (not confirmed in our sample)"),
            "revenue_growth_1y": (NOT_CONFIRMED, "weight zero (no published support)"),
            "earnings_growth_1y": (CONFIRMED, "keeps its weight (in our sample only)"),
            "net_issuance": (CONFIRMED, "added in Phase 9"),
            "asset_growth": (NOT_CONFIRMED, "added in Phase 9 (not confirmed in our sample)"),
            "fundamental": (CONTRADICTED, ""),
            "valuation": (CONTRADICTED, ""),
        }
        assert {key: (row["outcome"], row["action"]) for key, row in rows.items()} == expected
        accruals = rows["accruals"]
        assert (
            accruals["ic"]["1m"]["mean"] == pytest.approx(1.0) and accruals["ic"]["1m"]["n"] == 24
        )
        assert accruals["first_half"] == pytest.approx(1.0)
        assert accruals["plain"]["mean"] == pytest.approx(1.0)
        assert accruals["beta_adjusted"]["mean"] == pytest.approx(1.0)
        assert accruals["tickers_per_month"] == 24
        assert rows["roe"]["ic"]["1m"]["mean"] == pytest.approx(0.0)
        assert summary["composite_drives_actions"] is False
        assert "bands" not in summary

    def test_the_composite_keeps_driving_actions_unless_both_dimensions_fail(self):
        panel = _panel()
        obs = panel.assign(fundamental=-panel["k"], valuation=panel["flip"])

        assert summarize_fundamentals(obs, (1,))["composite_drives_actions"] is True

    def test_share_of_a_sub_score_on_a_flat_part_of_its_curve(self):
        obs = pd.DataFrame(
            {
                "s_roe": [85.0, 85.0, 60.0, 70.0, None],
                "s_roe_input": [50.0, 60.0, 20.0, 30.0, 10.0],
                "s_piotroski": [55.6, 55.6, 66.7, 77.8, 88.9],  # a step per input: never flat
                "s_piotroski_input": [5.0, 5.0, 6.0, 7.0, 8.0],
            }
        )

        assert flat_share(obs, "s_roe") == 0.5
        assert flat_share(obs, "s_piotroski") == 0.0
        assert flat_share(obs, "s_altman") is None

    def test_curve_check_puts_a_sub_score_next_to_its_raw_measure(self):
        panel = _panel()
        obs = panel.assign(
            roe=panel["k"],
            s_roe=panel["k"].clip(upper=5.0),  # flat from the sixth stock of twelve up
            s_roe_input=panel["k"],
        )

        curve = summarize_fundamentals(obs, (1,))["curves"][0]

        assert (curve["key"], curve["raw_label"]) == ("s_roe", "Return on equity")
        assert curve["raw_ic"]["mean"] == pytest.approx(1.0)
        assert 0 < curve["score_ic"]["mean"] < 1.0
        assert curve["flat_share"] == pytest.approx(7 / 12)

    def test_a_flag_keeps_its_role_unless_flagged_stocks_did_better(self):
        rows = []
        for m in range(24):
            for k in range(20):
                rows.append(
                    {
                        "month": str(pd.Period("2024-01", "M") + m),
                        "flag_altman": k < 6,  # flagged stocks lost
                        "flag_dilution": k >= 14,  # flagged stocks won
                        "flag_interest": k < 2,  # too few flagged to compare
                        "flag_dividend": None if k % 2 else False,
                        "ret_3m": (-0.05 if k < 6 else 0.05 if k >= 14 else 0.0) + 0.001 * (m % 3),
                    }
                )
        flags = {row["key"]: row for row in flag_rows(pd.DataFrame(rows), (1, 3))}

        assert flags["flag_altman"]["horizon"] == 3  # the longest, without a 12-month one
        assert flags["flag_altman"]["share_flagged"] == pytest.approx(0.3)
        assert flags["flag_altman"]["difference"]["mean"] < 0
        assert flags["flag_altman"]["outcome"] == "keeps its role"
        assert flags["flag_dilution"]["difference"]["low"] > 0
        assert flags["flag_dilution"]["outcome"].startswith("contradicted")
        assert flags["flag_interest"]["difference"] is None
        assert flags["flag_interest"]["outcome"] == "keeps its role"
        assert flags["flag_dividend"]["share_flagged"] == 0.0


# ==================== End to end ====================

SECTORS = ("Technology", "Industrials")


@pytest.fixture
def sec(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """Stands in for the SEC: ticker -> company facts, as `FactsStore` returns them."""
    filed: dict[str, dict] = {}
    monkeypatch.setattr(
        FactsStore, "cik", lambda self, ticker, use_cache=True: 1 if ticker in filed else None
    )
    monkeypatch.setattr(
        FactsStore, "company_facts", lambda self, ticker, use_cache=True: filed.get(ticker)
    )
    return filed


def _list(fake_market, sec, symbol: str, i: int, end: pd.Timestamp = END, sector: str = "") -> None:
    """A listed US company: prices, filings up to last year, and Yahoo's info."""
    raw = raw_bars(symbol, seed=i, end=end)
    fake_market.price_overrides[symbol] = raw
    sec[symbol] = filings(last=end.year - 1, growth=0.02 + 0.01 * i, net_margin=0.05 + 0.01 * i)
    fake_market.info_overrides[symbol] = {
        "sector": sector or SECTORS[i % 2],
        "marketCap": float(raw["Close"].iloc[-1]) * SHARES,
    }


@pytest.fixture
def us_market(fake_market, sec):
    fake_market.price_overrides["^SP500TR"] = BENCHMARK
    for i in range(24):
        _list(fake_market, sec, f"T{i}", i)
    return fake_market


class TestRun:
    def test_end_to_end(self, us_market, sec, tmp_path):
        _list(us_market, sec, "TWO", 30)  # two share classes: the filed count is half of Yahoo's
        us_market.info_overrides["TWO"]["marketCap"] *= 2
        us_market.price_overrides["NOSEC"] = raw_bars("NOSEC", seed=31)
        us_market.failing.add("BAD")
        tickers = [f"T{i}" for i in range(24)] + ["TWO", "NOSEC", "BAD"]

        result = run_fundamentals_backtest(
            past_universe("custom", 1, tickers=tickers, today=TODAY),
            DataFetcher(cache_dir=str(tmp_path)),
        )
        obs = result.observations

        assert result.tickers == 25 and len(obs) == 25 * 12
        assert set(result.errors) == {"NOSEC", "BAD"}
        assert "no SEC filings" in result.errors["NOSEC"]
        assert result.benchmark == "^SP500TR" and not result.as_it_was and not result.notes
        assert result.cap_checks["T0"][0] == "ok" and result.cap_checks["TWO"][0] == "mismatch"
        two = obs[obs["ticker"] == "TWO"]
        assert two["market_cap"].isna().all() and two["gross_margin"].notna().all()
        assert obs["month"].is_monotonic_increasing
        for column in ("factor_composite", "factor_value", "momentum", "beta", "sector"):
            assert obs.loc[obs["ticker"] != "TWO", column].notna().all(), column
        assert obs["ret_12m"].isna().all() and obs["ret_1m"].notna().sum() == 25 * 11
        assert "technical" not in obs
        assert result.coverage == [
            {"year": 2025, "members": 27, "with_prices": 25, "with_filings": 25, "missing": 2},
            {"year": 2026, "members": 27, "with_prices": 25, "with_filings": 25, "missing": 2},
        ]

        data = fundamentals_to_dict(result)
        rows = {row["key"]: row for row in data["summary"]["measures"]}
        assert rows["gross_margin"]["ic"]["1m"]["n"] == 11  # the last month has no 1m return
        assert rows["gross_margin"]["ic"]["12m"] is None
        assert {
            "earnings_yield",
            "net_issuance",
            "s_roe",
            "fundamental",
            "factor_composite",
        } <= set(rows)
        assert rows["momentum"]["outcome"] in {CONFIRMED, CONTRADICTED, NOT_CONFIRMED}
        assert data["market_cap_check"]["ok"] == 24
        assert data["market_cap_check"]["mismatch"] == {"TWO": pytest.approx(0.5)}
        json.dumps(data)  # everything in it can be saved

        text = render_text(data)
        for title in (
            "FUNDAMENTALS BACKTEST  custom  2025-10 to 2026-09",
            "DECISION TABLE",
            "OTHER VIEWS OF THE 1M IC",
            "LONGER HORIZONS",
            "CURVE CHECK",
            "COVERAGE",
            "CAVEATS",
            "Survivorship bias",
            "TWO (0.50x)",
            "Not tested (2)",
        ):
            assert title in text, title
        # One year of months has no 12-month return to judge the flags on
        assert "SIGNAL BANDS" not in text and "RED FLAGS" not in text
        assert "## Decision Table" in render_markdown(data)

    def test_members_as_they_were(self, us_market, sec, tmp_path):
        history = IndexHistory(
            "sp500",
            ["T0", "T1", "T2"],
            [
                IndexChange(date(2026, 3, 16), ("T2",), ("T3",)),
                IndexChange(date(2020, 1, 2), ("T1",), ("GONE",)),
            ],
        )

        result = run_fundamentals_backtest(
            past_universe("sp500", 1, index_history=history, today=TODAY),
            DataFetcher(cache_dir=str(tmp_path)),
            horizons=(1,),
        )
        months = result.observations.groupby("ticker")["month"].agg(["min", "max", "size"])

        assert months.loc["T0"].tolist() == ["2025-10", "2026-09", 12]
        assert months.loc["T3"].tolist() == ["2025-10", "2026-02", 5]  # until it left
        assert months.loc["T2"].tolist() == ["2026-03", "2026-09", 7]  # from when it joined
        data = fundamentals_to_dict(result)
        assert data["meta"]["as_it_was"] and data["index_changes"]["per_year"]["2026"] == 1
        assert data["summary"]["measures"][0]["outcome"] == NO_DATA  # three tickers: no IC
        text = render_text(data)
        assert "members as they were each month" in text and "Former members" in text
        assert "RED FLAGS (1-month return" in text

    def test_price_scores_add_the_technical_risk_and_composite_rows(self, us_market, sec, tmp_path):
        universe = past_universe("custom", 1, tickers=["T0", "T1"], today=TODAY)
        universe.months = universe.months[-2:]  # the price analyses take 50 ms a month

        result = run_fundamentals_backtest(
            universe, DataFetcher(cache_dir=str(tmp_path)), horizons=(1,), price_scores=True
        )
        data = fundamentals_to_dict(result)

        assert result.observations[["technical", "risk", "composite", "signal"]].notna().all().all()
        assert {"technical", "risk", "composite"} <= {r["key"] for r in data["summary"]["measures"]}
        assert "SIGNAL BANDS" in render_text(data)

    def test_falls_back_to_the_price_index_as_benchmark(self, us_market, sec, tmp_path):
        us_market.failing.add("^SP500TR")
        us_market.price_overrides["^GSPC"] = BENCHMARK

        result = run_fundamentals_backtest(
            past_universe("custom", 1, tickers=["T0"], today=TODAY),
            DataFetcher(cache_dir=str(tmp_path)),
        )

        assert result.benchmark == "^GSPC" and "^SP500TR unavailable" in result.notes[0]
        assert set(result.observations["benchmark"]) == {"^GSPC"}

    def test_no_benchmark_at_all_is_an_error(self, us_market, sec, tmp_path):
        us_market.failing.update({"^SP500TR", "^GSPC"})

        with pytest.raises(ValueError, match="No benchmark"):
            run_fundamentals_backtest(
                past_universe("custom", 1, tickers=["T0"], today=TODAY),
                DataFetcher(cache_dir=str(tmp_path)),
            )


@pytest.fixture
def todays_market(fake_market, sec):
    """Twelve companies in one sector, with prices up to today (the CLI reads the clock)."""
    end = pd.Timestamp.now().normalize()
    fake_market.price_overrides["^SP500TR"] = make_prices("^SP500TR", days=700, end=end, seed=99)
    for i in range(12):
        _list(fake_market, sec, f"T{i}", i, end=end, sector="Technology")
    return fake_market


def test_cli_fundamentals(todays_market, tmp_path):
    tickers = [f"T{i}" for i in range(12)]
    out = CliRunner().invoke(
        cli,
        [
            "--output-dir",
            str(tmp_path),
            "backtest",
            *tickers,
            "--fundamentals",
            "--years",
            "1",
            "--json",
        ],
    )

    assert out.exit_code == 0, out.output
    data = json.loads(out.stdout)  # saved paths go to stderr
    assert data["meta"]["kind"] == "fundamentals" and data["meta"]["tickers"] == 12
    assert data["meta"]["horizons"] == [1, 3, 6, 12]
    assert data["summary"]["measures"][0]["ic"]["1m"]["n"] == 11
    saved = sorted(p.name for p in (tmp_path / "_backtests").iterdir())
    assert len(saved) == 3 and all(name.startswith("fundamentals_tickers_1y_") for name in saved)


def test_cli_fundamentals_uses_the_index_as_it_was(todays_market, tmp_path, monkeypatch):
    this_year = date.today().year
    history = IndexHistory(
        "sp500",
        [f"T{i}" for i in range(11)],
        [IndexChange(date(this_year - 3, 1, 4), ("T10",), ("T11",))],
    )
    monkeypatch.setattr("src.screening.load_index_history", lambda *args, **kwargs: history)

    out = CliRunner().invoke(
        cli,
        [
            "--output-dir",
            str(tmp_path),
            "backtest",
            "sp500",
            "--fundamentals",
            "--years",
            "1",
            "--no-save",
        ],
    )

    assert out.exit_code == 0, out.output
    assert "FUNDAMENTALS BACKTEST  sp500" in out.output
    assert "11 tickers (members as they were each month)" in out.output
    assert not (tmp_path / "_backtests").exists()


def test_cli_price_scores_need_fundamentals(tmp_path):
    out = CliRunner().invoke(cli, ["backtest", "AAPL", "--price-scores"])

    assert out.exit_code != 0 and "--fundamentals" in out.output
