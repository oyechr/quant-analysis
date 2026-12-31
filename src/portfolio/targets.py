"""
Target Weights

Each holding's target weight, used by `review` (Trim / Add) and later by
the rebalance proposals.

- **Equal risk contribution** (ERC): every holding contributes the same
  share of portfolio risk, using the shrunk covariance from `exposure.py`.
  Unlike inverse volatility, it accounts for correlation, so a correlated
  cluster gets less than the same names would get separately. Solved by
  cyclical coordinate descent (Griveau-Billion, Richard and Roncalli, 2013).
- **Fixed weights** take their share first: targets set in the targets file,
  holdings to Exit (0), the core fund, and holdings under Review or without
  enough history (their current weight). ERC shares what's left.
- **Caps:** no position above `max_position` (or a ticker's own `max`, or
  its fixed `target` when that is higher; the core fund has no cap unless
  given a `max`), no sector above `max_sector` (funds and unknown sectors
  are exempt). What a cap removes is spread over the uncapped holdings pro
  rata.
- **The core fund** (`[core] fund`): a broad, cheap index fund that holds
  the cash nothing else has a reason to take. `rebalance` buys it with the
  cash left in ASK; `review` never trims it for its weight or for moving
  with another holding.

The targets file (`portfolio/targets.toml`, gitignored) is optional:

    [limits]
    max_position = 0.10    # of the portfolio
    max_sector = 0.35
    cash_reserve = 0       # base currency, kept out of buys (rebalance)
    min_trade = 2000       # base currency; smaller trades are dropped (rebalance)
    max_new = 3            # new names per proposal, shared over the accounts with cash
    min_position = 0.01    # review lists smaller holdings: top up or consolidate
    min_harvest = 500      # base currency; AF losses this large are listed (quant harvest)

    [core]
    fund = "XYZ.DE"        # the core index fund, held in ASK

    [ticker."XYZ.DE"]      # e.g. a broad ETF
    target = 0.10          # fixed target weight
    max = 0.15             # or only a cap of its own

    [ticker."ABC.OL"]      # e.g. employee shares
    keep = true            # never an Exit from the score alone (flags and caps still apply)

    [costs]                # rebalance; defaults: Nordnet's Mini price class
    home_min = 29          # commission per trade, base currency, Nordic markets
    home_rate = 0.0015     # ... or this share of the trade, if more
    foreign_min = 49       # the same for other markets
    foreign_rate = 0.002
    fx_rate = 0.0025       # currency exchange, when the listing currency isn't the base
    max_share = 0.01       # a trade costing more than this share of it is dropped
    fund_min = 0           # mutual funds (Nordnet charges no commission on them)
    fund_rate = 0
"""

import math
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..paths import TARGETS

DEFAULT_TARGETS = Path(TARGETS)
EXEMPT_SECTORS = ("Fund", "Unknown")

ERC_TOLERANCE = 1e-10
ERC_MAX_SWEEPS = 1000
CAP_ROUNDS = 50


@dataclass
class Limits:
    max_position: float = 0.10
    max_sector: float = 0.35
    cash_reserve: float = 0.0
    min_trade: float = 2000.0
    max_new: int = 3
    min_position: float = 0.01
    min_harvest: float = 500.0  # AF loss (base currency) worth a look for its tax value


@dataclass
class Costs:
    """
    Estimated trading costs per trade, in the base currency. The defaults are
    Nordnet's Mini price class as published in 2026 (29 kr or 0.15% on Nordic
    markets, 49 kr or 0.2% elsewhere, about 0.25% to exchange currency); the
    minimum on Stockholm, Copenhagen and Helsinki is in their own currency,
    which this treats as NOK. Check your own class and set [costs].
    """

    home_min: float = 29.0
    home_rate: float = 0.0015
    foreign_min: float = 49.0
    foreign_rate: float = 0.002
    fx_rate: float = 0.0025
    max_share: float = 0.01
    fund_min: float = 0.0  # mutual funds: Nordnet charges no commission
    fund_rate: float = 0.0

    def of(
        self, amount: float, home_market: bool, other_currency: bool, mutual_fund: bool = False
    ) -> float:
        """The cost of one trade of `amount`: commission, plus the exchange if needed."""
        if amount <= 0:
            return 0.0
        if mutual_fund:
            minimum, rate = self.fund_min, self.fund_rate
        elif home_market:
            minimum, rate = self.home_min, self.home_rate
        else:
            minimum, rate = self.foreign_min, self.foreign_rate
        return max(minimum, rate * amount) + (self.fx_rate * amount if other_currency else 0.0)


# Nordnet's Nordic markets, where the home commission applies
HOME_SUFFIXES = (".OL", ".ST", ".CO", ".HE")


def is_home_market(ticker: str) -> bool:
    return ticker.upper().endswith(HOME_SUFFIXES)


