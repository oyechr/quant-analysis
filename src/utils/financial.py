"""
Financial Calculation Utilities

Provides reusable financial calculations and type-safe conversions
used across technical, fundamental, and risk analysis modules.
"""

import math
from typing import Any

import numpy as np
import pandas as pd

from .dataframe_utils import safe_get_dataframe_value

# Financial constants
TRADING_DAYS_PER_YEAR = 252


def to_float(value: Any) -> float:
    """
    Safely convert pandas Scalar/numpy types to Python float

    Args:
        value: Value to convert (Scalar, numpy number, int, float, etc.)

    Returns:
        Python float, or 0.0 if conversion fails
    """
    if isinstance(value, (int, float, np.number)):
        return float(value)
    return 0.0


def finite_float(value: Any, default: float | None = None) -> float | None:
    """
    A value as a float, or `default` when it's missing, not a number, NaN or
    infinite. Use this where a missing value must stay missing; `to_float`
    turns it into 0.0.
    """
    try:
        result = float(value)
    except TypeError, ValueError:
        return default
    return result if math.isfinite(result) else default


def calculate_daily_returns(price_data: pd.DataFrame, column: str = "Close") -> pd.Series:
    """
    Calculate daily returns from price data

    Args:
        price_data: DataFrame with price data
        column: Column name to calculate returns from (default: 'Close')

    Returns:
        Series of daily percentage returns (NaN values dropped)
    """
    return price_data[column].pct_change().dropna()


def annualize_return(daily_return: float, periods: int = TRADING_DAYS_PER_YEAR) -> float:
    """
    Convert daily return to annualized return

    Args:
        daily_return: Daily return rate
        periods: Number of periods per year (default: 252 trading days)

    Returns:
        Annualized return
    """
    return daily_return * periods


def downside_deviation(returns: Any) -> float:
    """
    Target downside deviation (target 0): sqrt(mean(min(r, 0)^2)) over all
    periods, as in the Sortino ratio. Gains count as zero rather than being
    dropped, and the losses aren't centred on their own mean.
    """
    values = np.asarray(returns, dtype=float)
    values = values[~np.isnan(values)]
    if values.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.minimum(values, 0.0) ** 2)))


def annualize_volatility(daily_volatility: float, periods: int = TRADING_DAYS_PER_YEAR) -> float:
    """
    Convert daily volatility to annualized volatility

    Args:
        daily_volatility: Daily standard deviation
        periods: Number of periods per year (default: 252 trading days)

    Returns:
        Annualized volatility (standard deviation)
    """
    return float(daily_volatility * np.sqrt(periods))


def validate_price_data(price_data: pd.DataFrame, column: str = "Close") -> bool:
    """
    Validate that price data has required column and contains data

    Args:
        price_data: DataFrame to validate
        column: Required column name (default: 'Close')

    Returns:
        True if valid, False otherwise
    """
    return price_data is not None and not price_data.empty and column in price_data.columns


def convert_annual_to_daily_rate(annual_rate: float) -> float:
    """
    Convert annual rate to daily rate

    Args:
        annual_rate: Annual rate as a decimal fraction (e.g., 0.04 for 4%),
            matching AnalysisConfig.risk_free_rate

    Returns:
        Daily rate as decimal
    """
    return float((1 + annual_rate) ** (1 / TRADING_DAYS_PER_YEAR) - 1)


