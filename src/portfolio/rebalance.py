"""
Rebalance Proposals

Concrete trades from a portfolio review: sell Exits, trim towards target,
fix positions and sectors over their limits, add to Add holdings, and spend
what's left on the best candidates from the watchlist or `--candidates`.
The steps are explicit and run in order (see `propose_trades`):

1. Exit: sell everything.
2. Review and Check: no trade (look into the flag or the data first).
3. Trim, or above the position limit: sell down to the target or the cap.
4. A sector above its limit: sell its lowest-scoring stocks until it fits.
5. Cash (--cash, plus what the sales raised, minus the reserve) buys Add
   holdings up to their target, largest shortfall first.
6. Then candidates: a Look deeper verdict, not moving with a holding
   (weekly correlation >= 0.80), and a thesis the user wrote (on the
   watchlist, not the text `screen --add-to-watchlist` fills in, or an open
   journal entry); best score first. The `max_new` slots are shared over the
   accounts with cash, so one account's names can't take them all. The cash
   left in an account is split evenly over the new names that can go there;
   when an even split would make each trade cost more than
   `costs.max_share` or fall under `min_trade`, fewer and larger names are
   bought. Each is cut to fit the limits.
7. The core fund (`[core]` in targets.toml), if set: the cash left in ASK
   (and any new cash) buys it. It isn't bought in AF, where it would be
   taxed; AF cash left over gets a note that moving it to ASK is a
   withdrawal and a deposit.
8. Whole shares only; trades under `min_trade` are dropped (Exits aren't),
   and so are trades whose estimated cost is above `costs.max_share` of them.

Costs (targets.Costs, `[costs]` in targets.toml): commission per trade, the
minimum or a share of the amount, at the home (Nordic) or foreign rate, plus
the currency exchange when the listing currency isn't the base. They come out
of the cash, and each trade shows its own. A sale split over two accounts is
two trades and pays two commissions. Mutual funds (not ETFs) have no
commission at Nordnet (`fund_min`, `fund_rate`).

Accounts: sales come from ASK (and IPS) first, where gains are tax-free. A
sale in AF shows the estimated tax at `AF_TAX_RATE` (negative for a loss,
which is deductible against gains at the same rate), ignoring the
shielding deduction (skjermingsfradrag) and with the cost converted at
today's FX rate. ASK only takes shares in companies in the EEA, judged from
the company's country (Yahoo gives the headquarters, close to but not always
the domicile).

Cash is kept per account: what a sale raises stays in that account, and a
buy is paid from the account it goes into (ASK first for an EEA company, AF
for the rest). `--cash` is new money, not yet in an account, so it can top up
whichever account a buy goes into. A portfolio file without accounts has one
pool, and its buys are marked "ASK or AF" or "AF only".
"""

import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import pandas as pd

from ..data_fetcher import DataFetcher
from ..pipeline import AnalysisOptions
from ..utils.concurrency import DEFAULT_WORKERS, run_concurrently
from ..utils.fx import major_currency
from ..vetting.vet import LOOK_DEEPER, vet_ticker
from .exposure import closest_holding, measure_exposure
from .review import (
    ADD,
    CHECK,
    EXIT,
    REDUNDANT_CORRELATION,
    REVIEW,
    TAX_FREE_ACCOUNTS,
    TAXABLE_ACCOUNTS,
    TRIM,
    AccountPosition,
    Holding,
    HoldingReview,
    MarketData,
    PortfolioReview,
    apply_vet,
    has_data,
    is_under_review,
    unlabeled_account_note,
    unlabeled_accounts,
    value_holding,
)
from .targets import EXEMPT_SECTORS, TargetSettings

logger = logging.getLogger(__name__)

AF_TAX_RATE = 0.3784  # 22% on gains, grossed up by 1.72 (2025-2026)
SELL, BUY = "Sell", "Buy"
CASH = "Cash"  # the line for uninvested cash in the after-trade mix
FUND_UNITS = 10_000  # mutual fund units are bought to 4 decimals
NEW_CASH = "new cash"  # --cash: not in an account yet, deposited where it's spent

