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

Real holdings belong in the gitignored `portfolio/` folder.
"""

import csv
import re
from collections.abc import Iterable
from pathlib import Path

import pandas as pd

from ..utils.files import atomic_write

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
