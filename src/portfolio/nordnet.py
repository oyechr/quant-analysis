"""
Nordnet Holdings Import

Reads Nordnet's holdings export (UTF-16, tab-separated, decimal commas,
Norwegian headers) and combines one or more accounts into the portfolio file
`quant` uses:

    ticker,name,account,shares,cost_basis,currency,cost_nok

`cost_basis` is Nordnet's average price per share (GAV) in the instrument's
currency; `cost_nok` is the same cost in NOK at the exchange rates of the
purchases (the value less the return in NOK), which is what the tax on a sale
is computed from. Exports without the NOK columns leave it blank.

The export has instrument names but no tickers or ISINs, so names are mapped
to Yahoo tickers with a small CSV (`name,ticker`) kept next to the portfolio.
Unmapped names keep an empty ticker and are reported, so the map can be
filled in and the import rerun.

Nordnet's API is closed to retail customers, so the export downloaded from
the web app is the input. Two layouts are known:

- "aksjelister_konto-<account>_<date>.csv", with the name column "Navn"
- "Beholdningstabell eksport, kontono. <account>, <date>.csv" (2026), with the
  name column "Handel"

The transaction export ("transactions-and-notes-export.csv", UTF-16,
tab-separated, one file for the accounts chosen in the web app) is read by
`read_nordnet_transactions` into the ledger `performance.py` measures.
Instruments are mapped to tickers by ISIN (`isins.csv`, `isin,ticker`).

Real holdings belong in the gitignored `portfolio/` folder.
"""

import csv
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd

from ..utils.files import atomic_write
from .performance import (
    BUY,
    DEPOSIT,
    DIVIDEND,
    FEE,
    INTEREST,
    SELL,
    TAX,
    WITHDRAWAL,
    Transaction,
)

PORTFOLIO_COLUMNS = ["ticker", "name", "account", "shares", "cost_basis", "currency", "cost_nok"]

# Nordnet export header -> portfolio column (only the columns we keep)
_HEADERS = {
    "navn": "name",
    "handel": "name",  # the 2026 "Beholdningstabell" export
    "valuta": "currency",
    "antall": "shares",
    "gav": "cost_basis",  # average purchase price per share, in the instrument currency
    "verdi nok": "value_nok",  # market value in NOK
    "avkast. nok": "return_nok",  # value less cost, in NOK at the purchase-date rates
}
_REQUIRED = ["name", "currency", "shares", "cost_basis"]

_ACCOUNT_IN_FILENAME = re.compile(r"konto(?:-|no\.\s*)(\d+)", re.IGNORECASE)


def account_from_filename(path: Path) -> str | None:
    """The account number in a Nordnet export's file name, if any."""
    match = _ACCOUNT_IN_FILENAME.search(Path(path).name)
    return match.group(1) if match else None


def read_nordnet_holdings(path: Path, account: str | None = None) -> pd.DataFrame:
    """
    One Nordnet holdings export as a frame with name, account, shares,
    cost_basis, currency and cost_nok.

    Args:
        path: The exported CSV
        account: Account label; defaults to the account number in the file name
    """
    path = Path(path)
    raw = path.read_bytes()
    encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    frame = pd.read_csv(path, sep="\t", encoding=encoding, dtype=str)
    # Nordnet writes "Avkast. NOK" with a non-breaking space
    frame.columns = [str(c).replace("\u00a0", " ").strip().lower() for c in frame.columns]

    present = {h: c for h, c in _HEADERS.items() if h in frame.columns}
    missing = [c for c in _REQUIRED if c not in present.values()]
    if missing:
        raise ValueError(f"{path.name}: not a Nordnet holdings export (missing {missing})")

    out = frame[list(present)].rename(columns=present)
    out["name"] = out["name"].str.strip()
    out["currency"] = out["currency"].str.strip()
    for column in ("shares", "cost_basis", "value_nok", "return_nok"):
        if column in out.columns:
            out[column] = out[column].map(_nordnet_number)
    if {"value_nok", "return_nok"} <= set(out.columns):
        out["cost_nok"] = ((out["value_nok"] - out["return_nok"]) / out["shares"]).round(4)
    else:
        out["cost_nok"] = float("nan")
    out = out.drop(columns=["value_nok", "return_nok"], errors="ignore")
    if account is None:
        account = account_from_filename(path) or path.stem
    out["account"] = account
    return out[out["name"].astype(bool) & (out["shares"] > 0)].reset_index(drop=True)


def load_ticker_map(path: Path) -> dict[str, str]:
    """Instrument name -> Yahoo ticker, from a `name,ticker` CSV (missing file: empty)."""
    path = Path(path)
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        return {
            row["name"].strip(): row["ticker"].strip().upper()
            for row in csv.DictReader(f)
            if row.get("name") and row.get("ticker")
        }