EEA_COUNTRIES = frozenset(
    {
        "Austria",
        "Belgium",
        "Bulgaria",
        "Croatia",
        "Cyprus",
        "Czech Republic",
        "Czechia",
        "Denmark",
        "Estonia",
        "Finland",
        "France",
        "Germany",
        "Greece",
        "Hungary",
        "Iceland",
        "Ireland",
        "Italy",
        "Latvia",
        "Liechtenstein",
        "Lithuania",
        "Luxembourg",
        "Malta",
        "Netherlands",
        "Norway",
        "Poland",
        "Portugal",
        "Romania",
        "Slovakia",
        "Slovenia",
        "Spain",
        "Sweden",
    }
)


@dataclass
class Trade:
    ticker: str
    name: str
    side: str  # Sell or Buy
    shares: float
    amount: float  # base currency
    account: str
    reason: str
    tax: float | None = None  # estimated tax on an AF sale (negative: a deductible loss)
    new: bool = False  # a candidate, not a holding
    cost: float = 0.0  # estimated commission and currency exchange, base currency
    # Driven by the score alone (an Exit, an Add, a new name), not by a weight
    # or limit; see scoring.bands for what the score is and isn't
    from_score: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "name": self.name,
            "side": self.side,
            "shares": self.shares,
            "amount": round(self.amount, 2),
            "account": self.account,
            "reason": self.reason,
            "tax": round(self.tax, 2) if self.tax is not None else None,
            "new": self.new,
            "cost": round(self.cost, 2),
            "from_score": self.from_score,
        }


@dataclass
class Proposal:
    base_currency: str
    trades: list[Trade] = field(default_factory=list)
    shares_after: dict[str, float] = field(default_factory=dict)
    cash: float = 0.0  # given
    reserve: float = 0.0
    proceeds: float = 0.0
    spent: float = 0.0
    notes: list[str] = field(default_factory=list)  # trades not made, and why
    warnings: list[str] = field(default_factory=list)  # about the inputs (account types)
    before: dict[str, Any] = field(default_factory=dict)  # exposure summaries
    after: dict[str, Any] = field(default_factory=dict)
    # The cash left per account (NEW_CASH for --cash not spent), when the
    # portfolio file has accounts; empty otherwise
    cash_by_account: dict[str, float] = field(default_factory=dict)

    @property
    def costs(self) -> float:
        """Estimated commission and currency exchange over all trades."""
        return sum(t.cost for t in self.trades)

    @property
    def cash_left(self) -> float:
        return self.cash + self.proceeds - self.spent - self.costs

    @property
    def tax(self) -> float:
        """Net estimated AF tax: gains less deductible losses."""
        return sum(t.tax or 0.0 for t in self.trades)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_currency": self.base_currency,
            "trades": [t.to_dict() for t in self.trades],
            "shares_after": self.shares_after,
            "cash": self.cash,
            "reserve": self.reserve,
            "proceeds": round(self.proceeds, 2),
            "spent": round(self.spent, 2),
            "cash_left": round(self.cash_left, 2),
            "costs": round(self.costs, 2),
            "tax": round(self.tax, 2),
            "cash_by_account": {a: round(v, 2) for a, v in self.cash_by_account.items()},
            "notes": self.notes,
            "warnings": self.warnings,
            "before": self.before,
            "after": self.after,
        }


# ==================== Trades ====================


