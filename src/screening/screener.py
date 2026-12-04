"""
Two-stage stock screener

Stage 1 (cheap, whole universe): company info per ticker, the filters (they
read only the info), then one year of prices for what passed, and a
cross-sectional rank with the multi-factor model (value, quality, momentum,
low volatility).

Stage 2 (expensive, top N only): the full analysis pipeline and composite
score for the best factor-ranked candidates. Stage-1 data lands in the cache,
so stage 2 reuses it instead of downloading prices again.
"""

import json
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from ..data_fetcher import DataFetcher
from ..discovery.factor_ranking import FactorRanker, FactorScore, FactorWeights
from ..pipeline import AnalysisOptions, analyze_ticker
from ..scoring.scorer import ScoringResult
from ..utils.concurrency import DEFAULT_WORKERS, run_concurrently
from ..utils.files import atomic_write_text
from ..utils.fx import conversion_rate, major_currency
from ..utils.toon_serializer import report_to_toon

logger = logging.getLogger(__name__)

# Stage-1 price window. Matches the pipeline's technical/fundamental period so the
# cached file is reused in stage 2. Gives an ~11-minus-1-month momentum window.
STAGE1_PERIOD = "1y"

ProgressFn = Callable[[str, int, int], None]


@dataclass(frozen=True)
class ScreenFilters:
    """
    Universe filters applied to company info before ranking.

    Market cap thresholds are in `currency`; when it's None, the screen uses the
    universe's own currency, or USD if the universe mixes currencies (see
    `cap_currency`). Volume is in shares.
    """

    sectors: tuple[str, ...] = ()
    exclude_sectors: tuple[str, ...] = ()
    min_market_cap: float | None = None
    max_market_cap: float | None = None
    min_avg_volume: float | None = None
    currency: str | None = None

    @property
    def caps_active(self) -> bool:
        return self.min_market_cap is not None or self.max_market_cap is not None

    @property
    def active(self) -> bool:
        return bool(
            self.sectors
            or self.exclude_sectors
            or self.caps_active
            or self.min_avg_volume is not None
        )

    def rejection_reason(
        self, info: dict[str, Any], cap_rate: float | None = 1.0, cap_currency: str = ""
    ) -> str | None:
        """
        Why a ticker fails the filters, or None if it passes.

        `cap_rate` converts the ticker's market cap into the currency of the cap
        thresholds (`cap_currency`, named in the reason); None means no FX rate.
        """
        if not self.active:
            return None
        if not info:
            return "no company info to filter on"

        sector_text = f"{info.get('sector') or ''} / {info.get('industry') or ''}".lower()
        if self.sectors and not any(s.lower() in sector_text for s in self.sectors):
            return f"sector {info.get('sector') or 'unknown'}"
        if any(s.lower() in sector_text for s in self.exclude_sectors):
            return f"excluded sector {info.get('sector')}"

        if self.caps_active:
            if cap_rate is None:
                return f"no FX rate to compare its market cap in {cap_currency}"
            market_cap = info.get("market_cap")
            market_cap = market_cap * cap_rate if market_cap else market_cap
            unit = f" {cap_currency}" if cap_currency else ""
            if self.min_market_cap is not None and (market_cap or 0) < self.min_market_cap:
                return f"market cap {format_amount(market_cap)}{unit} below minimum"
            if self.max_market_cap is not None and market_cap and market_cap > self.max_market_cap:
                return f"market cap {format_amount(market_cap)}{unit} above maximum"

        volume = info.get("avg_volume")
        if self.min_avg_volume is not None and (volume or 0) < self.min_avg_volume:
            return f"avg volume {format_amount(volume)} below minimum"
        return None


