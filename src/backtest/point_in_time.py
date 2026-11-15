"""
Point-in-time Signals

What the scorer and the red flags would have said about a US company on a
past date, from what was public then: the annual reports filed with the SEC
by that date (`edgar.statements_as_of`) and the price on it.

The real code runs, not a copy of it: `FundamentalAnalyzer` on the filed
statements, `StockScorer` on its output, and the red-flag rules that need
only statements and a price. Next to the scores go the raw measures behind
them and three candidates the scorer doesn't use yet (gross profitability,
net share issuance, asset growth).

What has no free point-in-time source is left out: analyst estimates (PEG,
the earnings-beat rate), the DCF and the dividend's sustainability score. The
valuation dimension here is therefore the P/E and the FCF yield only.

Market cap: Yahoo's close without dividend adjustment is still adjusted for
splits, so the close on a past date is in the shares of the newest bar. The
share count known on that date is put on the same basis (`market_cap_at`); a
later split then changes neither the cap nor any ratio built on it.
"""

from bisect import bisect_right
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from ..analysis.fundamental import FundamentalAnalyzer
from ..edgar import ANNUAL_FORMS, FiledStatements, shares_as_of, split_factor, statements_as_of
from ..edgar.statements import Splits
from ..scoring import StockScorer
from ..scoring.dimensions import applicable_quality_models, is_financial
from ..scoring.scorer import ScoringResult
from ..utils.dataframe_utils import safe_get_dataframe_value
from ..vetting.red_flags import (
    RedFlag,
    check_altman,
    check_dilution,
    check_dividend_coverage,
    check_interest_coverage,
    check_negative_fcf,
)

# A filing counts from the day after its date: most annual reports are filed
# after the close, so one dated on a month's last trading day wasn't known at
# that close
FILING_LAG_DAYS = 1
# Annual statements older than this (fiscal year-end to the date) are not
# used: the company has stopped filing annual reports with the SEC. A report
# is due within 3 months of the year-end, so 15 months is the normal maximum.
MAX_STATEMENT_AGE_DAYS = 550
# The same for the share count's filing date (quarterly cover pages keep it fresh)
MAX_SHARE_COUNT_AGE_DAYS = 550
# The computed market cap must be within this of Yahoo's (the share count can
# be one class only for a company with several)
MARKET_CAP_TOLERANCE = 0.15

# The valuation analysis as far as it exists for a past date: nothing, which
# leaves the scorer the P/E (from the info) and the FCF yield (from the
# fundamental analysis). Non-empty, because the scorer skips an empty analysis.
PAST_VALUATION: dict[str, Any] = {"dcf_valuation": {"error": "not available for a past date"}}

QUALITY, VALUE, CANDIDATE = "quality", "value", "candidate"
SUB_SCORE, DIMENSION, FACTOR, PRICE = "sub_score", "dimension", "factor", "price"
GROUP_LABELS = {
    QUALITY: "Quality (raw measures)",
    VALUE: "Value (raw measures)",
    CANDIDATE: "Candidates (not scored today)",
    SUB_SCORE: "Scorer sub-scores (the measure through its curve)",
    DIMENSION: "Dimension scores",
    FACTOR: "Screen factor composite",
    PRICE: "Price signals",
}


@dataclass(frozen=True)
class Measure:
    """One tested column of the observations."""

    key: str
    label: str
    group: str
    sign: int = 1  # -1 where a low value is the good one; ICs are of sign * value
    # Published out-of-sample support, fixed before any results (the decision
    # rule in docs/ROADMAP.md). None where the rule doesn't ask: dimensions
    # and composites are judged on confirmed or contradicted alone.
    supported: bool | None = True
    raw: str | None = None  # sub-scores: the raw measure the curve is applied to