def combine_holdings(
    exports: Iterable[tuple[Path, str | None]], ticker_map: dict[str, str]
) -> tuple[pd.DataFrame, list[str]]:
    """
    Holdings from several exports in the portfolio format, one row per
    account and instrument, plus the names that have no ticker yet.
    """
    frames = [read_nordnet_holdings(path, account) for path, account in exports]
    holdings = pd.concat(frames, ignore_index=True)
    holdings["ticker"] = holdings["name"].map(ticker_map).fillna("")
    unmapped = sorted(holdings.loc[holdings["ticker"] == "", "name"].unique())
    holdings = holdings.sort_values(["account", "ticker", "name"]).reset_index(drop=True)
    return holdings[PORTFOLIO_COLUMNS], unmapped


def write_portfolio(holdings: pd.DataFrame, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        path, lambda tmp: holdings[PORTFOLIO_COLUMNS].to_csv(tmp, index=False, encoding="utf-8")
    )


def _nordnet_number(value: object) -> float:
    """'1 234,56' -> 1234.56, with a space or Nordnet's non-breaking space between thousands; blanks -> NaN."""
    text = str(value or "").replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return float("nan")


# ==================== Transactions ====================

# Transaction types (upper case) -> ledger kind, for lines that move cash only
_CASH_KINDS = {
    "INNSKUDD": DEPOSIT,
    "OVERFØRING VIA TRUSTLY": DEPOSIT,
    "UTTAK INTERNT": WITHDRAWAL,
    "UTTAK": WITHDRAWAL,
    "UTBYTTE": DIVIDEND,
    "TILBAKEBETALING": DIVIDEND,  # a return of paid-in capital: cash, shares unchanged
    "KUPONGSKATT": TAX,  # withholding tax on a dividend
    "TYSK SOLI SKATT UTBY": TAX,  # German solidarity surcharge on a dividend
    "DEBETRENTE": INTEREST,
    "OVERBELÅNINGSRENTE": INTEREST,
    "KREDITRENTE": INTEREST,
    "PLATTFORMAVGIFT": FEE,
    "TILBAKEBET. FOND AVG": FEE,  # a fund's fee rebate (positive)
    "PLATTFORMAVG KORR": FEE,  # a platform fee corrected (positive)
    "SLETTING DESIM. LIKV": SELL,  # the cash for a fractional share taken out
    "INNL. VP LIKVID": SELL,  # the cash part of a takeover (shares: INNLØSN. UTTAK VP)
}
_TRADES = {"KJØPT": (BUY, 1.0), "SALG": (SELL, -1.0)}
# Share changes without cash: splits, ISIN exchanges, fractional shares
# removed, spin-offs and takeovers (shares out, the new company's shares in)
_SECURITIES = {
    "SPLITT INNLEGG VP": 1.0,
    "SPLITT UTTAK VP": -1.0,
    "BYTTE INNLEGG VP": 1.0,
    "BYTTE UTTAK VP": -1.0,
    "SLETTING DESIM. UTTA": -1.0,
    "UTSKILLING FISJON IN": 1.0,
    "INNLØSN. UTTAK VP": -1.0,
}
# Shares moved between your own accounts: valued at the price on the line,
# a deposit and a buy coming in, a sale and a withdrawal going out
_TRANSFERS = {"INNLEGG OVERFØRING": 1.0, "UTTAK VP": -1.0}
_SPLITS = ("SPLITT UTTAK VP", "SPLITT INNLEGG VP")
UNMAPPED_PREFIX = "ISIN "


def load_isin_map(path: Path) -> dict[str, str]:
    """ISIN -> Yahoo ticker, from an `isin,ticker` CSV (missing file: empty)."""
    path = Path(path)
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        return {
            row["isin"].strip().upper(): row["ticker"].strip().upper()
            for row in csv.DictReader(f)
            if row.get("isin") and row.get("ticker")
        }


