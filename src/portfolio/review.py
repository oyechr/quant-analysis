"""
Portfolio Review

Vets every holding in a portfolio file and suggests Exit / Review / Trim /
Hold / Add for each, plus portfolio-level problems: sector and currency
concentration, and holdings that move together. The rules are explicit and
testable, like the red flags (see `decide_action`):

- Exit: a Weak or Poor band (from the score alone).
- Review: a high-severity red flag, or an open journal thesis that broke,
  when the band isn't Weak or Poor. Red flags such
  as Altman Z or Beneish M are screening models with known false positives
  (telecoms read as distressed, acquisitions as manipulation), so for a stock
  you own they mean "look into it", not "sell". `vet` still says Pass, since
  for a new candidate there's no cost to walking away. A broken thesis is
  your own rule (a stop, a minimum score, a new high flag; see
  tracking.journal), so it is asked about, not acted on.
- Trim: the weight is well above its target (equal risk contribution, see
  `targets.py`), or the holding moves
  with a larger one (weekly-return correlation >= 0.80, in the base currency).
- Add: the vet verdict is Look deeper, the weight is below the band around
  its target (at most target / 1.5 and 2+ points under; see TARGET_BAND_*), and it
  doesn't move with a larger holding.
- Hold: everything else.
- Check: no data (usually a wrong ticker in the map).

Exit and Add rest on the score, which Phase 8 found doesn't predict returns
(scoring.bands); they are marked `from_score` and listed after the actions
that don't (Review, Trim).

Funds (ETFs) have no statements, so their vet verdict means little: they are
never Exit or Add, only Trim (by weight or overlap) or Hold, and Review only
when a journal thesis on them broke.

Values are in one base currency (NOK by default), converted with Yahoo FX
rates. Taxes are ignored except for a note when a sale would realize a gain
outside an ASK. The portfolio-level exposure (risk, beta, factor tilts) is in
`exposure.py`.
"""

import logging
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from ..comparison import identify_correlation_flags
from ..data_fetcher import DataFetcher
from ..pipeline import AnalysisOptions
from ..scoring import ScoringConfig
from ..scoring.bands import LOW_BANDS
from ..tracking.history import Row, history_row, load_history
from ..tracking.journal import SCORE_BREAKS, Decision, check_journal
from ..utils.concurrency import DEFAULT_WORKERS, run_concurrently
from ..utils.financial import finite_float, to_float
from ..utils.fx import conversion_rate
from ..vetting.vet import LOOK_DEEPER, vet_ticker
from .exposure import (
    HISTORY_PERIOD,
    HOME_BENCHMARKS,
    WORLD_BENCHMARK,
    Exposure,
    measure_exposure,
    to_base_currency,
)
from .nordnet import PORTFOLIO_COLUMNS
from .targets import EXEMPT_SECTORS, Limits, TargetSettings, target_weights
from .tax import TAX_FREE_ACCOUNTS, TAXABLE_ACCOUNTS, find_harvests, find_placements

logger = logging.getLogger(__name__)

BASE_CURRENCY = "NOK"

EXIT = "Exit"
REVIEW = "Review"
TRIM = "Trim"
HOLD = "Hold"
ADD = "Add"
CHECK = "Check"
# What doesn't rest on the score comes first
ACTION_ORDER = [REVIEW, TRIM, EXIT, ADD, CHECK, HOLD]
SCORE_ACTIONS = (EXIT, ADD)

# The no-trade band around a target, the same on both sides: Trim needs the
# weight at least 1.5x the target and 2+ percentage points above it, Add at
# most the target / 1.5 and 2+ points below it. Inside the band a holding is
# left alone, so a weight a little off target doesn't cost a trade.
TARGET_BAND_RATIO = 1.5
TARGET_BAND_GAP = 0.02
# Weekly-return correlation (see exposure.py) at which two holdings count as one bet
REDUNDANT_CORRELATION = 0.80

_FUND_TYPES = ("ETF", "MUTUALFUND")
ACCOUNT_TYPES = (*TAXABLE_ACCOUNTS, *TAX_FREE_ACCOUNTS)