MEASURES: tuple[Measure, ...] = (
    Measure("piotroski_f", "Piotroski F-Score", QUALITY),
    Measure("altman_z", "Altman Z (Z'' outside manufacturing)", QUALITY),
    Measure("gross_margin", "Gross margin", QUALITY),
    Measure("operating_margin", "Operating margin", QUALITY),
    Measure("roe", "Return on equity", QUALITY),
    Measure("revenue_growth_1y", "Revenue growth, 1 year", QUALITY, supported=False),
    Measure("revenue_growth_3y", "Revenue growth, 3-year CAGR", QUALITY, supported=False),
    Measure("earnings_growth_1y", "Earnings growth, 1 year", QUALITY, supported=False),
    Measure("earnings_growth_3y", "Earnings growth, 3-year CAGR", QUALITY, supported=False),
    Measure("accruals", "Accruals (low)", QUALITY, sign=-1),
    Measure("earnings_yield", "Earnings yield (E/P)", VALUE),
    Measure("fcf_yield", "FCF yield", VALUE),
    Measure("book_to_market", "Book-to-market", VALUE),
    Measure("gross_profitability", "Gross profit / assets", CANDIDATE),
    Measure("net_issuance", "Net share issuance, 1 year (low)", CANDIDATE, sign=-1),
    Measure("asset_growth", "Asset growth, 1 year (low)", CANDIDATE, sign=-1),
    Measure("s_piotroski", "Piotroski score", SUB_SCORE, raw="piotroski_f"),
    Measure("s_altman", "Altman score", SUB_SCORE, raw="altman_z"),
    Measure(
        "s_revenue_growth",
        "Revenue growth score",
        SUB_SCORE,
        supported=False,
        raw="revenue_growth_1y",
    ),
    Measure(
        "s_earnings_growth",
        "Earnings growth score",
        SUB_SCORE,
        supported=False,
        raw="earnings_growth_1y",
    ),
    Measure("s_profitability", "Profitability (margins) score", SUB_SCORE, raw="gross_margin"),
    Measure("s_roe", "ROE score", SUB_SCORE, raw="roe"),
    Measure("s_accruals", "Accruals score", SUB_SCORE, raw="accruals"),
    Measure("s_pe", "P/E score", SUB_SCORE, raw="earnings_yield"),
    Measure("s_fcf_yield", "FCF yield score", SUB_SCORE, raw="fcf_yield"),
    Measure("fundamental", "Fundamental dimension", DIMENSION, supported=None),
    Measure("valuation", "Valuation dimension (P/E, FCF yield)", DIMENSION, supported=None),
    Measure("factor_composite", "Factor composite", FACTOR, supported=None),
    Measure("factor_value", "Value factor", FACTOR, supported=None),
    Measure("factor_quality", "Quality factor", FACTOR, supported=None),
    Measure("momentum", "Momentum 12-1", PRICE),
    Measure("low_vol", "Low volatility", PRICE),
    Measure("technical", "Technical score", PRICE, supported=False),
    Measure("risk", "Risk score", PRICE),
    Measure("composite", "Composite (all four dimensions)", PRICE, supported=None),
)

# The scorer's sub-score names -> observation columns. The input each curve
# was applied to goes in "<column>_input" (for the share on a flat part).
SUB_SCORE_COLUMNS = {
    "Piotroski F-Score": "s_piotroski",
    "Altman Z-Score": "s_altman",
    "Revenue Growth": "s_revenue_growth",
    "Earnings Growth": "s_earnings_growth",
    "Profitability": "s_profitability",
    "ROE": "s_roe",
    "Accruals Quality": "s_accruals",
    "P/E Ratio": "s_pe",
    "FCF Yield": "s_fcf_yield",
}

Rule = Callable[[dict[str, Any], datetime], list[RedFlag]]
# The red-flag rules that need only statements and a price: (column, label, rule)
FLAG_RULES: tuple[tuple[str, str, Rule], ...] = (
    ("flag_altman", "Altman Z in the distress zone", check_altman),
    ("flag_negative_fcf", "Negative free cash flow", check_negative_fcf),
    ("flag_dilution", "Share count dilution", check_dilution),
    ("flag_dividend", "Dividend not covered", check_dividend_coverage),
    ("flag_interest", "Weak interest coverage", check_interest_coverage),
)
FLAG_LABELS = {
    **{column: label for column, label, _ in FLAG_RULES},
    "flag_high": "Any high-severity flag",
    "flag_any": "Any flag",
}


