"""
Price-only Backtest

Walks forward through month-ends. At each one, every ticker is scored using
only the prices up to that day, and the returns over the following months
are recorded, raw and relative to the ticker's home benchmark.

Signals tested:
  - composite: the real scorer run on the technical and risk dimensions only
    (it rescales the weights over the dimensions it has), so its bands
    (Strong to Poor) are the ones `score` and `vet` use
  - technical, risk: the two dimension scores
  - momentum: 12-minus-1-month return (the screen's factor)
  - low_vol: 1 / annualized volatility (the screen's factor)

Fundamental and valuation scores are left out on purpose: Yahoo serves the
latest restated statements with no publication dates, so scoring a past date
with them would use information nobody had then.

Returns are recorded three ways:
  - ret_Hm: the raw return over the next H months
  - excess_Hm: minus the benchmark's return
  - alpha_Hm: net of market exposure, (ret - rf) - beta * (benchmark - rf),
    with beta from the same one-year window as the signals. Without this, a
    low-volatility (low-beta) tilt looks like a losing signal whenever the
    market rises.

Prices are Yahoo's adjusted closes (splits and dividends), so returns are
total returns. A signal is assumed to be traded at the close it was computed
from, with no costs.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import pandas as pd

from ..analysis.risk import RiskMetrics
from ..analysis.technical import TechnicalAnalyzer
from ..config import get_config
from ..data_fetcher import DataFetcher
from ..discovery.factor_ranking import inverse_volatility, momentum_12_1
from ..markets import benchmark_for
from ..scoring import ScoringConfig, StockScorer
from ..utils.concurrency import DEFAULT_WORKERS, run_concurrently
from ..utils.financial import trading_dates

logger = logging.getLogger(__name__)

LOOKBACK_BARS = 252  # one year: the 200-day SMA and the one-year risk window
DEFAULT_HORIZONS = (1, 3, 6)  # months
SIGNALS = ("composite", "technical", "risk", "momentum", "low_vol")
# A month whose last bar is further than this before its last calendar day has
# no month-end (a stale cache, a halt): long holidays stay within it
MAX_MONTH_END_GAP_DAYS = 5

# yfinance only takes these periods; the history must cover the test plus a lookback year
_PERIODS = (("2y", 2), ("5y", 5), ("10y", 10))


@dataclass
class BacktestResult:
    universe: str
    preset: str
    years: int
    horizons: tuple[int, ...]
    months: list[str]
    observations: pd.DataFrame
    errors: dict[str, str] = field(default_factory=dict)
    generated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @property
    def tickers(self) -> int:
        return int(self.observations["ticker"].nunique()) if not self.observations.empty else 0


def history_period(years: int) -> str:
    """The shortest Yahoo period covering `years` of tests plus a lookback year."""
    for period, span in _PERIODS:
        if years + 1 <= span:
            return period
    return "max"


def backtest_months(years: int, today: date | None = None) -> list[pd.Period]:
    """The last `years` complete calendar months, oldest first."""
    last = pd.Period(today or date.today(), freq="M") - 1
    return [last - k for k in range(years * 12 - 1, -1, -1)]


def month_end_positions(index: pd.DatetimeIndex) -> dict[pd.Period, int]:
    """
    Month -> position of that month's last bar.

    Months whose last bar is more than MAX_MONTH_END_GAP_DAYS before the
    month's last day are left out: the series stopped (an expired cache used
    after a failed fetch, or a halt), so that bar isn't the month-end, and
    returns to or from it would cover a different span than the benchmark's.
    """
    dates = trading_dates(index)
    ends: dict[pd.Period, int] = {}
    for position, month in enumerate(dates.to_period("M")):
        ends[month] = position  # later bars overwrite, so the last one wins
    return {
        month: position
        for month, position in ends.items()
        if (month.end_time.normalize() - dates[position]).days <= MAX_MONTH_END_GAP_DAYS
    }


def analyze_window(
    window: pd.DataFrame, benchmark_window: pd.DataFrame, benchmark_ticker: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The technical and risk analyses of one lookback window, as the scorer reads them."""
    technical = TechnicalAnalyzer(window)
    technical.calculate_all_indicators()
    risk = RiskMetrics(benchmark_ticker=benchmark_ticker).calculate_scoring_metrics(
        window, benchmark_window
    )
    return technical.get_summary(), risk


def score_window(
    window: pd.DataFrame,
    benchmark_window: pd.DataFrame,
    benchmark_ticker: str,
    config: ScoringConfig,
) -> dict[str, Any]:
    """Every signal from one lookback window of prices, plus the window's beta."""
    technical, risk = analyze_window(window, benchmark_window, benchmark_ticker)
    result = StockScorer(config=config).score(
        {
            "ticker": "",
            "info": {},
            "technical_analysis": technical,
            "risk_analysis": risk,
        }
    )
    close = window["Close"]
    return {
        "composite": result.composite_score if result.dimensions_available else None,
        "signal": result.signal if result.dimensions_available else None,
        "technical": result.technical.score if result.technical else None,
        "risk": result.risk.score if result.risk else None,
        "momentum": momentum_12_1(close),
        "low_vol": inverse_volatility(close),
        "beta": (risk.get("market_risk") or {}).get("beta"),
    }


