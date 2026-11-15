"""
Backtests: how well the signals predicted the following months. The price
signals on any universe (`run_backtest`), and the fundamental ones on US
filers from their SEC filings as they were (`run_fundamentals_backtest`).
"""

from .decision import summarize_fundamentals
from .engine import (
    DEFAULT_HORIZONS,
    SIGNALS,
    BacktestResult,
    backtest_months,
    history_period,
    run_backtest,
)
from .fundamentals import (
    FUNDAMENTAL_HORIZONS,
    FundamentalsResult,
    PastUniverse,
    past_universe,
    run_fundamentals_backtest,
)
from .render import (
    backtest_to_dict,
    fundamentals_to_dict,
    render_markdown,
    render_text,
    save_backtest,
)
from .stats import (
    band_table,
    mean_ci,
    monthly_ic,
    monthly_spread,
    newey_west_se,
    rank_ic,
    summarize,
)

__all__ = [
    "DEFAULT_HORIZONS",
    "FUNDAMENTAL_HORIZONS",
    "SIGNALS",
    "BacktestResult",
    "FundamentalsResult",
    "PastUniverse",
    "backtest_months",
    "backtest_to_dict",
    "band_table",
    "fundamentals_to_dict",
    "history_period",
    "mean_ci",
    "monthly_ic",
    "monthly_spread",
    "newey_west_se",
    "past_universe",
    "rank_ic",
    "render_markdown",
    "render_text",
    "run_backtest",
    "run_fundamentals_backtest",
    "save_backtest",
    "summarize",
    "summarize_fundamentals",
]
