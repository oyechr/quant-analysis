"""SEC company facts: the cache, and annual statements as known on a past date."""

import gzip
import json
import os
import time
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import requests
from click.testing import CliRunner

from src.analysis.fundamental import FundamentalAnalyzer
from src.cli import cli
from src.edgar import (
    FactsStore,
    SecClient,
    shares_as_of,
    slim_facts,
    split_events,
    split_factor,
    statements_as_of,
)
from src.edgar.facts import COMPANY_TICKERS_URL, FACTS_CACHE_VERSION
from tests.helpers import company, flow, steady_company, stock


def value(filed_statements, statement: str, row: str, column: int = 0) -> float:
    return float(filed_statements.statements[statement].loc[row].iloc[column])


# ==================== Point-in-time rule ====================


class TestAsOf:
    def test_a_report_filed_after_the_date_is_invisible(self):
        facts = steady_company()

        before = statements_as_of(facts, date(2021, 2, 14))
        on_the_day = statements_as_of(facts, date(2021, 2, 15))

        assert before.fiscal_year_ends[0] == date(2019, 12, 31)
        assert on_the_day.fiscal_year_ends[0] == date(2020, 12, 31)
        assert on_the_day.latest_filed == date(2021, 2, 15)

    def test_no_annual_report_yet_is_empty(self):
        filed = statements_as_of(steady_company(), date(2016, 6, 30))

        assert filed.empty and filed.latest_filed is None
        assert all(frame.empty for frame in filed.statements.values())

    def test_a_restatement_counts_from_the_day_it_was_filed(self):
        facts = company(
            {
                "Revenues": [
                    flow("2019-12-31", 100.0, "2020-02-15"),
                    flow("2020-12-31", 120.0, "2021-02-15"),
                    flow("2019-12-31", 90.0, "2021-02-15"),  # restated in the next report
                ]
            }
        )

        before = statements_as_of(facts, date(2020, 12, 31))
        after = statements_as_of(facts, date(2021, 3, 1))

        assert value(before, "income_stmt_annual", "Total Revenue") == 100.0
        assert value(after, "income_stmt_annual", "Total Revenue", 1) == 90.0
        assert after.filed[date(2019, 12, 31)] == date(2021, 2, 15)

    def test_an_amended_report_replaces_the_original(self):
        facts = company(
            {
                "Revenues": [
                    flow("2019-12-31", 100.0, "2020-02-15"),
                    flow("2019-12-31", 97.0, "2020-05-01", form="10-K/A"),
                ]
            }
        )

        assert (
            value(statements_as_of(facts, date(2020, 4, 30)), "income_stmt_annual", "Total Revenue")
            == 100.0
        )
        assert (
            value(statements_as_of(facts, date(2020, 5, 1)), "income_stmt_annual", "Total Revenue")
            == 97.0
        )

    def test_two_filings_on_one_day_take_the_later_accession(self):
        facts = company(
            {
                "Revenues": [
                    flow("2019-12-31", 97.0, "2020-02-15", accn="0001-20-000002"),
                    flow("2019-12-31", 100.0, "2020-02-15", accn="0001-20-000001"),
                ]
            }
        )

        filed = statements_as_of(facts, date(2020, 12, 31))

        assert value(filed, "income_stmt_annual", "Total Revenue") == 97.0

    def test_quarterly_figures_and_quarterly_reports_are_not_annual(self):
        facts = company(
            {
                "Revenues": [
                    flow("2019-12-31", 100.0, "2020-02-15"),
                    flow("2019-12-31", 27.0, "2020-02-15", days=91),  # Q4, in the same 10-K
                    flow("2020-03-31", 110.0, "2020-05-01", days=365, form="10-Q"),
                ],
                "Assets": [
                    stock("2019-12-31", 500.0, "2020-02-15"),
                    stock("2019-12-31", 480.0, "2020-05-01", form="10-Q"),
                ],
            }
        )

        filed = statements_as_of(facts, date(2020, 12, 31))

        assert filed.fiscal_year_ends == [date(2019, 12, 31)]
        assert value(filed, "income_stmt_annual", "Total Revenue") == 100.0
        assert value(filed, "balance_sheet_annual", "Total Assets") == 500.0


# ==================== Fiscal years and layout ====================