def propose_trades(
    holdings: list[HoldingReview],
    candidates: list[HoldingReview],
    settings: TargetSettings,
    cash: float = 0.0,
    base_currency: str = "NOK",
    account_cash: dict[str, float] | None = None,
    core: HoldingReview | None = None,
) -> Proposal:
    """
    The trades for one review, in the order of the module docstring.

    `holdings` come from `review_portfolio` (actions, targets, values and
    prices in the base currency); `candidates` are vetted reviews with no
    shares, each with its written `thesis` (or None). `cash` is new money for
    any account, `account_cash` cash already in an account (by its label).
    `core` is the core fund's review when it isn't held yet. Amounts are in
    the base currency; targets are fractions of the holdings plus all the cash.
    """
    limits, costs = settings.limits, settings.costs
    account_cash = {a: v for a, v in (account_cash or {}).items() if v}
    given = cash + sum(account_cash.values())
    proposal = Proposal(base_currency=base_currency, cash=given, reserve=limits.cash_reserve)
    valued = [r for r in holdings if r.value and r.price_base]
    total = sum(r.value or 0.0 for r in valued) + given
    amounts: dict[str, float] = {r.holding.ticker: r.value or 0.0 for r in valued}
    shares: dict[str, float] = {r.holding.ticker: r.holding.shares for r in holdings}
    # Shares left per account, reduced by every sale (a holding can be trimmed
    # and then sold again for its sector)
    accounts: dict[str, list[AccountPosition]] = {
        r.holding.ticker: [replace(p) for p in r.holding.positions] for r in holdings
    }
    proposal.warnings = [
        unlabeled_account_note(a) for a in unlabeled_accounts(r.holding for r in valued)
    ]
    sectors: dict[str, str] = {r.holding.ticker: r.sector or "Unknown" for r in valued}
    if total <= 0:
        proposal.shares_after = shares
        return proposal
    # Cash per account (module docstring); one pool when the file has no accounts
    known = list(dict.fromkeys(p.account for r in holdings for p in _positions(r.holding)))
    pools: dict[str, float] = {NEW_CASH: cash}
    for label, amount in account_cash.items():
        name = next((k for k in known if k.upper() == label.upper()), label)
        known += [] if name in known else [name]
        pools[name] = pools.get(name, 0.0) + amount

    cap = settings.position_cap

    def sector_total(sector: str) -> float:
        return sum(a for t, a in amounts.items() if sectors.get(t) == sector)

    def cost_of(r: HoldingReview, amount: float) -> float:
        return costs.of(
            amount,
            home_market=is_home_market(r.holding.ticker),
            other_currency=major_currency(r.listing_currency or base_currency)[0]
            != base_currency.upper(),
            mutual_fund=r.mutual_fund,
        )

    def too_costly(ticker: str, reason: str, cost: float, value: float) -> bool:
        if value > 0 and cost <= costs.max_share * value:
            return False
        proposal.notes.append(
            f"{ticker}: {reason}, but its cost (about {cost:,.0f}, {cost / value:.1%} of "
            f"{value:,.0f}) is above the {costs.max_share:.1%} limit"
            if value > 0
            else f"{ticker}: {reason}, but there is nothing to trade"
        )
        return True

    def sell(r: HoldingReview, amount: float, reason: str, everything: bool = False) -> float:
        ticker, price = r.holding.ticker, r.price_base or 0.0
        n = shares[ticker] if everything else min(shares[ticker], math.floor(amount / price))
        value = n * price
        if n <= 0 or (not everything and value < limits.min_trade):
            if amount > 0:
                proposal.notes.append(f"{ticker}: {reason}, but the sale is under the minimum")
            return 0.0
        # Priced on a copy of the accounts first: a split sale pays twice
        pieces = _sell_by_account(r, n, reason, [replace(p) for p in accounts[ticker]])
        cost = sum(cost_of(r, t.amount) for t in pieces)
        if not everything and too_costly(ticker, reason, cost, value):
            return 0.0
        shares[ticker] -= n
        amounts[ticker] -= value
        proposal.proceeds += value
        for trade in _sell_by_account(r, n, reason, accounts[ticker]):
            trade.cost = cost_of(r, trade.amount)
            trade.from_score = everything and r.action == EXIT
            proposal.trades.append(trade)
            # The proceeds stay in the account sold from
            pool = trade.account if trade.account in known else NEW_CASH
            pools[pool] = pools.get(pool, 0.0) + trade.amount - trade.cost
        return value

    def accounts_for(r: HoldingReview) -> list[str]:
        """Where a buy of `r` can go: tax-free accounts first, then untyped ones, then AF."""
        if not known:
            return [NEW_CASH]
        rank = {**dict.fromkeys(TAX_FREE_ACCOUNTS, 0), **dict.fromkeys(TAXABLE_ACCOUNTS, 2)}
        ordered = sorted(known, key=lambda a: rank.get(a.upper(), 1))
        return [a for a in ordered if _can_hold(a, r)]

    def money(account: str) -> float:
        """Cash a buy in `account` can use: its own plus the new cash, less the reserve."""
        own = pools.get(account, 0.0) + (pools[NEW_CASH] if account != NEW_CASH else 0.0)
        return max(0.0, min(own, proposal.cash_left - limits.cash_reserve))

    def pick_account(r: HoldingReview, amount: float) -> str | None:
        """The first account, in order, with `amount`; else the one with the most cash."""
        options = accounts_for(r)
        if not options:
            return None
        return next((a for a in options if money(a) >= amount), max(options, key=money))

    def spend(account: str, amount: float) -> None:
        own = min(max(pools.get(account, 0.0), 0.0), amount) if account != NEW_CASH else 0.0
        if own:
            pools[account] -= own
        pools[NEW_CASH] -= amount - own

    def buy(
        r: HoldingReview,
        amount: float,
        reason: str,
        account: str | None = None,
        from_score: bool = True,
    ) -> float:
        ticker, price = r.holding.ticker, r.price_base or 0.0
        account = account or pick_account(r, amount)
        if account is None:
            proposal.notes.append(
                f"{ticker}: {reason}, but no account in the portfolio file can hold it "
                "(ASK takes EEA companies only)"
            )
            return 0.0
        available = money(account)
        sector = r.sector or "Unknown"
        room = [amount, cap(ticker) * total - amounts.get(ticker, 0.0), available]
        if sector not in EXEMPT_SECTORS:
            room.append(limits.max_sector * total - sector_total(sector))

        def units(value: float) -> float:
            """Whole shares; a mutual fund is bought for an amount, in units to 4 decimals."""
            if price <= 0:
                return 0
            if r.mutual_fund:
                return math.floor(max(0.0, value) / price * FUND_UNITS) / FUND_UNITS
            return math.floor(max(0.0, value) / price)

        n = units(min(room))
        # The cost comes out of the same cash: fewer shares until both fit
        while n > 0 and n * price + cost_of(r, n * price) > available:
            n = units(available - cost_of(r, n * price)) if r.mutual_fund else n - 1
        value = n * price
        cost = cost_of(r, value)
        if value <= 0 or value < limits.min_trade:
            if available < max(limits.min_trade, price) and amount >= available:
                why = "too little cash is left"
                if known:
                    why += " in " + " or ".join(accounts_for(r))
            elif amount < max(limits.min_trade, price):
                why = "the gap is under the minimum trade"
            else:
                why = "the position or sector limit leaves too little room"
            proposal.notes.append(f"{ticker}: {reason}, but {why}")
            return 0.0
        if too_costly(ticker, reason, cost, value):
            return 0.0
        shares[ticker] = shares.get(ticker, 0.0) + n
        amounts[ticker] = amounts.get(ticker, 0.0) + value
        sectors[ticker] = sector
        proposal.spent += value
        spend(account, value + cost)
        label = buy_account(r) if account == NEW_CASH else account
        if r.is_fund and account.upper() in TAX_FREE_ACCOUNTS and not r.is_core:
            label += " (check ASK eligibility)"
        proposal.trades.append(
            Trade(
                ticker,
                r.holding.name,
                BUY,
                n,
                value,
                label,
                reason,
                new=r.holding.shares == 0,
                cost=cost,
                # Add holdings and new names both rest on a Look deeper verdict
                from_score=from_score,
            )
        )
        return value

    def fits(r: HoldingReview, size: float) -> bool:
        """A buy of `size` is at least the minimum trade and within the cost limit."""
        return size >= limits.min_trade and cost_of(r, size) <= costs.max_share * size

    # 1. Exit
    for r in valued:
        if r.action == EXIT:
            sell(r, amounts[r.holding.ticker], f"Exit: {_first(r.reasons)}", everything=True)

    # 2. Review and Check: no trade. 3. Trim and the position limit
    frozen = {
        r.holding.ticker
        for r in valued
        if r.action in (REVIEW, CHECK) or is_under_review(r) or not has_data(r)
    }
    for r in valued:
        ticker = r.holding.ticker
        if r.action == EXIT or ticker in frozen:
            continue
        target = (r.target_weight or 0.0) * total
        limit = cap(ticker) * total
        if amounts[ticker] > limit:
            sell(r, amounts[ticker] - limit, f"above the {cap(ticker):.0%} position limit")
        elif r.action == TRIM and amounts[ticker] > target:
            sell(r, amounts[ticker] - target, f"Trim to target {r.target_weight or 0:.1%}")
        elif r.action == TRIM:
            proposal.notes.append(f"{ticker}: Trim, but already at its target; {_first(r.reasons)}")

    # 4. Sector limit: the lowest-scoring stocks go first
    for sector in sorted(set(sectors.values()) - set(EXEMPT_SECTORS)):
        over = sector_total(sector) - limits.max_sector * total
        if over <= 0:
            continue
        reason = f"{sector} above the {limits.max_sector:.0%} sector limit"
        sellable = [
            r
            for r in valued
            if sectors[r.holding.ticker] == sector
            and r.holding.ticker not in frozen
            and shares[r.holding.ticker] > 0
        ]
        for r in sorted(sellable, key=lambda r: r.score or 0.0):
            # What whole-share rounding leaves over isn't a sale to note
            if over < max(limits.min_trade, 1e-9):
                break
            if over < (r.price_base or 0.0):
                continue
            over -= sell(r, min(over, amounts[r.holding.ticker]), reason)

    # 5. Add holdings, largest shortfall first
    shortfalls = [
        (r, (r.target_weight or 0.0) * total - amounts[r.holding.ticker])
        for r in valued
        if r.action == ADD
    ]
    for r, shortfall in sorted(shortfalls, key=lambda rs: rs[1], reverse=True):
        if shortfall > 0:
            buy(r, shortfall, f"Add to target {r.target_weight or 0:.1%}")

    # 6. Candidates: the cash left in an account, split evenly over the new
    # names that can go there (fewer, larger names when a split would be too
    # small or too costly a trade)
    eligible = []
    for c in sorted(candidates, key=lambda c: c.score or 0.0, reverse=True):
        why_not = _not_a_buy(c, held=c.holding.ticker in amounts)
        if why_not:
            proposal.notes.append(f"{c.holding.ticker}: not bought ({why_not})")
        else:
            eligible.append(c)
    # The new-name slots, shared over the accounts with cash (most cash first)
    with_cash = [a for a in known or [NEW_CASH] if money(a) > 0 and money(a) >= limits.min_trade]
    slots = _share_slots(limits.max_new, sorted(with_cash, key=money, reverse=True))
    used = dict.fromkeys(slots, 0)
    for i, c in enumerate(eligible):
        ticker = c.holding.ticker
        reason = f"new: {c.call} {c.score or 0:.0f}/100"
        account = pick_account(c, limits.min_trade)
        if account is None:
            buy(c, 0.0, reason)  # notes that no account can hold it
            continue
        where = f" in {account}" if known else ""
        if account in slots and used[account] >= slots[account]:
            proposal.notes.append(
                f"{ticker}: not bought (already {slots[account]} new names{where})"
                if slots[account]
                else f"{ticker}: not bought (no new-name slot{where}; max_new {limits.max_new})"
            )
            continue
        left = slots.get(account, 1) - used.get(account, 0)
        sharing = len([x for x in eligible[i:] if account in accounts_for(x)][:left])
        pot = money(account)
        size = next((pot / n for n in range(sharing, 0, -1) if fits(c, pot / n)), pot)
        if buy(c, size, reason, account) > 0:
            used[account] = used.get(account, 0) + 1

    # 7. The core fund: the cash left in ASK (and new cash)
    if settings.core:
        fund = next((r for r in valued if r.holding.ticker == settings.core), None) or core
        homes = [a for a in known if a.upper() in TAX_FREE_ACCOUNTS] if known else [NEW_CASH]
        if fund is None or not fund.price_base:
            proposal.notes.append(f"{settings.core}: the core fund, but it has no price")
        elif fund.holding.ticker in frozen:
            proposal.notes.append(f"{settings.core}: the core fund, but it's under Review")
        elif homes and money(homes[0]) >= max(
            limits.min_trade, 0.0 if fund.mutual_fund else fund.price_base
        ):
            where = f" in {homes[0]}" if known else ""
            buy(fund, money(homes[0]), f"core fund: the cash left{where}", homes[0], False)
        for account in (a for a in known if a.upper() in TAXABLE_ACCOUNTS and homes):
            idle = pools.get(account, 0.0)
            if idle >= max(limits.min_trade, 1.0):
                proposal.notes.append(
                    f"{settings.core}: not bought with the {idle:,.0f} left in {account}; "
                    f"the core fund belongs in {homes[0]}, so move the cash there "
                    "(a withdrawal and a deposit; no tax on cash)"
                )

    proposal.shares_after = {t: n for t, n in shares.items() if n > 0}
    if known:
        proposal.cash_by_account = {a: v for a, v in pools.items() if abs(v) >= 0.5}
    return proposal


