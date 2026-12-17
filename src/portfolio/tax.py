"""
Tax in AF and ASK (Phase 15): the AF tax on a sale, and loss harvesting.

Norwegian rules for a personal investor, checked against Skatteetaten
(Skatte-ABC) and Nordnet on 2026-12-17; the sources are in docs/DESIGN.md:

- A gain on shares in AF is taxed at 22% times 1.72 = 37.84% (2026). A loss
  is multiplied by 1.72 and deducted from ordinary income (alminnelig
  inntekt) at 22%, so it is worth 37.84% of the loss, salary included; it
  does not reduce trygdeavgift or trinnskatt. In ASK a sale is neither
  taxed nor deductible.
- The gain or loss counts in the year of the trade: it is timed when the
  ownership passes, which normally is the trade (agreement) date.
- No fixed rule against buying back the same share, but the sale must be
  real: the seller should carry a real price risk before buying back (a few
  trading days, by Nordnet's rule of thumb), or the tax office can set the
  pair aside (gjennomskjæring).
- The shielding deduction (skjermingsfradrag) for a year goes to whoever
  owns the share on 31 December. Unused shielding can't create or increase
  a deductible loss, and lapses when the share is sold: a cost of
  harvesting that isn't counted here (the portfolio file has no purchase
  dates); it is small for a share held a year or two.

A harvest sells a position at a loss in AF and buys it back (or a close
substitute) after a few trading days, so the portfolio's exposure doesn't
change; the deduction comes now and a larger taxable gain later, so it is
mostly a deferral. `find_harvests` lists the AF positions with a loss of at
least `min_harvest`, with the tax value, the cost of selling and of buying
back, and the net.
"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from ..utils.fx import major_currency
from .targets import Costs, is_home_market

if TYPE_CHECKING:
    from .review import AccountPosition, HoldingReview

AF_TAX_RATE = 0.3784  # 22% on gains, grossed up by 1.72 (2025-2026)
TAXABLE_ACCOUNTS = ("AF",)
TAX_FREE_ACCOUNTS = ("ASK", "IPS")

HARVEST, MARGINAL, NOT_WORTH_IT = "Harvest", "Marginal", "Not worth it"
# A harvest keeps at least this share of its tax value after costs; above zero
# but below it is Marginal (the spread and the price risk while out eat the rest)
GOOD_NET_SHARE = 0.5


def af_gain(
    review: HoldingReview,
    shares: float,
    position: AccountPosition | None,
    base_currency: str,
) -> float | None:
    """
    The gain (negative for a loss) on selling `shares` of a position at
    today's price, in the base currency. The cost is the position's NOK cost
    at the purchase-date rates when the base is NOK and the portfolio file
    has it (the figure the tax uses); otherwise the cost per share in the
    holding's currency, converted at today's FX rate. None without a price
    or a cost.
    """
    price = review.price_base
    if not price:
        return None
    if position is not None and position.cost_nok and base_currency.upper() == "NOK":
        return shares * (price - position.cost_nok)
    cost_basis = (position.cost_basis if position else None) or review.holding.cost_basis
    if not cost_basis or not review.cost_price:
        return None
    return shares * (price - cost_basis * price / review.cost_price)


def trade_cost(costs: Costs, review: HoldingReview, amount: float, base_currency: str) -> float:
    """One trade's estimated cost: commission plus the currency exchange, if any."""
    return costs.of(
        amount,
        home_market=is_home_market(review.holding.ticker),
        other_currency=major_currency(review.listing_currency or base_currency)[0]
        != base_currency.upper(),
        mutual_fund=review.mutual_fund,
    )


@dataclass
class Harvest:
    """One AF position at a loss: what selling it is worth in tax, and what it costs."""

    ticker: str
    name: str
    account: str
    shares: float
    value: float  # base currency, today
    loss: float  # positive, base currency
    tax_value: float  # loss x AF_TAX_RATE
    sell_cost: float
    buy_back_cost: float
    listing_currency: str | None = None

    @property
    def net(self) -> float:
        """Tax value less the cost of selling and buying back (exposure kept)."""
        return self.tax_value - self.sell_cost - self.buy_back_cost

    @property
    def net_without_buy_back(self) -> float:
        return self.tax_value - self.sell_cost

    @property
    def verdict(self) -> str:
        if self.net <= 0:
            return NOT_WORTH_IT
        return HARVEST if self.net >= GOOD_NET_SHARE * self.tax_value else MARGINAL

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "net": self.net,
            "net_without_buy_back": self.net_without_buy_back,
            "verdict": self.verdict,
        }


def find_harvests(
    reviews: Iterable[HoldingReview],
    costs: Costs,
    base_currency: str,
    min_loss: float,
) -> list[Harvest]:
    """
    Every AF position with a loss of at least `min_loss` (base currency),
    best net first. ASK and IPS are never listed: a loss there isn't
    deductible until the account is closed.
    """
    found: list[Harvest] = []
    for r in reviews:
        h = r.holding
        price = r.price_base
        if not price:
            continue
        for position in h.positions:
            if position.account.upper() not in TAXABLE_ACCOUNTS or position.shares <= 0:
                continue
            gain = af_gain(r, position.shares, position, base_currency)
            if gain is None or gain >= 0 or -gain < min_loss:
                continue
            value = position.shares * price
            cost = trade_cost(costs, r, value, base_currency)
            found.append(
                Harvest(
                    ticker=h.ticker,
                    name=h.name,
                    account=position.account,
                    shares=position.shares,
                    value=value,
                    loss=-gain,
                    tax_value=-gain * AF_TAX_RATE,
                    sell_cost=cost,
                    buy_back_cost=cost,
                    listing_currency=r.listing_currency,
                )
            )
    return sorted(found, key=lambda x: x.net, reverse=True)


HARVEST_NOTES = [
    "The loss counts in the year of the trade (the trade date, Skatte-ABC A-5-8): sell by the "
    "last trading day of the year.",
    "Buy back after a few trading days, not the same day: the sale must carry a real price "
    "risk, or the tax office can set the pair aside (gjennomskjæring). Or buy a close substitute.",
    "Bought back by 31 December, the new shares get this year's shielding deduction (it goes to "
    "the owner at year-end); unused shielding on the shares sold lapses and isn't counted here.",
    "A loss deducts 37.84% (22% x 1.72) from ordinary income, salary included, but not from "
    "trygdeavgift or trinnskatt. Most of it is a deferral: the buy-back has a lower cost price.",
    "The loss uses Nordnet's NOK cost at the purchase-date rates (cost_nok, from the holdings "
    "export); without it, the cost converted at today's rate. Costs are commission and exchange "
    "from [costs]; spreads are not included.",
]