class TestLayout:
    def test_newest_five_years_newest_first_in_the_fetchers_layout(self):
        filed = statements_as_of(steady_company(first=2012, last=2020), date(2021, 6, 30))

        income = filed.statements["income_stmt_annual"]
        assert filed.fiscal_year_ends == [date(year, 12, 31) for year in range(2020, 2015, -1)]
        assert list(income.columns) == [pd.Timestamp(end) for end in filed.fiscal_year_ends]
        assert set(filed.statements) >= {
            "income_stmt_annual",
            "balance_sheet_annual",
            "cash_flow_annual",
            "income_stmt_quarterly",
        }
        assert filed.statements["income_stmt_quarterly"].empty
        assert not any(
            str(row).startswith("_") for frame in filed.statements.values() for row in frame.index
        )

    @pytest.mark.parametrize("days", [363, 364, 370, 371])
    def test_52_and_53_week_years_ending_in_september(self, days):
        facts = company(
            {
                "Revenues": [
                    flow("2019-09-28", 260.0, "2019-10-31", days=days),
                    flow("2020-09-26", 275.0, "2020-10-30", days=days),
                ],
                "Assets": [stock("2020-09-26", 320.0, "2020-10-30")],
            }
        )

        filed = statements_as_of(facts, date(2020, 12, 31))

        assert filed.fiscal_year_ends == [date(2020, 9, 26), date(2019, 9, 28)]
        assert value(filed, "balance_sheet_annual", "Total Assets") == 320.0
        assert pd.isna(filed.statements["balance_sheet_annual"].loc["Total Assets"].iloc[1])

    def test_a_year_recast_after_a_change_of_year_end_is_one_year(self):
        """Twelve months to December, then (recast) twelve months to the next September."""
        facts = company(
            {
                "Revenues": [
                    flow("2018-12-31", 90.0, "2019-02-15", days=365),
                    flow("2019-12-31", 100.0, "2020-02-15", days=365),
                    flow("2020-09-30", 104.0, "2020-11-15", days=365),
                ]
            }
        )

        filed = statements_as_of(facts, date(2021, 1, 1))

        assert filed.fiscal_year_ends == [date(2020, 9, 30), date(2018, 12, 31)]

    def test_the_real_analyzer_runs_on_the_result(self):
        filed = statements_as_of(steady_company(), date(2021, 6, 30))
        info = {"sector": "Technology", "market_cap": 2.5e9 * 120, "currency": "USD"}

        results = FundamentalAnalyzer(info, filed.statements).calculate_all()

        assert results["growth_rates"]["revenue"]["1y"] == pytest.approx(8.0)
        assert results["growth_rates"]["revenue"]["3y_cagr"] == pytest.approx(8.0)
        assert results["quality_scores"]["piotroski_f"] is not None
        assert results["quality_scores"]["altman_z"] is not None
        assert results["margins"]


# ==================== Rows: concepts and derived figures ====================


