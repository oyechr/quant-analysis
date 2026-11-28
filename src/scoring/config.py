"""
Scoring Configuration
Defines weights, thresholds, and scoring parameters for the Composite Scoring Engine
"""

import json
import logging
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .bands import BANDS, MIXED, POOR, SOUND, STRONG, WEAK, band_name

logger = logging.getLogger(__name__)


@dataclass
class DimensionWeight:
    """Weights for each scoring dimension (must sum to 1.0)"""

    technical: float = 0.25
    fundamental: float = 0.30
    risk: float = 0.20
    valuation: float = 0.25

    def __post_init__(self):
        total = self.technical + self.fundamental + self.risk + self.valuation
        if abs(total - 1.0) > 0.01:
            raise ValueError(
                f"Dimension weights must sum to 1.0, got {total:.3f}. "
                f"Current: technical={self.technical}, fundamental={self.fundamental}, "
                f"risk={self.risk}, valuation={self.valuation}"
            )


@dataclass
class SignalThresholds:
    """
    Lower edges of the score bands (see `bands.py`); below `weak` is Poor.

    These are rules of thumb, not calibrated cut-offs. Neither backtest found
    that the bands order later returns: the price-only one (sp100 and OBX,
    2021-2026) nor the one on SEC filings as they were (S&P 500, 2012-2026),
    where the Sound band trailed the benchmark by 3% over 12 months and Weak
    beat it slightly. A band describes the score, not what the stock will do.
    """

    strong: float = 80.0
    sound: float = 65.0
    mixed: float = 50.0
    weak: float = 35.0
    # A band, once recorded, holds until the score passes its edge by this
    # many points (see `get_signal`). 3 is about the 90th percentile of daily
    # score moves; on the score history to 2026-11-23 it removes 27 of 36
    # day-to-day band changes (buffers of 2 and 4 remove 23 and 29).
    buffer: float = 3.0


@dataclass
class TechnicalScoringParams:
    """Parameters for technical dimension scoring"""

    # RSI thresholds
    rsi_oversold: float = 30.0  # Below = bullish signal
    rsi_overbought: float = 70.0  # Above = bearish signal
    rsi_neutral_low: float = 40.0
    rsi_neutral_high: float = 60.0

    # MACD
    macd_weight: float = 0.20

    # Moving average alignment
    ma_weight: float = 0.25

    # ADX trend strength (moderate only changes the label, matching the technical signals)
    adx_moderate_trend: float = 20.0
    adx_strong_trend: float = 25.0
    adx_very_strong: float = 40.0

    # MFI thresholds (similar to RSI)
    mfi_oversold: float = 20.0
    mfi_overbought: float = 80.0


@dataclass
class FundamentalScoringParams:
    """Parameters for fundamental dimension scoring"""

    # Piotroski F-Score thresholds
    f_score_strong: int = 8
    f_score_average: int = 5

    # Altman Z-Score thresholds
    z_score_safe: float = 2.99
    z_score_grey: float = 1.81

    # Growth rate thresholds (percentage)
    revenue_growth_strong: float = 15.0
    revenue_growth_moderate: float = 5.0
    earnings_growth_strong: float = 20.0
    earnings_growth_moderate: float = 5.0

    # Margin thresholds
    gross_margin_excellent: float = 40.0
    gross_margin_good: float = 25.0
    operating_margin_excellent: float = 20.0
    operating_margin_good: float = 10.0

    # ROE thresholds
    roe_excellent: float = 20.0
    roe_good: float = 10.0


@dataclass
class RiskScoringParams:
    """Parameters for risk dimension scoring"""

    # Sharpe ratio thresholds
    sharpe_excellent: float = 2.0
    sharpe_good: float = 1.0
    sharpe_acceptable: float = 0.5

    # Maximum drawdown thresholds (absolute values)
    drawdown_low: float = 0.10  # <10% = low risk
    drawdown_moderate: float = 0.20  # 10-20% = moderate
    drawdown_high: float = 0.35  # 20-35% = high

    # Beta thresholds
    beta_ideal_low: float = 0.7
    beta_ideal_high: float = 1.3

    # Volatility thresholds (annualized)
    volatility_low: float = 0.15
    volatility_moderate: float = 0.25
    volatility_high: float = 0.40


@dataclass
class ValuationScoringParams:
    """Parameters for valuation dimension scoring"""

    # DCF discount thresholds (positive = undervalued)
    dcf_deep_discount: float = -30.0  # >30% below intrinsic = deep value
    dcf_moderate_discount: float = -10.0
    dcf_fair_value_range: float = 10.0  # Within 10% of intrinsic

    # P/E thresholds
    pe_undervalued: float = 15.0
    pe_fair: float = 25.0
    pe_expensive: float = 35.0

    # Peer-relative P/E: when a report carries `peer_valuation` with enough peers,
    # the P/E cutoffs above are rescaled around the peer median (pe_fair maps to
    # the median). With fewer peers the absolute cutoffs apply.
    peer_relative: bool = True
    min_peers: int = 4

    # PEG ratio thresholds
    peg_undervalued: float = 1.0
    peg_fair: float = 2.0

    # FCF yield thresholds
    fcf_yield_attractive: float = 5.0
    fcf_yield_moderate: float = 3.0

    # Dividend sustainability
    div_sustainability_excellent: float = 80.0
    div_sustainability_good: float = 60.0

    # Earnings quality
    earnings_beat_rate_strong: float = 75.0
    earnings_beat_rate_moderate: float = 50.0


