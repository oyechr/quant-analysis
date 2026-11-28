"""
Portfolio Fit

What buying a candidate would do to the portfolio you hold, for `quant vet`:
volatility and beta before and after, how spread out the risk is (the
diversification ratio, Σ w_i σ_i / σ_p), the
candidate's own share of it, the sector, country and currency it adds to,
the holding it moves with most, and the account it can go in. This is
arithmetic on what is owned, not a forecast (see scoring.bands).

It is light on purpose. The holdings are valued from Yahoo info and two years
of closes, without vetting each one as `review` does, so `vet` stays fast.
The numbers come from the code `review` and `rebalance` use (exposure.py).

The size of the purchase is `amount` in the base currency, new money on top
of the portfolio; by default the median holding's value, a typical position.
"""

import logging
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import pandas as pd

from ..data_fetcher import DataFetcher
from ..utils.concurrency import DEFAULT_WORKERS, run_concurrently
from ..utils.fx import major_currency
from .exposure import MIN_WEEKS, closest_holding, diversification_ratio, measure_exposure
from .rebalance import buy_account
from .review import (
    BASE_CURRENCY,
    REDUNDANT_CORRELATION,
    Holding,
    HoldingReview,
    MarketData,
    apply_info,
    value_holding,
)

logger = logging.getLogger(__name__)

# The portfolio-level numbers kept before and after; the fit leads with the
# diversification ratio, since the effective number of risk positions rises
# when one bet is split over two tickers that move together
_SUMMARY_KEYS = ("volatility", "betas", "effective_positions", "effective_risk_positions")

# (label, exposure summary key, the group a review falls in)
_MIX: list[tuple[str, str, Callable[[HoldingReview], str]]] = [
    ("Sector", "by_sector", lambda r: r.sector or "Unknown"),
    ("Country", "by_country", lambda r: "Fund" if r.is_fund else (r.country or "Unknown")),
    ("Currency", "by_currency", lambda r: major_currency(r.listing_currency or "?")[0]),
]


@dataclass
class Fit:
    ticker: str
    base_currency: str
    amount: float  # the purchase, base currency
    holdings: int  # valued holdings the fit is measured against
    held_value: float = 0.0  # already held, base currency
    weight_after: float | None = None
    risk_share_after: float | None = None
    closest: tuple[str, float] | None = None  # the holding it moves with most
    account: str = ""
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    mix: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "base_currency": self.base_currency,
            "amount": round(self.amount, 2),
            "holdings": self.holdings,
            "held_value": round(self.held_value, 2),
            "weight_after": self.weight_after,
            "risk_share_after": self.risk_share_after,
            "closest": (
                {
                    "ticker": self.closest[0],
                    "correlation": self.closest[1],
                    "redundant": self.closest[1] >= REDUNDANT_CORRELATION,
                }
                if self.closest
                else None
            ),
            "account": self.account,
            "before": self.before,
            "after": self.after,
            "mix": self.mix,
            "notes": self.notes,
        }