class FiledHistory:
    """
    One company's filings and split history. The statements known on a date
    are rebuilt only when an annual report or a split has come since the last
    date asked for; between those they are the same.
    """

    def __init__(
        self, facts: Mapping[str, Any], splits: Splits = (), sector: str | None = None
    ) -> None:
        self.facts = facts
        self.splits = list(splits)
        self.sector = sector
        self._report_dates = sorted(
            {
                date.fromisoformat(entry["filed"])
                for concepts in (facts.get("facts") or {}).values()
                for units in (concepts or {}).values()
                for entries in (units or {}).values()
                for entry in entries or []
                if entry.get("filed") and entry.get("form") in ANNUAL_FORMS
            }
        )
        self._split_dates = [when for when, _ in self.splits]
        self._statements: dict[tuple[int, int], FiledStatements] = {}

    def statements(self, as_of: date) -> FiledStatements | None:
        """The annual statements known on `as_of`; None with none filed, or only stale ones."""
        known = as_of - timedelta(days=FILING_LAG_DAYS)
        key = (bisect_right(self._report_dates, known), bisect_right(self._split_dates, as_of))
        if key[0] == 0:
            return None
        if key not in self._statements:
            # Filings up to `known`, share figures on the basis of `as_of`:
            # between two keys neither the filings nor the basis change
            self._statements[key] = _statements_on_basis(self.facts, known, as_of, self.splits)
        filed = self._statements[key]
        if filed.empty or (as_of - filed.fiscal_year_ends[0]).days > MAX_STATEMENT_AGE_DAYS:
            return None
        return filed

    def shares(self, as_of: date) -> float | None:
        """
        Shares outstanding known on `as_of`, on that date's share basis.

        A company with several share classes reports its count per class,
        which company facts leave out: there is no count, or an old one from
        before the classes were reported apart (Visa's and Mastercard's last
        is from 2010). The latest annual report's diluted average then
        stands in; it covers every class.
        """
        known = as_of - timedelta(days=FILING_LAG_DAYS)
        count = shares_as_of(self.facts, known, self.splits)
        if count is not None and (as_of - count.filed).days <= MAX_SHARE_COUNT_AGE_DAYS:
            # `known` is a day earlier: a split on `as_of` itself still applies
            return count.shares * split_factor(self.splits, known, as_of)
        filed = self.statements(as_of)
        if filed is None:
            return None
        average = safe_get_dataframe_value(
            filed.statements.get("income_stmt_annual"), "Diluted Average Shares"
        )
        return float(average) if average is not None and average > 0 else None

    def market_cap(self, as_of: date, close: float | None, close_basis: date) -> float | None:
        """
        Market cap on `as_of` from Yahoo's close for that day, which is in
        the shares of `close_basis` (the newest bar's date).
        """
        shares = self.shares(as_of)
        if shares is None or close is None or not close > 0:
            return None
        return close * shares * split_factor(self.splits, as_of, close_basis)


def _statements_on_basis(
    facts: Mapping[str, Any], known: date, basis: date, splits: Splits
) -> FiledStatements:
    """Statements from the filings made by `known`, share figures on the basis of `basis`."""
    filed = statements_as_of(facts, known, splits)
    factor = split_factor(splits, known, basis)
    if factor == 1.0 or filed.empty:
        return filed
    statements = dict(filed.statements)
    for key, frame in statements.items():
        if frame.empty:
            continue
        frame = frame.copy()
        for row in frame.index:
            name = str(row)
            if name.endswith("EPS"):
                frame.loc[row] = frame.loc[row] / factor
            elif name.endswith(("Shares", "Shares Number")):
                frame.loc[row] = frame.loc[row] * factor
        statements[key] = frame
    return FiledStatements(
        as_of=filed.as_of,
        fiscal_year_ends=filed.fiscal_year_ends,
        statements=statements,
        filed=filed.filed,
        currency=filed.currency,
    )


def check_market_cap(
    computed: float | None, yahoo: float | None, tolerance: float = MARKET_CAP_TOLERANCE
) -> tuple[str, float | None]:
    """
    ("ok" | "mismatch" | "unchecked" | "no share count", computed / Yahoo's).
    A mismatch means the filed share count doesn't cover the whole company,
    so nothing built on its market cap can be used.
    """
    if computed is None:
        return "no share count", None
    if yahoo is None or not yahoo > 0:
        return "unchecked", None
    ratio = computed / yahoo
    return ("ok" if abs(ratio - 1.0) <= tolerance else "mismatch"), ratio