def trading_dates(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """
    Convert daily-bar timestamps to tz-naive trading dates.

    Exchange-local stamps keep their local date. UTC stamps (how price caches
    are reloaded) turn exchange-local midnight into the previous evening (Oslo)
    or early morning (New York); shifting by 12h before flooring recovers the
    trading date for exchanges between UTC-12 and UTC+12.
    """
    if index.tz is not None and str(index.tz) == "UTC":
        return (index + pd.Timedelta(hours=12)).tz_localize(None).floor("D")
    if index.tz is not None:
        return index.tz_localize(None).normalize()
    return index.normalize()


def align_daily_returns(stock_returns: pd.Series, benchmark_returns: pd.Series) -> pd.DataFrame:
    """
    Align two daily return series on calendar date.

    Daily bars from different exchanges carry midnight timestamps in their own
    timezone (e.g. Europe/Oslo vs America/New_York), so aligning on the raw
    index yields no overlap. Normalizing to tz-naive dates fixes that.

    See trading_dates() for how cached UTC stamps are handled.

    Returns:
        DataFrame with 'stock' and 'benchmark' columns, rows with gaps dropped
    """

    def _by_date(series: pd.Series) -> pd.Series:
        by_date = series.copy()
        by_date.index = trading_dates(pd.DatetimeIndex(series.index))
        return by_date[~by_date.index.duplicated(keep="last")]

    return pd.DataFrame(
        {"stock": _by_date(stock_returns), "benchmark": _by_date(benchmark_returns)}
    ).dropna()


def calculate_cagr(ending_value: float, beginning_value: float, num_periods: int) -> float:
    """
    Calculate Compound Annual Growth Rate

    Args:
        ending_value: Final value
        beginning_value: Initial value
        num_periods: Number of periods (years)

    Returns:
        CAGR as percentage, or 0.0 if calculation invalid (including a non-positive
        start or end: growth into or out of a loss has no compound rate)
    """
    if (
        ending_value is None
        or beginning_value is None
        or beginning_value <= 0
        or ending_value <= 0
        or num_periods <= 0
    ):
        return 0.0
    return float((pow(ending_value / beginning_value, 1 / num_periods) - 1) * 100)


def calculate_growth_rate(current: float | None, previous: float | None) -> float | None:
    """
    Calculate percentage growth rate between two values

    Args:
        current: Current period value
        previous: Previous period value

    Returns:
        Growth rate as percentage, or None if calculation invalid
    """
    if current is None or previous is None or previous == 0:
        return None
    return ((current - previous) / abs(previous)) * 100


def safe_divide(numerator: float | None, denominator: float | None) -> float | None:
    """
    Safely divide two numbers, returning None on invalid inputs

    Args:
        numerator: Dividend
        denominator: Divisor

    Returns:
        Division result or None if inputs are invalid
    """
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator


# Operating cash flow under the names Yahoo uses for different reporters
OCF_ROWS = (
    "Operating Cash Flow",
    "Cash From Operating Activities",
    "Cash Flowsfromusedin Operating Activities Direct",
    "Total Cash From Operating Activities",
    "Net Cash Provided By Operating Activities",
)


def operating_cash_flow(cash_flow: pd.DataFrame | None, col: int = 0) -> float | None:
    """Operating cash flow in column `col` (0 = latest), or None."""
    for row in OCF_ROWS:
        value = safe_get_dataframe_value(cash_flow, row, col)
        if value is not None:
            return value
    return None


def free_cash_flow(cash_flow: pd.DataFrame | None, col: int = 0) -> float | None:
    """
    Free cash flow in column `col` (0 = latest): Yahoo's "Free Cash Flow" row,
    else operating cash flow minus capex. One rule for the DCF, the FCF yield
    and FCF growth. A zero capex is a value, not a missing one.
    """
    fcf = safe_get_dataframe_value(cash_flow, "Free Cash Flow", col)
    if fcf is not None:
        return fcf
    ocf = operating_cash_flow(cash_flow, col)
    capex = safe_get_dataframe_value(cash_flow, "Capital Expenditure", col)
    if ocf is None or capex is None:
        return None
    return ocf - abs(capex)  # Yahoo reports capex as negative; some sources don't


def calculate_kelly_criterion(price_data: pd.DataFrame) -> dict | None:
    """
    Calculate Kelly Criterion for optimal position sizing

    Kelly% = (Win_Rate × Avg_Win/Avg_Loss - (1 - Win_Rate)) / (Avg_Win/Avg_Loss)

    Or equivalently: Kelly% = W - (1-W)/R
    where W = win rate, R = win/loss ratio (average win / average loss)

    Returns full Kelly and half-Kelly. Both treat the past period's returns as
    the expected ones, so they describe the past, not a position size.
    Based on daily returns — represents theoretical optimal daily allocation.

    Args:
        price_data: DataFrame with 'Close' prices and DatetimeIndex

    Returns:
        Dictionary with Kelly sizing metrics, or None if insufficient data
    """
    if price_data is None or price_data.empty or "Close" not in price_data.columns:
        return None

    daily_returns = price_data["Close"].pct_change().dropna()

    if len(daily_returns) < 30:
        return None

    wins = daily_returns[daily_returns > 0]
    losses = daily_returns[daily_returns < 0]

    if len(wins) == 0 or len(losses) == 0:
        return None

    win_rate = len(wins) / len(daily_returns)
    avg_win = float(wins.mean())
    avg_loss = float(abs(losses.mean()))

    if avg_loss == 0:
        return None

    # Win/loss ratio
    payoff_ratio = avg_win / avg_loss

    # Kelly formula: f* = W - (1-W)/R
    kelly_pct = win_rate - (1 - win_rate) / payoff_ratio

    # Half-Kelly (the usual practical fraction; both assume the past returns continue)
    half_kelly = kelly_pct / 2

    # What the past period looked like (the keys are kept for the JSON)
    if kelly_pct <= 0:
        recommendation = "no_position"
        description = "The past period lost more than it won"
    elif half_kelly < 0.05:
        recommendation = "minimal"
        description = "The past period won slightly more than it lost"
    elif half_kelly < 0.15:
        recommendation = "moderate"
        description = "The past period won moderately more than it lost"
    elif half_kelly < 0.25:
        recommendation = "significant"
        description = "The past period won clearly more than it lost"
    else:
        recommendation = "large"
        description = "The past period won far more than it lost (unlikely to last)"

    return {
        "kelly_pct": kelly_pct * 100,
        "half_kelly_pct": half_kelly * 100,
        "win_rate": win_rate,
        "avg_win_pct": avg_win * 100,
        "avg_loss_pct": avg_loss * 100,
        "payoff_ratio": payoff_ratio,
        "recommendation": recommendation,
        "description": description,
        "total_trades": len(daily_returns),
    }