def _share_slots(slots: int, accounts: list[str]) -> dict[str, int]:
    """`slots` spread evenly over the accounts; the first ones get any remainder."""
    if not accounts:
        return {}
    each, extra = divmod(slots, len(accounts))
    return {a: each + (1 if i < extra else 0) for i, a in enumerate(accounts)}


def _positions(h: Holding) -> list[AccountPosition]:
    return h.positions or [AccountPosition(a, 0.0, None) for a in h.accounts]


def _can_hold(account: str, r: HoldingReview) -> bool:
    """ASK (and IPS) take shares in EEA companies only; funds are left to the user."""
    if account.upper() in TAX_FREE_ACCOUNTS:
        return r.is_fund or r.country in EEA_COUNTRIES
    return True  # AF, the new cash, or an account without a type


def _not_a_buy(c: HoldingReview, held: bool) -> str | None:
    if held:
        return "already held"
    if c.error or not c.vet:
        return f"no data: {c.error or 'not vetted'}"
    if c.is_fund:
        return "a fund; add it to the portfolio file to size it"
    if c.call != LOOK_DEEPER:
        return f"verdict {c.call}"
    if c.moves_with:
        return f"moves with {c.moves_with[0]} ({c.moves_with[1]:.2f})"
    if not c.price_base:
        return "no price"
    if not c.thesis:
        return "no written thesis: add one on the watchlist or in the journal"
    return None