@dataclass
class TickerTarget:
    target: float | None = None
    max: float | None = None
    # Held by choice (employee shares, say): no Exit from the score or band
    # alone; red flags, the journal's own rules and the caps still apply
    keep: bool = False


@dataclass
class TargetSettings:
    limits: Limits = field(default_factory=Limits)
    tickers: dict[str, TickerTarget] = field(default_factory=dict)
    costs: Costs = field(default_factory=Costs)
    core: str | None = None  # the core index fund's ticker ([core] fund)
    source: str | None = None  # the file read, or None for the defaults

    def position_cap(self, ticker: str) -> float:
        """
        The ticker's own max; else none for the core fund; else max_position,
        raised to a fixed target above it.
        """
        own = self.tickers.get(ticker)
        if own and own.max is not None:
            return own.max
        if ticker == self.core:
            return 1.0
        if own and own.target is not None:
            return max(self.limits.max_position, own.target)
        return self.limits.max_position


def load_targets(path: Path = DEFAULT_TARGETS) -> TargetSettings:
    """Limits and per-ticker targets from a TOML file; the defaults if it doesn't exist."""
    path = Path(path)
    if not path.exists():
        return TargetSettings()
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    unknown = set(raw) - {"limits", "ticker", "costs", "core"}
    if unknown:
        raise ValueError(f"{path.name}: unknown section(s) {sorted(unknown)}")

    limits = Limits()
    allowed = {f.name for f in fields(Limits)}
    for key, value in _table(raw.get("limits"), f"{path.name}: [limits]").items():
        if key not in allowed:
            raise ValueError(f"{path.name}: unknown limit {key!r} (known: {sorted(allowed)})")
        setattr(limits, key, _limit(value, type(getattr(limits, key)), f"{path.name}: {key}"))

    tickers: dict[str, TickerTarget] = {}
    for ticker, values in _table(raw.get("ticker"), f"{path.name}: [ticker]").items():
        values = _table(values, f"{path.name}: [ticker.{ticker!r}]")
        bad = set(values) - {"target", "max", "keep"}
        if bad:
            raise ValueError(f"{path.name}: {ticker}: unknown key(s) {sorted(bad)}")
        tickers[ticker.upper()] = TickerTarget(
            target=_fraction(values.get("target"), f"{ticker} target"),
            max=_fraction(values.get("max"), f"{ticker} max"),
            keep=_flag(values.get("keep", False), f"{ticker} keep"),
        )
    for name in ("max_position", "max_sector", "min_position"):
        _fraction(getattr(limits, name), name)

    core_table = _table(raw.get("core"), f"{path.name}: [core]")
    if set(core_table) - {"fund"}:
        raise ValueError(
            f"{path.name}: [core]: unknown key(s) {sorted(set(core_table) - {'fund'})}"
        )
    fund = core_table.get("fund")
    if fund is not None and (not isinstance(fund, str) or not fund.strip()):
        raise ValueError(f"{path.name}: [core] fund must be a ticker, got {fund!r}")
    core = fund.strip().upper() if fund else None

    costs = Costs()
    known = {f.name for f in fields(Costs)}
    for key, value in _table(raw.get("costs"), f"{path.name}: [costs]").items():
        if key not in known:
            raise ValueError(f"{path.name}: unknown cost {key!r} (known: {sorted(known)})")
        setattr(costs, key, _limit(value, float, f"{path.name}: {key}"))
    _fraction(costs.max_share, "max_share")
    return TargetSettings(limits=limits, tickers=tickers, costs=costs, core=core, source=str(path))


