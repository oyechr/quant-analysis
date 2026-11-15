"""
Data Fetcher Module
Handles fetching historical market data from Yahoo Finance
"""

import json
import logging
import random
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import yfinance as yf
from yfinance.exceptions import YFRateLimitError

from .config import get_config
from .utils.files import atomic_write, atomic_write_text, ticker_dir
from .utils.financial import trading_dates
from .utils.serialization import dataframe_to_json_dict, dataframe_to_records, series_to_dataframe

logger = logging.getLogger(__name__)

# Bump when get_ticker_info extracts new fields, so older cached info is refetched
INFO_CACHE_VERSION = 4
# Throttled, Yahoo answers `info` with a near-empty dict instead of an error
MIN_INFO_FIELDS = 5

STATEMENT_KEYS = (
    "income_stmt_quarterly",
    "income_stmt_annual",
    "balance_sheet_quarterly",
    "balance_sheet_annual",
    "cash_flow_quarterly",
    "cash_flow_annual",
)
EARNINGS_KEYS = ("earnings_history", "earnings_dates")
ESTIMATE_KEYS = (
    "earnings_estimate",
    "revenue_estimate",
    "eps_trend",
    "eps_revisions",
    "growth_estimates",
)

# Yahoo's screener returns at most this many rows per request
LISTING_PAGE_SIZE = 250
LISTING_MAX_PAGES = 20

_PRICE_COLUMNS = ("Open", "High", "Low", "Adj Close")


def clean_price_bars(data: pd.DataFrame) -> pd.DataFrame:
    """
    Daily bars with Yahoo's placeholder prices treated as missing.

    Yahoo sometimes returns a zero Open/High/Low (common for funds, which only
    have a NAV). A non-positive price is missing data: such Open/High/Low
    values take the Close, and bars without a positive Close are dropped.
    """
    if data is None or data.empty or "Close" not in data.columns:
        return data
    out = data[pd.to_numeric(data["Close"], errors="coerce") > 0].copy()
    for column in _PRICE_COLUMNS:
        if column in out.columns:
            bad = ~(pd.to_numeric(out[column], errors="coerce") > 0)
            if bad.any():
                out.loc[bad, column] = out.loc[bad, "Close"]
    return out


def adjusted_bars(raw: pd.DataFrame) -> pd.DataFrame:
    """
    Bars fetched with `auto_adjust=False`, adjusted for dividends as well:
    the frame Yahoo serves by default (Open, High, Low and Close scaled by
    Adj Close / Close; no Adj Close column). One download then gives both the
    quoted price, for a market cap, and total returns.
    """
    if raw is None or raw.empty or "Adj Close" not in raw.columns:
        return raw
    ratio = pd.to_numeric(raw["Adj Close"], errors="coerce") / pd.to_numeric(
        raw["Close"], errors="coerce"
    )
    out = raw.drop(columns="Adj Close")
    for column in ("Open", "High", "Low", "Close"):
        if column in out.columns:
            out[column] = out[column] * ratio
    return out


_INTRADAY_INTERVALS = frozenset({"1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h"})


def normalize_bar_index(data: pd.DataFrame, interval: str = "1d") -> pd.DataFrame:
    """
    One index convention for fresh and cached bars.

    Daily and longer bars get tz-naive trading dates: yfinance stamps them at
    exchange-local midnight, and a CSV round trip reloads them in UTC, which
    moves Oslo's 4 Nov to 3 Nov 23:00. Intraday bars keep their time, in UTC.
    """
    if data is None or data.empty or not isinstance(data.index, pd.DatetimeIndex):
        return data
    out = data.copy()
    index = pd.DatetimeIndex(out.index)
    if interval in _INTRADAY_INTERVALS:
        out.index = index.tz_convert("UTC") if index.tz is not None else index.tz_localize("UTC")
    else:
        out.index = trading_dates(index)
    return out


# How long an all-empty statements/earnings/dividends result counts as fresh,
# however long the resource's own TTL
EMPTY_RESULT_TTL_HOURS = 12


def _age_hours(path: Path) -> float:
    return (datetime.now().timestamp() - path.stat().st_mtime) / 3600


def _is_empty(value: Any) -> bool:
    """An empty frame or series, or no value at all."""
    if isinstance(value, (pd.DataFrame, pd.Series)):
        return bool(value.empty)
    return not value


# Retries after Yahoo answers HTTP 429. Waits double from the base and are
# jittered, so worst case a call waits about 2.5-5, 5-10 and 10-20 seconds
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_BASE_SECONDS = 5.0
RATE_LIMIT_MAX_SECONDS = 60.0