def _sell_by_account(
    r: HoldingReview, n: float, reason: str, left: list[AccountPosition]
) -> list[Trade]:
    """
    Split a sale over the accounts, tax-free ones first, with the tax on AF
    sales. `left` is the shares still held per account; it's reduced.
    """
    h = r.holding
    price = r.price_base or 0.0
    positions = sorted(left, key=lambda p: 0 if p.account.upper() in TAX_FREE_ACCOUNTS else 1)
    if not positions:
        return [Trade(h.ticker, h.name, SELL, n, n * price, ", ".join(h.accounts), reason)]
    trades = []
    remaining = n
    for position in positions:
        part = min(remaining, position.shares)
        if part <= 0:
            continue
        remaining -= part
        position.shares -= part
        tax = None
        cost = position.cost_basis or h.cost_basis
        if position.account.upper() in TAXABLE_ACCOUNTS and cost and r.cost_price:
            # Cost in the base currency, converted at today's rate. A loss is
            # deductible at the same rate, so its "tax" is negative.
            gain = part * (price - cost * price / r.cost_price)
            tax = gain * AF_TAX_RATE
        trades.append(
            Trade(h.ticker, h.name, SELL, part, part * price, position.account, reason, tax)
        )
    return trades


# Nordnet's Nordic markets, where the home commission applies
HOME_SUFFIXES = (".OL", ".ST", ".CO", ".HE")