@dataclass
class ScreenCandidate:
    """One ticker's journey through the screen."""

    ticker: str
    info: dict[str, Any] = field(default_factory=dict)
    factor: FactorScore | None = None
    factor_rank: int | None = None
    scoring: ScoringResult | None = None
    report: dict[str, Any] | None = field(default=None, repr=False)  # stage 2 only
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def name(self) -> str:
        name = self.info.get("name")
        return name if name and name != "N/A" else self.ticker

    @property
    def sector(self) -> str:
        sector = self.info.get("sector")
        return sector if sector and sector != "N/A" else ""

    def to_row(self) -> dict[str, Any]:
        """Flat record for CSV/JSON export."""
        s, f = self.scoring, self.factor

        def _dim(name: str) -> float | None:
            dim = getattr(s, name, None) if s else None
            return round(dim.score, 1) if dim else None

        def _pct(value: float | None) -> float | None:
            return round(value, 1) if value is not None else None

        return {
            "ticker": self.ticker,
            "name": self.name,
            "sector": self.sector,
            "industry": self.info.get("industry"),
            "currency": self.info.get("currency"),
            "market_cap": self.info.get("market_cap"),
            "factor_rank": self.factor_rank,
            "factor_composite": _pct(f.composite_score) if f else None,
            "factor_value": _pct(f.value_score) if f else None,
            "factor_quality": _pct(f.quality_score) if f else None,
            "factor_momentum": _pct(f.momentum_score) if f else None,
            "factor_low_vol": _pct(f.low_vol_score) if f else None,
            "score": round(s.composite_score, 1) if s else None,
            "signal": s.signal if s else None,
            "confidence": s.confidence if s else None,
            "technical": _dim("technical"),
            "fundamental": _dim("fundamental"),
            "risk": _dim("risk"),
            "valuation": _dim("valuation"),
            "warnings": "; ".join(self.warnings) or None,
            "error": self.error,
        }


@dataclass
class ScreenResult:
    universe: str
    preset: str
    universe_size: int
    scored: list[ScreenCandidate]  # stage-2 candidates, best composite score first
    ranked: list[ScreenCandidate]  # every stage-1 survivor, in factor order
    excluded: dict[str, str]  # ticker -> reason (filtered out or data unavailable)
    cap_currency: str | None = None  # currency of the market cap filters, if any were set
    generated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "meta": {
                "universe": self.universe,
                "preset": self.preset,
                "generated_at": self.generated_at,
                "universe_size": self.universe_size,
                "ranked": len(self.ranked),
                "scored": len(self.scored),
                "excluded": len(self.excluded),
                "cap_currency": self.cap_currency,
            },
            "results": [c.to_row() for c in self.scored],
            "factor_ranking": [c.to_row() for c in self.ranked],
            "excluded": self.excluded,
        }