def read_nordnet_transactions(
    path: Path, isin_map: Mapping[str, str], labels: Mapping[str, str] | None = None
) -> tuple[list[Transaction], dict[str, str]]:
    """
    Nordnet's transaction export as a ledger in NOK, oldest first, and the
    ISINs with no ticker in `isin_map` (ISIN -> name). Their lines keep the
    ticker "ISIN <isin>", so they show as unpriced. `labels` renames
    accounts (number -> ASK or AF).

    The trade date is the day. A split whose two lines map to one ticker is
    folded into the earlier share counts, since Yahoo's prices are split
    adjusted. Unknown transaction types are refused, so a new one is added
    here on purpose.
    """
    path = Path(path)
    raw = path.read_bytes()
    encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    with path.open(encoding=encoding, newline="") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    if not rows:
        raise ValueError(f"{path.name}: empty")
    header = [c.replace("\u00a0", " ").strip().lower() for c in rows[0]]
    need = ["handelsdag", "portefølje", "transaksjonstype", "isin", "antall", "kurs", "beløp"]
    missing = [c for c in need if c not in header]
    if missing:
        raise ValueError(f"{path.name}: not a Nordnet transaction export (missing {missing})")
    col = {name: header.index(name) for name in need}
    # "Valuta" appears five times: the amount's currency is the column after Beløp
    amount_ccy = col["beløp"] + 1
    rate_col = header.index("vekslingskurs") if "vekslingskurs" in header else None
    labels = dict(labels or {})

    unmapped: dict[str, str] = {}
    unknown: set[str] = set()
    ledger: list[tuple[date, int, str, Transaction]] = []
    for n, row in enumerate(rows[1:]):
        if not any(cell.strip() for cell in row):
            continue
        row = row + [""] * (len(header) - len(row))
        kind = row[col["transaksjonstype"]].strip().upper()
        day = date.fromisoformat(row[col["handelsdag"]].strip())
        account = row[col["portefølje"]].strip()
        account = labels.get(account, account)
        isin = row[col["isin"]].strip().upper()
        ticker = None
        if isin:
            ticker = isin_map.get(isin)
            if ticker is None:
                unmapped[isin] = row[header.index("verdipapir")] if "verdipapir" in header else ""
                ticker = UNMAPPED_PREFIX + isin
        amount = _number(row[col["beløp"]])
        if amount and row[amount_ccy].strip().upper() not in ("", "NOK"):
            raise ValueError(f"{path.name}, line {n + 2}: an amount in {row[amount_ccy]}, not NOK")
        shares = _number(row[col["antall"]])

        def add(t: Transaction, kind: str = kind, n: int = n) -> None:
            ledger.append((t.day, n, kind, t))

        if kind in _TRADES:
            ledger_kind, sign = _TRADES[kind]
            add(Transaction(day, account, ledger_kind, amount, ticker, sign * shares))
        elif kind in _CASH_KINDS:
            add(Transaction(day, account, _CASH_KINDS[kind], amount, ticker if amount else None))
        elif kind in _SECURITIES:
            sign = _SECURITIES[kind]
            add(Transaction(day, account, BUY if sign > 0 else SELL, 0.0, ticker, sign * shares))
        elif kind in _TRANSFERS and ticker:
            sign = _TRANSFERS[kind]
            rate = _number(row[rate_col]) if rate_col is not None else 0.0
            value = shares * _number(row[col["kurs"]]) * (rate or 1.0)
            flow = DEPOSIT if sign > 0 else WITHDRAWAL
            trade = BUY if sign > 0 else SELL
            add(Transaction(day, account, flow, sign * value))
            add(Transaction(day, account, trade, -sign * value, ticker, sign * shares))
        elif kind in _TRANSFERS:
            add(Transaction(day, account, DEPOSIT if _TRANSFERS[kind] > 0 else WITHDRAWAL, amount))
        else:
            unknown.add(kind)
    if unknown:
        raise ValueError(f"{path.name}: unknown transaction type(s) {sorted(unknown)}; add them")
    ledger.sort(key=lambda x: (x[0], x[1]))
    return _fold_splits(ledger), unmapped


def _fold_splits(ledger: list[tuple[date, int, str, Transaction]]) -> list[Transaction]:
    """
    Fold each split (an out and an in line, one ticker, one day) into the share
    counts before it: they are scaled by in / out and the two lines dropped.
    """
    rows = list(ledger)
    splits: dict[tuple[date, str, str], dict[str, float]] = {}
    for day, _, kind, t in rows:
        if kind in _SPLITS and t.ticker:
            splits.setdefault((day, t.account, t.ticker), {})[kind] = abs(t.shares)
    for (day, account, ticker), legs in splits.items():
        before, after = legs.get("SPLITT UTTAK VP"), legs.get("SPLITT INNLEGG VP")
        if not before or not after:
            continue
        ratio = after / before
        folded = []
        for d, n, kind, t in rows:
            if t.account == account and t.ticker == ticker:
                if d == day and kind in _SPLITS:
                    continue
                if d < day and t.shares:
                    t = replace(t, shares=t.shares * ratio)
            folded.append((d, n, kind, t))
        rows = folded
    return [t for _, _, _, t in rows]


def _number(value: object) -> float:
    """A Nordnet number, 0 when blank."""
    number = _nordnet_number(value)
    return 0.0 if math.isnan(number) else number