class RateLimitBackoff:
    """
    Retry of Yahoo calls that hit a rate limit, with one pause for all threads.

    yfinance raises `YFRateLimitError` on HTTP 429 from price history, info
    and the other quote endpoints (statements come back empty instead, which
    the callers' expired-cache fallback handles). After a 429 every thread
    waits out the same pause before its next request, so concurrent fetches
    don't keep Yahoo's limit tripped. Waits are exponential with equal jitter
    (half fixed, half random), so threads that were throttled together don't
    retry in step.
    """

    def __init__(
        self,
        retries: int = RATE_LIMIT_RETRIES,
        base_seconds: float = RATE_LIMIT_BASE_SECONDS,
        max_seconds: float = RATE_LIMIT_MAX_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.retries = retries
        self.base_seconds = base_seconds
        self.max_seconds = max_seconds
        self._sleep = sleep
        self._clock = clock
        self._rng = rng
        self._lock = threading.Lock()
        self._resume_at = 0.0

    def delay(self, attempt: int) -> float:
        """Wait before retry `attempt + 1` (attempt counts from 0)."""
        ceiling = min(self.max_seconds, self.base_seconds * 2.0**attempt)
        return ceiling / 2 + self._rng() * ceiling / 2

    def call[T](self, fn: Callable[[], T], what: str) -> T:
        """`fn()`, retried on `YFRateLimitError`; the last one is raised."""
        for attempt in range(self.retries + 1):
            self._wait_for_pause()
            try:
                return fn()
            except YFRateLimitError:
                # Even after the last attempt: the next ticker shouldn't go straight in
                wait = self.delay(attempt)
                with self._lock:
                    self._resume_at = max(self._resume_at, self._clock() + wait)
                if attempt == self.retries:
                    raise
                logger.warning(
                    f"Yahoo rate limit on {what}; retrying in {wait:.0f}s "
                    f"({attempt + 1}/{self.retries})"
                )
        raise AssertionError("unreachable")  # pragma: no cover

    def _wait_for_pause(self) -> None:
        with self._lock:
            wait = self._resume_at - self._clock()
        if wait > 0:
            self._sleep(wait)


# Shared by every DataFetcher, since Yahoo's limit is per client, not per fetcher
_yahoo = RateLimitBackoff()


def serialize_statements(frames: dict[str, pd.DataFrame]) -> dict[str, Any]:
    """Statements as the cache and the snapshot archive store them: {date: {row: value}}."""
    return {k: dataframe_to_json_dict(v) if not v.empty else {} for k, v in frames.items()}


def serialize_records(frames: dict[str, pd.DataFrame]) -> dict[str, Any]:
    """Row-shaped frames (earnings, estimates) as lists of records, the index kept as a column."""
    return {k: dataframe_to_records(v) if not v.empty else [] for k, v in frames.items()}


def deserialize_frames(stored: Any, keys: tuple[str, ...]) -> dict[str, pd.DataFrame]:
    """The frames back from either stored shape; a missing key is an empty frame."""
    stored = stored if isinstance(stored, dict) else {}
    return {k: pd.DataFrame(stored.get(k) or {}) for k in keys}


def exchange_listing(region: str, exchange: str) -> list[dict[str, Any]]:
    """
    Every equity Yahoo lists on one exchange, from its screener.

    Args:
        region: Yahoo's region code, e.g. "no"
        exchange: Yahoo's exchange code, e.g. "OSL"

    Returns:
        Yahoo's quote rows (each has a `symbol`), in ticker order
    """
    query = yf.EquityQuery(
        "and",
        [yf.EquityQuery("eq", ["region", region]), yf.EquityQuery("eq", ["exchange", exchange])],
    )
    quotes: list[dict[str, Any]] = []
    for page in range(LISTING_MAX_PAGES):

        def fetch(offset: int = page * LISTING_PAGE_SIZE) -> Any:  # yfinance is untyped
            # Ticker order, so the pages don't shift while they're being read
            return yf.screen(
                query, offset=offset, size=LISTING_PAGE_SIZE, sortField="ticker", sortAsc=True
            )

        result = _yahoo.call(fetch, f"{exchange} listing") or {}
        rows = [q for q in result.get("quotes") or [] if isinstance(q, dict) and q.get("symbol")]
        quotes.extend(rows)
        total = result.get("total")
        if len(rows) < LISTING_PAGE_SIZE or (isinstance(total, int) and len(quotes) >= total):
            break
    return quotes


def is_rate_limit(e: Exception) -> bool:
    """Whether a failed Yahoo call was throttling (HTTP 429)."""
    if isinstance(e, YFRateLimitError):
        return True
    message = str(e).lower()
    return "429" in message or "too many requests" in message or "rate limit" in message


class DataFetcher:
    """Fetches and caches financial market data"""

    def __init__(self, cache_dir: str = "data"):
        """
        Initialize DataFetcher

        Args:
            cache_dir: Directory to store cached data files
        """
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.config = get_config()
        # ticker -> resource -> ISO timestamp of when the data was fetched from the source
        self._fetched_at: dict[str, dict[str, str]] = {}
        self._fetched_at_lock = threading.Lock()

    def _validate_params(
        self, period: str | None, interval: str, start: str | None, end: str | None
    ):
        """
        Validate fetch parameters

        Args:
            period: Period string
            interval: Interval string
            start: Start date string
            end: End date string

        Raises:
            ValueError: If parameters are invalid
        """
        # Validate period
        if period and not self.config.validate_period(period):
            valid_options = sorted(self.config.valid_periods) if self.config.valid_periods else []
            raise ValueError(f"Invalid period '{period}'. Valid options: {valid_options}")

        # Validate interval
        if not self.config.validate_interval(interval):
            valid_options = (
                sorted(self.config.valid_intervals) if self.config.valid_intervals else []
            )
            raise ValueError(f"Invalid interval '{interval}'. Valid options: {valid_options}")

        # Validate date range if provided
        if start and end:
            try:
                start_date = datetime.strptime(start, "%Y-%m-%d")
                end_date = datetime.strptime(end, "%Y-%m-%d")

                if start_date >= end_date:
                    raise ValueError(f"Start date '{start}' must be before end date '{end}'")

                if end_date > datetime.now():
                    logger.warning(f"End date '{end}' is in the future, using current date instead")

            except ValueError as e:
                if "does not match format" in str(e):
                    raise ValueError(
                        f"Invalid date format. Use YYYY-MM-DD. Got start='{start}', end='{end}'"
                    ) from e
                raise

    def fetch_ticker(
        self,
        ticker: str,
        start: str | None = None,
        end: str | None = None,
        period: str = "1y",
        interval: str = "1d",
        use_cache: bool = True,
        auto_adjust: bool = True,
    ) -> pd.DataFrame:
        """
        Fetch historical data for a single ticker

        Args:
            ticker: Stock ticker symbol (e.g., 'AAPL', 'MSFT')
            start: Start date (YYYY-MM-DD format)
            end: End date (YYYY-MM-DD format)
            period: Period to fetch (1d, 5d, 1mo, 3mo, 6mo, 1y, 2y, 5y, 10y, ytd, max)
            interval: Data interval (1m, 2m, 5m, 15m, 30m, 60m, 90m, 1h, 1d, 5d, 1wk, 1mo, 3mo)
            use_cache: Whether to use cached data if available
            auto_adjust: True (the default) for prices adjusted for splits and
                dividends, which give total returns. False for the prices as
                Yahoo quotes them, adjusted for splits only, with the fully
                adjusted close in an extra "Adj Close" column (see
                `adjusted_bars`). A past market cap needs these: a
                dividend-adjusted price times the shares of the day is too low.
                Cached in its own file.

        Returns:
            DataFrame with columns: Open, High, Low, Close, Volume, Dividends,
            Stock Splits (and Adj Close without auto_adjust)

        Raises:
            ValueError: If ticker is invalid or parameters are incorrect
            ConnectionError: If network request fails
            RuntimeError: If Yahoo Finance API returns an error
        """
        ticker = ticker.upper()

        # Validate parameters
        self._validate_params(period, interval, start, end)

        cache_file = self._get_cache_filename(ticker, start, end, period, interval, auto_adjust)

        # Check cache. Invalid symbols are caught below when history() comes back empty.
        if use_cache and self._is_fresh(cache_file, "prices"):
            cached = self._load_price_cache(cache_file, interval)
            if cached is not None:
                return cached

        # Fetch from Yahoo Finance
        logger.info(f"Fetching data for {ticker} from Yahoo Finance")
        # Only passed when asked for, so the default request is yfinance's own
        adjust: dict[str, Any] = {} if auto_adjust else {"auto_adjust": False}

        def history() -> Any:  # yfinance is untyped
            stock = yf.Ticker(ticker)
            if start and end:
                return stock.history(start=start, end=end, interval=interval, **adjust)
            return stock.history(period=period, interval=interval, **adjust)

        try:
            data = _yahoo.call(history, f"{ticker} prices")
            data = normalize_bar_index(clean_price_bars(data), interval)
            if data.empty:
                raise ValueError(
                    f"No data returned for ticker {ticker}. "
                    f"This may indicate an invalid ticker, delisted stock, "
                    f"or no data available for the specified period/interval."
                )

            self._record_fetch(ticker, "prices", datetime.now())

            # Save to cache
            try:
                atomic_write(cache_file, lambda tmp: data.to_csv(tmp))
                logger.info(f"Cached data saved to {cache_file}")
            except PermissionError:
                logger.warning(f"Permission denied writing cache to {cache_file}")
            except OSError as e:
                logger.warning(f"Failed to write cache: {e}")

            return data

        except Exception as e:
            # Network trouble or rate limiting: an expired cache beats no data.
            # yfinance often reports connection failures as an empty history
            # ("possibly delisted"), so the empty-data ValueError gets the same fallback.
            stale = self._load_price_cache(cache_file, interval) if cache_file.exists() else None
            if stale is not None:
                logger.warning(f"Fetch failed for {ticker} ({e}); using expired cache")
                return stale
            if isinstance(e, ValueError):
                raise
            raise self._fetch_error(ticker, e) from e

    @staticmethod
    def _fetch_error(ticker: str, e: Exception) -> Exception:
        """Translate a failed price fetch into a descriptive exception."""
        error_msg = str(e).lower()
        if isinstance(e, ConnectionError):
            logger.error(f"Network error fetching {ticker}: {e}")
            return ConnectionError(
                f"Failed to connect to Yahoo Finance for {ticker}. Check your internet connection."
            )
        if "404" in error_msg or "not found" in error_msg:
            return ValueError(f"Ticker '{ticker}' not found. Verify the symbol is correct.")
        if "timeout" in error_msg:
            return ConnectionError(
                f"Request timeout for {ticker}. Yahoo Finance may be slow or unreachable."
            )
        if is_rate_limit(e):
            return RuntimeError(
                "Yahoo Finance rate limit exceeded. Please wait a few minutes before retrying."
            )
        logger.error(f"Unexpected error fetching {ticker}: {e}")
        return RuntimeError(f"Failed to fetch data for {ticker}: {e}")

    def get_ticker_info(self, ticker: str, use_cache: bool = True) -> dict[str, Any]:
        """
        Get detailed information about a ticker

        Args:
            ticker: Stock ticker symbol
            use_cache: Whether to use cached data

        Returns:
            Dictionary with ticker metadata (empty dict if fetch fails)

        Note:
            Returns empty dict on failure rather than raising exception
            to allow other report sections to continue
        """
        ticker = ticker.upper()
        cache_file = self._get_cache_file_path(ticker, "info.json")

        # Check cache (info saved with an older field set is refetched)
        if use_cache:
            cached = self._load_json_cache(cache_file)
            if isinstance(cached, dict) and cached.get("cache_version") == INFO_CACHE_VERSION:
                logger.info(f"Loaded cached ticker info for {ticker}")
                return cached

        try:
            # A new Ticker per attempt: a failed .info marks it as fetched
            info = _yahoo.call(lambda: yf.Ticker(ticker).info, f"{ticker} info")

            # Validate we got meaningful data (callers decide whether it matters:
            # a delisted name in a Yahoo peer list shouldn't warn). Throttled,
            # Yahoo answers with a near-empty dict, so an expired cache wins.
            if not info or len(info) < MIN_INFO_FIELDS:
                stale = self._load_json_cache(cache_file, ignore_ttl=True)
                if stale:
                    logger.warning(f"Info for {ticker} came back nearly empty; using expired cache")
                    return dict(stale)
                logger.info(
                    f"Minimal or no information returned for {ticker}. "
                    f"Ticker may be invalid or delisted."
                )
                return {}

            # Extract comprehensive fields
            result = {
                "cache_version": INFO_CACHE_VERSION,
                "symbol": ticker,
                "name": info.get("longName", "N/A"),
                # EQUITY, ETF, MUTUALFUND, ...: funds have no statements to vet
                "quote_type": info.get("quoteType"),
                "sector": info.get("sector", "N/A"),
                "industry": info.get("industry", "N/A"),
                "country": info.get("country"),
                # Yahoo's slugs for yf.Sector / yf.Industry (e.g. "consumer-electronics")
                "sector_key": info.get("sectorKey"),
                "industry_key": info.get("industryKey"),
                "market_cap": info.get("marketCap", None),
                "currency": info.get("currency", "USD"),
                # Statements can be in another currency than the listing (EQNR.OL
                # trades in NOK, reports in USD)
                "financial_currency": info.get("financialCurrency"),
                "exchange": info.get("exchange", "N/A"),
                "website": info.get("website", "N/A"),
                # Valuation metrics
                "pe_ratio": info.get("trailingPE", None),
                "forward_pe": info.get("forwardPE", None),
                "peg_ratio": info.get("pegRatio", None),
                "price_to_book": info.get("priceToBook", None),
                "price_to_sales": info.get("priceToSalesTrailing12Months", None),
                "ev_to_ebitda": info.get("enterpriseToEbitda", None),
                "enterprise_value": info.get("enterpriseValue", None),
                "current_price": info.get("currentPrice") or info.get("regularMarketPrice"),
                "shares_outstanding": info.get("sharesOutstanding", None),
                "free_cashflow": info.get("freeCashflow", None),
                # Profitability
                "profit_margin": info.get("profitMargins", None),
                "operating_margin": info.get("operatingMargins", None),
                "roe": info.get("returnOnEquity", None),
                "roa": info.get("returnOnAssets", None),
                # Financial health
                "debt_to_equity": info.get("debtToEquity", None),
                "current_ratio": info.get("currentRatio", None),
                "quick_ratio": info.get("quickRatio", None),
                # Dividends
                "dividend_yield": info.get("dividendYield", None),
                "payout_ratio": info.get("payoutRatio", None),
                # Other
                "beta": info.get("beta", None),
                "52w_high": info.get("fiftyTwoWeekHigh", None),
                "52w_low": info.get("fiftyTwoWeekLow", None),
                "avg_volume": info.get("averageVolume", None),
                # Analyst consensus (price targets are in the listing currency)
                "target_mean_price": info.get("targetMeanPrice"),
                "target_median_price": info.get("targetMedianPrice"),
                "target_low_price": info.get("targetLowPrice"),
                "target_high_price": info.get("targetHighPrice"),
                "analyst_count": info.get("numberOfAnalystOpinions"),
                "recommendation_mean": info.get("recommendationMean"),  # 1 = strong buy, 5 = sell
                "recommendation_key": info.get("recommendationKey"),
            }

            # Cache the result
            try:
                self._save_json_cache(cache_file, result)
            except (PermissionError, OSError) as e:
                logger.warning(f"Failed to cache ticker info for {ticker}: {e}")

            return result

        except Exception as e:
            stale = self._load_json_cache(cache_file, ignore_ttl=True)
            if stale is not None:
                logger.warning(f"Fetch of info failed for {ticker} ({e}); using expired cache")
                return dict(stale)
            logger.error(f"Error fetching info for {ticker}: {e}")
            logger.info("Returning empty dict to allow other sections to continue")
            return {}

    def get_raw_info(self, ticker: str) -> dict[str, Any]:
        """
        Yahoo's whole `info` dict, as served now (never cached).

        `get_ticker_info` keeps the fields the analysis reads; the snapshot
        archive keeps everything, since a field nobody reads today can't be
        fetched for a past date later.

        Returns:
            The dict, or {} when Yahoo has next to nothing for the symbol

        Raises:
            YFRateLimitError: still throttled after the retries
            Exception: any other failed fetch
        """
        ticker = ticker.upper()
        info = _yahoo.call(lambda: yf.Ticker(ticker).info, f"{ticker} info")
        if not isinstance(info, dict) or len(info) < MIN_INFO_FIELDS:
            return {}
        return dict(info)

    def fetch_fundamentals(self, ticker: str, use_cache: bool = True) -> dict[str, pd.DataFrame]:
        """
        Fetch fundamental financial statements

        Args:
            ticker: Stock ticker symbol
            use_cache: Whether to use cached data

        Returns:
            Dictionary with keys: 'income_stmt', 'balance_sheet', 'cash_flow'
            Each containing quarterly and annual DataFrames
        """

        def fetch_fn(stock):
            return {
                "income_stmt_quarterly": stock.quarterly_income_stmt,
                "income_stmt_annual": stock.income_stmt,
                "balance_sheet_quarterly": stock.quarterly_balance_sheet,
                "balance_sheet_annual": stock.balance_sheet,
                "cash_flow_quarterly": stock.quarterly_cashflow,
                "cash_flow_annual": stock.cashflow,
            }

        return self._fetch_resource(
            ticker=ticker,
            resource_name="fundamentals",
            cache_filename="fundamentals.json",
            fetch_fn=fetch_fn,
            serialize_fn=serialize_statements,
            deserialize_fn=lambda c: deserialize_frames(c, STATEMENT_KEYS),
            empty_result={k: pd.DataFrame() for k in STATEMENT_KEYS},
            use_cache=use_cache,
        )

    def get_industry_peers(self, industry_key: str, use_cache: bool = True) -> list[str]:
        """
        Yahoo's leading companies in an industry (yf.Industry(key).top_companies).

        Args:
            industry_key: Yahoo industry slug, e.g. "consumer-electronics"
                (``get_ticker_info(...)["industry_key"]``)
            use_cache: Whether to use cached data

        Returns:
            Ticker symbols in Yahoo's order (largest first); [] if unavailable
        """
        return self._peer_group("industry", industry_key, use_cache)

    def get_sector_peers(self, sector_key: str, use_cache: bool = True) -> list[str]:
        """
        Yahoo's leading companies in a sector (yf.Sector(key).top_companies).

        Args:
            sector_key: Yahoo sector slug, e.g. "technology"
                (``get_ticker_info(...)["sector_key"]``)
            use_cache: Whether to use cached data

        Returns:
            Ticker symbols in Yahoo's order (largest first); [] if unavailable
        """
        return self._peer_group("sector", sector_key, use_cache)

    def _peer_group(self, kind: str, key: str, use_cache: bool) -> list[str]:
        """
        Fetch and cache a Yahoo industry/sector company list.

        Cached in <cache_dir>/_peer_groups/cache/<kind>-<key>.json for the
        "industry" TTL; falls back to an expired cache, then to [], on failure.
        """
        # Not a ticker, so not through ticker_dir (no symbol starts with "_")
        cache_dir = self.cache_dir / "_peer_groups" / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / f"{kind}-{key}.json"
        if use_cache and self._is_fresh(cache_file, "industry"):
            cached = self._load_json_cache(cache_file, ignore_ttl=True)
            if isinstance(cached, dict):
                return [str(t) for t in cached.get("tickers", [])]

        try:

            def top_companies() -> Any:  # yfinance is untyped
                group = yf.Industry(key) if kind == "industry" else yf.Sector(key)
                return group.top_companies

            top = _yahoo.call(top_companies, f"{kind} {key}")
            if top is None or top.empty:
                raise ValueError(f"no companies listed for {kind} {key!r}")
            symbols = top["symbol"] if "symbol" in top.columns else top.index
            tickers = [str(t).upper() for t in symbols if str(t).strip()]
            self._save_json_cache(cache_file, {kind: key, "tickers": tickers})
            return tickers
        except Exception as e:
            stale = self._load_json_cache(cache_file, ignore_ttl=True)
            if isinstance(stale, dict):
                logger.warning(f"{kind} lookup failed for {key} ({e}); using expired cache")
                return [str(t) for t in stale.get("tickers", [])]
            logger.warning(f"{kind} lookup failed for {key}: {e}")
            return []

    def latest_close(self, symbol: str, use_cache: bool = True) -> float | None:
        """Most recent close for a symbol (e.g. an FX pair like USDNOK=X), or None."""
        try:
            prices = self.fetch_ticker(symbol, period="1mo", use_cache=use_cache)
        except Exception as e:
            logger.warning(f"No price for {symbol}: {e}")
            return None
        if prices is None or prices.empty or "Close" not in prices.columns:
            return None
        closes = prices["Close"].dropna()
        return float(closes.iloc[-1]) if not closes.empty else None

    def fetch_earnings(self, ticker: str, use_cache: bool = True) -> dict[str, pd.DataFrame]:
        """
        Fetch earnings history and upcoming earnings dates

        Args:
            ticker: Stock ticker symbol
            use_cache: Whether to use cached data

        Returns:
            Dictionary with 'earnings_history' and 'earnings_dates' DataFrames
        """

        def fetch_fn(stock):
            return {
                "earnings_history": (
                    stock.earnings_history if hasattr(stock, "earnings_history") else pd.DataFrame()
                ),
                "earnings_dates": (
                    stock.earnings_dates if hasattr(stock, "earnings_dates") else pd.DataFrame()
                ),
            }

        return self._fetch_resource(
            ticker=ticker,
            resource_name="earnings",
            cache_filename="earnings.json",
            fetch_fn=fetch_fn,
            serialize_fn=serialize_records,
            deserialize_fn=lambda c: deserialize_frames(c, EARNINGS_KEYS),
            empty_result={k: pd.DataFrame() for k in EARNINGS_KEYS},
            use_cache=use_cache,
        )

    def fetch_estimates(self, ticker: str, use_cache: bool = True) -> dict[str, pd.DataFrame]:
        """
        Fetch the analyst consensus: EPS and revenue estimates, the EPS trend
        (the estimate 7 to 90 days ago), revisions and growth estimates

        Yahoo serves only today's consensus, so the snapshot archive is the
        only record of what it was. Thin or empty for small listings.

        Args:
            ticker: Stock ticker symbol
            use_cache: Whether to use cached data

        Returns:
            Dictionary with one DataFrame per ESTIMATE_KEYS entry, a row per period
        """

        def fetch_fn(stock):
            frames = {key: getattr(stock, key, None) for key in ESTIMATE_KEYS}
            return {
                key: frame if isinstance(frame, pd.DataFrame) else pd.DataFrame()
                for key, frame in frames.items()
            }

        return self._fetch_resource(
            ticker=ticker,
            resource_name="estimates",
            cache_filename="estimates.json",
            fetch_fn=fetch_fn,
            serialize_fn=serialize_records,
            deserialize_fn=lambda c: deserialize_frames(c, ESTIMATE_KEYS),
            empty_result={k: pd.DataFrame() for k in ESTIMATE_KEYS},
            use_cache=use_cache,
        )

    def fetch_institutional_holders(
        self, ticker: str, use_cache: bool = True
    ) -> dict[str, pd.DataFrame]:
        """
        Fetch institutional and mutual fund holders

        Args:
            ticker: Stock ticker symbol
            use_cache: Whether to use cached data

        Returns:
            Dictionary with 'institutional_holders' and 'mutualfund_holders'
        """
        keys = ["institutional_holders", "mutualfund_holders"]

        def fetch_fn(stock):
            return {
                "institutional_holders": stock.institutional_holders,
                "mutualfund_holders": stock.mutualfund_holders,
            }

        return self._fetch_resource(
            ticker=ticker,
            resource_name="holders",
            cache_filename="holders.json",
            fetch_fn=fetch_fn,
            serialize_fn=lambda r: {
                k: dataframe_to_records(v, preserve_index=False) if not v.empty else []
                for k, v in r.items()
            },
            deserialize_fn=lambda c: {k: pd.DataFrame(c.get(k, {})) for k in keys},
            empty_result={k: pd.DataFrame() for k in keys},
            use_cache=use_cache,
        )

    def fetch_dividends(self, ticker: str, use_cache: bool = True) -> dict[str, pd.DataFrame]:
        """
        Fetch dividend and stock split history

        Args:
            ticker: Stock ticker symbol
            use_cache: Whether to use cached data

        Returns:
            Dictionary with 'dividends', 'splits', and 'actions' DataFrames
        """
        keys = ["dividends", "splits", "actions"]

        def fetch_fn(stock: yf.Ticker) -> dict[str, pd.DataFrame]:
            # Get data and convert Series to DataFrame if needed
            dividends_data = getattr(stock, "dividends", pd.Series())
            splits_data = getattr(stock, "splits", pd.Series())
            actions_data = getattr(stock, "actions", pd.DataFrame())

            # Convert Series to DataFrame using utility
            dividends_df = (
                series_to_dataframe(dividends_data, "Dividends", "Date")
                if isinstance(dividends_data, pd.Series)
                else pd.DataFrame()
            )
            splits_df = (
                series_to_dataframe(splits_data, "Stock Splits", "Date")
                if isinstance(splits_data, pd.Series)
                else pd.DataFrame()
            )

            if not isinstance(actions_data, pd.DataFrame):
                actions_df = pd.DataFrame()
            else:
                actions_df = actions_data
                if not actions_df.empty:
                    actions_df.index.name = "Date"

            return {"dividends": dividends_df, "splits": splits_df, "actions": actions_df}

        return self._fetch_resource(
            ticker=ticker,
            resource_name="dividends",
            cache_filename="dividends.json",
            fetch_fn=fetch_fn,
            serialize_fn=lambda r: {
                k: dataframe_to_records(v) if not v.empty else [] for k, v in r.items()
            },
            deserialize_fn=lambda c: {k: pd.DataFrame(c.get(k, {})) for k in keys},
            empty_result={k: pd.DataFrame() for k in keys},
            use_cache=use_cache,
        )

    def fetch_analyst_ratings(self, ticker: str, use_cache: bool = True) -> dict[str, pd.DataFrame]:
        """
        Fetch analyst recommendations and price targets

        Args:
            ticker: Stock ticker symbol
            use_cache: Whether to use cached data

        Returns:
            Dictionary with 'recommendations' and 'upgrades_downgrades' DataFrames
        """
        keys = ["recommendations", "upgrades_downgrades"]

        def fetch_fn(stock):
            recommendations_data = getattr(stock, "recommendations", None)
            upgrades_data = getattr(stock, "upgrades_downgrades", None)
            return {
                "recommendations": (
                    recommendations_data
                    if isinstance(recommendations_data, pd.DataFrame)
                    else pd.DataFrame()
                ),
                "upgrades_downgrades": (
                    upgrades_data if isinstance(upgrades_data, pd.DataFrame) else pd.DataFrame()
                ),
            }

        return self._fetch_resource(
            ticker=ticker,
            resource_name="analyst ratings",
            cache_filename="analyst_ratings.json",
            fetch_fn=fetch_fn,
            serialize_fn=lambda r: {
                k: dataframe_to_records(v) if not v.empty else [] for k, v in r.items()
            },
            deserialize_fn=lambda c: {k: pd.DataFrame(c.get(k, {})) for k in keys},
            empty_result={k: pd.DataFrame() for k in keys},
            use_cache=use_cache,
        )

    def fetch_news(
        self,
        ticker: str,
        use_cache: bool = False,  # News is time-sensitive, default to fresh
    ) -> list[dict[str, Any]]:
        """
        Fetch recent news articles for a ticker

        Args:
            ticker: Stock ticker symbol
            use_cache: Whether to use cached data (default False for time-sensitive news)

        Returns:
            List of news article dictionaries with title, publisher, link, etc.
        """
        ticker = ticker.upper()
        cache_file = self._get_cache_file_path(ticker, "news.json")

        # Check cache
        if use_cache:
            cached = self._load_json_cache(cache_file)
            if isinstance(cached, list):
                return cached

        try:
            logger.info(f"Fetching news for {ticker}")
            news_data = _yahoo.call(
                lambda: getattr(yf.Ticker(ticker), "news", []), f"{ticker} news"
            )
            news = news_data if isinstance(news_data, list) else []

            # Cache the result
            self._save_json_cache(cache_file, news)

            return news

        except Exception as e:
            # News is optional context; the report is complete without it
            logger.warning(f"News unavailable for {ticker}: {e}")
            return []

    # ==================== Cache Helper Methods ====================

    def _get_cache_file_path(self, ticker: str, filename: str) -> Path:
        """
        Get cache file path and ensure directory exists

        Args:
            ticker: Stock ticker symbol
            filename: Name of cache file (e.g., 'info.json', 'fundamentals.json')

        Returns:
            Path object for the cache file
        """
        cache_dir = ticker_dir(self.cache_dir, ticker) / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir / filename

    def _is_fresh(self, cache_path: Path, resource: str) -> bool:
        """
        Whether a cache file exists and is younger than the resource's TTL.

        TTLs come from AnalysisConfig.cache_ttl_hours; resources without a TTL
        (or with TTL <= 0) never expire.
        """
        if not cache_path.exists():
            return False
        ttl_hours = (self.config.cache_ttl_hours or {}).get(resource, 0)
        if ttl_hours <= 0:
            return True
        age_hours = (datetime.now().timestamp() - cache_path.stat().st_mtime) / 3600
        if age_hours >= ttl_hours:
            logger.info(f"Cache expired ({age_hours:.0f}h old, TTL {ttl_hours:.0f}h): {cache_path}")
            return False
        return True

    def _record_fetch(self, ticker: str, resource: str, when: datetime) -> None:
        """Remember when a resource's data was pulled from the source (for freshness reporting)."""
        with self._fetched_at_lock:
            self._fetched_at.setdefault(ticker.upper(), {})[resource] = when.isoformat(
                timespec="seconds"
            )

    def freshness(self, ticker: str) -> dict[str, str]:
        """
        When each resource used for a ticker was fetched from the source.

        Returns:
            Mapping of resource name (prices, info, fundamentals, ...) to ISO timestamp.
            Cached data reports the cache file's write time.
        """
        with self._fetched_at_lock:
            return dict(self._fetched_at.get(ticker.upper(), {}))

    def _load_price_cache(self, cache_file: Path, interval: str = "1d") -> pd.DataFrame | None:
        """Load a cached price CSV, recording its age. Returns None if unreadable."""
        try:
            logger.info(f"Loading cached prices from {cache_file}")
            df = pd.read_csv(cache_file, index_col=0)
            # utc=True parses both plain dates and older caches with mixed
            # exchange offsets (DST); normalize_bar_index then recovers the dates
            df.index = pd.to_datetime(df.index, utc=True)
            ticker = cache_file.parent.parent.name
            self._record_fetch(ticker, "prices", datetime.fromtimestamp(cache_file.stat().st_mtime))
            return normalize_bar_index(clean_price_bars(df), interval)
        except Exception as e:
            logger.warning(f"Failed to load price cache {cache_file}: {e}")
            return None

    def _load_json_cache(self, cache_path: Path, ignore_ttl: bool = False) -> Any | None:
        """
        Load data from JSON cache file if it exists and has not expired

        The TTL key is the cache file stem (info.json -> "info").

        Args:
            cache_path: Path to cache file
            ignore_ttl: Return expired data too (fallback when a fresh fetch fails)

        Returns:
            Cached data or None if cache doesn't exist, is expired, or is invalid
        """
        if not cache_path.exists():
            return None
        if not ignore_ttl and not self._is_fresh(cache_path, cache_path.stem):
            return None

        try:
            logger.info(f"Loading from cache: {cache_path}")
            with open(cache_path) as f:
                data = json.load(f)
            self._record_fetch(
                cache_path.parent.parent.name,
                cache_path.stem,
                datetime.fromtimestamp(cache_path.stat().st_mtime),
            )
            return data
        except json.JSONDecodeError as e:
            logger.warning(f"Invalid JSON in cache file {cache_path}: {e}")
            logger.info("Cache will be regenerated")
            return None
        except PermissionError:
            logger.warning(f"Permission denied reading cache: {cache_path}")
            return None
        except OSError as e:
            logger.warning(f"OS error reading cache {cache_path}: {e}")
            return None

    def _save_json_cache(self, cache_path: Path, data: Any) -> None:
        """
        Save data to JSON cache file with error handling

        Args:
            cache_path: Path to cache file
            data: Data to cache (must be JSON-serializable)

        Note:
            Logs warnings on failure but does not raise exceptions
            to avoid breaking the main fetch operations
        """
        self._record_fetch(cache_path.parent.parent.name, cache_path.stem, datetime.now())
        try:
            atomic_write_text(cache_path, json.dumps(data, indent=2, default=str))
            logger.info(f"Saved to cache: {cache_path}")
        except PermissionError:
            logger.warning(f"Permission denied writing cache to {cache_path}")
        except OSError as e:
            logger.warning(f"OS error saving cache to {cache_path}: {e}")
        except TypeError as e:
            logger.warning(f"Data not JSON-serializable for {cache_path}: {e}")

    # ==================== Fetch Template ====================

    def _fetch_resource(
        self,
        ticker: str,
        resource_name: str,
        cache_filename: str,
        fetch_fn: Callable[[yf.Ticker], dict[str, pd.DataFrame]],
        serialize_fn: Callable[[dict[str, pd.DataFrame]], Any],
        deserialize_fn: Callable[[Any], dict[str, pd.DataFrame]],
        empty_result: dict[str, pd.DataFrame],
        use_cache: bool = True,
    ) -> dict[str, pd.DataFrame]:
        """
        Generic template for fetching and caching financial data resources

        Args:
            ticker: Stock ticker symbol
            resource_name: Human-readable name for logging
            cache_filename: Cache file name (e.g., 'fundamentals.json')
            fetch_fn: Function that fetches data from yfinance Ticker
            serialize_fn: Function to serialize data for caching
            deserialize_fn: Function to deserialize cached data
            empty_result: Default empty result on failure
            use_cache: Whether to use cached data

        Returns:
            Dictionary with fetched data
        """
        ticker = ticker.upper()
        cache_file = self._get_cache_file_path(ticker, cache_filename)

        # Check cache. An all-empty result is often a throttled fetch rather
        # than a company without statements, so it's only trusted briefly.
        if use_cache:
            cached = self._load_json_cache(cache_file)
            if cached is not None and not (
                isinstance(cached, dict)
                and not any(cached.values())
                and _age_hours(cache_file) >= EMPTY_RESULT_TTL_HOURS
            ):
                return deserialize_fn(cached)

        try:
            logger.info(f"Fetching {resource_name} for {ticker}")
            fetched = _yahoo.call(lambda: fetch_fn(yf.Ticker(ticker)), f"{ticker} {resource_name}")
            # yfinance returns None instead of an empty frame for some resources
            # (earnings dates of funds and new listings)
            result = {
                k: v if v is not None else empty_result.get(k, pd.DataFrame())
                for k, v in fetched.items()
            }
            # yfinance hides most failures (throttling included) behind empty
            # frames. Empty everywhere while the cache has data is a failed
            # refresh, not news: keep the old file, so its age shows as stale.
            if all(_is_empty(v) for v in result.values()):
                stale = self._load_json_cache(cache_file, ignore_ttl=True)
                if isinstance(stale, dict) and any(stale.values()):
                    logger.warning(
                        f"{resource_name.capitalize()} for {ticker} came back empty; "
                        "using expired cache"
                    )
                    return deserialize_fn(stale)
            cache_data = serialize_fn(result)
            self._save_json_cache(cache_file, cache_data)
            return result

        except Exception as e:
            stale = self._load_json_cache(cache_file, ignore_ttl=True)
            if stale is not None:
                logger.warning(
                    f"Fetch of {resource_name} failed for {ticker} ({e}); using expired cache"
                )
                return deserialize_fn(stale)
            logger.error(f"Error fetching {resource_name} for {ticker}: {e}")
            return empty_result

    # ==================== Legacy Methods ====================

    def _get_cache_filename(
        self,
        ticker: str,
        start: str | None,
        end: str | None,
        period: str,
        interval: str,
        auto_adjust: bool = True,
    ) -> Path:
        """Generate cache filename based on parameters (for CSV price data)"""
        # Create cache subdirectory
        cache_dir = ticker_dir(self.cache_dir, ticker) / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)

        span = f"{start}_{end}" if start and end else period
        suffix = "" if auto_adjust else "_raw"
        return cache_dir / f"prices_{span}_{interval}{suffix}.csv"