@dataclass
class ScoringConfig:
    """
    Complete configuration for the Composite Scoring Engine

    Controls weights, thresholds, and parameters for all scoring dimensions.
    Can be customized per investment style (e.g., value, growth, income).
    """

    name: str = "default"
    weights: DimensionWeight = field(default_factory=DimensionWeight)
    signals: SignalThresholds = field(default_factory=SignalThresholds)
    technical: TechnicalScoringParams = field(default_factory=TechnicalScoringParams)
    fundamental: FundamentalScoringParams = field(default_factory=FundamentalScoringParams)
    risk: RiskScoringParams = field(default_factory=RiskScoringParams)
    valuation: ValuationScoringParams = field(default_factory=ValuationScoringParams)

    def get_signal(self, score: float, previous: str | None = None) -> str:
        """
        The band of a composite score (0-100): Strong, Sound, Mixed, Weak or Poor.

        With `previous` (the band recorded on an earlier day), that band holds
        while the score is within `signals.buffer` points of its range, so a
        score that wavers around an edge doesn't flip the band (and with it an
        Exit or an Add) back and forth.
        """
        raw = self._band(score)
        previous = band_name(previous)
        if previous not in BANDS or previous == raw or self.signals.buffer <= 0:
            return raw
        low, high = self.band_range(previous)
        if low - self.signals.buffer <= score < high + self.signals.buffer:
            return previous
        return raw

    def band_range(self, band: str) -> tuple[float, float]:
        """[low, high) of a band's scores."""
        t = self.signals
        edges = {
            STRONG: (t.strong, math.inf),
            SOUND: (t.sound, t.strong),
            MIXED: (t.mixed, t.sound),
            WEAK: (t.weak, t.mixed),
            POOR: (-math.inf, t.weak),
        }
        return edges[band]

    def band_note(self, score: float, band: str) -> str | None:
        """
        Why `band` was kept for a score outside its range, and where it changes:
        'Sound kept: it turns Mixed below 62'. None when the score is in range.
        """
        raw = self._band(score)
        if raw == band:
            return None
        low, high = self.band_range(band)
        if score < low:
            return f"{band} kept: it turns {raw} below {low - self.signals.buffer:g}"
        return f"{band} kept: it turns {raw} at {high + self.signals.buffer:g}"

    def _band(self, score: float) -> str:
        t = self.signals
        if score >= t.strong:
            return STRONG
        if score >= t.sound:
            return SOUND
        if score >= t.mixed:
            return MIXED
        if score >= t.weak:
            return WEAK
        return POOR

    @classmethod
    def load_from_file(cls, path: Path) -> ScoringConfig:
        """Load scoring configuration from JSON file"""
        if not path.exists():
            logger.info(f"Scoring config not found at {path}, using defaults")
            return cls()

        try:
            with open(path) as f:
                data = json.load(f)

            config = cls(name=data.get("name", path.stem))
            if "weights" in data:
                config.weights = DimensionWeight(**data["weights"])
            if "signals" in data:
                config.signals = SignalThresholds(**data["signals"])
            if "technical" in data:
                config.technical = TechnicalScoringParams(**data["technical"])
            if "fundamental" in data:
                config.fundamental = FundamentalScoringParams(**data["fundamental"])
            if "risk" in data:
                config.risk = RiskScoringParams(**data["risk"])
            if "valuation" in data:
                config.valuation = ValuationScoringParams(**data["valuation"])

            logger.info(f"Loaded scoring configuration from {path}")
            return config

        except Exception as e:
            logger.error(f"Error loading scoring config from {path}: {e}")
            return cls()

    def save_to_file(self, path: Path):
        """Save scoring configuration to JSON file"""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(asdict(self), f, indent=2)
        logger.info(f"Scoring configuration saved to {path}")

    @classmethod
    def value_investor(cls) -> ScoringConfig:
        """Preset: Value-oriented investor (emphasizes fundamentals + valuation)"""
        return cls(
            name="value",
            weights=DimensionWeight(technical=0.10, fundamental=0.35, risk=0.20, valuation=0.35),
        )

    @classmethod
    def growth_investor(cls) -> ScoringConfig:
        """Preset: Growth-oriented investor (emphasizes growth + momentum)"""
        return cls(
            name="growth",
            weights=DimensionWeight(technical=0.30, fundamental=0.35, risk=0.15, valuation=0.20),
        )

    @classmethod
    def income_investor(cls) -> ScoringConfig:
        """Preset: Income-oriented investor (emphasizes dividends + risk)"""
        return cls(
            name="income",
            weights=DimensionWeight(technical=0.10, fundamental=0.25, risk=0.30, valuation=0.35),
        )