@dataclass
class AccountPosition:
    account: str
    shares: float
    cost_basis: float | None  # average cost per share, in the holding's currency
    cost_nok: float | None = None  # the same in NOK at the purchase-date rates (Nordnet)


@dataclass
class Holding:
    """One ticker across all accounts."""

    ticker: str
    name: str
    shares: float
    cost_basis: float | None  # average cost per share, in `currency`
    currency: str
    accounts: list[str] = field(default_factory=list)
    positions: list[AccountPosition] = field(default_factory=list)  # per account


@dataclass
class HoldingReview:
    holding: Holding
    action: str = CHECK
    reasons: list[str] = field(default_factory=list)
    vet: dict[str, Any] = field(default_factory=dict)  # VetResult.to_dict()
    is_fund: bool = False
    mutual_fund: bool = False  # not an ETF: no commission at Nordnet
    is_core: bool = False  # the core index fund ([core] in targets.toml)
    kept: bool = False  # keep = true in targets.toml: no Exit from the score alone
    sector: str | None = None
    country: str | None = None
    # earnings_yield, roe (from Yahoo info) for the factor tilts
    characteristics: dict[str, float | None] = field(default_factory=dict)
    dividend_yield: float | None = None  # fraction, from Yahoo info (tax placement)
    beta: float | None = None  # vs the world benchmark, in the base currency
    risk_share: float | None = None  # share of portfolio risk (see exposure.py)
    price: float | None = None  # listing currency
    listing_currency: str | None = None
    price_base: float | None = None  # one share in the base currency
    cost_price: float | None = None  # one share in the cost currency
    value: float | None = None  # base currency
    weight: float | None = None
    target_weight: float | None = None
    gain_pct: float | None = None
    moves_with: tuple[str, float] | None = None  # larger holding, correlation
    thesis_broken: list[str] = field(default_factory=list)  # from the journal
    thesis: str | None = None  # a candidate's written thesis (watchlist or journal)
    error: str | None = None

    @property
    def from_score(self) -> bool:
        """The action rests on the score alone (see scoring.bands)."""
        return self.action in SCORE_ACTIONS

    @property
    def call(self) -> str | None:
        return (self.vet.get("verdict") or {}).get("call")

    @property
    def signal(self) -> str | None:
        return (self.vet.get("header") or {}).get("signal")

    @property
    def score(self) -> float | None:
        return (self.vet.get("header") or {}).get("score")

    def to_dict(self) -> dict[str, Any]:
        h = self.holding
        return {
            "ticker": h.ticker,
            "name": h.name,
            "accounts": h.accounts,
            "shares": h.shares,
            "cost_basis": h.cost_basis,
            "cost_currency": h.currency,
            "action": self.action,
            "from_score": self.from_score,
            "reasons": self.reasons,
            "thesis_broken": self.thesis_broken,
            "verdict": self.vet.get("verdict"),
            "signal": self.signal,
            "score": self.score,
            "is_fund": self.is_fund,
            "is_core": self.is_core,
            "sector": self.sector,
            "country": self.country,
            "characteristics": self.characteristics,
            "beta": self.beta,
            "risk_share": self.risk_share,
            "price": self.price,
            "listing_currency": self.listing_currency,
            "value": self.value,
            "weight": self.weight,
            "target_weight": self.target_weight,
            "gain_pct": self.gain_pct,
            "moves_with": (
                {"ticker": self.moves_with[0], "correlation": self.moves_with[1]}
                if self.moves_with
                else None
            ),
            "red_flags": self.vet.get("red_flags") or [],
            "signal_flips": self.vet.get("signal_flips") or {},
            "error": self.error,
        }


@dataclass
class PortfolioReview:
    holdings: list[HoldingReview]
    base_currency: str
    preset: str
    unmapped: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    exposure: Exposure | None = None  # the data behind summary["exposure"]
    history_rows: list[Row] = field(default_factory=list)  # for the score history

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_currency": self.base_currency,
            "preset": self.preset,
            "summary": self.summary,
            "holdings": [r.to_dict() for r in sort_reviews(self.holdings)],
            "unmapped": self.unmapped,
        }