def portfolio_fit(
    ticker: str,
    holdings: list[Holding],
    fetcher: DataFetcher,
    base_currency: str = BASE_CURRENCY,
    amount: float | None = None,
    use_cache: bool = True,
    workers: int = DEFAULT_WORKERS,
) -> Fit | None:
    """
    The fit of buying `amount` (base currency) of `ticker` into `holdings`.
    None when no holding or the candidate can't be valued.
    """
    ticker = ticker.upper()
    market = MarketData(fetcher, base_currency, use_cache)
    reviews = {h.ticker: HoldingReview(holding=h) for h in holdings}
    held = ticker in reviews
    candidate = reviews.get(ticker) or HoldingReview(holding=Holding(ticker, ticker, 0.0, None, ""))
    everyone = [*reviews.values(), *([] if held else [candidate])]

    def load(review: HoldingReview) -> dict[str, Any]:
        info = fetcher.get_ticker_info(review.holding.ticker, use_cache=use_cache)
        market.closes(review.holding.ticker)  # memoized for the exposure below
        return info

    for review, info, error in run_concurrently(load, everyone, workers=workers):
        if error is not None or info is None:
            continue
        if review is candidate and not held:
            review.holding.name = str(info.get("name") or ticker)
        apply_info(review, info)
        if review.price is None:  # no quote in info: the last close
            close = market.closes(review.holding.ticker)
            if close is not None and not close.dropna().empty:
                review.price = float(close.dropna().iloc[-1])

    for review in everyone:
        value_holding(review, base_currency, market.rate)
    valued = [r for r in reviews.values() if r.value]
    if not valued or not candidate.price_base:
        return None

    total = sum(r.value or 0.0 for r in valued)
    if amount is None:
        amount = statistics.median(r.value or 0.0 for r in valued)
    fit = Fit(
        ticker=ticker,
        base_currency=base_currency,
        amount=amount,
        holdings=len(valued),
        held_value=(candidate.value or 0.0) if held else 0.0,
        account=buy_account(candidate),
    )

    local: dict[str, pd.Series] = {}
    in_base: dict[str, pd.Series] = {}
    for review in [*valued, *([] if held else [candidate])]:
        symbol = review.holding.ticker
        close = market.closes(symbol)
        converted = market.base_closes(symbol, review.listing_currency or "")
        if close is not None and converted is not None:
            local[symbol], in_base[symbol] = close, converted
    benchmarks = market.benchmarks()

    before_reviews = [replace(r, weight=(r.value or 0.0) / total) for r in valued]
    before = measure_exposure(before_reviews, in_base, benchmarks, local)

    after_values = {r.holding.ticker: r.value or 0.0 for r in valued}
    after_values[ticker] = after_values.get(ticker, 0.0) + amount
    after_total = total + amount
    after_reviews = [
        replace(r, value=after_values[r.holding.ticker])
        for r in [*valued, *([] if held else [candidate])]
    ]
    for r in after_reviews:
        r.weight = (r.value or 0.0) / after_total
    after = measure_exposure(after_reviews, in_base, benchmarks, local)
    mine = next(r for r in after_reviews if r.holding.ticker == ticker)

    fit.weight_after = mine.weight
    fit.risk_share_after = mine.risk_share
    fit.before = {
        **{k: before.summary.get(k) for k in _SUMMARY_KEYS},
        "diversification": _diversification(before_reviews, before.returns),
    }
    fit.after = {
        **{k: after.summary.get(k) for k in _SUMMARY_KEYS},
        "diversification": _diversification(after_reviews, after.returns),
    }
    if ticker in in_base:
        others = before.returns.drop(columns=[ticker], errors="ignore")
        fit.closest = closest_holding(in_base[ticker], others)
    fit.mix = _mix_changes(candidate, before.summary, after.summary)

    if ticker not in after.returns.columns:
        # Its weight would only be dropped from the risk numbers, which would
        # then read "unchanged": show none rather than a false before/after
        for key in ("volatility", "betas", "diversification"):
            fit.after[key] = None
        why = (
            "its prices stop before the holdings' (stale, suspended or delisted)"
            if ticker in (after.summary.get("stale") or [])
            else f"it has less than {MIN_WEEKS} weeks of prices"
        )
        fit.notes.append(
            f"No effect on volatility, beta or diversification shown: {why}; "
            "the mix and account lines still apply"
        )
    excluded = [t for t in before.summary.get("excluded") or [] if t != ticker]
    if excluded:
        fit.notes.append(
            "Holdings not in the risk numbers (short or stopped price history): "
            + ", ".join(excluded)
        )
    missing = len(reviews) - len(valued)
    if missing:
        fit.notes.append(f"{missing} holding(s) couldn't be valued and are left out")
    return fit


def _diversification(reviews: list[HoldingReview], returns: pd.DataFrame) -> float | None:
    """
    The diversification ratio from the sample covariance of the weekly returns.
    The shrunk one would make an exact copy of a holding look slightly less
    than perfectly correlated with it, and so a little diversifying.
    """
    if returns.shape[1] < 1:
        return None
    weights = pd.Series({r.holding.ticker: r.weight or 0.0 for r in reviews}, dtype=float)
    return diversification_ratio(weights, returns.cov())


def _mix_changes(
    candidate: HoldingReview, before: dict[str, Any], after: dict[str, Any]
) -> list[dict[str, Any]]:
    """The candidate's sector, country and currency: share of value and of risk, before and after."""
    rows = []
    for label, key, group in _MIX:
        name = group(candidate)
        old: dict[str, Any] = next((g for g in before.get(key) or [] if g["name"] == name), {})
        new: dict[str, Any] = next((g for g in after.get(key) or [] if g["name"] == name), {})
        rows.append(
            {
                "kind": label,
                "name": name,
                "before": old.get("weight", 0.0),
                "after": new.get("weight"),
                "risk_before": old.get("risk"),
                "risk_after": new.get("risk"),
            }
        )
    return rows