def point_in_time_info(
    statements: Mapping[str, pd.DataFrame],
    sector: str | None,
    market_cap: float | None,
    shares: float | None,
) -> dict[str, Any]:
    """
    The fields of Yahoo's info that the analyzer, the scorers, the screen's
    factors and the red flags read, rebuilt from the latest filed year and
    the market cap of the day. Ratios follow Yahoo's units (ROE and the
    payout as fractions, debt/equity and the dividend yield in percent).
    """
    income = statements.get("income_stmt_annual")
    balance = statements.get("balance_sheet_annual")
    cash_flow = statements.get("cash_flow_annual")
    net_income = safe_get_dataframe_value(income, "Net Income")
    revenue = safe_get_dataframe_value(income, "Total Revenue")
    equity = safe_get_dataframe_value(balance, "Stockholders Equity")
    debt = safe_get_dataframe_value(balance, "Total Debt")
    dividends = safe_get_dataframe_value(cash_flow, "Cash Dividends Paid")

    info: dict[str, Any] = {
        "sector": sector,
        "currency": "USD",
        "market_cap": market_cap,
        "shares_outstanding": shares,
    }
    if net_income is not None and revenue:
        info["profit_margin"] = net_income / revenue
    if equity is not None and equity > 0:
        if net_income is not None:
            info["roe"] = net_income / equity
        if debt is not None:
            info["debt_to_equity"] = debt / equity * 100.0
    if dividends and net_income is not None and net_income > 0:
        info["payout_ratio"] = abs(dividends) / net_income
    if market_cap:
        if net_income is not None and net_income > 0:
            info["pe_ratio"] = market_cap / net_income
        if revenue is not None and revenue > 0:
            info["price_to_sales"] = market_cap / revenue
        if equity is not None and equity > 0:
            info["price_to_book"] = market_cap / equity
        if dividends:
            info["dividend_yield"] = abs(dividends) / market_cap * 100.0
    return info


# The info fields the screen's factor ranking reads, kept as observation columns
FACTOR_INFO_FIELDS = (
    "pe_ratio",
    "profit_margin",
    "price_to_sales",
    "price_to_book",
    "debt_to_equity",
)


