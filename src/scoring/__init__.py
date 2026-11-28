"""Composite Scoring Engine for stock analysis"""

from .bands import BAND_NOTE, BANDS, HIGH_BANDS, LOW_BANDS, band_name
from .config import ScoringConfig
from .dimensions import (
    FundamentalScorer,
    RiskScorer,
    TechnicalScorer,
    ValuationScorer,
)
from .scorer import StockScorer, format_score_table
from .trade_levels import TradeLevelsResult, compute_trade_levels_from_report

__all__ = [
    "BAND_NOTE",
    "BANDS",
    "HIGH_BANDS",
    "LOW_BANDS",
    "band_name",
    "StockScorer",
    "format_score_table",
    "ScoringConfig",
    "TechnicalScorer",
    "FundamentalScorer",
    "RiskScorer",
    "ValuationScorer",
    "TradeLevelsResult",
    "compute_trade_levels_from_report",
]