# ==================== Input ====================


def load_portfolio(path: Path) -> tuple[list[Holding], list[str]]:
    """
    Holdings from a portfolio file (see `quant import-portfolio`), one per
    ticker across accounts, plus the names that have no ticker.

    Shares are summed and the cost basis is share-weighted over the rows that
    have one; `positions` keeps each account's shares and cost.
    """
    frame = pd.read_csv(path, dtype={"ticker": str, "account": str, "name": str})
    missing = [c for c in ("ticker", "shares") if c not in frame.columns]
    if missing:
        raise ValueError(f"{Path(path).name}: missing column(s) {missing}")
    for column in PORTFOLIO_COLUMNS:
        if column not in frame.columns:
            frame[column] = None
    frame["ticker"] = frame["ticker"].fillna("").str.strip().str.upper()
    frame["name"] = frame["name"].fillna("").astype(str)
    frame["account"] = frame["account"].fillna("").astype(str)
    frame["shares"] = pd.to_numeric(frame["shares"], errors="coerce")
    frame["cost_basis"] = pd.to_numeric(frame["cost_basis"], errors="coerce")
    frame["cost_nok"] = pd.to_numeric(frame["cost_nok"], errors="coerce")

    unmapped = sorted({n or "?" for n in frame.loc[frame["ticker"] == "", "name"]})
    holdings: list[Holding] = []
    for ticker, rows in frame[frame["ticker"] != ""].groupby("ticker", sort=False):
        rows = rows[rows["shares"] > 0]
        if rows.empty:
            continue
        currency = next((str(c) for c in rows["currency"] if isinstance(c, str) and c), "")
        positions = [
            AccountPosition(
                str(account),
                float(group["shares"].sum()),
                _average_cost(group),
                _average_cost(group, "cost_nok"),
            )
            for account, group in rows.groupby("account", sort=False)
        ]
        holdings.append(
            Holding(
                ticker=str(ticker),
                name=str(rows["name"].iloc[0]),
                shares=float(rows["shares"].sum()),
                cost_basis=_average_cost(rows),
                currency=currency,
                accounts=list(dict.fromkeys(a for a in rows["account"] if a)),
                positions=positions,
            )
        )
    return holdings, unmapped


def _average_cost(rows: pd.DataFrame, column: str = "cost_basis") -> float | None:
    """Share-weighted cost over the rows that have one."""
    costed = rows.dropna(subset=[column])
    if costed.empty or costed["shares"].sum() <= 0:
        return None
    return float((costed["shares"] * costed[column]).sum() / costed["shares"].sum())


class MarketData:
    """Memoized FX rates and two-year closes for one run."""

    def __init__(self, fetcher: DataFetcher, base_currency: str, use_cache: bool = True):
        self.fetcher = fetcher
        self.base_currency = base_currency
        self.use_cache = use_cache
        self._rates: dict[tuple[str, str], float | None] = {}
        self._closes: dict[str, pd.Series | None] = {}

    def rate(self, from_ccy: str, to_ccy: str) -> float | None:
        """Latest multiplier from one currency (minor units allowed) into another."""
        key = (from_ccy, to_ccy)
        if key not in self._rates:
            converted = conversion_rate(
                from_ccy,
                to_ccy,
                lambda symbol: self.fetcher.latest_close(symbol, use_cache=self.use_cache),
            )
            self._rates[key] = converted[0] if converted else None
        return self._rates[key]

    def closes(self, symbol: str) -> pd.Series | None:
        """Daily closes over `HISTORY_PERIOD`, in the symbol's own currency."""
        if symbol not in self._closes:
            try:
                frame = self.fetcher.fetch_ticker(
                    symbol, period=HISTORY_PERIOD, use_cache=self.use_cache
                )
                self._closes[symbol] = frame["Close"] if "Close" in frame.columns else None
            except Exception as e:
                logger.warning(f"No {HISTORY_PERIOD} prices for {symbol}: {e}")
                self._closes[symbol] = None
        return self._closes[symbol]

    def base_closes(self, symbol: str, currency: str) -> pd.Series | None:
        """Daily closes converted into the base currency."""
        close = self.closes(symbol)
        if close is None:
            return None
        return to_base_currency(close, currency, self.base_currency, self.closes)

    def benchmarks(self) -> dict[str, pd.Series]:
        """Home and world benchmark closes in the base currency, by label."""
        home = HOME_BENCHMARKS.get(self.base_currency.upper())
        found: dict[str, pd.Series] = {}
        for symbol, currency, label in [*([home] if home else []), WORLD_BENCHMARK]:
            converted = self.base_closes(symbol, currency)
            if converted is not None:
                found[label] = converted
        return found


