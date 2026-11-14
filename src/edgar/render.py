"""Text and JSON output for `quant statements`."""

import math
from typing import Any

import pandas as pd

from ..vetting.render import Block, Section, Table, sections_to_text
from .statements import FiledStatements, ShareCount

# Rows shown, in statement order; a row the company never reported is skipped
_SHOWN = {
    "income_stmt_annual": (
        "Total Revenue",
        "Cost Of Revenue",
        "Gross Profit",
        "Operating Income",
        "EBIT",
        "EBITDA",
        "Interest Expense",
        "Net Income",
        "Diluted EPS",
        "Diluted Average Shares",
    ),
    "balance_sheet_annual": (
        "Total Assets",
        "Current Assets",
        "Cash And Cash Equivalents",
        "Current Liabilities",
        "Total Liabilities Net Minority Interest",
        "Long Term Debt",
        "Total Debt",
        "Retained Earnings",
        "Stockholders Equity",
        "Ordinary Shares Number",
    ),
    "cash_flow_annual": (
        "Operating Cash Flow",
        "Capital Expenditure",
        "Free Cash Flow",
        "Cash Dividends Paid",
    ),
}
_TITLES = {
    "income_stmt_annual": "INCOME STATEMENT",
    "balance_sheet_annual": "BALANCE SHEET",
    "cash_flow_annual": "CASH FLOW",
}
_PER_SHARE_ROWS = ("Diluted EPS", "Basic EPS")


def _day(column: Any) -> str:
    return pd.Timestamp(column).strftime("%Y-%m-%d")


def _values(frame: pd.DataFrame, row: Any) -> list[float]:
    return [float(value) for value in pd.Series(frame.loc[row], dtype=float)]


def _cell(row: str, value: float) -> str:
    if value is None or math.isnan(value):
        return "-"
    if row in _PER_SHARE_ROWS:
        return f"{value:,.2f}"
    return f"{value / 1e6:,.0f}"


def _table(frame: pd.DataFrame, rows: tuple[str, ...]) -> Table:
    headers = ["", *(_day(column) for column in frame.columns)]
    body = [
        [row, *(_cell(row, value) for value in _values(frame, row))]
        for row in rows
        if row in frame.index
    ]
    return Table(headers, body)


def to_dict(
    ticker: str,
    entity: str | None,
    filed: FiledStatements,
    shares: ShareCount | None,
) -> dict[str, Any]:
    """The statements as JSON: {statement: {row: {fiscal year-end: value}}}."""
    return {
        "ticker": ticker,
        "entity": entity,
        "as_of": filed.as_of.isoformat(),
        "currency": filed.currency,
        "fiscal_year_ends": [end.isoformat() for end in filed.fiscal_year_ends],
        "filed": {end.isoformat(): when.isoformat() for end, when in filed.filed.items()},
        "shares": None
        if shares is None
        else {
            "shares": shares.shares,
            "counted_on": shares.counted_on.isoformat(),
            "filed": shares.filed.isoformat(),
            "source": shares.source,
        },
        "statements": {
            key: {
                str(row): {
                    _day(column): None if math.isnan(value) else value
                    for column, value in zip(frame.columns, _values(frame, row), strict=True)
                }
                for row in frame.index
            }
            for key, frame in filed.statements.items()
            if not frame.empty
        },
    }


def render_text(
    ticker: str,
    entity: str | None,
    filed: FiledStatements,
    shares: ShareCount | None,
    split_adjusted: bool,
) -> str:
    """The statements as known on the date, in millions (per-share rows as they are)."""
    title = f"STATEMENTS AS FILED BY {filed.as_of.isoformat()}: {ticker}"
    if entity:
        title += f"  {entity}"
    header: list[Block] = []
    if filed.empty:
        header.append("No annual report had been filed by this date.")
    else:
        header.append(
            Table(
                ["Fiscal year ending", "Figures last filed"],
                [
                    [end.isoformat(), filed.filed[end].isoformat() if end in filed.filed else "-"]
                    for end in filed.fiscal_year_ends
                ],
                align="ll",
            )
        )
    if shares is not None:
        header.append(
            f"Shares outstanding: {shares.shares / 1e6:,.1f}m, counted on "
            f"{shares.counted_on.isoformat()}, filed {shares.filed.isoformat()} ({shares.source})"
        )
    header.append(
        "Share and per-share figures are on the share basis of the date (splits applied)."
        if split_adjusted
        else "Share and per-share figures are as filed: no split history was applied."
    )
    header.append(f"Amounts in {filed.currency} millions; shares in millions.")

    sections = [Section(title, header)]
    for key, rows in _SHOWN.items():
        frame = filed.statements.get(key)
        if frame is not None and not frame.empty:
            sections.append(Section(_TITLES[key], [_table(frame, rows)]))
    return sections_to_text(sections)
