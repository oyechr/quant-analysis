"""
Fundamentals Backtest

The price-only backtest (`engine`) with the half it had to leave out: at each
month-end every company is scored from the annual reports it had filed with
the SEC by then (`point_in_time`), and the returns over the following months
are recorded. US filers only: that is where filings are free with their dates.

The universe is the index as it was. With an index history
(`screening.load_index_history`), a company is in a month's cross-section
only if it was a member at that month-end, and companies that have since left
the index are fetched too. Without one (any other universe) the tickers given
are members in every month, which is today's survivors.

Three inputs per company: Yahoo's prices without the dividend adjustment (the
quoted close for the market cap, the adjusted one for returns, and the split
history), the SEC's company facts, and Yahoo's info for today's sector and
for a check of the computed market cap against Yahoo's.

The screen's factor composite is added afterwards, because it ranks each
company against the others in the same month.
"""

import logging
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from ..analysis.risk import RiskMetrics
from ..config import get_config
from ..data_fetcher import DataFetcher, adjusted_bars
from ..discovery.factor_ranking import FactorRanker, inverse_volatility, momentum_12_1
from ..edgar import FactsStore, split_events
from ..scoring import ScoringConfig, StockScorer
from ..screening.universe import IndexHistory
from ..utils.concurrency import DEFAULT_WORKERS, run_concurrently
from ..utils.financial import finite_float, trading_dates
from .engine import (
    LOOKBACK_BARS,
    BacktestResult,
    analyze_window,
    backtest_months,
    benchmark_window_for,
    forward_returns,
    month_end_positions,
)
from .point_in_time import (
    FACTOR_INFO_FIELDS,
    FiledHistory,
    check_market_cap,
    fundamental_signals,
)

logger = logging.getLogger(__name__)

FUNDAMENTAL_HORIZONS = (1, 3, 6, 12)  # months
# The whole history in one request: every split is in it, and the filings
# known at the first test month reach back six years before it
PRICE_PERIOD = "max"
# Returns include dividends, so the benchmark's must too
TOTAL_RETURN_BENCHMARK = "^SP500TR"

CapCheck = tuple[str, float | None]  # check_market_cap's result


@dataclass
class PastUniverse:
    """The test months and who is in each month's cross-section."""

    label: str
    years: int
    months: list[pd.Period]
    members: dict[pd.Period, frozenset[str]]
    as_it_was: bool  # False: the same tickers every month (today's list)
    changes_per_year: dict[int, int] = field(default_factory=dict)
    unmatched_changes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def tickers(self) -> list[str]:
        """Everyone who was a member in any test month."""
        return sorted(set().union(*self.members.values())) if self.members else []


@dataclass
class FundamentalsResult(BacktestResult):
    as_it_was: bool = False
    benchmark: str = ""
    price_scores: bool = False
    # Per year: members, how many had prices and filings, how many are missing
    coverage: list[dict[str, Any]] = field(default_factory=list)
    cap_checks: dict[str, CapCheck] = field(default_factory=dict)
    changes_per_year: dict[int, int] = field(default_factory=dict)
    unmatched_changes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def past_universe(
    label: str,
    years: int,
    tickers: Sequence[str] = (),
    index_history: IndexHistory | None = None,
    today: date | None = None,
) -> PastUniverse:
    """
    The last `years` years of complete months with each month's members: from
    the index's change log when there is one, else `tickers` in every month.
    Months before the log's first change are left out; who was in the index
    then is unknown.
    """
    months = backtest_months(years, today)
    if index_history is None:
        fixed = frozenset(dict.fromkeys(t.upper() for t in tickers))
        return PastUniverse(label, years, months, dict.fromkeys(months, fixed), as_it_was=False)

    notes: list[str] = []
    first = index_history.first_change
    if first is not None:
        known = [month for month in months if month.end_time.date() >= first]
        if len(known) < len(months):
            notes.append(
                f"The {index_history.name} change log starts on {first.isoformat()}: "
                f"{len(months) - len(known)} earlier months are left out."
            )
        months = known
    return PastUniverse(
        label,
        years,
        months,
        index_history.members_by_month(months),
        as_it_was=True,
        changes_per_year=index_history.changes_per_year(),
        # Only those inside the window can put a ticker in the wrong months
        unmatched_changes=index_history.unmatched_steps(
            since=months[0].start_time.date() if months else None
        ),
        notes=notes,
    )