class TestRows:
    def test_each_year_uses_the_concept_the_company_used_then(self):
        facts = company(
            {
                "SalesRevenueNet": [
                    flow("2016-12-31", 80.0, "2017-02-15"),
                    flow("2017-12-31", 90.0, "2018-02-15"),
                ],
                "RevenueFromContractWithCustomerExcludingAssessedTax": [
                    flow("2018-12-31", 100.0, "2019-02-15"),
                    flow("2019-12-31", 110.0, "2020-02-15"),
                ],
            }
        )

        revenue = (
            statements_as_of(facts, date(2020, 6, 30))
            .statements["income_stmt_annual"]
            .loc["Total Revenue"]
        )

        assert list(revenue) == [110.0, 100.0, 90.0, 80.0]

    def test_a_restatement_under_a_newer_concept_replaces_the_original(self):
        facts = company(
            {
                "Revenues": [flow("2017-12-31", 90.0, "2018-02-15")],
                "RevenueFromContractWithCustomerExcludingAssessedTax": [
                    flow("2018-12-31", 100.0, "2019-02-15"),
                    flow("2017-12-31", 88.0, "2019-02-15"),  # recast under the new standard
                ],
            }
        )

        before = statements_as_of(facts, date(2019, 2, 14))
        after = statements_as_of(facts, date(2019, 2, 15))

        assert value(before, "income_stmt_annual", "Total Revenue") == 90.0
        assert value(after, "income_stmt_annual", "Total Revenue", 1) == 88.0

    def test_concepts_in_one_filing_are_taken_in_the_rows_order(self):
        """`Revenues` is the total; the contract-revenue concept can be a part of it."""
        facts = company(
            {
                "RevenueFromContractWithCustomerExcludingAssessedTax": [
                    flow("2019-12-31", 70.0, "2020-02-15")
                ],
                "Revenues": [flow("2019-12-31", 100.0, "2020-02-15")],
            }
        )

        filed = statements_as_of(facts, date(2020, 6, 30))

        assert value(filed, "income_stmt_annual", "Total Revenue") == 100.0

    def test_derived_rows(self):
        filed = statements_as_of(steady_company(first=2020, last=2020), date(2021, 6, 30))
        rev = 100e9

        income, balance, cash = (
            filed.statements[key]
            for key in ("income_stmt_annual", "balance_sheet_annual", "cash_flow_annual")
        )
        assert income.loc["Gross Profit"].iloc[0] == pytest.approx(rev * 0.45)  # revenue - cost
        assert income.loc["EBIT"].iloc[0] == pytest.approx(rev * 0.28)  # pretax + interest
        assert income.loc["EBITDA"].iloc[0] == pytest.approx(rev * 0.32)
        # No total-liabilities concept: the balance sheet total less equity
        assert balance.loc["Total Liabilities Net Minority Interest"].iloc[0] == pytest.approx(
            rev * 0.8
        )
        assert balance.loc["Common Stock Equity"].iloc[0] == pytest.approx(rev * 0.7)
        assert balance.loc["Long Term Debt"].iloc[0] == pytest.approx(rev * 0.3)
        assert balance.loc["Total Debt"].iloc[0] == pytest.approx(rev * 0.3)
        # Payments are negative, as Yahoo shows them
        assert cash.loc["Capital Expenditure"].iloc[0] == pytest.approx(-rev * 0.05)
        assert cash.loc["Cash Dividends Paid"].iloc[0] == pytest.approx(-rev * 0.2 * 0.3)
        assert cash.loc["Free Cash Flow"].iloc[0] == pytest.approx(rev * 0.2 * 1.3 - rev * 0.05)

    def test_reported_figures_win_over_derived_ones(self):
        facts = company(
            {
                "Revenues": [flow("2019-12-31", 100.0, "2020-02-15")],
                "CostOfRevenue": [flow("2019-12-31", 60.0, "2020-02-15")],
                "GrossProfit": [flow("2019-12-31", 41.0, "2020-02-15")],
                "Liabilities": [stock("2019-12-31", 77.0, "2020-02-15")],
                "LiabilitiesAndStockholdersEquity": [stock("2019-12-31", 200.0, "2020-02-15")],
                "StockholdersEquity": [stock("2019-12-31", 100.0, "2020-02-15")],
            }
        )

        filed = statements_as_of(facts, date(2020, 6, 30))

        assert value(filed, "income_stmt_annual", "Gross Profit") == 41.0
        assert (
            value(filed, "balance_sheet_annual", "Total Liabilities Net Minority Interest") == 77.0
        )

    def test_total_debt_from_its_parts(self):
        """us-gaap's LongTermDebt includes the part due within a year."""
        facts = company(
            {
                "Revenues": [flow("2019-12-31", 100.0, "2020-02-15")],
                "LongTermDebt": [stock("2019-12-31", 50.0, "2020-02-15")],
                "LongTermDebtCurrent": [stock("2019-12-31", 8.0, "2020-02-15")],
                "CommercialPaper": [stock("2019-12-31", 5.0, "2020-02-15")],
            }
        )

        filed = statements_as_of(facts, date(2020, 6, 30))

        assert value(filed, "balance_sheet_annual", "Long Term Debt") == 42.0
        assert value(filed, "balance_sheet_annual", "Total Debt") == 55.0

    def test_shares_outstanding_from_issued_less_treasury(self):
        """Coca-Cola reports shares issued and treasury shares, not shares outstanding."""
        facts = company(
            {
                "Revenues": [flow("2014-12-31", 45998.0, "2015-02-25")],
                "CommonStockSharesIssued": [stock("2014-12-31", 7040e6, "2015-02-25")],
                "TreasuryStockShares": [stock("2014-12-31", 2674e6, "2015-02-25")],
            }
        )

        filed = statements_as_of(facts, date(2015, 3, 1))

        assert value(filed, "balance_sheet_annual", "Ordinary Shares Number") == 4366e6

    def test_depreciation_from_its_parts_when_not_reported_together(self):
        """Alphabet reports depreciation alone; others add amortization of intangibles."""
        facts = company(
            {
                "Revenues": [flow("2019-12-31", 100.0, "2020-02-15")],
                "OperatingIncomeLoss": [flow("2019-12-31", 30.0, "2020-02-15")],
                "Depreciation": [flow("2019-12-31", 8.0, "2020-02-15")],
                "AmortizationOfIntangibleAssets": [flow("2019-12-31", 2.0, "2020-02-15")],
            }
        )

        filed = statements_as_of(facts, date(2020, 6, 30))

        assert value(filed, "income_stmt_annual", "Reconciled Depreciation") == 10.0
        assert value(filed, "income_stmt_annual", "EBITDA") == 40.0

    def test_average_shares_from_net_income_and_eps_when_reported_per_class(self):
        facts = company(
            {
                "Revenues": [flow("2021-12-31", 257637e6, "2022-02-02")],
                "NetIncomeLoss": [flow("2021-12-31", 76033e6, "2022-02-02")],
                "EarningsPerShareDiluted": [flow("2021-12-31", 112.20, "2022-02-02")],
            }
        )
        split = [(date(2022, 7, 18), 20.0)]

        as_filed = statements_as_of(facts, date(2022, 6, 30), split)
        after_split = statements_as_of(facts, date(2022, 12, 31), split)

        assert value(as_filed, "income_stmt_annual", "Diluted Average Shares") == pytest.approx(
            677.7e6, rel=1e-3
        )
        assert value(after_split, "income_stmt_annual", "Diluted Average Shares") == pytest.approx(
            13553e6, rel=1e-3
        )

    def test_a_zero_payment_is_not_minus_zero(self):
        facts = company(
            {
                "Revenues": [flow("2019-12-31", 100.0, "2020-02-15")],
                "PaymentsOfDividends": [flow("2019-12-31", 0, "2020-02-15")],
            }
        )

        dividends = (
            statements_as_of(facts, date(2020, 6, 30))
            .statements["cash_flow_annual"]
            .loc["Cash Dividends Paid"]
        )

        assert str(dividends.iloc[0]) == "0.0"

    def test_a_row_never_reported_is_left_out(self):
        facts = company({"Revenues": [flow("2019-12-31", 100.0, "2020-02-15")]})

        income = statements_as_of(facts, date(2020, 6, 30)).statements["income_stmt_annual"]

        assert list(income.index) == ["Total Revenue"]