def _table(value: Any, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be a table, got {value!r}")
    return value


def _limit(value: Any, kind: type, what: str) -> float | int:
    """A limit of the default's type (whole numbers stay whole), zero or more."""
    whole = isinstance(value, int) and not isinstance(value, bool)
    if kind is int and not whole:
        raise ValueError(f"{what} must be a whole number, got {value!r}")
    if not (whole or isinstance(value, float)) or not math.isfinite(value):
        raise ValueError(f"{what} must be a number, got {value!r}")
    if value < 0:
        raise ValueError(f"{what} can't be negative, got {value!r}")
    return int(value) if kind is int else float(value)


def _flag(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{what} must be true or false, got {value!r}")
    return value


def _fraction(value: Any, what: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number, got {value!r}")
    number = float(value)
    if not 0 <= number <= 1:
        raise ValueError(f"{what} must be a fraction between 0 and 1, got {value}")
    return number


# ==================== Equal risk contribution ====================


def equal_risk_weights(cov: pd.DataFrame) -> pd.Series:
    """
    Weights (summing to 1) at which every asset contributes the same share
    of portfolio variance.

    Cyclical coordinate descent: each weight in turn is set to the positive
    root of Σii x_i² + (Σ_j≠i Σij x_j) x_i - σ(x) / n = 0, which makes its
    risk contribution x_i (Σx)_i equal σ(x) / n. Starts from inverse
    volatility, which is the answer when assets are uncorrelated.
    """
    sigma = cov.to_numpy(dtype=float)
    n = len(sigma)
    if n == 0:
        return pd.Series(dtype=float)
    diag = np.diag(sigma)
    x = 1 / np.sqrt(diag)
    x /= x.sum()
    budget = 1.0 / n
    for _ in range(ERC_MAX_SWEEPS):
        for i in range(n):
            others = float(sigma[i] @ x - sigma[i, i] * x[i])
            vol = math.sqrt(float(x @ sigma @ x))
            x[i] = (-others + math.sqrt(others**2 + 4 * sigma[i, i] * budget * vol)) / (
                2 * sigma[i, i]
            )
        contributions = x * (sigma @ x)
        if np.max(np.abs(contributions / contributions.sum() - budget)) < ERC_TOLERANCE:
            break
    return pd.Series(x / x.sum(), index=cov.columns)


# ==================== Targets ====================


def target_weights(
    weights: dict[str, float],
    cov: pd.DataFrame,
    sectors: dict[str, str],
    settings: TargetSettings,
    exits: set[str],
    frozen: set[str],
) -> tuple[dict[str, float], dict[str, Any]]:
    """
    Target weight per holding, and notes on how they were set.

    `weights` are the current weights; `cov` covers the holdings with
    enough history; `exits` get 0; `frozen` (Review, or no history) and the
    core fund keep their current weight. Returns ({ticker: target}, notes),
    where notes lists the fixed, the capped and any weight left unallocated
    because every holding hit a cap.
    """
    fixed: dict[str, float] = {}
    for ticker, weight in weights.items():
        own = settings.tickers.get(ticker)
        if ticker in exits:
            fixed[ticker] = 0.0
        elif own and own.target is not None:
            fixed[ticker] = own.target
        elif ticker == settings.core or ticker in frozen or ticker not in cov.columns:
            fixed[ticker] = weight
    free = [t for t in weights if t not in fixed]

    budget = max(0.0, 1.0 - sum(fixed.values()))
    targets = dict(fixed)
    if free:
        erc = equal_risk_weights(cov.loc[free, free])
        targets.update({t: float(erc[t]) * budget for t in free})
    capped = _apply_caps(targets, free, sectors, settings)

    notes = {
        "method": "equal risk contribution",
        "free": len(free),
        "fixed": sorted(t for t in fixed if t not in exits),
        "core": settings.core if settings.core in weights else None,
        "core_max": (settings.tickers.get(settings.core or "") or TickerTarget()).max,
        "capped": capped,
        "unallocated": max(0.0, 1.0 - sum(targets.values())),
        "limits": {
            "max_position": settings.limits.max_position,
            "max_sector": settings.limits.max_sector,
        },
        "source": settings.source,
    }
    return targets, notes


def _apply_caps(
    targets: dict[str, float],
    free: list[str],
    sectors: dict[str, str],
    settings: TargetSettings,
) -> list[str]:
    """Cap positions and sectors in place, spreading the excess over the uncapped free holdings."""
    limits = settings.limits
    position_cap = settings.position_cap

    capped: set[str] = set()
    for _ in range(CAP_ROUNDS):
        excess = 0.0
        for ticker in free:
            cap = position_cap(ticker)
            if targets[ticker] > cap + 1e-12:
                excess += targets[ticker] - cap
                targets[ticker] = cap
                capped.add(ticker)
        for sector in {sectors.get(t) or "Unknown" for t in free}:
            if sector in EXEMPT_SECTORS:
                continue
            members = [t for t, s in sectors.items() if s == sector and t in targets]
            total = sum(targets[t] for t in members)
            movable = [t for t in members if t in free and targets[t] > 0]
            if total <= limits.max_sector + 1e-12 or not movable:
                continue
            over = total - limits.max_sector
            movable_total = sum(targets[t] for t in movable)
            scale = max(0.0, 1 - over / movable_total)
            for t in movable:
                excess += targets[t] * (1 - scale)
                targets[t] *= scale
                capped.add(t)
        if excess <= 1e-12:
            break
        # Spread over free holdings that are below their cap and not in a full sector
        receivers = [
            t
            for t in free
            if t not in capped
            and targets[t] < position_cap(t) - 1e-12
            and not _sector_full(t, targets, sectors, limits)
        ]
        receiving = sum(targets[t] for t in receivers)
        if not receivers or receiving <= 0:
            break  # nowhere to put it: left unallocated
        for t in receivers:
            targets[t] += excess * targets[t] / receiving
    return sorted(capped)


def _sector_full(
    ticker: str, targets: dict[str, float], sectors: dict[str, str], limits: Limits
) -> bool:
    sector = sectors.get(ticker) or "Unknown"
    if sector in EXEMPT_SECTORS:
        return False
    total = sum(w for t, w in targets.items() if (sectors.get(t) or "Unknown") == sector)
    return total >= limits.max_sector - 1e-12