def fundamental_signals(
    filed: FiledStatements,
    as_of: date,
    sector: str | None,
    market_cap: float | None,
    shares: float | None,
    scorer: StockScorer,
    technical: dict[str, Any] | None = None,
    risk: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    One company on one date: the raw measures, the scorer's sub-scores and
    dimension scores, and the red flags.

    Args:
        filed: The statements known on `as_of` (`FiledHistory.statements`)
        market_cap: On `as_of`; None leaves out everything built on it
        technical, risk: The price analyses for the same date. With both, the
            row also has the technical and risk scores and the composite of
            all four dimensions.
    """
    info = point_in_time_info(filed.statements, sector, market_cap, shares)
    summary = FundamentalAnalyzer(info, filed.statements).get_summary()
    analysis = summary["analysis"]
    result = scorer.score_from_analyses(
        technical_data=technical,
        fundamental_data=summary,
        risk_data=risk,
        valuation_data=PAST_VALUATION,
        ticker_info=info,
    )

    row: dict[str, Any] = {
        "fiscal_year_end": filed.fiscal_year_ends[0].isoformat(),
        "market_cap": market_cap,
        **_raw_measures(analysis, info, filed.statements),
        **{field: info.get(field) for field in FACTOR_INFO_FIELDS},
        **_scores(result),
        **_red_flags({"info": info, "fundamental_analysis": summary}, as_of),
    }
    if technical is not None and risk is not None:
        row["technical"] = result.technical.score if result.technical else None
        row["risk"] = result.risk.score if result.risk else None
        row["composite"] = result.composite_score if result.dimensions_available else None
        row["signal"] = result.signal if result.dimensions_available else None
    return row


def _raw_measures(
    analysis: Mapping[str, Any], info: Mapping[str, Any], statements: Mapping[str, pd.DataFrame]
) -> dict[str, float | None]:
    """The measures before any curve, with the scorer's rules for which apply to a sector."""
    income = statements.get("income_stmt_annual")
    balance = statements.get("balance_sheet_annual")
    quality = analysis.get("quality_scores") or {}
    models = applicable_quality_models(dict(info))
    financial = is_financial(dict(info))
    margins = (analysis.get("margins") or {}).get("current") or {}
    growth = analysis.get("growth_rates") or {}
    market_cap = info.get("market_cap")

    net_income = safe_get_dataframe_value(income, "Net Income")
    equity = safe_get_dataframe_value(balance, "Stockholders Equity")
    assets = safe_get_dataframe_value(balance, "Total Assets")
    assets_before = safe_get_dataframe_value(balance, "Total Assets", 1)
    gross_profit = safe_get_dataframe_value(income, "Gross Profit")
    positive_equity = equity is not None and equity > 0

    return {
        "piotroski_f": quality.get("piotroski_f"),
        "altman_z": quality.get("altman_z") if "altman_z" in models else None,
        "gross_margin": margins.get("gross_margin"),
        "operating_margin": margins.get("operating_margin"),
        # Over negative equity the ratio says nothing (the scorer drops it too)
        "roe": (analysis.get("dupont") or {}).get("roe_calculated") if positive_equity else None,
        "revenue_growth_1y": (growth.get("revenue") or {}).get("1y"),
        "revenue_growth_3y": (growth.get("revenue") or {}).get("3y_cagr"),
        "earnings_growth_1y": (growth.get("earnings") or {}).get("1y"),
        "earnings_growth_3y": (growth.get("earnings") or {}).get("3y_cagr"),
        "accruals": (quality.get("accruals_quality") or {}).get("accrual_ratio_pct")
        if "accruals_quality" in models
        else None,
        "earnings_yield": net_income / market_cap
        if market_cap and net_income is not None
        else None,
        "fcf_yield": None if financial else (analysis.get("fcf_metrics") or {}).get("fcf_yield"),
        "book_to_market": equity / market_cap if market_cap and positive_equity else None,
        "gross_profitability": gross_profit / assets
        if gross_profit is not None and assets
        else None,
        "net_issuance": _share_change_pct(statements),
        "asset_growth": (assets / assets_before - 1.0) * 100.0
        if assets and assets_before and assets_before > 0
        else None,
    }


def _share_change_pct(statements: Mapping[str, pd.DataFrame]) -> float | None:
    """The year's change in shares (%), from one row for both years; splits are already out."""
    for key, row in (
        ("balance_sheet_annual", "Ordinary Shares Number"),
        ("income_stmt_annual", "Diluted Average Shares"),
    ):
        now = safe_get_dataframe_value(statements.get(key), row)
        before = safe_get_dataframe_value(statements.get(key), row, 1)
        if now and before and now > 0 and before > 0:
            return (now / before - 1.0) * 100.0
    return None


def _scores(result: ScoringResult) -> dict[str, float | None]:
    """Fundamental and valuation: the dimension scores, and each sub-score with its input."""
    row: dict[str, float | None] = {}
    for column, dimension in (("fundamental", result.fundamental), ("valuation", result.valuation)):
        # A dimension with no input scores a placeholder 50
        scored = dimension is not None and dimension.data_coverage > 0
        row[column] = dimension.score if dimension is not None and scored else None
        row[f"{column}_coverage"] = dimension.data_coverage if dimension is not None else None
        for sub in dimension.sub_scores if dimension is not None else []:
            key = SUB_SCORE_COLUMNS.get(sub.name)
            if key is not None:
                row[key] = sub.score if sub.available else None
                row[f"{key}_input"] = sub.raw_value if sub.available else None
    return row


def _red_flags(report: dict[str, Any], as_of: date) -> dict[str, bool]:
    today = datetime(as_of.year, as_of.month, as_of.day)
    row: dict[str, bool] = {}
    high = False
    for column, _, rule in FLAG_RULES:
        flags = rule(report, today)
        row[column] = bool(flags)
        high = high or any(flag.severity == "high" for flag in flags)
    row["flag_high"] = high
    row["flag_any"] = any(row[column] for column, _, _ in FLAG_RULES)
    return row