# ==================== Splits and share counts ====================

SPLIT = [(date(2020, 8, 31), 4.0)]


class TestSplits:
    def test_split_events_from_yahoos_shapes(self):
        cached = pd.DataFrame(
            {
                "Date": ["2014-06-09 09:30:00-04:00", "2020-08-31 09:30:00-04:00"],
                "Stock Splits": [7.0, 4.0],
            }
        )
        series = pd.Series(
            [4.0, 0.0],
            index=pd.to_datetime(["2020-08-31", "2021-01-01"]).tz_localize("America/New_York"),
        )

        assert split_events(cached) == [(date(2014, 6, 9), 7.0), (date(2020, 8, 31), 4.0)]
        assert split_events(series) == [(date(2020, 8, 31), 4.0)]
        assert split_events(None) == [] and split_events(pd.DataFrame()) == []

    def test_split_factor_counts_splits_after_the_figure_up_to_the_date(self):
        splits = [(date(2014, 6, 9), 7.0), (date(2020, 8, 31), 4.0)]

        assert split_factor(splits, date(2013, 1, 1), date(2021, 1, 1)) == 28.0
        assert split_factor(splits, date(2014, 6, 9), date(2020, 8, 31)) == 4.0
        assert split_factor(splits, date(2020, 8, 31), date(2021, 1, 1)) == 1.0
        assert split_factor(splits, date(2013, 1, 1), date(2014, 6, 8)) == 1.0

    def test_figures_filed_before_a_split_are_put_on_the_new_share_basis(self):
        facts = company(
            {
                "Revenues": [
                    flow("2019-09-28", 260.0, "2019-10-31"),
                    flow("2020-09-26", 275.0, "2020-10-30"),
                ],
                "WeightedAverageNumberOfDilutedSharesOutstanding": [
                    flow("2019-09-28", 4.6e9, "2019-10-31"),  # before the 4:1 split
                    flow("2020-09-26", 17.5e9, "2020-10-30"),  # after it, already restated
                ],
                "EarningsPerShareDiluted": [
                    flow("2019-09-28", 11.89, "2019-10-31"),
                    flow("2020-09-26", 3.28, "2020-10-30"),
                ],
            }
        )

        adjusted = statements_as_of(facts, date(2020, 12, 31), SPLIT).statements[
            "income_stmt_annual"
        ]
        as_filed = statements_as_of(facts, date(2020, 12, 31)).statements["income_stmt_annual"]
        before_split = statements_as_of(facts, date(2020, 6, 30), SPLIT).statements[
            "income_stmt_annual"
        ]

        assert list(adjusted.loc["Diluted Average Shares"]) == [17.5e9, 18.4e9]
        assert adjusted.loc["Diluted EPS"].iloc[1] == pytest.approx(11.89 / 4)
        assert as_filed.loc["Diluted Average Shares"].iloc[1] == 4.6e9
        assert before_split.loc["Diluted Average Shares"].iloc[0] == 4.6e9  # no split yet
        assert adjusted.loc["Total Revenue"].iloc[1] == 260.0  # money is never adjusted

    def test_share_count_prefers_the_freshest_cover_page(self):
        facts = company(
            {"CommonStockSharesOutstanding": [stock("2019-12-31", 900.0e6, "2020-02-15")]},
            dei={
                "EntityCommonStockSharesOutstanding": [
                    stock("2020-01-31", 1000.0e6, "2020-02-15"),
                    stock("2020-04-17", 990.0e6, "2020-05-01", form="10-Q"),
                    stock("2020-07-17", 980.0e6, "2020-07-31", form="10-Q"),
                ]
            },
        )

        count = shares_as_of(facts, date(2020, 6, 30))

        assert count is not None
        assert (count.shares, count.counted_on, count.filed) == (
            990.0e6,
            date(2020, 4, 17),
            date(2020, 5, 1),
        )
        assert count.source == "EntityCommonStockSharesOutstanding"

    def test_share_count_falls_back_to_the_statements(self):
        balance = company(
            {"CommonStockSharesOutstanding": [stock("2019-12-31", 900.0e6, "2020-02-15")]}
        )
        average = company(
            {
                "WeightedAverageNumberOfSharesOutstandingBasic": [
                    flow("2019-12-31", 880.0e6, "2020-02-15")
                ],
                "WeightedAverageNumberOfDilutedSharesOutstanding": [
                    flow("2019-12-31", 890.0e6, "2020-02-15")
                ],
            }
        )

        assert shares_as_of(balance, date(2020, 6, 30)).source == "CommonStockSharesOutstanding"  # type: ignore[union-attr]
        assert shares_as_of(average, date(2020, 6, 30)).shares == 890.0e6  # type: ignore[union-attr]
        assert shares_as_of(balance, date(2020, 1, 1)) is None
        assert shares_as_of(company({}), date(2020, 6, 30)) is None

    def test_a_source_the_company_stopped_reporting_gives_way_to_a_newer_one(self):
        # Several share classes from 2011: the cover-page count is no longer in the facts
        facts = company(
            {
                "WeightedAverageNumberOfDilutedSharesOutstanding": [
                    flow("2010-12-31", 320.0e6, "2011-02-15"),
                    flow("2019-12-31", 690.0e6, "2020-02-15"),
                ]
            },
            dei={
                "EntityCommonStockSharesOutstanding": [stock("2010-01-31", 240.0e6, "2010-02-12")]
            },
        )

        early = shares_as_of(facts, date(2010, 6, 30))
        late = shares_as_of(facts, date(2020, 6, 30))

        assert (early.shares, early.source) == (240.0e6, "EntityCommonStockSharesOutstanding")  # type: ignore[union-attr]
        assert (late.shares, late.filed) == (690.0e6, date(2020, 2, 15))  # type: ignore[union-attr]

    def _quarterly_counts(self, cover: list[float]) -> dict:
        """Four quarterly filings: the cover-page count as given, the diluted average 190 million."""
        filed = ["2020-02-07", "2020-05-05", "2020-07-31", "2020-10-30"]
        ends = ["2019-12-31", "2020-03-31", "2020-06-30", "2020-09-30"]
        return company(
            {
                "WeightedAverageNumberOfDilutedSharesOutstanding": [
                    flow(end, 190.0e6, day, days=90, form="10-Q")
                    for end, day in zip(ends, filed, strict=True)
                ]
            },
            dei={
                "EntityCommonStockSharesOutstanding": [
                    stock(end, count, day, form="10-Q")
                    for end, count, day in zip(ends, cover, filed, strict=True)
                ]
            },
        )

    def test_a_cover_page_count_a_million_times_off_is_passed_over(self):
        # As filed by Arthur J. Gallagher in 2020: two quarterly cover pages in the wrong unit
        facts = self._quarterly_counts([188e6, 189.6e12, 191.5e12, 192.3e6])

        counts = [
            shares_as_of(facts, date(2020, month, 28)).shares  # type: ignore[union-attr]
            for month in (2, 6, 8, 11)
        ]

        assert counts == [188e6, 190e6, 190e6, 192.3e6]

    def test_a_subsidiarys_own_thousand_shares_is_passed_over(self):
        facts = self._quarterly_counts([188e6, 1000.0, 1000.0, 1000.0])
        for entry in facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"][
            "shares"
        ]:
            entry["val"] = 190e6

        count = shares_as_of(facts, date(2020, 12, 31))

        assert count.shares == 190e6  # type: ignore[union-attr]
        assert count.source == "WeightedAverageNumberOfDilutedSharesOutstanding"  # type: ignore[union-attr]

    def test_a_count_that_doubles_in_a_merger_is_believed(self):
        facts = self._quarterly_counts([188.0e6, 189.0e6, 380.0e6, 381.0e6])

        assert shares_as_of(facts, date(2020, 8, 31)).shares == 380.0e6  # type: ignore[union-attr]

    def _with_earnings(self, facts: dict, net_income: float, eps: float) -> dict:
        """Add an annual report whose net income and diluted EPS imply the share count."""
        gaap = facts["facts"]["us-gaap"]
        gaap["NetIncomeLoss"] = {"USD": [flow("2019-12-31", net_income, "2020-02-07", days=365)]}
        gaap["EarningsPerShareDiluted"] = {
            "USD/shares": [flow("2019-12-31", eps, "2020-02-07", days=365)]
        }
        return facts

    def test_statements_in_thousands_do_not_outvote_a_right_cover_page(self):
        # As ConocoPhillips files: every share figure in the statements in thousands
        facts = self._with_earnings(
            self._quarterly_counts([188e6, 189e6, 190e6, 191e6]), 380e6, 2.0
        )
        for entry in facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"][
            "shares"
        ]:
            entry["val"] = 190e3

        count = shares_as_of(facts, date(2020, 12, 31))

        assert (count.shares, count.source) == (191e6, "EntityCommonStockSharesOutstanding")  # type: ignore[union-attr]

    def test_with_every_share_figure_wrong_the_count_is_net_income_over_eps(self):
        # A shell's 1,000 on the cover, the averages in thousands: nothing usable
        facts = self._with_earnings(self._quarterly_counts([1000.0] * 4), 380e6, 2.0)
        for entry in facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"][
            "shares"
        ]:
            entry["val"] = 190e3

        count = shares_as_of(facts, date(2020, 12, 31), [(date(2020, 6, 1), 2.0)])

        assert count.shares == 380e6  # type: ignore[union-attr]  # 190 million, split 2-for-1 since
        assert count.source == "NetIncomeLoss / EarningsPerShareDiluted"  # type: ignore[union-attr]

    def test_a_shell_companys_handful_of_shares_is_no_count(self):
        # A new holding company before its spin-off: 100 shares, and no annual report yet
        facts = self._quarterly_counts([100.0, 100.0, 100.0, 250e6])
        del facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]

        assert shares_as_of(facts, date(2020, 8, 31)) is None
        assert shares_as_of(facts, date(2020, 11, 30)).shares == 250e6  # type: ignore[union-attr]

    def test_several_share_classes_get_the_count_their_earnings_imply(self):
        # No share figure in the facts at all: each class reports its own
        facts = self._with_earnings(company({}), 12e9, 6.0)

        assert shares_as_of(facts, date(2020, 6, 30)).shares == 2e9  # type: ignore[union-attr]
        assert shares_as_of(facts, date(2020, 1, 31)) is None  # nothing filed yet

    def test_a_cover_count_dated_before_a_split_but_counted_after_it(self):
        # Dated at the quarter's end, 30 November; counted in January, after the split
        split = [(date(2019, 12, 24), 2.0)]
        facts = self._with_earnings(company({}), 380e6, 4.0)  # 95 million shares before the split
        facts["facts"]["dei"]["EntityCommonStockSharesOutstanding"] = {
            "shares": [stock("2019-11-30", 190e6, "2020-01-09", form="10-Q")]
        }
        # The annual report came after the split, so its EPS is per new share
        facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["USD/shares"][0]["val"] = 2.0

        assert shares_as_of(facts, date(2020, 3, 31), split).shares == 190e6  # type: ignore[union-attr]

    def test_revenue_before_interest_and_dividends_is_an_asset_managers_revenue(self):
        facts = company(
            {"RevenuesExcludingInterestAndDividends": [flow("2014-12-31", 11.0, "2015-02-27")]}
        )

        filed = statements_as_of(facts, date(2015, 6, 30))

        assert value(filed, "income_stmt_annual", "Total Revenue") == 11.0

    def test_share_count_is_on_the_share_basis_of_the_date(self):
        """A cover-page count is in the shares of its own date; a statement figure, of its filing."""
        cover = company(
            {},
            dei={
                "EntityCommonStockSharesOutstanding": [
                    stock("2020-07-17", 4.3e9, "2020-07-31", form="10-Q")
                ]
            },
        )
        # Counted before the split, but in a report filed after it: already restated
        statement = company(
            {"CommonStockSharesOutstanding": [stock("2020-06-27", 17.1e9, "2020-10-30")]}
        )

        assert shares_as_of(cover, date(2020, 8, 30), SPLIT).shares == 4.3e9  # type: ignore[union-attr]
        assert shares_as_of(cover, date(2020, 9, 30), SPLIT).shares == 17.2e9  # type: ignore[union-attr]
        assert shares_as_of(statement, date(2020, 12, 31), SPLIT).shares == 17.1e9  # type: ignore[union-attr]