# ==================== Review ====================


def review_portfolio(
    holdings: list[Holding],
    fetcher: DataFetcher | None = None,
    options: AnalysisOptions | None = None,
    base_currency: str = BASE_CURRENCY,
    workers: int = DEFAULT_WORKERS,
    data_dir: str = "data",
    progress: Callable[[str, Exception | None], None] | None = None,
    targets: TargetSettings | None = None,
    journal: Sequence[Decision] = (),
) -> PortfolioReview:
    """
    Vet every holding, value it in the base currency and decide an action.
    `journal` (tracking.load_journal) adds each open thesis that broke.
    """
    targets = targets or TargetSettings()
    fetcher = fetcher or DataFetcher(cache_dir=data_dir)
    options = options or AnalysisOptions(include_context=False)
    config = options.scoring_config or ScoringConfig()
    use_cache = options.use_cache
    by_ticker = {h.ticker: h for h in holdings}
    reviews: dict[str, HoldingReview] = {h.ticker: HoldingReview(holding=h) for h in holdings}

    history: list[Row] = []

    def vet(ticker: str) -> tuple[dict[str, Any], dict[str, Any], Row | None]:
        result = vet_ticker(ticker, fetcher=fetcher, options=options, data_dir=data_dir)
        # The score before the peer rescale, like `vet` records (see tracking.history)
        row = history_row(result.report, result.base_scoring, "review", result.red_flags)
        return result.to_dict(), result.report.get("info") or {}, row

    for ticker, outcome, error in run_concurrently(vet, list(by_ticker), workers=workers):
        review = reviews[ticker]
        if error is not None or outcome is None:
            review.error = str(error or "no result")
        else:
            data, info, row = outcome
            apply_vet(review, data, info)
            if row:
                history.append(row)
        if progress:
            progress(ticker, error)

    market = MarketData(fetcher, base_currency, use_cache)
    for review in reviews.values():
        value_holding(review, base_currency, market.rate)
    total = sum(r.value for r in reviews.values() if r.value)
    for review in reviews.values():
        if review.value and total:
            review.weight = review.value / total

    if targets.core in reviews:
        reviews[targets.core].is_core = True
    for ticker, own in targets.tickers.items():
        if own.keep and ticker in reviews:
            reviews[ticker].kept = True
    exposure = _exposure(list(reviews.values()), market)
    target_notes = _set_targets(list(reviews.values()), exposure, targets)
    _find_overlaps(list(reviews.values()), exposure.correlations)
    if journal:
        # This run's rows come last, so they are the latest for today
        _find_broken_theses(reviews, journal, [*load_history(data_dir), *history])

    for review in reviews.values():
        review.action, review.reasons = decide_action(review)

    return PortfolioReview(
        holdings=list(reviews.values()),
        base_currency=base_currency,
        preset=config.name,
        summary={
            **summarize_portfolio(
                list(reviews.values()),
                exposure.correlations,
                base_currency,
                exposure.summary,
                sector_limit=targets.limits.max_sector,
                min_position=targets.limits.min_position,
            ),
            "targets": target_notes,
            "harvest": [
                h.to_dict()
                for h in find_harvests(
                    reviews.values(), targets.costs, base_currency, targets.limits.min_harvest
                )
            ],
            "placement": [
                p.to_dict()
                for p in find_placements(
                    reviews.values(),
                    targets.costs,
                    base_currency,
                    {a for r in reviews.values() for a in r.holding.accounts},
                )
            ],
        },
        exposure=exposure,
        history_rows=history,
    )