def company_observations(
    ticker: str,
    raw: pd.DataFrame,
    benchmark: pd.DataFrame,
    benchmark_ticker: str,
    history: FiledHistory,
    yahoo_market_cap: float | None,
    months: Sequence[pd.Period],
    member_months: Container[pd.Period],
    horizons: Sequence[int],
    scorer: StockScorer,
    price_scores: bool = False,
) -> tuple[list[dict[str, Any]], CapCheck]:
    """
    One row per month the company was a member: what its filings and prices
    said at that month-end, and the forward returns.

    Args:
        raw: Bars fetched with `auto_adjust=False`
        yahoo_market_cap: Today's, to check the share count against. On a
            mismatch every measure built on the market cap is left out, for
            all months.
        price_scores: Also the technical and risk scores and the composite of
            all four dimensions (about 50 ms more per month)

    Returns:
        The rows, and the market cap check's result
    """
    prices = adjusted_bars(raw)
    close, quoted = prices["Close"], raw["Close"]
    index = pd.DatetimeIndex(prices.index)
    dates = trading_dates(index)
    ends = month_end_positions(index)
    bench_close = benchmark["Close"]
    bench_dates = trading_dates(pd.DatetimeIndex(benchmark.index))
    bench_ends = month_end_positions(pd.DatetimeIndex(benchmark.index))
    risk_free = get_config().risk_free_rate
    risk_metrics = RiskMetrics(benchmark_ticker=benchmark_ticker)

    # Yahoo's close is in the shares of the newest bar, whatever the date
    basis = dates[-1].date()
    check = check_market_cap(
        history.market_cap(basis, float(quoted.iloc[-1]), basis), yahoo_market_cap
    )
    cap_usable = check[0] in ("ok", "unchecked")

    rows: list[dict[str, Any]] = []
    for month in months:
        if month not in ends or month not in member_months:
            continue
        i = ends[month]
        as_of = dates[i].date()
        row: dict[str, Any] = {
            "month": str(month),
            "ticker": ticker,
            "sector": history.sector,
            "benchmark": benchmark_ticker,
        }

        technical = risk = None
        beta = None
        has_window = i + 1 >= LOOKBACK_BARS
        if has_window:
            window = prices.iloc[i + 1 - LOOKBACK_BARS : i + 1]
            benchmark_window = benchmark_window_for(window, benchmark, bench_dates)
            row["momentum"] = momentum_12_1(window["Close"])
            row["low_vol"] = inverse_volatility(window["Close"])
            if price_scores:
                technical, risk = analyze_window(window, benchmark_window, benchmark_ticker)
                market_risk = risk.get("market_risk") or {}
            else:
                market_risk = risk_metrics.calculate_beta_alpha(window, benchmark_window)
            beta = market_risk.get("beta")
            row["beta"] = beta

        filed = history.statements(as_of)
        if filed is not None:
            cap = history.market_cap(as_of, float(quoted.iloc[i]), basis) if cap_usable else None
            row.update(
                fundamental_signals(
                    filed,
                    as_of,
                    history.sector,
                    cap,
                    history.shares(as_of),
                    scorer,
                    technical,
                    risk,
                )
            )
        elif technical is not None:
            # No filings yet: the two price scores alone, no composite of four
            result = scorer.score_from_analyses(technical_data=technical, risk_data=risk)
            row["technical"] = result.technical.score if result.technical else None
            row["risk"] = result.risk.score if result.risk else None
        elif not has_window:
            continue

        row.update(
            forward_returns(
                close, ends, bench_close, bench_ends, month, horizons, months[-1], beta, risk_free
            )
        )
        rows.append(row)
    return rows, check


