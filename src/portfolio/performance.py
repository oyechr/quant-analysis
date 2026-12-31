"""
Performance (Phase 11): what the portfolio returned, against simply holding
an index fund with the same money.

Works from a ledger of transactions in NOK (`Transaction`): Nordnet's
transaction export, once parsed, or any other source. Each day the holdings
are valued at their last known close in NOK, plus the account's cash.

- **Time-weighted return (TWR):** daily returns chained between external
  flows (deposits and withdrawals), so it measures the investments, not when
  money went in or out. A flow counts at the start of its day. This is the
  return to compare with an index.
- **Money-weighted return (MWR):** the yearly rate (XIRR) at which the flows
  and today's value net to zero; it includes the timing of the money, so it
  is what your kroner actually earned.
- **The shadow fund:** every deposit buys the benchmark on its day and every
  withdrawal sells it. Same money, same dates, so the end values compare
  directly ("the fund would have left you X NOK more or less"), and its TWR
  is the benchmark's own return over the same days.

Costs are in: commission and currency exchange are in the trades' cash
amounts, and fees and withholding tax are transactions of their own. A
transfer between your own accounts is a flow for each account; in the total
the two legs cancel when they share a day.
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from .exposure import to_base_currency

if TYPE_CHECKING:
    from ..data_fetcher import DataFetcher

DEPOSIT, WITHDRAWAL = "deposit", "withdrawal"
BUY, SELL, DIVIDEND, FEE, TAX, INTEREST = "buy", "sell", "dividend", "fee", "tax", "interest"
EXTERNAL = (DEPOSIT, WITHDRAWAL)
KINDS = (DEPOSIT, WITHDRAWAL, BUY, SELL, DIVIDEND, FEE, TAX, INTEREST)
DAYS_PER_YEAR = 365.25
TOTAL = "Total"
BACKFILL_DAYS = 5


@dataclass(frozen=True)
class Transaction:
    """One line of the ledger, in NOK."""

    day: date
    account: str
    kind: str
    amount: float  # the change in the account's cash: + deposit, sale, dividend; - the rest
    ticker: str | None = None
    shares: float = 0.0  # the change in shares held: + buy, - sell

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown transaction kind {self.kind!r} (known: {list(KINDS)})")
        if self.shares and not self.ticker:
            raise ValueError(f"{self.day} {self.kind}: shares without a ticker")
        if not math.isfinite(self.amount) or not math.isfinite(self.shares):
            raise ValueError(f"{self.day} {self.kind}: amount and shares must be numbers")


# ==================== Building blocks ====================


def business_days(start: date, end: date) -> pd.DatetimeIndex:
    """Weekdays from start to end; a weekend transaction counts on the next one."""
    return pd.bdate_range(pd.Timestamp(start), pd.Timestamp(end))


def _day_index(days: pd.DatetimeIndex, day: date) -> int:
    """The first business day on or after `day` (len(days) if after the last)."""
    return int(days.searchsorted(pd.Timestamp(day)))


def holdings_by_day(
    transactions: Iterable[Transaction], days: pd.DatetimeIndex
) -> tuple[pd.DataFrame, pd.Series]:
    """Shares per ticker and cash at the end of each day."""
    tx = list(transactions)
    tickers = sorted({t.ticker for t in tx if t.ticker and t.shares})
    column = {ticker: j for j, ticker in enumerate(tickers)}
    shares = np.zeros((len(days), len(tickers)))
    cash = np.zeros(len(days))
    for t in tx:
        i = _day_index(days, t.day)
        if i >= len(days):
            continue
        cash[i] += t.amount
        if t.ticker and t.shares:
            shares[i, column[t.ticker]] += t.shares
    return (
        pd.DataFrame(shares, index=days, columns=tickers).cumsum(),
        pd.Series(cash, index=days).cumsum(),
    )


def external_flows(transactions: Iterable[Transaction], days: pd.DatetimeIndex) -> pd.Series:
    """Deposits (+) and withdrawals (-) per day."""
    flows = np.zeros(len(days))
    for t in transactions:
        i = _day_index(days, t.day)
        if t.kind in EXTERNAL and i < len(days):
            flows[i] += t.amount
    return pd.Series(flows, index=days)


def on_days(series: pd.Series | pd.DataFrame, days: pd.Index) -> Any:
    """Prices carried forward onto `days` (NaN before the first price)."""
    index = series.index.union(days)
    return series.reindex(index).ffill().reindex(days)


def value_by_day(
    shares: pd.DataFrame, cash: pd.Series, prices: pd.DataFrame
) -> tuple[pd.Series, list[str]]:
    """
    Holdings at the day's last known close (NOK) plus cash, and the tickers
    held on some day without a price (valued at zero there). Shares received
    just before a listing's first close (a takeover paid in new shares) take
    that close, up to BACKFILL_DAYS business days back.
    """
    px: pd.DataFrame = on_days(prices.reindex(columns=shares.columns), shares.index)
    px = px.bfill(limit=BACKFILL_DAYS)
    held = shares.ne(0)
    missing = sorted(str(c) for c in shares.columns if (held[c] & px[c].isna()).any())
    return (shares * px.fillna(0.0)).sum(axis=1) + cash, missing


def time_weighted(values: pd.Series, flows: pd.Series) -> pd.Series:
    """Cumulative time-weighted return by day; flows count at the start of their day."""
    base = values.shift(1).fillna(0.0) + flows
    daily = pd.Series(0.0, index=values.index)
    ok = base > 1e-9
    daily[ok] = values[ok] / base[ok] - 1.0
    return (1.0 + daily).cumprod() - 1.0


def money_weighted(flows: pd.Series, end_value: float) -> float | None:
    """
    The yearly internal rate of return: deposits paid in, withdrawals and the
    end value paid out. None without both, or without a root.
    """
    paid = -flows[flows != 0]
    when = [*paid.index, flows.index[-1]]
    amounts = np.array([*paid.to_numpy(), end_value], dtype=float)
    if not (amounts < 0).any() or not (amounts > 0).any():
        return None
    years = np.array([(w - when[0]).days / DAYS_PER_YEAR for w in when])

    def npv(rate: float) -> float:
        return float((amounts / (1.0 + rate) ** years).sum())

    lo, hi = -0.99, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if f_lo * f_mid <= 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
        if hi - lo < 1e-10:
            break
    return (lo + hi) / 2


def shadow_values(flows: pd.Series, prices: pd.Series) -> pd.Series:
    """The benchmark bought with every deposit and sold for every withdrawal, valued daily."""
    px: pd.Series = on_days(prices, flows.index)
    first_flow = flows[flows != 0].index.min()
    if px.loc[first_flow:].isna().any():
        raise ValueError(f"benchmark has no price on {first_flow.date()}, the first flow")
    units = (flows / px.fillna(1.0)).where(flows != 0, 0.0).cumsum()
    return (units * px).fillna(0.0)


def annualised(total: float, years: float) -> float | None:
    """A cumulative return as a yearly rate; None under a year, where it would mislead."""
    if years < 1.0 or total <= -1.0:
        return None
    return float((1.0 + total) ** (1.0 / years) - 1.0)


# ==================== Measuring ====================


@dataclass
class BenchmarkResult:
    name: str
    end_value: float  # the shadow fund's value at the end
    twr: float  # the benchmark's return over the same days
    mwr: float | None

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "end_value": self.end_value, "twr": self.twr, "mwr": self.mwr}


@dataclass
class Performance:
    label: str  # an account, or "Total"
    start: date
    end: date
    deposits: float
    withdrawals: float
    end_value: float
    twr: float
    mwr: float | None
    benchmarks: list[BenchmarkResult] = field(default_factory=list)
    missing_prices: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def years(self) -> float:
        return (self.end - self.start).days / DAYS_PER_YEAR

    @property
    def twr_annual(self) -> float | None:
        return annualised(self.twr, self.years)

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "years": self.years,
            "deposits": self.deposits,
            "withdrawals": self.withdrawals,
            "end_value": self.end_value,
            "twr": self.twr,
            "twr_annual": self.twr_annual,
            "mwr": self.mwr,
            "benchmarks": [
                {
                    **b.to_dict(),
                    "twr_annual": annualised(b.twr, self.years),
                    "difference": self.end_value - b.end_value,
                }
                for b in self.benchmarks
            ],
            "missing_prices": self.missing_prices,
            "notes": self.notes,
        }


def measure(
    transactions: Iterable[Transaction],
    prices: pd.DataFrame,
    benchmarks: Mapping[str, pd.Series],
    end: date,
    label: str = TOTAL,
) -> Performance:
    """
    One account's (or the total's) performance from its first transaction to
    `end`. `prices` are daily closes in NOK by ticker; `benchmarks` daily
    closes in NOK by name.
    """
    tx = sorted(transactions, key=lambda t: t.day)
    if not tx:
        raise ValueError(f"{label}: no transactions")
    days = business_days(tx[0].day, end)
    if days.empty:
        raise ValueError(f"{label}: no business day between {tx[0].day} and {end}")
    shares, cash = holdings_by_day(tx, days)
    values, missing = value_by_day(shares, cash, prices)
    flows = external_flows(tx, days)
    end_value = float(values.iloc[-1])

    results, notes = [], []
    for name, series in benchmarks.items():
        try:
            shadow = shadow_values(flows, series)
        except ValueError as e:
            notes.append(f"{name} left out: {e}")
            continue
        results.append(
            BenchmarkResult(
                name=name,
                end_value=float(shadow.iloc[-1]),
                twr=float(time_weighted(shadow, flows).iloc[-1]),
                mwr=money_weighted(flows, float(shadow.iloc[-1])),
            )
        )
    return Performance(
        label=label,
        start=days[0].date(),
        end=days[-1].date(),
        deposits=float(flows[flows > 0].sum()),
        withdrawals=float(-flows[flows < 0].sum()),
        end_value=end_value,
        twr=float(time_weighted(values, flows).iloc[-1]),
        mwr=money_weighted(flows, end_value),
        benchmarks=results,
        missing_prices=missing,
        notes=notes,
    )


def measure_accounts(
    transactions: Iterable[Transaction],
    prices: pd.DataFrame,
    benchmarks: Mapping[str, pd.Series],
    end: date,
) -> list[Performance]:
    """Each account, then the total over all of them."""
    tx = list(transactions)
    accounts = list(dict.fromkeys(t.account for t in tx))
    found = [
        measure([t for t in tx if t.account == a], prices, benchmarks, end, label=a)
        for a in accounts
    ]
    return [*found, measure(tx, prices, benchmarks, end)] if len(accounts) > 1 else found


def without(transactions: Iterable[Transaction], ticker: str) -> list[Transaction]:
    """
    The ledger with one holding taken out, as its own sleeve: buying it is
    money leaving (a withdrawal), selling it money coming in (a deposit), and
    its dividends and other lines are dropped. Measuring the result gives the
    picks without the core fund, with the same flows as the fund would see.
    """
    out = []
    for t in transactions:
        if t.ticker != ticker:
            out.append(t)
        elif t.kind == BUY:
            out.append(Transaction(t.day, t.account, WITHDRAWAL, t.amount))
        elif t.kind == SELL:
            out.append(Transaction(t.day, t.account, DEPOSIT, t.amount))
    return out


# ==================== Prices ====================


def trade_prices(transactions: Iterable[Transaction]) -> dict[str, pd.Series]:
    """
    NOK per share on each day a ticker was bought or sold for cash (the cash
    over the shares, costs included): the fallback where Yahoo has no usable
    history. Lines without cash (splits, spin-offs) don't count.
    """
    points: dict[str, dict[pd.Timestamp, float]] = {}
    for t in transactions:
        if t.kind in (BUY, SELL) and t.ticker and t.shares and t.amount:
            points.setdefault(t.ticker, {})[pd.Timestamp(t.day)] = abs(t.amount / t.shares)
    return {ticker: pd.Series(p).sort_index() for ticker, p in points.items()}


def price_mismatches(
    prices: pd.DataFrame, trades: Mapping[str, pd.Series], tolerance: float = 0.25
) -> dict[str, float]:
    """
    Tickers whose Yahoo price on their trade days is off from the trades by
    more than `tolerance` either way, as the median ratio (Yahoo / trades): a
    wrong ticker, or history adjusted for an event the ledger doesn't hold.
    """
    off = {}
    for ticker, points in trades.items():
        if ticker not in prices.columns:
            continue
        ratio = (on_days(prices[ticker].dropna(), points.index) / points).dropna()
        if ratio.empty:
            continue
        median = float(ratio.median())
        if median <= 0 or abs(math.log(median)) > math.log(1 + tolerance):
            off[ticker] = median
    return off


def with_trade_prices(
    prices: pd.DataFrame, trades: Mapping[str, pd.Series], tickers: Iterable[str]
) -> pd.DataFrame:
    """`prices` with these tickers priced from their trades, carried forward."""
    use = [t for t in tickers if t in trades]
    kept = prices.drop(columns=[t for t in use if t in prices.columns])
    if not use:
        return kept
    return pd.concat([kept, pd.DataFrame({t: trades[t] for t in use})], axis=1).sort_index()


def load_prices(
    fetcher: DataFetcher,
    symbols: Mapping[str, str | None],
    start: date,
    today: date,
    base_currency: str = "NOK",
    use_cache: bool = True,
    total_return: bool = False,
) -> tuple[pd.DataFrame, dict[str, str]]:
    """
    Daily closes in the base currency by symbol from Yahoo, and the symbols
    that failed (symbol -> reason). `symbols` maps each to its currency, or
    None to look it up. Holdings take prices adjusted for splits only, since
    their dividends are in the ledger (`total_return=False`); benchmarks take
    total-return prices, since the shadow fund reinvests.
    """
    period = "5y" if (today - start).days < 5 * 365 - 31 else "max"
    fx_cache: dict[str, pd.Series | None] = {}

    def fx(symbol: str) -> pd.Series | None:
        if symbol not in fx_cache:
            try:
                frame = fetcher.fetch_ticker(symbol, period=period, use_cache=use_cache)
                fx_cache[symbol] = frame["Close"]
            except Exception:
                fx_cache[symbol] = None
        return fx_cache[symbol]

    found: dict[str, pd.Series] = {}
    failed: dict[str, str] = {}
    for symbol, currency in symbols.items():
        try:
            ccy = currency or fetcher.get_ticker_info(symbol, use_cache=use_cache).get("currency")
            if not ccy:
                raise ValueError("no currency on Yahoo")
            frame = fetcher.fetch_ticker(
                symbol, period=period, use_cache=use_cache, auto_adjust=total_return
            )
            converted = to_base_currency(frame["Close"], str(ccy), base_currency, fx)
            if converted is None:
                raise ValueError(f"no {ccy}/{base_currency} rate")
            found[symbol] = converted
        except Exception as e:
            failed[symbol] = str(e)
    return pd.DataFrame(found), failed