def price_holdings(
    holdings: list[Holding],
    fetcher: DataFetcher,
    base_currency: str = BASE_CURRENCY,
    use_cache: bool = True,
    workers: int = DEFAULT_WORKERS,
) -> list[HoldingReview]:
    """
    Price and value holdings from Yahoo info alone, without vetting: for
    commands that only need today's value and gain (`quant harvest`).
    """
    reviews = {h.ticker: HoldingReview(holding=h) for h in holdings}

    def info(ticker: str) -> dict[str, Any]:
        return fetcher.get_ticker_info(ticker, use_cache=use_cache)

    for ticker, found, error in run_concurrently(info, list(reviews), workers=workers):
        review = reviews[ticker]
        if error is not None or found is None:
            review.error = str(error or "no info")
            continue
        apply_info(review, found)
        if review.price is None:
            review.price = fetcher.latest_close(ticker, use_cache=use_cache)
    market = MarketData(fetcher, base_currency, use_cache)
    for review in reviews.values():
        value_holding(review, base_currency, market.rate)
    return list(reviews.values())


def apply_vet(review: HoldingReview, data: dict[str, Any], info: dict[str, Any]) -> None:
    """Fill a review from `vet_ticker`'s result (to_dict) and the report's info."""
    review.vet = data
    apply_info(review, info)
    review.price = finite_float((data.get("header") or {}).get("price"))


def apply_info(review: HoldingReview, info: dict[str, Any]) -> None:
    """The facts a review takes from Yahoo info: fund or not, sector, country, price, currency."""
    review.is_fund = is_fund(info, review.holding.name)
    review.mutual_fund = str(info.get("quote_type") or "").upper() == "MUTUALFUND"
    review.sector = "Fund" if review.is_fund else _clean(info.get("sector"))
    review.country = _clean(info.get("country"))
    review.characteristics = characteristics(info)
    dividend_yield = finite_float(info.get("dividend_yield"))  # Yahoo gives percent
    review.dividend_yield = (
        dividend_yield / 100.0 if dividend_yield and dividend_yield > 0 else None
    )
    review.price = finite_float(info.get("current_price"))
    review.listing_currency = info.get("currency") or review.holding.currency


def is_fund(info: dict[str, Any], name: str = "") -> bool:
    """ETFs and mutual funds: by Yahoo's quote type, else by the name."""
    quote_type = str(info.get("quote_type") or "").upper()
    if quote_type:
        return quote_type in _FUND_TYPES
    return any(word in name.upper().split() for word in ("ETF", "UCITS"))


def characteristics(info: dict[str, Any]) -> dict[str, float | None]:
    """Earnings yield (1 / P/E, forward if trailing is missing) and ROE from Yahoo info."""
    pe = finite_float(info.get("pe_ratio")) or finite_float(info.get("forward_pe"))
    return {
        "earnings_yield": 1.0 / pe if pe and pe > 0 else None,
        "roe": finite_float(info.get("roe")),
    }


def value_holding(
    review: HoldingReview,
    base_currency: str,
    rate: Callable[[str, str], float | None],
) -> None:
    """Market value in the base currency, and gain vs cost in the cost currency."""
    h = review.holding
    if review.price is None or not review.listing_currency:
        return
    to_base = rate(review.listing_currency, base_currency)
    if to_base is not None:
        review.price_base = review.price * to_base
        review.value = h.shares * review.price_base
    if h.currency:
        to_cost = rate(review.listing_currency, h.currency)
        if to_cost is not None:
            review.cost_price = review.price * to_cost
            if h.cost_basis and h.cost_basis > 0:
                review.gain_pct = (review.cost_price / h.cost_basis - 1) * 100


