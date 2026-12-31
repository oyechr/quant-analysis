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

Placement (`find_placements`): an EEA company's share can be held in either
account, and ASK defers what AF taxes every year. Dividends in AF are taxed
at 37.84% above the shielding deduction (the NOK cost times the shielding
rate); in ASK they are taxed only when more than was deposited is withdrawn
(Skatte-ABC A-10-5.4.1). Foreign withholding tax is paid now in either
account: AF credits it against the Norwegian tax the same year, ASK only at
a taxable withdrawal. So the yearly saving of ASK is the AF tax on the
dividend above the shielding, less the withholding paid anyway, and moving
costs a sale in AF (with the tax on its gain, or the deduction for its loss)
and a buy in ASK. A share can't be moved from AF to ASK without realising it.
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
MOVE = "Move"
# A harvest keeps at least this share of its tax value after costs; above zero
# but below it is Marginal (the spread and the price risk while out eat the rest)
GOOD_NET_SHARE = 0.5

# Shielding rate for personal shareholders, 2025 (Skatteetaten); the 2026 rate
# is set in January 2027. The deduction is about the NOK cost times the rate.
SHIELDING_RATE = 0.036
HOME_COUNTRY = "Norway"
# Withholding on dividends from other EEA countries at the usual treaty rate;
# a higher rate at source is reclaimable down to it
FOREIGN_WITHHOLDING = 0.15
# A move pays for itself within this many years: Move; within the longer one,
# Marginal (the saving is a deferral, and the price can move while out)
MOVE_WITHIN_YEARS = 3.0
MARGINAL_WITHIN_YEARS = 10.0

# ASK takes shares in companies resident in the EEA (Yahoo gives the
# headquarters, close to but not always the domicile)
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


@dataclass
class Placement:
    """An EEA share held in AF: what holding it in ASK would save a year, and what moving costs."""

    ticker: str
    name: str
    shares: float
    value: float  # base currency, today
    dividend_yield: float  # fraction
    dividend: float  # a year, at today's yield
    shielding: float  # a year: the NOK cost times SHIELDING_RATE
    withholding_rate: float  # 0 at home, FOREIGN_WITHHOLDING elsewhere
    yearly_saving: float  # the AF tax a year that ASK defers
    gain: float  # negative for a loss
    sell_cost: float  # in AF
    buy_cost: float  # in ASK
    listing_currency: str | None = None

    @property
    def tax_on_move(self) -> float:
        """The AF tax on selling now; negative for a loss (a deduction)."""
        return self.gain * AF_TAX_RATE

    @property
    def one_off(self) -> float:
        """Moving: the tax on the AF sale (less a loss's deduction) plus both trades."""
        return self.tax_on_move + self.sell_cost + self.buy_cost

    @property
    def break_even_years(self) -> float | None:
        """Years of saving to pay for the move; None when the move costs nothing."""
        if self.one_off <= 0:
            return None
        return self.one_off / self.yearly_saving

    @property
    def verdict(self) -> str:
        years = self.break_even_years
        if years is None or years <= MOVE_WITHIN_YEARS:
            return MOVE
        return MARGINAL if years <= MARGINAL_WITHIN_YEARS else NOT_WORTH_IT

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "tax_on_move": self.tax_on_move,
            "one_off": self.one_off,
            "break_even_years": self.break_even_years,
            "verdict": self.verdict,
        }


def yearly_af_saving(dividend: float, shielding: float, withholding_rate: float) -> float:
    """
    The AF tax a year that ASK defers. AF: 37.84% of the dividend above the
    shielding, and never less than the foreign withholding (the credit is
    capped at the Norwegian tax). ASK pays the withholding now as well.
    """
    withheld = withholding_rate * dividend
    af_tax = max(withheld, max(dividend - shielding, 0.0) * AF_TAX_RATE)
    return max(af_tax - withheld, 0.0)


def find_placements(
    reviews: Iterable[HoldingReview],
    costs: Costs,
    base_currency: str,
    accounts: Iterable[str],
) -> list[Placement]:
    """
    Every AF position in an EEA company that would be taxed less in ASK,
    quickest to pay for itself first. Empty unless the base is NOK (the rules
    are Norwegian) and the portfolio has an ASK. Funds are left out: whether
    one is eligible for ASK depends on its equity share, which Yahoo doesn't give.
    """
    if base_currency.upper() != "NOK" or not any(a.upper() in TAX_FREE_ACCOUNTS for a in accounts):
        return []
    found: list[Placement] = []
    for r in reviews:
        h = r.holding
        price = r.price_base
        if r.is_fund or r.country not in EEA_COUNTRIES or not price or not r.dividend_yield:
            continue
        for position in h.positions:
            if position.account.upper() not in TAXABLE_ACCOUNTS or position.shares <= 0:
                continue
            gain = af_gain(r, position.shares, position, base_currency)
            if gain is None:
                continue
            value = position.shares * price
            dividend = value * r.dividend_yield
            shielding = (value - gain) * SHIELDING_RATE  # value less gain = the NOK cost
            withholding = 0.0 if r.country == HOME_COUNTRY else FOREIGN_WITHHOLDING
            saving = yearly_af_saving(dividend, shielding, withholding)
            if saving <= 0:
                continue
            cost = trade_cost(costs, r, value, base_currency)
            found.append(
                Placement(
                    ticker=h.ticker,
                    name=h.name,
                    shares=position.shares,
                    value=value,
                    dividend_yield=r.dividend_yield,
                    dividend=dividend,
                    shielding=shielding,
                    withholding_rate=withholding,
                    yearly_saving=saving,
                    gain=gain,
                    sell_cost=cost,
                    buy_cost=cost,
                    listing_currency=r.listing_currency,
                )
            )
    return sorted(found, key=lambda p: p.break_even_years or 0.0)


PLACEMENT_NOTES = [
    "ASK defers the tax rather than removing it: dividends and gains are taxed when more than "
    "was deposited is withdrawn (Skatte-ABC A-10-5.4.1). The yearly saving counts the AF tax a "
    "year as saved, which a long holding comes close to.",
    f"Dividends in AF are taxed at 37.84% above the shielding deduction, about the NOK cost "
    f"times the shielding rate ({SHIELDING_RATE:.1%} for 2025; the 2026 rate is set in January "
    "2027). Today's yield is assumed to continue.",
    f"Foreign EEA dividends lose {FOREIGN_WITHHOLDING:.0%} withholding in either account (the "
    "usual treaty rate); AF credits it the same year, ASK only at a taxable withdrawal.",
    "A share can't move from AF to ASK without being sold: the move is a sale in AF, with tax on "
    "the gain or a deduction for the loss, and a buy in ASK. Buy after a few trading days, as "
    "with a harvest. Unused shielding on the shares sold isn't counted.",
]