# ==================== Cache and SEC client ====================


class FakeResponse:
    def __init__(self, data: Any) -> None:
        self.data = data

    def json(self) -> Any:
        return self.data


class FakeSec:
    """Stands in for SecClient: the ticker list and one facts file per CIK."""

    is_default_user_agent = False

    def __init__(self, tickers: dict[str, int], raw_facts: dict[int, dict]) -> None:
        self.tickers = tickers
        self.raw_facts = raw_facts
        self.requests: list[str] = []
        self.offline = False

    def get(self, url: str, **_: Any) -> FakeResponse:
        self.requests.append(url)
        if self.offline:
            raise requests.ConnectionError("offline")
        if url == COMPANY_TICKERS_URL:
            rows = {
                str(i): {"cik_str": cik, "ticker": ticker, "title": f"{ticker} Inc"}
                for i, (ticker, cik) in enumerate(self.tickers.items())
            }
            return FakeResponse(rows)
        for cik, raw in self.raw_facts.items():
            if url.endswith(f"CIK{cik:010d}.json"):
                return FakeResponse(raw)
        raise requests.HTTPError(f"404 {url}")


def raw_facts() -> dict:
    """A company facts file as the SEC serves it."""
    revenue = [
        {**flow("2019-12-31", 100.0, "2020-02-15"), "fy": 2019, "fp": "FY", "frame": "CY2019"},
        {**flow("2020-03-31", 30.0, "2020-05-01", days=90, form="10-Q"), "fy": 2020, "fp": "Q1"},
    ]
    cover = [
        {**stock("2020-01-31", 1000.0, "2020-02-15"), "fy": 2019, "fp": "FY"},
        {**stock("2020-04-17", 990.0, "2020-05-01", form="10-Q"), "fy": 2020, "fp": "Q1"},
    ]
    return {
        "cik": 320193,
        "entityName": "Test Corp",
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "label": "Revenues",
                    "description": "x" * 500,
                    "units": {"USD": revenue},
                },
                "OnlyQuarterly": {"label": "Q", "units": {"USD": [revenue[1]]}},
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "label": "Shares",
                    "units": {"shares": cover},
                }
            },
        },
    }