def _exposure(reviews: list[HoldingReview], market: MarketData) -> Exposure:
    """Two years of closes per valued holding, in the base currency, then the exposure."""
    local: dict[str, pd.Series] = {}
    in_base: dict[str, pd.Series] = {}
    for review in reviews:
        ticker = review.holding.ticker
        if not review.weight or not review.listing_currency:
            continue
        close = market.closes(ticker)
        if close is None:
            continue
        local[ticker] = close
        converted = market.base_closes(ticker, review.listing_currency)
        if converted is not None:
            in_base[ticker] = converted
    return measure_exposure(reviews, in_base, market.benchmarks(), local)


def _set_targets(
    reviews: list[HoldingReview], exposure: Exposure, settings: TargetSettings
) -> dict[str, Any]:
    """Target weight per valued holding (see `targets.py`), and how they were set."""
    valued = [r for r in reviews if r.weight]
    targets, notes = target_weights(
        weights={r.holding.ticker: r.weight or 0.0 for r in valued},
        cov=exposure.covariance,
        sectors={r.holding.ticker: r.sector or "Unknown" for r in valued},
        settings=settings,
        exits={r.holding.ticker for r in valued if is_exit(r)},
        frozen={r.holding.ticker for r in valued if is_under_review(r) or not has_data(r)},
    )
    for review in valued:
        review.target_weight = targets.get(review.holding.ticker)
    return notes


def _find_overlaps(reviews: list[HoldingReview], correlations: pd.DataFrame) -> None:
    """For each holding, the most correlated larger holding at or above the threshold."""
    if correlations.empty:
        return
    for review in reviews:
        ticker = review.holding.ticker
        if review.value is None or ticker not in correlations.columns:
            continue
        best: tuple[str, float] | None = None
        for other in reviews:
            other_ticker = other.holding.ticker
            if (
                other is review
                or other.value is None
                or other.value <= review.value
                or other_ticker not in correlations.columns
            ):
                continue
            corr = to_float(correlations.loc[ticker, other_ticker])
            if (
                math.isfinite(corr)
                and corr >= REDUNDANT_CORRELATION
                and (best is None or corr > best[1])
            ):
                best = (other_ticker, corr)
        review.moves_with = best


def _find_broken_theses(
    reviews: dict[str, HoldingReview], journal: Sequence[Decision], history: Sequence[Row]
) -> None:
    """
    Each holding's open theses that broke, checked as `quant journal ls` does.
    A kept holding drops the breaks that come from the score or band alone.
    """
    for check in check_journal(journal, history):
        review = reviews.get(check.decision.ticker)
        if review is None:
            continue
        broken = check.broken
        if review.kept:
            broken = [b for b in broken if not b.startswith(SCORE_BREAKS)]
        review.thesis_broken += broken


def is_overweight(weight: float | None, target: float | None) -> bool:
    """Above the no-trade band: at least 1.5x the target and 2+ points over it."""
    if weight is None or target is None:
        return False
    return weight >= target * TARGET_BAND_RATIO and weight - target >= TARGET_BAND_GAP


def is_underweight(weight: float | None, target: float | None) -> bool:
    """Below the no-trade band: at most the target / 1.5 and 2+ points under it."""
    if weight is None or target is None:
        return False
    return weight <= target / TARGET_BAND_RATIO and target - weight >= TARGET_BAND_GAP


def has_data(review: HoldingReview) -> bool:
    return bool(review.vet) and review.price is not None and review.score is not None


def is_exit(review: HoldingReview) -> bool:
    """A stock with a Weak or Poor band, unless it is kept by choice."""
    return (
        has_data(review) and not review.is_fund and not review.kept and review.signal in LOW_BANDS
    )


def is_under_review(review: HoldingReview) -> bool:
    """
    A holding with a broken thesis, or a stock with a high-severity red flag,
    that isn't an Exit. A fund's thesis counts (it's your rule); its flags don't.
    """
    high_flag = not review.is_fund and any(
        f.get("severity") == "high" for f in review.vet.get("red_flags") or []
    )
    return has_data(review) and not is_exit(review) and (bool(review.thesis_broken) or high_flag)