class Screener:
    """Runs the two-stage screen over a list of tickers."""

    def __init__(
        self,
        fetcher: DataFetcher | None = None,
        options: AnalysisOptions | None = None,
        workers: int = DEFAULT_WORKERS,
        factor_weights: FactorWeights | None = None,
    ):
        self.fetcher = fetcher or DataFetcher()
        # Holders/ratings/news aren't used by scoring; skip them for speed
        self.options = replace(options or AnalysisOptions(), include_context=False)
        self.workers = workers
        self.ranker = FactorRanker(weights=factor_weights)

    def run(
        self,
        tickers: Sequence[str],
        filters: ScreenFilters | None = None,
        top_n: int = 20,
        universe_label: str = "custom",
        progress: ProgressFn | None = None,
    ) -> ScreenResult:
        filters = filters or ScreenFilters()
        tickers = list(dict.fromkeys(t.upper() for t in tickers))
        excluded: dict[str, str] = {}

        # ---- Stage 1: info for everyone, the filters, then prices for what's left ----
        # The filters read only the info, so a filtered company costs one request,
        # not two (a Nordic screen is about 1,350 companies; Yahoo throttles)
        infos: dict[str, dict[str, Any]] = {}
        for i, (ticker, info, error) in enumerate(
            run_concurrently(self._fetch_info, tickers, workers=self.workers), 1
        ):
            if progress:
                progress("rank", i, len(tickers))
            if error is not None or info is None:
                excluded[ticker] = f"data unavailable: {error}"
                continue
            infos[ticker] = info

        currency = None
        if filters.caps_active:
            currency = major_currency(filters.currency or cap_currency(infos.values()))[0]
        cap_rate = self._cap_rates(currency) if currency else None
        kept: list[str] = []
        for ticker, info in infos.items():
            rate = cap_rate(info.get("currency") or str(currency)) if cap_rate else 1.0
            reason = filters.rejection_reason(info, rate, currency or "")
            if reason:
                excluded[ticker] = f"filtered: {reason}"
            else:
                kept.append(ticker)

        stage1: dict[str, tuple[dict[str, Any], pd.DataFrame]] = {}
        for i, (ticker, prices, error) in enumerate(
            run_concurrently(self._fetch_prices, kept, workers=self.workers), 1
        ):
            if progress:
                progress("prices", i, len(kept))
            if error is not None or prices is None:
                excluded[ticker] = f"data unavailable: {error}"
                continue
            stage1[ticker] = (infos[ticker], prices)

        candidates = {t: ScreenCandidate(ticker=t, info=info) for t, (info, _) in stage1.items()}

        # Factor ranking needs a cross-section; a lone survivor goes straight to scoring
        factor_scores = self.ranker.rank_universe(
            {t: {"info": info, "price_data": prices} for t, (info, prices) in stage1.items()}
        )
        for rank, factor in enumerate(factor_scores, 1):
            candidates[factor.ticker].factor = factor
            candidates[factor.ticker].factor_rank = rank
        ranked = sorted(
            candidates.values(),
            key=lambda c: c.factor_rank if c.factor_rank is not None else float("inf"),
        )

        # ---- Stage 2: full analysis for the top N ----
        shortlist = ranked[:top_n]
        for i, (candidate, bundle, error) in enumerate(
            run_concurrently(self._analyze, shortlist, workers=self.workers), 1
        ):
            if progress:
                progress("score", i, len(shortlist))
            if error is not None or bundle is None:
                candidate.error = str(error)
                continue
            candidate.scoring = bundle.scoring
            candidate.report = bundle.report
            candidate.warnings = bundle.freshness_warnings
            if bundle.scoring is None:
                candidate.error = bundle.errors.get("scoring", "scoring failed")

        scored = sorted(
            shortlist,
            key=lambda c: (c.scoring is None, -(c.scoring.composite_score if c.scoring else 0)),
        )
        preset = self.options.scoring_config.name if self.options.scoring_config else "default"
        return ScreenResult(
            universe=universe_label,
            preset=preset,
            universe_size=len(tickers),
            scored=scored,
            ranked=ranked,
            excluded=excluded,
            cap_currency=currency,
        )

    def _cap_rates(self, currency: str) -> Callable[[str], float | None]:
        """Listing currency -> multiplier taking its market caps into `currency` (memoized)."""
        rates: dict[str, float | None] = {}

        def fx_lookup(symbol: str) -> float | None:
            return self.fetcher.latest_close(symbol, use_cache=self.options.use_cache)

        def rate(listing_currency: str) -> float | None:
            # Yahoo gives market cap in the major unit (GBP for a GBp listing)
            major = major_currency(listing_currency)[0]
            if major not in rates:
                converted = conversion_rate(major, currency, fx_lookup)
                rates[major] = converted[0] if converted else None
            return rates[major]

        return rate

    def _fetch_info(self, ticker: str) -> dict[str, Any]:
        return self.fetcher.get_ticker_info(ticker, use_cache=self.options.use_cache)

    def _fetch_prices(self, ticker: str) -> pd.DataFrame:
        return self.fetcher.fetch_ticker(
            ticker, period=STAGE1_PERIOD, use_cache=self.options.use_cache
        )

    def _analyze(self, candidate: ScreenCandidate):
        return analyze_ticker(candidate.ticker, self.fetcher, self.options)


# ==================== Output ====================


