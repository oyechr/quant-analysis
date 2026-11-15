"""
Point-in-time statements from SEC company facts

`statements_as_of(facts, date)` rebuilds a company's annual statements as an
investor could read them on that date, in Yahoo's layout (the same row names,
one column per fiscal year-end, newest first), so the real analyzers and
scorers can run on them for any past date.

The rule: a figure for a fiscal year is the value from the latest annual
report filed on or before the date. A restatement filed later is invisible;
one filed earlier replaces the original, as it did for investors then.

Periods are identified by their own start and end dates. EDGAR's `fy` and
`fp` fields describe the filing a fact came from, not the fact: last year's
revenue, repeated in this year's report, carries this year's `fy`.

Companies tag the same line with different concepts, and change concept over
the years (revenue alone has moved twice). Each row therefore has a list of
concepts. For every fiscal year the one filed last is used, and when one
filing has several of them, the first in the list.

Share counts and per-share figures are as reported, so a year filed before a
stock split is in pre-split shares while the years restated after it are not.
Pass the split history to put every year on the share basis of the date.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median
from typing import Any

import pandas as pd

from .facts import ANNUAL_FORMS

# A fiscal year is 52 or 53 weeks, or a calendar year
ANNUAL_DAYS = (350, 380)
# Fiscal years kept: enough for the 3- and 4-year growth rates
MAX_YEARS = 5
# Year-ends closer than this belong to one year (recast after a change of year-end)
MIN_YEAR_GAP_DAYS = 300

USD, SHARES, PER_SHARE = "USD", "shares", "USD/shares"
US_GAAP, DEI = "us-gaap", "dei"

# Where a share count can come from, best first (see `shares_as_of`)
_SHARE_COUNT_SOURCES = (
    (DEI, "EntityCommonStockSharesOutstanding"),
    (US_GAAP, "CommonStockSharesOutstanding"),
    (US_GAAP, "WeightedAverageNumberOfDilutedSharesOutstanding"),
    (US_GAAP, "WeightedAverageNumberOfSharesOutstandingBasic"),
)
# A share figure is checked against the median of those filed in this many
# days up to the newest filing, and must be within this factor of it. The
# errors seen are 5 times off or more; a merger rarely triples the count.
SHARE_COUNT_WINDOW_DAYS = 400
SHARE_COUNT_BAND = 3.0
MIN_EPS_FOR_IMPLIED = 0.10  # dollars a share
# No listed company has fewer shares than this. A smaller figure is a shell's
# (a new holding company reports its own 100 or 1,000 shares until the
# reorganisation or spin-off is done) or one in millions with the unit lost.
MIN_PLAUSIBLE_SHARES = 100_000


@dataclass(frozen=True)
class Row:
    """One statement row: Yahoo's name and the concepts that can fill it, in order."""

    name: str  # a leading underscore marks a helper row, dropped from the result
    tags: tuple[str, ...]
    sign: int = 1  # -1 where Yahoo shows a payment as negative
    unit: str = USD