def is_home_market(ticker: str) -> bool:
    return ticker.upper().endswith(HOME_SUFFIXES)


def buy_account(r: HoldingReview) -> str:
    """Where a buy can go: ASK only takes shares in EEA companies."""
    if r.is_fund:
        return "check ASK eligibility"
    if not r.country:
        return "AF (country unknown)"
    return "ASK or AF" if r.country in EEA_COUNTRIES else "AF only (not EEA)"


def _first(reasons: list[str]) -> str:
    return reasons[0] if reasons else ""


# ==================== Orchestration ====================


def rebalance_portfolio(
    review: PortfolioReview,
    candidates: list[str],
    settings: TargetSettings,
    cash: float = 0.0,
    fetcher: DataFetcher | None = None,
    account_cash: dict[str, float] | None = None,
    options: AnalysisOptions | None = None,
    workers: int = DEFAULT_WORKERS,
    data_dir: str = "data",
    progress: Callable[[str, Exception | None], None] | None = None,
    theses: Mapping[str, str] | None = None,
) -> Proposal:
    """
    Vet the candidates, propose trades, and measure the exposure after them.
    `theses` are the user's written theses by ticker (`written_theses`): a
    candidate without one isn't bought.
    """
    fetcher = fetcher or DataFetcher(cache_dir=data_dir)
    options = options or AnalysisOptions(include_context=False)
    market = MarketData(fetcher, review.base_currency, options.use_cache)
    held = {r.holding.ticker: r for r in review.holdings}
    wanted = list(dict.fromkeys(c.upper() for c in candidates))
    vetted = _vet_candidates(
        [t for t in wanted if t not in held],
        fetcher,
        options,
        workers,
        data_dir,
        progress,
    )
    for c in vetted:
        c.thesis = (theses or {}).get(c.holding.ticker)
    core = None
    if settings.core and settings.core not in held:
        (core,) = _vet_candidates([settings.core], fetcher, options, 1, data_dir, progress)
        core.is_core = True
    extra = [core] if core is not None else []
    exposure = review.exposure
    closes = dict(exposure.closes) if exposure else {}
    local = dict(exposure.local_closes) if exposure else {}
    for c in [*vetted, *extra]:
        value_holding(c, review.base_currency, market.rate)
        ticker = c.holding.ticker
        own = market.closes(ticker)
        converted = market.base_closes(ticker, c.listing_currency) if c.listing_currency else None
        if own is None or converted is None:
            continue
        closes[ticker], local[ticker] = converted, own
        if exposure is not None:
            c.moves_with = _moves_with(converted, exposure.returns)

    proposal = propose_trades(
        review.holdings, vetted, settings, cash, review.base_currency, account_cash, core
    )
    proposal.notes += [
        f"{t}: not bought as a new name (already held; its action is {held[t].action})"
        for t in wanted
        if t in held
    ]
    proposal.before = review.summary.get("exposure") or {}
    after = _after_trades(
        [*review.holdings, *vetted, *extra], proposal.shares_after, proposal.cash_left
    )
    benchmarks = exposure.benchmarks if exposure else market.benchmarks()
    proposal.after = _with_cash(
        measure_exposure(after, closes, benchmarks, local).summary,
        1.0 - sum(r.weight or 0.0 for r in after),
    )
    return proposal