class _PastFactorRanker(FactorRanker):
    """The screen's ranking, with momentum and volatility computed beforehand."""

    def _calc_momentum_factor(self, data: dict[str, Any]) -> float | None:
        return finite_float(data.get("momentum"))

    def _calc_low_vol_factor(self, data: dict[str, Any]) -> float | None:
        return finite_float(data.get("low_vol"))


def add_factor_composite(obs: pd.DataFrame) -> pd.DataFrame:
    """
    The screen's stage-1 factor ranking (`FactorRanker`) for each month's
    members: value and quality from the point-in-time info fields (the screen
    ranks on Yahoo's info alone), momentum and low volatility from the price
    window. Percentiles are within the month, as they are within a screen.
    """
    columns = ["factor_composite", "factor_value", "factor_quality"]
    if obs.empty:
        return obs
    ranker = _PastFactorRanker()
    scores: dict[Any, list[float | None]] = {}
    for _, rows in obs.groupby("month"):
        labels: dict[str, Any] = {}
        universe: dict[str, dict[str, Any]] = {}
        for label, row in zip(rows.index, rows.to_dict("records"), strict=True):
            info = {
                name: value
                for name in FACTOR_INFO_FIELDS
                if (value := finite_float(row.get(name))) is not None
            }
            # The roe column is in percent; Yahoo's info field is a fraction
            roe = finite_float(row.get("roe"))
            if roe is not None:
                info["roe"] = roe / 100.0
            labels[row["ticker"]] = label
            universe[row["ticker"]] = {
                "info": info,
                "momentum": row.get("momentum"),
                "low_vol": row.get("low_vol"),
            }
        for score in ranker.rank_universe(universe):
            scores[labels[score.ticker]] = [
                score.composite_score,
                score.value_score,
                score.quality_score,
            ]
    ranked = pd.DataFrame.from_dict(scores, orient="index", columns=columns, dtype=float)
    return obs.join(ranked.reindex(obs.index))


def coverage_by_year(
    months: Sequence[pd.Period],
    members: Mapping[pd.Period, frozenset[str]],
    obs: pd.DataFrame,
) -> list[dict[str, Any]]:
    """
    Per year: the members, how many of them have prices and filings, and how
    many are missing altogether (acquired, bankrupt or renamed since: Yahoo
    has no prices under the old ticker).
    """
    priced: dict[str, set[str]] = {}
    filed: dict[str, set[str]] = {}
    if not obs.empty:
        has_filings = (
            obs["fiscal_year_end"].notna()
            if "fiscal_year_end" in obs
            else pd.Series(False, index=obs.index)
        )
        for key, rows in obs.groupby(obs["month"].str[:4]):
            priced[str(key)] = set(rows["ticker"])
            filed[str(key)] = set(rows.loc[has_filings.loc[rows.index], "ticker"])

    coverage: list[dict[str, Any]] = []
    for year in sorted({month.year for month in months}):
        in_year: set[str] = set().union(*(members[month] for month in months if month.year == year))
        with_prices = in_year & priced.get(str(year), set())
        coverage.append(
            {
                "year": year,
                "members": len(in_year),
                "with_prices": len(with_prices),
                "with_filings": len(in_year & filed.get(str(year), set())),
                "missing": len(in_year - with_prices),
            }
        )
    return coverage


def members_without_filings(obs: pd.DataFrame, min_months: int = 12) -> dict[str, int]:
    """
    Ticker -> member months with prices but no annual report in use, for the
    tickers with `min_months` or more of them, most first. Usually a company
    whose earlier filings are under another SEC number
    (`edgar.PREDECESSOR_CIKS`), or one that files no annual report on form 10-K.
    """
    if obs.empty or "fiscal_year_end" not in obs:
        return {}
    months = obs.loc[obs["fiscal_year_end"].isna()].groupby("ticker").size()
    months = months[months >= min_months].sort_values(ascending=False, kind="stable")
    return {str(ticker): int(count) for ticker, count in months.items()}