def decide_action(review: HoldingReview) -> tuple[str, list[str]]:
    """The action for one holding and its reasons, most decisive first."""
    if not has_data(review):
        detail = review.error or ("no price" if review.vet else "no score")
        return CHECK, [f"no data ({detail}); check the ticker in portfolio/tickers.csv"]

    # The verdict itself is shown next to the action, so reasons say why.
    # Verdict reasons start with the score ("score 44/100, Weak ...") and
    # include "red flag: ..." for the first high-severity flag.
    verdict_reasons: list[str] = list((review.vet.get("verdict") or {}).get("reasons") or [])
    weight, target = review.weight, review.target_weight
    call = review.call
    high_flags = [
        f["title"] for f in review.vet.get("red_flags") or [] if f.get("severity") == "high"
    ]
    thesis = [f"your thesis broke: {reason}" for reason in review.thesis_broken]

    if is_exit(review):
        return EXIT, _with_tax_note(review, [*verdict_reasons[:2], *thesis])

    if is_under_review(review):
        what = "the flag" if high_flags else "the thesis"
        return REVIEW, [
            *thesis,
            *(f"red flag: {title.lower()}" for title in high_flags),
            f"{verdict_reasons[0]}; look into {what} before selling"
            if verdict_reasons
            else f"look into {what} before selling",
        ]

    trims: list[str] = []
    if is_overweight(weight, target):
        trims.append(f"weight {_weights(weight, target)}")
    if review.moves_with and not review.is_core:
        other, corr = review.moves_with
        trims.append(f"moves with {other}, a larger holding (correlation {corr:.2f})")
    if trims:
        return TRIM, _with_tax_note(review, trims)

    if review.is_core:
        return HOLD, ["core fund: takes the cash left in ASK"]
    if review.kept:
        return HOLD, ["kept by choice (keep in targets.toml)", *verdict_reasons[:1]]
    if review.is_fund:
        return HOLD, ["fund: judged on weight and overlap only"]
    if call == LOOK_DEEPER:
        if is_underweight(weight, target):
            return ADD, [f"weight {_weights(weight, target)}", *verdict_reasons[:1]]
        if weight is not None and target is not None and weight < target:
            return HOLD, [
                f"Look deeper, but within the band around its target "
                f"(weight {_weights(weight, target)})",
                *verdict_reasons[:1],
            ]
        return HOLD, ["Look deeper, but already at or above target weight", *verdict_reasons[:1]]
    return HOLD, verdict_reasons[:2] or [f"vet verdict {call}"]


def _weights(weight: float | None, target: float | None) -> str:
    return f"{weight or 0.0:.1%} vs target {target or 0.0:.1%}"


def _with_tax_note(review: HoldingReview, reasons: list[str]) -> list[str]:
    """Selling at a gain outside a tax-free account realizes it."""
    accounts = [a.upper() for a in review.holding.accounts]
    if not review.gain_pct or review.gain_pct <= 0:
        return reasons
    if any(a in TAX_FREE_ACCOUNTS for a in accounts) and len(accounts) > 1:
        return [*reasons, "sell from the ASK first: a sale in AF realizes the gain"]
    if any(a in TAXABLE_ACCOUNTS for a in accounts):
        return [*reasons, f"selling realizes a {review.gain_pct:.0f}% gain in AF"]
    return reasons


# ==================== Portfolio level ====================