def _vet_candidates(
    tickers: list[str],
    fetcher: DataFetcher,
    options: AnalysisOptions,
    workers: int,
    data_dir: str,
    progress: Callable[[str, Exception | None], None] | None,
) -> list[HoldingReview]:
    def vet(ticker: str) -> tuple[dict[str, Any], dict[str, Any]]:
        result = vet_ticker(ticker, fetcher=fetcher, options=options, data_dir=data_dir)
        return result.to_dict(), result.report.get("info") or {}

    reviews = []
    for ticker, outcome, error in run_concurrently(vet, tickers, workers=workers):
        review = HoldingReview(holding=Holding(ticker, ticker, 0.0, None, ""))
        if error is not None or outcome is None:
            review.error = str(error or "no result")
        else:
            data, info = outcome
            review.holding.name = str(info.get("name") or ticker)
            apply_vet(review, data, info)
        reviews.append(review)
        if progress:
            progress(ticker, error)
    return reviews


def _moves_with(closes: pd.Series, returns: pd.DataFrame) -> tuple[str, float] | None:
    """The holding a candidate moves with most (weekly correlation >= the threshold)."""
    best = closest_holding(closes, returns)
    return best if best is not None and best[1] >= REDUNDANT_CORRELATION else None


def _after_trades(
    reviews: list[HoldingReview], shares: dict[str, float], cash: float = 0.0
) -> list[HoldingReview]:
    """
    Copies of the reviews valued at the post-trade share counts. Weights are
    of the holdings plus the cash left, the basis the limits are set on.
    """
    after = []
    for r in reviews:
        n = shares.get(r.holding.ticker, 0.0)
        value = n * (r.price_base or 0.0)
        after.append(replace(r, value=value or None, beta=None, risk_share=None))
    total = sum(r.value or 0.0 for r in after) + max(0.0, cash)
    for r in after:
        r.weight = (r.value or 0.0) / total if total and r.value else None
    return after


def _with_cash(summary: dict[str, Any], cash_share: float) -> dict[str, Any]:
    """The cash left as its own line in the sector, country and currency mix."""
    if cash_share < 0.0005:  # it would show as 0.0%
        return summary
    for key in ("by_sector", "by_country", "by_currency"):
        if key in summary:
            summary[key] = [*summary[key], {"name": CASH, "weight": cash_share, "risk": 0.0}]
    return summary