def run_fundamentals_backtest(
    universe: PastUniverse,
    fetcher: DataFetcher | None = None,
    store: FactsStore | None = None,
    horizons: Sequence[int] = FUNDAMENTAL_HORIZONS,
    config: ScoringConfig | None = None,
    use_cache: bool = True,
    workers: int = DEFAULT_WORKERS,
    price_scores: bool = False,
    progress: Callable[[str, Exception | None], None] | None = None,
) -> FundamentalsResult:
    """
    Score every member at every month-end of `universe` from its filings and
    prices as they were, and record the forward returns.

    Raises:
        ValueError: If no benchmark can be loaded
    """
    fetcher = fetcher or DataFetcher()
    store = store or FactsStore(fetcher.cache_dir)
    config = config or ScoringConfig()
    horizons = tuple(sorted(set(horizons)))
    tickers = universe.tickers
    months = universe.months
    member_months: dict[str, set[pd.Period]] = {ticker: set() for ticker in tickers}
    for month, members in universe.members.items():
        for ticker in members:
            member_months[ticker].add(month)

    notes = list(universe.notes)
    benchmark_ticker = TOTAL_RETURN_BENCHMARK
    try:
        benchmark = fetcher.fetch_ticker(benchmark_ticker, period=PRICE_PERIOD, use_cache=use_cache)
    except Exception as e:
        benchmark_ticker = get_config().benchmark_ticker
        notes.append(
            f"{TOTAL_RETURN_BENCHMARK} unavailable ({e}); {benchmark_ticker} is used, a price "
            "index: beta-adjusted returns are a little too high for high-beta stocks."
        )
        try:
            benchmark = fetcher.fetch_ticker(
                benchmark_ticker, period=PRICE_PERIOD, use_cache=use_cache
            )
        except Exception as e2:
            raise ValueError(f"No benchmark: {benchmark_ticker} unavailable ({e2})") from e2

    if tickers:
        store.cik(tickers[0], use_cache)  # the ticker list once, before the threads ask

    def run(ticker: str) -> tuple[list[dict[str, Any]], CapCheck]:
        raw = fetcher.fetch_ticker(
            ticker, period=PRICE_PERIOD, use_cache=use_cache, auto_adjust=False
        )
        facts = store.company_facts(ticker, use_cache=use_cache)
        if facts is None:
            raise ValueError("no SEC filings under this ticker (not a US filer, or renamed)")
        info = fetcher.get_ticker_info(ticker, use_cache=use_cache)
        sector = info.get("sector")
        history = FiledHistory(
            facts, split_events(raw), sector if sector and sector != "N/A" else None
        )
        return company_observations(
            ticker,
            raw,
            benchmark,
            benchmark_ticker,
            history,
            finite_float(info.get("market_cap")),
            months,
            member_months[ticker],
            horizons,
            StockScorer(config=config),
            price_scores,
        )

    rows: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    cap_checks: dict[str, CapCheck] = {}
    for ticker, result, error in run_concurrently(run, tickers, workers=workers):
        if error is not None or result is None:
            errors[ticker] = str(error or "no result")
        else:
            rows.extend(result[0])
            cap_checks[ticker] = result[1]
        if progress:
            progress(ticker, error)

    obs = pd.DataFrame(rows)
    if not obs.empty:
        obs = add_factor_composite(obs.sort_values(["month", "ticker"], ignore_index=True))
    return FundamentalsResult(
        universe=universe.label,
        preset=config.name,
        years=universe.years,
        horizons=horizons,
        months=[str(m) for m in months],
        observations=obs,
        errors=errors,
        as_it_was=universe.as_it_was,
        benchmark=benchmark_ticker,
        price_scores=price_scores,
        coverage=coverage_by_year(months, universe.members, obs),
        cap_checks=cap_checks,
        changes_per_year=universe.changes_per_year,
        unmatched_changes=universe.unmatched_changes,
        notes=notes,
    )