def summarize_portfolio(
    reviews: list[HoldingReview],
    correlations: pd.DataFrame,
    base_currency: str,
    exposure: dict[str, Any] | None = None,
    sector_limit: float = Limits.max_sector,
    min_position: float = Limits.min_position,
) -> dict[str, Any]:
    """
    Portfolio totals, concentration and overlap; `exposure` from
    `measure_exposure`, `sector_limit` and `min_position` from the targets
    file. Holdings under `min_position` (not being sold) are listed as small.
    """
    exposure = exposure or {}
    valued = [r for r in reviews if r.value is not None and r.weight is not None]
    total = sum(r.value or 0.0 for r in valued)

    def weighted(attr: Callable[[HoldingReview], float | None]) -> float | None:
        pairs = [(r.weight or 0.0, attr(r)) for r in valued if attr(r) is not None]
        weight_sum = sum(w for w, _ in pairs)
        if not pairs or weight_sum <= 0:
            return None
        return sum(w * (v or 0.0) for w, v in pairs) / weight_sum

    by_sector = exposure.get("by_sector") or _shares(valued, lambda r: r.sector or "Unknown")
    flags = [
        f"{row['name']} is {row['weight']:.0%} of the portfolio (limit {sector_limit:.0%})"
        for row in by_sector
        if row["weight"] > sector_limit and row["name"] not in EXEMPT_SECTORS
    ]
    flags += [unlabeled_account_note(a) for a in unlabeled_accounts(r.holding for r in reviews)]
    largest = max(valued, key=lambda r: r.value or 0.0, default=None)

    diversification = identify_correlation_flags(correlations, REDUNDANT_CORRELATION)
    pairs = sorted(
        diversification.get("redundant_pairs") or [],
        key=lambda p: p["correlation"],
        reverse=True,
    )
    actions = {a: sum(1 for r in reviews if r.action == a) for a in ACTION_ORDER}

    return {
        "total_value": total,
        "base_currency": base_currency,
        "holdings": len(reviews),
        "valued": len(valued),
        "actions": {a: n for a, n in actions.items() if n},
        "weighted_score": _round(weighted(lambda r: r.score), 1),
        "gain_pct": _round(_portfolio_gain(valued, total), 1),
        "largest": (
            {"ticker": largest.holding.ticker, "weight": largest.weight} if largest else None
        ),
        "by_sector": by_sector,
        "concentration_flags": flags,
        "small_positions": [
            {"ticker": r.holding.ticker, "weight": r.weight}
            for r in sorted(valued, key=lambda r: r.weight or 0.0)
            if (r.weight or 0.0) < min_position and r.action != EXIT
        ],
        "min_position": min_position,
        "correlated_pairs": [
            {"pair": list(p["pair"]), "correlation": p["correlation"]} for p in pairs
        ],
        "diversification_score": diversification.get("diversification_score"),
        "average_correlation": diversification.get("average_correlation"),
        "exposure": exposure,
    }


def unlabeled_accounts(holdings: Iterable[Holding]) -> list[str]:
    """Named accounts that aren't labelled ASK, IPS or AF (a bare Nordnet number), in order."""
    seen = dict.fromkeys(
        p.account
        for h in holdings
        for p in (h.positions or [AccountPosition(a, 0.0, None) for a in h.accounts])
    )
    return [a for a in seen if a and a.upper() not in ACCOUNT_TYPES]


def unlabeled_account_note(account: str) -> str:
    return (
        f"account {account} has no type, so its sales aren't ordered ASK first and carry "
        f"no AF tax estimate; rerun import-portfolio with --label {account}=ASK (or =AF)"
    )


def _shares(
    reviews: list[HoldingReview], key: Callable[[HoldingReview], str]
) -> list[dict[str, Any]]:
    """Weight per group, largest first."""
    totals: dict[str, float] = {}
    for r in reviews:
        totals[key(r)] = totals.get(key(r), 0.0) + (r.weight or 0.0)
    return [
        {"name": name, "weight": weight}
        for name, weight in sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    ]


def _portfolio_gain(valued: list[HoldingReview], total: float) -> float | None:
    """Value-weighted gain, from each holding's gain (cost = value / (1 + gain))."""
    with_gain = [r for r in valued if r.gain_pct is not None and r.value]
    if not with_gain:
        return None
    value = sum(r.value or 0.0 for r in with_gain)
    cost = sum((r.value or 0.0) / (1 + (r.gain_pct or 0.0) / 100) for r in with_gain)
    return (value / cost - 1) * 100 if cost > 0 else None


def sort_reviews(reviews: list[HoldingReview]) -> list[HoldingReview]:
    """By action (Exit first), then by weight, largest first."""
    return sorted(reviews, key=lambda r: (ACTION_ORDER.index(r.action), -(r.weight or 0.0)))


def _clean(value: Any) -> str | None:
    text = str(value or "").strip()
    return None if not text or text == "N/A" else text


def _round(value: float | None, digits: int) -> float | None:
    return round(value, digits) if value is not None else None