def benchmark_window_for(
    window: pd.DataFrame, benchmark: pd.DataFrame, bench_dates: pd.DatetimeIndex
) -> pd.DataFrame:
    """The benchmark's lookback window up to the window's last trading date."""
    # Exchanges keep different holidays, so the same date, not the same position
    j = int(
        bench_dates.searchsorted(
            trading_dates(pd.DatetimeIndex(window.index[-1:]))[0], side="right"
        )
    )
    return benchmark.iloc[max(0, j - LOOKBACK_BARS) : j]


def forward_returns(
    close: pd.Series,
    ends: dict[pd.Period, int],
    bench_close: pd.Series,
    bench_ends: dict[pd.Period, int],
    month: pd.Period,
    horizons: Sequence[int],
    last_month: pd.Period,
    beta: float | None,
    risk_free: float,
) -> dict[str, float | None]:
    """
    ret_Hm, excess_Hm and alpha_Hm from `month`'s last bar, for each horizon.
    None past the last complete month, where a month-end is missing, and
    (alpha) without a beta.
    """
    row: dict[str, float | None] = {}
    for h in horizons:
        target = month + h
        ret = excess = alpha = None
        # Only complete months: the current month's last bar isn't its month-end
        if target <= last_month and target in ends:
            ret = float(close.iloc[ends[target]] / close.iloc[ends[month]] - 1)
            if month in bench_ends and target in bench_ends:
                bench_ret = float(
                    bench_close.iloc[bench_ends[target]] / bench_close.iloc[bench_ends[month]] - 1
                )
                excess = ret - bench_ret
                if beta is not None:
                    rf = (1 + risk_free) ** (h / 12) - 1
                    alpha = (ret - rf) - beta * (bench_ret - rf)
        row[f"ret_{h}m"] = ret
        row[f"excess_{h}m"] = excess
        row[f"alpha_{h}m"] = alpha
    return row


def ticker_observations(
    ticker: str,
    prices: pd.DataFrame,
    benchmark: pd.DataFrame,
    benchmark_ticker: str,
    months: Sequence[pd.Period],
    horizons: Sequence[int],
    config: ScoringConfig,
) -> list[dict[str, Any]]:
    """One row per test month: the signals at that month-end and the forward returns."""
    close = prices["Close"]
    ends = month_end_positions(pd.DatetimeIndex(prices.index))
    bench_close = benchmark["Close"]
    bench_dates = trading_dates(pd.DatetimeIndex(benchmark.index))
    bench_ends = month_end_positions(pd.DatetimeIndex(benchmark.index))
    last_month = months[-1]
    risk_free = get_config().risk_free_rate

    rows: list[dict[str, Any]] = []
    for month in months:
        if month not in ends:
            continue
        i = ends[month]
        if i + 1 < LOOKBACK_BARS:
            continue
        window = prices.iloc[i + 1 - LOOKBACK_BARS : i + 1]
        benchmark_window = benchmark_window_for(window, benchmark, bench_dates)

        row: dict[str, Any] = {
            "month": str(month),
            "ticker": ticker,
            "benchmark": benchmark_ticker,
            **score_window(window, benchmark_window, benchmark_ticker, config),
        }
        row.update(
            forward_returns(
                close,
                ends,
                bench_close,
                bench_ends,
                month,
                horizons,
                last_month,
                row.get("beta"),
                risk_free,
            )
        )
        rows.append(row)
    return rows


def run_backtest(
    tickers: Sequence[str],
    fetcher: DataFetcher | None = None,
    years: int = 5,
    horizons: Sequence[int] = DEFAULT_HORIZONS,
    config: ScoringConfig | None = None,
    use_cache: bool = True,
    workers: int = DEFAULT_WORKERS,
    universe_label: str = "custom",
    today: date | None = None,
    progress: Callable[[str, Exception | None], None] | None = None,
) -> BacktestResult:
    """Score every ticker at every month-end of the last `years` years."""
    fetcher = fetcher or DataFetcher()
    config = config or ScoringConfig()
    horizons = tuple(sorted(set(horizons)))
    tickers = list(dict.fromkeys(t.upper() for t in tickers))
    months = backtest_months(years, today)
    period = history_period(years)

    # Each benchmark once, before the tickers that share it
    benchmarks: dict[str, pd.DataFrame] = {}
    errors: dict[str, str] = {}
    for symbol in dict.fromkeys(benchmark_for(t) for t in tickers):
        try:
            benchmarks[symbol] = fetcher.fetch_ticker(symbol, period=period, use_cache=use_cache)
        except Exception as e:
            errors[symbol] = f"benchmark unavailable: {e}"

    def run(ticker: str) -> list[dict[str, Any]]:
        symbol = benchmark_for(ticker)
        if symbol not in benchmarks:
            raise ValueError(f"benchmark {symbol} unavailable")
        prices = fetcher.fetch_ticker(ticker, period=period, use_cache=use_cache)
        if len(prices) <= LOOKBACK_BARS:
            raise ValueError(f"only {len(prices)} days of prices")
        return ticker_observations(
            ticker, prices, benchmarks[symbol], symbol, months, horizons, config
        )

    rows: list[dict[str, Any]] = []
    for ticker, result, error in run_concurrently(run, tickers, workers=workers):
        if error is not None or result is None:
            errors[ticker] = str(error or "no result")
        else:
            rows.extend(result)
        if progress:
            progress(ticker, error)

    return BacktestResult(
        universe=universe_label,
        preset=config.name,
        years=years,
        horizons=horizons,
        months=[str(m) for m in months],
        observations=pd.DataFrame(rows),
        errors=errors,
    )