def format_screen_table(result: ScreenResult) -> str:
    """Console table of scored candidates."""
    lines = [
        "=" * 100,
        f"  SCREEN: {result.universe}  |  preset: {result.preset}  |  "
        f"{result.universe_size} tickers -> {len(result.ranked)} ranked -> "
        f"{len(result.scored)} scored",
        "=" * 100,
        "",
        f"  {'#':>3} {'Ticker':<10} {'Name':<22} {'Sector':<18} {'Score':>5}  {'Band':<11} "
        f"{'Conf':<6} {'FRank':>5}  {'Val':>3} {'Qua':>3} {'Mom':>3} {'LVo':>3}",
        "  " + "-" * 98,
    ]

    def _pct(value: float | None) -> str:
        return f"{value:.0f}" if value is not None else "-"

    for i, c in enumerate(result.scored, 1):
        f = c.factor
        if c.scoring:
            score_cols = (
                f"{c.scoring.composite_score:>5.0f}  {c.scoring.signal:<11} "
                f"{c.scoring.confidence:<6}"
            )
        else:
            score_cols = f"{'ERR':>5}  {'':<11} {'':<6}"
        lines.append(
            f"  {i:>3} {c.ticker:<10} {c.name[:21]:<22} {c.sector[:17]:<18} {score_cols} "
            f"{_pct(c.factor_rank):>5}  "
            f"{_pct(f.value_score if f else None):>3} {_pct(f.quality_score if f else None):>3} "
            f"{_pct(f.momentum_score if f else None):>3} {_pct(f.low_vol_score if f else None):>3}"
        )
        if c.error:
            lines.append(f"        └─ error: {c.error[:80]}")
        for warning in c.warnings:
            lines.append(f"        └─ ! {warning[:90]}")

    lines += [
        "",
        "  Score = composite 0-100 (technical/fundamental/risk/valuation); Band = its range.",
        "  FRank = factor rank in the universe; Val/Qua/Mom/LVo = factor percentiles (100 = best).",
        "  Neither the score nor the factor rank predicted returns in the backtest: use the",
        "  list to choose what to vet, not what to buy.",
    ]
    return "\n".join(lines)


def save_screen(result: ScreenResult, output_dir: str, output_format: str = "all") -> list[Path]:
    """
    Write screen results to <output_dir>/_screens/.

    CSV is always written (spreadsheet-friendly); JSON for json/all, TOON for toon/all.
    A `latest.*` copy is kept alongside the timestamped file.
    """
    screens_dir = Path(output_dir) / "_screens"
    screens_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    safe_label = re.sub(r"[^A-Za-z0-9_+-]+", "_", result.universe)[:60]
    base = f"screen_{safe_label}_{stamp}"
    data = result.to_dict()
    written: list[Path] = []

    def _write(suffix: str, content: str):
        for name in (f"{base}.{suffix}", f"latest.{suffix}"):
            path = screens_dir / name
            atomic_write_text(path, content)
        written.append(screens_dir / f"{base}.{suffix}")

    _write("csv", pd.DataFrame(data["results"]).to_csv(index=False))
    if output_format in ("json", "all"):
        _write("json", json.dumps(data, indent=2, default=str))
    if output_format in ("toon", "all"):
        _write("toon", report_to_toon(data))
    return written


_AMOUNT = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*([kKmMbBtT]?)\s*$")
_MULTIPLIERS = {"": 1, "k": 1e3, "m": 1e6, "b": 1e9, "t": 1e12}


def parse_amount(text: str) -> float:
    """Parse '10B', '500m', '2.5T', '750000' into a number."""
    match = _AMOUNT.match(text)
    if not match:
        raise ValueError(f"Can't parse amount '{text}' (examples: 500M, 10B, 1.5T)")
    number, unit = match.groups()
    return float(number) * _MULTIPLIERS[unit.lower()]


def cap_currency(infos: Iterable[dict[str, Any]]) -> str:
    """Currency for market cap thresholds: the universe's own if it has one, else USD."""
    currencies = {major_currency(info["currency"])[0] for info in infos if info.get("currency")}
    return currencies.pop() if len(currencies) == 1 else "USD"


def format_amount(value: float | None) -> str:
    if value is None:
        return "N/A"
    for unit, size in (("T", 1e12), ("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(value) >= size:
            return f"{value / size:.1f}{unit}"
    return f"{value:.0f}"