class TestFactsStore:
    def test_slim_keeps_annual_reports_and_every_share_count(self):
        slim = slim_facts(raw_facts())

        revenue = slim["facts"]["us-gaap"]["Revenues"]["USD"]
        cover = slim["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["shares"]
        assert [entry["form"] for entry in revenue] == ["10-K"]
        assert [entry["form"] for entry in cover] == ["10-K", "10-Q"]
        assert "OnlyQuarterly" not in slim["facts"]["us-gaap"]
        assert set(revenue[0]) == {"start", "end", "val", "form", "filed"}
        assert slim["entity"] == "Test Corp" and slim["cache_version"] == FACTS_CACHE_VERSION

    def test_facts_are_fetched_once_and_cached_gzipped(self, default_config, tmp_path):
        sec = FakeSec({"TEST": 320193}, {320193: raw_facts()})
        store = FactsStore(tmp_path, client=sec)  # type: ignore[arg-type]

        first = store.company_facts("test")
        again = FactsStore(tmp_path, client=sec).company_facts("TEST")  # type: ignore[arg-type]

        assert first is not None and again is not None
        assert again["facts"] == first["facts"]
        assert len(sec.requests) == 2  # the ticker list, then the facts
        with gzip.open(store.facts_path(320193), "rt", encoding="utf-8") as f:
            assert json.load(f)["entity"] == "Test Corp"
        filed = statements_as_of(first, date(2020, 12, 31))
        assert value(filed, "income_stmt_annual", "Total Revenue") == 100.0

    def test_filings_under_an_earlier_sec_number_are_the_companys_own(
        self, default_config, tmp_path, monkeypatch
    ):
        # Reorganised under a new holding company in 2021: a new number from then on
        def served(cik: int, entries: list[dict]) -> dict:
            units = {"USD": entries}
            return {
                "cik": cik,
                "entityName": f"Co {cik}",
                "facts": {"us-gaap": {"Revenues": {"units": units}}},
            }

        old = served(
            1, [flow("2019-12-31", 100.0, "2020-02-15"), flow("2020-12-31", 110.0, "2021-02-15")]
        )
        new = served(
            2,
            [
                flow("2020-12-31", 108.0, "2022-02-15"),  # last year, restated by the successor
                flow("2021-12-31", 120.0, "2022-02-15"),
            ],
        )
        monkeypatch.setattr("src.edgar.facts.PREDECESSOR_CIKS", {2: (1,)})
        sec = FakeSec({"NEW": 2}, {1: old, 2: new})
        store = FactsStore(tmp_path, client=sec)  # type: ignore[arg-type]

        facts = store.company_facts("NEW")

        assert facts is not None and facts["cik"] == 2 and facts["predecessor_ciks"] == [1]
        before = statements_as_of(facts, date(2021, 6, 30))
        after = statements_as_of(facts, date(2022, 6, 30))
        assert before.fiscal_year_ends == [date(2020, 12, 31), date(2019, 12, 31)]
        assert value(before, "income_stmt_annual", "Total Revenue") == 110.0
        assert after.fiscal_year_ends[0] == date(2021, 12, 31) and len(after.fiscal_year_ends) == 3
        assert value(after, "income_stmt_annual", "Total Revenue", 1) == 108.0
        assert store.facts_path(1).is_file() and store.facts_path(2).is_file()
        # Each number's cache file holds its own filings only
        with gzip.open(store.facts_path(2), "rt", encoding="utf-8") as f:
            assert len(json.load(f)["facts"]["us-gaap"]["Revenues"]["USD"]) == 2

    def test_a_predecessor_the_sec_no_longer_serves_is_left_out(
        self, default_config, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("src.edgar.facts.PREDECESSOR_CIKS", {320193: (1,)})
        sec = FakeSec({"TEST": 320193}, {320193: raw_facts()})

        facts = FactsStore(tmp_path, client=sec).company_facts("TEST")  # type: ignore[arg-type]

        assert facts is not None and "predecessor_ciks" not in facts
        assert (
            value(
                statements_as_of(facts, date(2020, 12, 31)), "income_stmt_annual", "Total Revenue"
            )
            == 100.0
        )

    def test_unknown_ticker_asks_for_no_facts(self, default_config, tmp_path):
        sec = FakeSec({"TEST": 320193}, {})
        store = FactsStore(tmp_path, client=sec)  # type: ignore[arg-type]

        assert store.company_facts("EQNR.OL") is None
        assert sec.requests == [COMPANY_TICKERS_URL]

    def test_company_without_facts_is_none(self, default_config, tmp_path):
        sec = FakeSec({"TEST": 320193}, {})

        assert FactsStore(tmp_path, client=sec).company_facts("TEST") is None  # type: ignore[arg-type]

    def test_expired_cache_is_refetched_and_kept_when_the_sec_is_down(
        self, default_config, tmp_path
    ):
        sec = FakeSec({"TEST": 320193}, {320193: raw_facts()})
        store = FactsStore(tmp_path, client=sec)  # type: ignore[arg-type]
        store.company_facts("TEST")
        long_ago = time.time() - 30 * 86400
        for path in (store.facts_path(320193), store.root / "company_tickers.json"):
            os.utime(path, (long_ago, long_ago))

        FactsStore(tmp_path, client=sec).company_facts("TEST")  # type: ignore[arg-type]
        refetched = len(sec.requests)
        for path in (store.facts_path(320193), store.root / "company_tickers.json"):
            os.utime(path, (long_ago, long_ago))
        sec.offline = True
        offline = FactsStore(tmp_path, client=sec).company_facts("TEST")  # type: ignore[arg-type]

        assert refetched == 4
        assert offline is not None and offline["entity"] == "Test Corp"

    def test_no_cache_and_no_sec_is_a_clear_error(self, default_config, tmp_path):
        sec = FakeSec({}, {})
        sec.offline = True

        with pytest.raises(ValueError, match="Could not load the SEC ticker list"):
            FactsStore(tmp_path, client=sec).company_facts("TEST")  # type: ignore[arg-type]

    def test_cache_from_an_older_version_is_refetched(self, default_config, tmp_path):
        sec = FakeSec({"TEST": 320193}, {320193: raw_facts()})
        store = FactsStore(tmp_path, client=sec)  # type: ignore[arg-type]
        store.company_facts("TEST")
        path = store.facts_path(320193)
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump({"cache_version": FACTS_CACHE_VERSION - 1, "facts": {}}, f)

        fresh = FactsStore(tmp_path, client=sec).company_facts("TEST")  # type: ignore[arg-type]

        assert fresh is not None and fresh["facts"]["us-gaap"]["Revenues"]

    def test_the_first_ticker_row_wins_for_a_cik_lookup(self, default_config, tmp_path):
        sec = FakeSec({"brk-b": 1067983}, {})

        assert FactsStore(tmp_path, client=sec).cik("BRK-B") == 1067983  # type: ignore[arg-type]


class TestSecClient:
    def test_requests_are_paced_and_carry_the_user_agent(self, monkeypatch):
        client = SecClient("Test test@test")
        sleeps: list[float] = []
        monkeypatch.setattr("src.edgar.client.time.sleep", sleeps.append)

        class Ok:
            def raise_for_status(self) -> None:
                pass

        monkeypatch.setattr(client.session, "get", lambda url, **kwargs: Ok())
        client.get("https://data.sec.gov/a")
        client.get("https://data.sec.gov/b")
        client.session.close()

        assert client.session.headers["User-Agent"] == "Test test@test"
        assert not client.is_default_user_agent
        assert len(sleeps) == 1 and 0 < sleeps[0] <= 0.12

    def test_the_placeholder_user_agent_is_recognised(self, default_config):
        client = SecClient()
        client.session.close()

        assert client.is_default_user_agent


# ==================== CLI ====================


class TestStatementsCommand:
    @pytest.fixture
    def sec(self, monkeypatch, fake_market):
        facts = steady_company()
        monkeypatch.setattr(
            "src.edgar.facts.FactsStore.company_facts",
            lambda self, ticker, use_cache=True: facts if ticker == "TEST" else None,
        )
        fake_market.attribute_overrides["TEST"] = {
            "splits": pd.Series([2.0], index=pd.to_datetime(["2019-06-03"]))
        }
        return fake_market

    def test_prints_the_statements_as_of_a_date(self, sec):
        result = CliRunner().invoke(cli, ["statements", "test", "--as-of", "2020-06-30"])

        assert result.exit_code == 0, result.output
        assert "STATEMENTS AS FILED BY 2020-06-30: TEST  Test Corp" in result.output
        assert "2019-12-31" in result.output and "2020-12-31" not in result.output
        assert "INCOME STATEMENT" in result.output and "CASH FLOW" in result.output
        assert "Total Revenue" in result.output
        assert "1 split(s)" in result.output

    def test_json_is_only_json_and_split_adjusted(self, sec):
        result = CliRunner().invoke(cli, ["statements", "TEST", "--as-of", "2020-06-30", "--json"])
        raw = CliRunner().invoke(
            cli, ["statements", "TEST", "--as-of", "2020-06-30", "--json", "--no-splits"]
        )

        data, as_filed = json.loads(result.stdout), json.loads(raw.stdout)
        shares = data["statements"]["income_stmt_annual"]["Diluted Average Shares"]
        assert data["fiscal_year_ends"][0] == "2019-12-31"
        assert data["filed"]["2019-12-31"] == "2020-02-15"
        # Filed in February 2019, before the 2:1 split in June 2019
        assert shares["2018-12-31"] == 5.0e9 and shares["2019-12-31"] == 2.5e9
        assert (
            as_filed["statements"]["income_stmt_annual"]["Diluted Average Shares"]["2018-12-31"]
            == 2.5e9
        )

    def test_unknown_company_is_a_clean_error(self, sec):
        result = CliRunner().invoke(cli, ["statements", "EQNR.OL"])

        assert result.exit_code == 1
        assert "The SEC has no filed figures for EQNR.OL" in result.output

    def test_nothing_filed_by_the_date_exits_1(self, sec):
        result = CliRunner().invoke(cli, ["statements", "TEST", "--as-of", "2015-01-01"])

        assert result.exit_code == 1
        assert "No annual report had been filed by this date." in result.output


def test_edgar_dir_is_under_the_data_folder(tmp_path: Path):
    assert FactsStore(tmp_path).root == tmp_path / "_edgar"