INCOME_ROWS = (
    Row(
        "Total Revenue",
        (
            "Revenues",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "SalesRevenueGoodsNet",
            "RevenuesNetOfInterestExpense",
            "RevenuesExcludingInterestAndDividends",  # asset managers (BlackRock to 2017)
        ),
    ),
    Row("Cost Of Revenue", ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold")),
    Row("Gross Profit", ("GrossProfit",)),
    Row("Selling General And Administration", ("SellingGeneralAndAdministrativeExpense",)),
    Row("Operating Income", ("OperatingIncomeLoss",)),
    Row(
        "Pretax Income",
        (
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        ),
    ),
    Row(
        "Interest Expense",
        ("InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"),
    ),
    Row(
        "Net Income",
        ("NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"),
    ),
    Row(
        "Reconciled Depreciation",
        (
            "DepreciationDepletionAndAmortization",
            "DepreciationAndAmortization",
            "DepreciationAmortizationAndAccretionNet",
        ),
    ),
    # Some companies (Alphabet) report depreciation and amortization separately
    Row(
        "_Depreciation",
        ("Depreciation", "DepreciationAndImpairmentOnDispositionOfPropertyAndEquipment"),
    ),
    Row(
        "_Amortization",
        ("AmortizationOfIntangibleAssets", "AmortizationAndImpairmentOfIntangibleAssets"),
    ),
    Row("Diluted EPS", ("EarningsPerShareDiluted",), unit=PER_SHARE),
    Row("Basic EPS", ("EarningsPerShareBasic",), unit=PER_SHARE),
    Row(
        "Diluted Average Shares",
        ("WeightedAverageNumberOfDilutedSharesOutstanding",),
        unit=SHARES,
    ),
    Row("Basic Average Shares", ("WeightedAverageNumberOfSharesOutstandingBasic",), unit=SHARES),
)

BALANCE_ROWS = (
    Row("Total Assets", ("Assets",)),
    Row("Current Assets", ("AssetsCurrent",)),
    Row(
        "Cash And Cash Equivalents",
        (
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        ),
    ),
    Row("_Cash And Short Term", ("CashCashEquivalentsAndShortTermInvestments",)),
    Row(
        "_Short Term Investments",
        (
            "ShortTermInvestments",
            "MarketableSecuritiesCurrent",
            "AvailableForSaleSecuritiesCurrent",
        ),
    ),
    Row("Accounts Receivable", ("AccountsReceivableNetCurrent", "ReceivablesNetCurrent")),
    Row("Inventory", ("InventoryNet",)),
    Row("Net PPE", ("PropertyPlantAndEquipmentNet",)),
    Row("Current Liabilities", ("LiabilitiesCurrent",)),
    Row(
        "Accounts Payable",
        ("AccountsPayableCurrent", "AccountsPayableAndAccruedLiabilitiesCurrent"),
    ),
    Row("_Liabilities", ("Liabilities",)),
    Row("_Liabilities And Equity", ("LiabilitiesAndStockholdersEquity",)),
    Row(
        "_Long Term Debt Noncurrent",
        ("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"),
    ),
    # us-gaap's LongTermDebt includes the part due within a year
    Row("_Long Term Debt With Current", ("LongTermDebt",)),
    Row(
        "_Long Term Debt Current",
        ("LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
    ),
    Row("_Short Term Borrowings", ("ShortTermBorrowings", "CommercialPaper")),
    Row("_Debt Combined", ("DebtLongtermAndShorttermCombinedAmount",)),
    Row("Retained Earnings", ("RetainedEarningsAccumulatedDeficit",)),
    Row("Stockholders Equity", ("StockholdersEquity",)),
    Row(
        "_Equity With Minority Interest",
        ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",),
    ),
    Row("Ordinary Shares Number", ("CommonStockSharesOutstanding",), unit=SHARES),
    # Others (Coca-Cola) report shares issued and treasury shares instead
    Row("_Shares Issued", ("CommonStockSharesIssued",), unit=SHARES),
    Row("_Treasury Shares", ("TreasuryStockShares", "TreasuryStockCommonShares"), unit=SHARES),
)

CASH_FLOW_ROWS = (
    Row(
        "Operating Cash Flow",
        (
            "NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
        ),
    ),
    Row(
        "Capital Expenditure",
        ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
        sign=-1,
    ),
    Row(
        "Cash Dividends Paid",
        ("PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "PaymentsOfOrdinaryDividends"),
        sign=-1,
    ),
)

# Rows whose periods define the company's fiscal years
_ANCHOR_ROWS = ("Total Revenue", "Net Income", "Operating Cash Flow")

# The statements the data fetcher returns; the quarterly ones stay empty here
STATEMENT_KEYS = (
    "income_stmt_annual",
    "balance_sheet_annual",
    "cash_flow_annual",
    "income_stmt_quarterly",
    "balance_sheet_quarterly",
    "cash_flow_quarterly",
)


@dataclass
class FiledStatements:
    """A company's annual statements as known on `as_of`."""

    as_of: date
    fiscal_year_ends: list[date]  # newest first: the statements' columns
    statements: dict[str, pd.DataFrame]  # the data fetcher's keys and layout
    # Fiscal year-end -> the latest filing date among the figures used for it
    filed: dict[date, date] = field(default_factory=dict)
    currency: str = USD

    @property
    def empty(self) -> bool:
        return not self.fiscal_year_ends

    @property
    def latest_filed(self) -> date | None:
        return max(self.filed.values()) if self.filed else None


@dataclass(frozen=True)
class ShareCount:
    """Shares outstanding as known on a date, on that date's share basis."""

    shares: float
    counted_on: date  # the date the count refers to
    filed: date
    source: str  # the concept it came from


Splits = Sequence[tuple[date, float]]


def split_events(splits: Any) -> list[tuple[date, float]]:
    """
    (date, ratio) pairs, oldest first, from Yahoo's split history: the series
    yfinance returns, or the frame the data fetcher caches (a Date column, or
    a date index, and a "Stock Splits" column). A 4-for-1 split has ratio 4.
    """
    if splits is None:
        return []
    if isinstance(splits, pd.DataFrame):
        if splits.empty or "Stock Splits" not in splits.columns:
            return []
        dates = splits["Date"] if "Date" in splits.columns else splits.index
        ratios: Iterable[Any] = splits["Stock Splits"]
    elif isinstance(splits, pd.Series):
        dates, ratios = splits.index, splits
    else:
        return sorted((when, float(ratio)) for when, ratio in splits)
    events: list[tuple[date, float]] = []
    for when, ratio in zip(dates, ratios, strict=True):
        if ratio and ratio > 0:
            # Yahoo stamps a split at the exchange's open; the local date is the split date
            events.append((pd.Timestamp(str(when)[:10]).date(), float(ratio)))
    return sorted(events)


def split_factor(splits: Splits, after: date, upto: date) -> float:
    """The product of the split ratios effective after `after`, up to and including `upto`."""
    factor = 1.0
    for when, ratio in splits:
        if after < when <= upto:
            factor *= ratio
    return factor


def _entries(facts: Mapping[str, Any], taxonomy: str, concept: str, unit: str) -> list[dict]:
    units = ((facts.get("facts") or {}).get(taxonomy) or {}).get(concept) or {}
    return list(units.get(unit) or [])


def _is_annual_duration(entry: Mapping[str, Any]) -> bool:
    start, end = entry.get("start"), entry.get("end")
    if not start or not end:
        return False
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days
    return ANNUAL_DAYS[0] <= days <= ANNUAL_DAYS[1]


def _latest_by_period(
    entries: Iterable[Mapping[str, Any]], as_of: date, instant: bool
) -> dict[date, tuple[float, date]]:
    """
    Period end -> (value, filing date) from the latest annual report filed by
    `as_of`: instants (no start date), or durations of about a year.
    """
    cutoff = as_of.isoformat()
    best: dict[str, tuple[tuple[str, str], float]] = {}
    for entry in entries:
        filed, end, value = entry.get("filed"), entry.get("end"), entry.get("val")
        if not filed or not end or value is None or filed > cutoff:
            continue
        if entry.get("form") not in ANNUAL_FORMS:
            continue
        if instant == bool(entry.get("start")):
            continue
        if not instant and not _is_annual_duration(entry):
            continue
        order = (filed, str(entry.get("accn") or ""))
        if end not in best or order > best[end][0]:
            best[end] = (order, float(value))
    return {
        date.fromisoformat(end): (value, date.fromisoformat(order[0]))
        for end, (order, value) in best.items()
    }


def _row_values(
    facts: Mapping[str, Any], row: Row, as_of: date, instant: bool, splits: Splits
) -> dict[date, tuple[float, date]]:
    """
    Period end -> (value, filing date). Among the row's concepts, the one
    filed last wins (a restatement under a newer concept replaces the
    original); concepts from the same filing are taken in the row's order.
    """
    values: dict[date, tuple[float, date]] = {}
    for tag in row.tags:
        found = _latest_by_period(_entries(facts, US_GAAP, tag, row.unit), as_of, instant)
        for end, (value, filed) in found.items():
            if end in values and values[end][1] >= filed:
                continue
            value = value * row.sign + 0.0  # + 0.0: a zero payment is 0, not -0
            # A figure filed before a split is in pre-split shares
            if row.unit == SHARES:
                value *= split_factor(splits, filed, as_of)
            elif row.unit == PER_SHARE:
                value /= split_factor(splits, filed, as_of)
            values[end] = (value, filed)
    return values


def _fiscal_year_ends(anchors: Iterable[dict[date, tuple[float, date]]]) -> list[date]:
    """The newest MAX_YEARS fiscal year-ends, newest first."""
    ends = sorted({end for values in anchors for end in values}, reverse=True)
    kept: list[date] = []
    for end in ends:
        if kept and (kept[-1] - end).days < MIN_YEAR_GAP_DAYS:
            continue
        kept.append(end)
        if len(kept) == MAX_YEARS:
            break
    return kept


def _frame(values: dict[str, dict[date, tuple[float, date]]], ends: Sequence[date]) -> pd.DataFrame:
    """Rows by name, one column per fiscal year-end; a row with no value at all is left out."""
    columns = [pd.Timestamp(end) for end in ends]
    data = {
        name: [by_end[end][0] if end in by_end else float("nan") for end in ends]
        for name, by_end in values.items()
        if any(end in by_end for end in ends)
    }
    return pd.DataFrame.from_dict(data, orient="index", columns=columns, dtype=float)


def _get(frame: pd.DataFrame, name: str) -> pd.Series:
    """A row, or all-NaN when the company never reported it."""
    if name in frame.index:
        return pd.Series(frame.loc[name], dtype=float)
    return pd.Series(float("nan"), index=frame.columns, dtype=float)


def _set(frame: pd.DataFrame, name: str, values: pd.Series) -> None:
    if values.notna().any():
        frame.loc[name] = values


def _public(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.loc[[name for name in frame.index if not str(name).startswith("_")]]


def _derive_income(income: pd.DataFrame) -> pd.DataFrame:
    revenue, cost = _get(income, "Total Revenue"), _get(income, "Cost Of Revenue")
    _set(income, "Gross Profit", _get(income, "Gross Profit").fillna(revenue - cost))
    # Yahoo's EBIT: pretax income with interest added back
    interest = _get(income, "Interest Expense")
    ebit = (_get(income, "Pretax Income") + interest.fillna(0)).fillna(
        _get(income, "Operating Income")
    )
    _set(income, "EBIT", ebit)
    depreciation = _get(income, "Reconciled Depreciation").fillna(
        _get(income, "_Depreciation") + _get(income, "_Amortization").fillna(0)
    )
    _set(income, "Reconciled Depreciation", depreciation)
    _set(income, "EBITDA", ebit + depreciation)
    # A company with several share classes reports the average per class, which
    # company facts leave out; its total follows from net income and EPS
    eps = _get(income, "Diluted EPS")
    _set(
        income,
        "Diluted Average Shares",
        _get(income, "Diluted Average Shares").fillna(
            _get(income, "Net Income") / eps.where(eps != 0)
        ),
    )
    return _public(income)


def _derive_balance(balance: pd.DataFrame) -> pd.DataFrame:
    with_minority = _get(balance, "_Equity With Minority Interest")
    equity = _get(balance, "Stockholders Equity").fillna(with_minority)
    _set(balance, "Stockholders Equity", equity)
    _set(balance, "Common Stock Equity", equity)
    # Many companies tag only the balance sheet total, not total liabilities
    liabilities = _get(balance, "_Liabilities").fillna(
        _get(balance, "_Liabilities And Equity") - with_minority.fillna(equity)
    )
    _set(balance, "Total Liabilities Net Minority Interest", liabilities)

    with_current = _get(balance, "_Long Term Debt With Current")
    current = _get(balance, "_Long Term Debt Current")
    long_term = _get(balance, "_Long Term Debt Noncurrent").fillna(with_current - current.fillna(0))
    _set(balance, "Long Term Debt", long_term)
    short_term = _get(balance, "_Short Term Borrowings").fillna(0)
    total_debt = (
        _get(balance, "_Debt Combined")
        .fillna(with_current + short_term)
        .fillna(long_term + current.fillna(0) + short_term)
    )
    _set(balance, "Total Debt", total_debt)

    cash = _get(balance, "Cash And Cash Equivalents")
    _set(
        balance,
        "Cash Cash Equivalents And Short Term Investments",
        _get(balance, "_Cash And Short Term").fillna(
            cash + _get(balance, "_Short Term Investments").fillna(0)
        ),
    )
    _set(
        balance,
        "Ordinary Shares Number",
        _get(balance, "Ordinary Shares Number").fillna(
            _get(balance, "_Shares Issued") - _get(balance, "_Treasury Shares").fillna(0)
        ),
    )
    return _public(balance)


def _derive_cash_flow(cash_flow: pd.DataFrame) -> pd.DataFrame:
    # Capital expenditure is already negative, as Yahoo shows it
    _set(
        cash_flow,
        "Free Cash Flow",
        _get(cash_flow, "Operating Cash Flow") + _get(cash_flow, "Capital Expenditure"),
    )
    return _public(cash_flow)


def statements_as_of(facts: Mapping[str, Any], as_of: date, splits: Splits = ()) -> FiledStatements:
    """
    The annual statements an investor could read on `as_of`.

    Args:
        facts: A company's facts (`FactsStore.company_facts`)
        as_of: Only filings made on or before this date count
        splits: (date, ratio) pairs from `split_events`. With them, share
            counts and per-share figures from before a split are put on the
            share basis of `as_of`; without them they stay as filed.

    Returns:
        The newest five fiscal years known then, in the data fetcher's layout.
        Empty when no annual report had been filed by `as_of`.
    """
    groups = (
        ("income_stmt_annual", INCOME_ROWS, False, _derive_income),
        ("balance_sheet_annual", BALANCE_ROWS, True, _derive_balance),
        ("cash_flow_annual", CASH_FLOW_ROWS, False, _derive_cash_flow),
    )
    values = {
        key: {row.name: _row_values(facts, row, as_of, instant, splits) for row in rows}
        for key, rows, instant, _ in groups
    }
    anchors = [
        by_name[name] for by_name in values.values() for name in _ANCHOR_ROWS if name in by_name
    ]
    ends = _fiscal_year_ends(anchors)

    statements = {key: pd.DataFrame() for key in STATEMENT_KEYS}
    filed: dict[date, date] = {}
    if ends:
        for key, _, _, derive in groups:
            statements[key] = derive(_frame(values[key], ends))
            for by_end in values[key].values():
                for end in ends:
                    if end in by_end:
                        filed[end] = max(filed.get(end, by_end[end][1]), by_end[end][1])
    return FiledStatements(as_of=as_of, fiscal_year_ends=ends, statements=statements, filed=filed)


def shares_as_of(facts: Mapping[str, Any], as_of: date, splits: Splits = ()) -> ShareCount | None:
    """
    The latest share count filed by `as_of`, on that date's share basis.

    Sources: the count on a filing's cover page (quarterly reports included,
    so it is at most a few months old), the balance sheet's count, then the
    diluted and basic weighted averages. The figure filed last is used, and
    that order decides within one filing. A source the company stopped
    reporting therefore gives way: Visa's and Alphabet's last cover-page
    count in company facts is from 2010.

    Filings get these figures wrong: a cover page a thousand or a million
    times off (Oracle's September 2012 quarterly report says 4.8 quadrillion
    shares), statements with every share figure in thousands (ConocoPhillips,
    Garmin), a subsidiary's own 1,000 shares, a figure from before a split in
    a later filing. A figure under MIN_PLAUSIBLE_SHARES is not a count at all.
    The others must be within SHARE_COUNT_BAND of an anchor:
    net income over diluted EPS from the annual reports (`_implied_shares`),
    or, without one, the median of the figures filed in the last
    SHARE_COUNT_WINDOW_DAYS. One that isn't is passed over for the next, and
    with none left the anchor itself is the count.

    Company facts leave out figures reported per share class, so for a company
    with several classes (GOOGL, BRK-B, META) the cover-page count is missing
    or covers one class, and the result can be far too low. Check the market
    cap it gives against another source before using it.
    """
    cutoff = as_of.isoformat()
    # (filing date, source rank, period end, accession) orders the candidates;
    # then the readings of the figure on the basis of `as_of`, and its concept
    found: list[tuple[tuple[str, int, str, str], tuple[float, ...], str]] = []
    for rank, (taxonomy, concept) in enumerate(_SHARE_COUNT_SOURCES):
        for entry in _entries(facts, taxonomy, concept, SHARES):
            filed, end, value = entry.get("filed"), entry.get("end"), entry.get("val")
            if not filed or not end or not value or filed > cutoff:
                continue
            if float(value) < MIN_PLAUSIBLE_SHARES:
                continue
            # A figure in the statements is restated for any split before the
            # filing. A cover-page count is in the shares of its own date, but
            # some filers date it at the period's end while counting later: with
            # a split in between, both readings are kept and the anchor decides.
            after_filing = split_factor(splits, date.fromisoformat(filed), as_of)
            readings: tuple[float, ...] = (float(value) * after_filing,)
            if taxonomy == DEI:
                between = split_factor(splits, date.fromisoformat(end), date.fromisoformat(filed))
                if between != 1.0:
                    readings = (readings[0] * between, readings[0])
            found.append(((filed, -rank, end, str(entry.get("accn") or "")), readings, concept))

    implied = _implied_shares(facts, as_of, splits)
    if not found:
        return implied
    found.sort(key=lambda candidate: candidate[0], reverse=True)
    newest_filing = date.fromisoformat(found[0][0][0])
    window_start = (newest_filing - timedelta(days=SHARE_COUNT_WINDOW_DAYS)).isoformat()
    recent = [candidate for candidate in found if candidate[0][0] >= window_start]
    anchor = (
        implied.shares if implied is not None else median(candidate[1][0] for candidate in recent)
    )
    for (filed, _, end, _), readings, concept in recent:
        shares = min(readings, key=lambda reading: abs(math.log(reading / anchor)))
        if anchor / SHARE_COUNT_BAND <= shares <= anchor * SHARE_COUNT_BAND:
            return ShareCount(
                shares=shares,
                counted_on=date.fromisoformat(end),
                filed=date.fromisoformat(filed),
                source=concept,
            )
    if implied is not None:
        return implied
    (filed, _, end, _), readings, concept = recent[0]
    return ShareCount(readings[0], date.fromisoformat(end), date.fromisoformat(filed), concept)


def _implied_shares(facts: Mapping[str, Any], as_of: date, splits: Splits) -> ShareCount | None:
    """
    Net income over diluted earnings per share, from the annual reports filed
    by `as_of`: the median of the newest three fiscal years, on the share basis
    of `as_of`. Both figures are in dollars, so it is right where a share figure
    is in the wrong unit, and it covers every share class. A year whose EPS is
    under MIN_EPS_FOR_IMPLIED in size says too little and is left out.
    """
    income = _latest_by_period(_entries(facts, US_GAAP, "NetIncomeLoss", USD), as_of, False)
    per_share = _latest_by_period(
        _entries(facts, US_GAAP, "EarningsPerShareDiluted", PER_SHARE), as_of, False
    )
    implied: list[tuple[date, date, float]] = []
    for end in sorted(set(income) & set(per_share), reverse=True)[:3]:
        eps, filed = per_share[end]
        if abs(eps) >= MIN_EPS_FOR_IMPLIED and income[end][0] / eps > 0:
            # EPS filed before a split is per pre-split share
            implied.append((end, filed, income[end][0] / eps * split_factor(splits, filed, as_of)))
    if not implied:
        return None
    return ShareCount(
        shares=median(shares for _, _, shares in implied),
        counted_on=implied[0][0],
        filed=implied[0][1],
        source="NetIncomeLoss / EarningsPerShareDiluted",
    )
