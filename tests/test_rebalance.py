"""
Tests for rebalance proposals (src/portfolio/rebalance.py). Tickers, amounts
and accounts are made up; real holdings never go in tests.
"""

import json

import click
import pandas as pd
import pytest
from click.testing import CliRunner

from src.cli import cli
from src.data_fetcher import DataFetcher
from src.pipeline import AnalysisOptions
from src.portfolio import (
    Holding,
    HoldingReview,
    Limits,
    TargetSettings,
    load_portfolio,
    propose_trades,
    rebalance_portfolio,
    render_proposal_text,
    review_portfolio,
)
from src.portfolio.rebalance import AF_TAX_RATE, BUY, SELL, buy_account
from src.portfolio.render import proposal_headline
from src.portfolio.review import ADD, CHECK, EXIT, HOLD, REVIEW, TRIM, AccountPosition
from src.portfolio.targets import Costs, TickerTarget

LOOSE = {"max_position": 1.0, "max_sector": 1.0, "min_trade": 0.0, "max_new": 3}
# The step tests check exact amounts; costs have tests of their own
FREE = Costs(
    home_min=0.0, home_rate=0.0, foreign_min=0.0, foreign_rate=0.0, fx_rate=0.0, max_share=1.0
)


def _r(
    ticker,
    action=HOLD,
    value=10_000.0,
    price=100.0,
    target=None,
    sector=None,
    score=55.0,
    call="Watch",
    positions=None,
    **kwargs,
):
    """A reviewed holding worth `value` at `price` a share (base currency)."""
    shares = value / price
    holding = Holding(
        ticker,
        ticker,
        shares,
        kwargs.pop("cost", None),
        "NOK",
        accounts=[p.account for p in positions or []],
        positions=positions or [],
    )
    flags = kwargs.pop("flags", [])
    return HoldingReview(
        holding=holding,
        action=action,
        reasons=[f"{action} reason"],
        vet={
            "header": {"score": score, "signal": "Mixed"},
            "verdict": {"call": call},
            "red_flags": [{"severity": "high", "title": f} for f in flags],
        },
        sector=sector or f"Sector {ticker}",
        price=price,
        price_base=price,
        cost_price=price,
        value=value,
        target_weight=target,
        **kwargs,
    )


def _candidate(ticker, score, call="Look deeper", price=50.0, thesis="Written thesis", **kwargs):
    c = _r(ticker, value=0.0, price=price, score=score, call=call, thesis=thesis, **kwargs)
    c.holding.shares = 0.0
    c.value = None
    return c


def _propose(holdings, candidates=(), cash=0.0, costs=None, **limits):
    settings = TargetSettings(limits=Limits(**{**LOOSE, **limits}), costs=costs or FREE)
    return propose_trades(list(holdings), list(candidates), settings, cash)


def _trades(proposal, side=None):
    return {t.ticker: t for t in proposal.trades if side is None or t.side == side}


class TestSteps:
    def test_exit_sells_everything_even_under_the_minimum(self):
        p = _propose(
            [_r("OUT", EXIT, value=500.0, target=0.0), _r("A", value=9500.0)], min_trade=2000
        )
        trade = _trades(p)["OUT"]
        assert (trade.side, trade.shares, trade.amount) == (SELL, 5, 500.0)
        assert p.shares_after.get("OUT") is None
        assert p.proceeds == 500.0 and p.cash_left == 500.0

    def test_score_driven_trades_are_marked(self):
        # The Exit, the Add and the new name rest on the score; the trim doesn't
        p = _propose(
            [
                _r("OUT", EXIT, value=2000.0, target=0.0),
                _r("FAT", TRIM, value=5000.0, target=0.2),
                _r("THIN", ADD, value=1000.0, target=0.3),
                _r("A", value=2000.0, target=0.2),
            ],
            [_candidate("NEW", 70.0)],
            cash=1000.0,
        )
        marked = {t.ticker: t.from_score for t in p.trades}
        assert marked == {"OUT": True, "FAT": False, "THIN": True, "NEW": True}

        text = render_proposal_text(p.to_dict())
        assert "SELL*" in text and "BUY*" in text and "\n  SELL " in text
        assert "* From the score alone" in text

    def test_review_and_check_never_trade(self):
        p = _propose(
            [
                _r("FLAG", REVIEW, value=8000.0, target=0.1, flags=["Altman"]),
                _r("NODATA", CHECK, value=2000.0, target=0.1),
            ],
            max_position=0.2,
        )
        assert p.trades == []

    def test_a_check_holding_with_a_vet_but_no_score_never_trades(self):
        # Vetted and priced but unscored: above the position limit, and in a
        # sector above its limit where it would otherwise be sold first
        holdings = [
            _r("NOSCORE", CHECK, value=3600.0, sector="Energy", score=None),
            _r("E2", value=2400.0, sector="Energy", score=40.0),
            _r("T", value=4000.0, sector="Tech"),
        ]
        p = _propose(holdings, max_position=0.35, max_sector=0.4)
        assert "NOSCORE" not in _trades(p)
        assert _trades(p)["E2"].amount == 2000.0  # the sector is fixed with the others

    def test_sector_rounding_leaves_no_false_note(self):
        # 2000 over: E1 sells 6 shares (1800) and leaves 200, under one E2 share
        holdings = [
            _r("E1", value=3000.0, price=300.0, sector="Energy", score=50.0),
            _r("E2", value=3000.0, price=500.0, sector="Energy", score=60.0),
            _r("T", value=4000.0, sector="Tech"),
        ]
        p = _propose(holdings, max_sector=0.4)
        assert list(_trades(p)) == ["E1"] and _trades(p)["E1"].amount == 1800.0
        assert p.notes == []

    def test_sector_overshoot_under_the_minimum_trade_isnt_noted(self):
        holdings = [
            _r("E1", value=3000.0, price=10.0, sector="Energy", score=50.0),
            _r("E2", value=3000.0, price=10.0, sector="Energy", score=60.0),
            _r("T", value=4000.0, sector="Tech"),
        ]
        p = _propose(holdings, max_sector=0.58, min_trade=500)  # 200 over
        assert p.trades == [] and p.notes == []

    def test_trim_sells_down_to_target_in_whole_shares(self):
        p = _propose([_r("BIG", TRIM, value=6000.0, target=0.25), _r("A", value=4000.0)])
        trade = _trades(p)["BIG"]
        assert trade.shares == 35  # 6000 - 2500 = 3500 at 100 a share
        assert p.shares_after["BIG"] == 25

    def test_trim_at_target_is_noted(self):
        p = _propose([_r("PAIR", TRIM, value=2000.0, target=0.3), _r("A", value=8000.0)])
        assert p.trades == []
        assert "PAIR: Trim, but already at its target" in p.notes[0]

    def test_a_hold_above_the_position_limit_is_cut(self):
        p = _propose([_r("BIG", value=5000.0, target=0.5), _r("A", value=5000.0)], max_position=0.4)
        assert _trades(p)["BIG"].amount == 1000.0
        assert "above the 40% position limit" in _trades(p)["BIG"].reason

    def test_a_tickers_own_cap_wins(self):
        settings = TargetSettings(limits=Limits(**LOOSE), costs=FREE)
        settings.tickers["BIG"] = TickerTarget(max=0.3)
        p = propose_trades([_r("BIG", value=5000.0), _r("A", value=5000.0)], [], settings)
        assert _trades(p)["BIG"].amount == 2000.0

    def test_a_fixed_target_above_the_position_limit_is_its_cap(self):
        # A core fund pinned above max_position is held, not cut to the limit
        settings = TargetSettings(limits=Limits(**{**LOOSE, "max_position": 0.4}), costs=FREE)
        settings.tickers["CORE"] = TickerTarget(target=0.5)
        holdings = [
            _r("CORE", value=5000.0, target=0.5),
            _r("A", value=2500.0),
            _r("B", value=2500.0),
        ]
        assert propose_trades(holdings, [], settings).trades == []
        settings.tickers["CORE"] = TickerTarget(target=0.5, max=0.45)  # its own max still wins
        assert _trades(propose_trades(holdings, [], settings))["CORE"].amount == 500.0

    def test_sector_limit_sells_the_lowest_score_first(self):
        holdings = [
            _r("E1", value=3000.0, sector="Energy", score=70.0),
            _r("E2", value=3000.0, sector="Energy", score=50.0),
            _r("T", value=4000.0, sector="Tech"),
        ]
        p = _propose(holdings, max_sector=0.4)
        assert list(_trades(p)) == ["E2"]
        assert _trades(p)["E2"].amount == 2000.0
        assert "Energy above the 40% sector limit" in _trades(p)["E2"].reason

    def test_funds_are_exempt_from_the_sector_limit(self):
        p = _propose([_r("F", value=8000.0, sector="Fund"), _r("A", value=2000.0)], max_sector=0.4)
        assert p.trades == []

    def test_adds_buy_the_largest_shortfall_first_within_the_cash(self):
        holdings = [
            _r("OUT", EXIT, value=1500.0, target=0.0),
            _r("SMALL", ADD, value=1000.0, target=0.2),  # short 1000
            _r("TINY", ADD, value=500.0, target=0.15),  # short 1000 of 10,000
            _r("A", value=7000.0, target=0.65),
        ]
        p = _propose(holdings, cash=0.0)
        buys = _trades(p, BUY)
        # 1500 raised: the first Add takes its 1000, the next what's left
        assert buys["SMALL"].amount == 1000.0 and buys["TINY"].amount == 500.0
        assert p.cash_left == pytest.approx(0.0)

    def test_cash_reserve_is_kept(self):
        p = _propose([_r("A", ADD, value=5000.0, target=0.9)], cash=5000.0, cash_reserve=3000.0)
        assert _trades(p)["A"].amount == 2000.0
        assert p.cash_left == 3000.0

    def test_small_trades_are_dropped(self):
        p = _propose([_r("A", ADD, value=9000.0, target=0.95)], cash=1000.0, min_trade=2000)
        assert p.trades == []
        assert "the gap is under the minimum trade" in p.notes[0]


class TestCandidates:
    def _holdings(self):
        return [_r("A", value=6000.0, target=0.2), _r("B", value=4000.0, target=0.1)]

    def test_best_look_deeper_names_first_up_to_max_new(self):
        candidates = [
            _candidate("LOW", 61.0),
            _candidate("TOP", 75.0),
            _candidate("MID", 68.0),
            _candidate("WATCH", 80.0, call="Watch"),
            _candidate("TWIN", 90.0, moves_with=("A", 0.93)),
            _candidate("ETF", 85.0, is_fund=True),
        ]
        p = _propose(self._holdings(), candidates, cash=10_000.0, max_new=2)
        buys = _trades(p, BUY)
        assert set(buys) == {"TOP", "MID"}
        assert all(t.new for t in buys.values())
        # the 10,000 cash split evenly over the two new names
        assert buys["TOP"].amount == 5000.0 and buys["TOP"].shares == 100
        assert buys["MID"].amount == 5000.0
        notes = "\n".join(p.notes)
        assert "WATCH: not bought (verdict Watch)" in notes
        assert "TWIN: not bought (moves with A (0.93))" in notes
        assert "ETF: not bought (a fund" in notes
        assert "LOW: not bought (already 2 new names)" in notes

    def test_candidates_fit_the_cash_and_the_sector_limit(self):
        candidates = [_candidate("NEW", 70.0, sector="Sector A")]
        p = _propose(self._holdings(), candidates, cash=10_000.0, max_sector=0.35)
        # Sector A holds 6000 of 20,000; the limit leaves 1000
        assert _trades(p)["NEW"].amount == 1000.0

    def test_a_candidate_without_cash_is_not_bought(self):
        p = _propose(self._holdings(), [_candidate("NEW", 70.0)], cash=0.0, min_trade=1)
        assert p.trades == []
        assert "too little cash is left" in p.notes[0]


class TestAccounts:
    def test_sales_come_from_ask_first(self):
        positions = [AccountPosition("AF", 30, 50.0), AccountPosition("ASK", 20, 50.0)]
        r = _r("BOTH", TRIM, value=5000.0, target=0.25, positions=positions, cost=50.0)
        p = _propose([r, _r("A", value=5000.0)])
        trades = [t for t in p.trades if t.ticker == "BOTH"]
        # 5000 - 2500 = 2500 to sell = 25 shares: all 20 in ASK, then 5 in AF
        assert [(t.account, t.shares) for t in trades] == [("ASK", 20), ("AF", 5)]
        assert trades[0].tax is None  # ASK
        assert trades[1].tax == pytest.approx(5 * (100 - 50) * AF_TAX_RATE)

    def test_a_loss_in_af_deducts(self):
        r = _r("LOSS", EXIT, value=1000.0, target=0.0, positions=[AccountPosition("AF", 10, 150.0)])
        p = _propose([r, _r("A", value=9000.0)])
        assert p.tax == pytest.approx(10 * (100 - 150) * AF_TAX_RATE)

    def test_cost_in_another_currency_is_converted_at_todays_rate(self):
        # Price 100 NOK = 10 USD; cost 8 USD a share -> 80 NOK, a 20 NOK gain each
        r = _r("USD", EXIT, value=1000.0, target=0.0, positions=[AccountPosition("AF", 10, 8.0)])
        r.cost_price = 10.0
        p = _propose([r, _r("A", value=9000.0)])
        assert p.tax == pytest.approx(10 * 20 * AF_TAX_RATE)

    def test_a_holding_trimmed_then_sold_for_its_sector_never_oversells(self):
        # 100 shares: 60 in ASK, 40 in AF. The trim sells 40 (all from ASK),
        # then the sector limit sells 30 more: the last 20 in ASK, then 10 in AF.
        positions = [AccountPosition("ASK", 60, 50.0), AccountPosition("AF", 40, 50.0)]
        holdings = [
            _r("BIG", TRIM, value=10_000.0, target=0.3, sector="Energy", score=40.0,
               positions=positions, cost=50.0),
            _r("E2", value=4000.0, sector="Energy", score=70.0),
            _r("T", value=6000.0, sector="Tech"),
        ]  # fmt: skip
        p = _propose(holdings, max_sector=0.35)
        sold: dict = {}
        for t in p.trades:
            if t.ticker == "BIG":
                sold[t.account] = sold.get(t.account, 0) + t.shares
        assert sold == {"ASK": 60, "AF": 10}
        assert p.shares_after["BIG"] == 30
        assert p.tax == pytest.approx(10 * (100 - 50) * AF_TAX_RATE)  # the AF part only
        assert [p.shares for p in positions] == [60, 40]  # the review's holding is untouched

    def test_an_account_without_a_type_is_warned_about(self):
        r = _r(
            "ODD", EXIT, value=1000.0, target=0.0, positions=[AccountPosition("12345678", 10, 50.0)]
        )
        p = _propose([r, _r("A", value=9000.0, positions=[AccountPosition("ASK", 90, 50.0)])])
        assert p.tax == 0.0  # no AF tax estimate for an unknown account type
        assert len(p.warnings) == 1
        assert "12345678 has no type" in p.warnings[0]
        assert "--label 12345678=ASK" in p.warnings[0]
        text = render_proposal_text(p.to_dict())
        assert "!  account 12345678 has no type" in text
        assert "Not traded: account" not in text

    def test_proceeds_stay_in_the_account_they_were_raised_in(self):
        # 5000 raised in ASK: a Norwegian name can use it, a US one can't
        holdings = [
            _r(
                "OUT", EXIT, value=5000.0, target=0.0, positions=[AccountPosition("ASK", 50, 100.0)]
            ),
            _r("A", value=5000.0, positions=[AccountPosition("AF", 50, 100.0)]),
        ]
        candidates = [
            _candidate("US", 75.0, country="United States"),
            _candidate("NO", 70.0, country="Norway"),
        ]
        p = _propose(holdings, candidates, min_trade=1000)
        buys = _trades(p, BUY)
        assert list(buys) == ["NO"]
        assert (buys["NO"].account, buys["NO"].amount) == ("ASK", 5000.0)
        assert "US: new: Look deeper 75/100, but too little cash is left in AF" in p.notes
        assert p.cash_by_account == {}

    def test_an_eea_buy_falls_back_to_af_cash(self):
        holdings = [
            _r("OUT", EXIT, value=4000.0, target=0.0, positions=[AccountPosition("AF", 40, 100.0)]),
            _r("A", ADD, value=6000.0, target=0.9, country="Norway",
               positions=[AccountPosition("ASK", 60, 100.0)]),
        ]  # fmt: skip
        p = _propose(holdings)
        assert (_trades(p, BUY)["A"].account, _trades(p, BUY)["A"].amount) == ("AF", 3000.0)

    def test_new_cash_tops_up_the_account_a_buy_goes_into(self):
        holdings = [_r("A", value=10_000.0, positions=[AccountPosition("AF", 100, 100.0)])]
        p = _propose(holdings, [_candidate("US", 70.0, country="United States")], cash=5000.0)
        assert (_trades(p)["US"].account, _trades(p)["US"].amount) == ("AF", 5000.0)
        assert p.cash_left == pytest.approx(0.0)

    def test_cash_left_is_shown_per_account(self):
        holdings = [
            _r(
                "OUT", EXIT, value=5000.0, target=0.0, positions=[AccountPosition("ASK", 50, 100.0)]
            ),
            _r("A", value=5000.0, positions=[AccountPosition("AF", 50, 100.0)]),
        ]
        p = _propose(holdings)
        assert p.cash_by_account == {"ASK": 5000.0}
        assert "cash left 5,000 NOK (ASK 5,000)" in proposal_headline(p.to_dict())

    def test_new_names_split_the_cash_or_take_fewer_larger_buys(self):
        # 18,000 for three US names: 6000 each would cost 49 + 0.25% FX = 1.07%,
        # over the 1% limit, so the best two get about 9000 each
        costs = Costs(home_min=0.0, home_rate=0.0, foreign_min=49.0, foreign_rate=0.0,
                      fx_rate=0.0025, max_share=0.01)  # fmt: skip
        holdings = [_r("A", value=20_000.0, positions=[AccountPosition("AF", 200, 100.0)])]
        candidates = [
            _candidate(t, s, country="United States", listing_currency="USD")
            for t, s in (("TOP", 75.0), ("MID", 70.0), ("LOW", 65.0))
        ]
        p = _propose(holdings, candidates, cash=18_000.0, costs=costs, min_trade=2000)
        buys = _trades(p, BUY)
        assert list(buys) == ["TOP", "MID"]
        assert buys["TOP"].amount == 9000.0
        assert buys["MID"].amount == pytest.approx(8850.0)  # what's left, less its cost
        assert any(
            n.startswith("LOW: new: Look deeper 65/100, but too little cash") for n in p.notes
        )

    def test_buy_accounts(self):
        assert buy_account(_r("X", country="Norway")) == "ASK or AF"
        assert buy_account(_r("X", country="United States")) == "AF only (not EEA)"
        assert buy_account(_r("X", country="United Kingdom")) == "AF only (not EEA)"
        assert buy_account(_r("X", is_fund=True)) == "check ASK eligibility"
        assert buy_account(_r("X")) == "AF (country unknown)"


def test_load_portfolio_keeps_each_account(tmp_path):
    path = tmp_path / "portfolio.csv"
    pd.DataFrame(
        [
            ["SMB.OL", "Sample Bank", "ASK", 10, 100.0, "NOK"],
            ["SMB.OL", "Sample Bank", "AF", 30, 200.0, "NOK"],
        ],
        columns=["ticker", "name", "account", "shares", "cost_basis", "currency"],
    ).to_csv(path, index=False)
    (holding,), _ = load_portfolio(path)
    assert [(p.account, p.shares, p.cost_basis) for p in holding.positions] == [
        ("ASK", 10, 100.0),
        ("AF", 30, 200.0),
    ]


def test_load_portfolio_reads_the_nok_cost_per_account(tmp_path):
    path = tmp_path / "portfolio.csv"
    pd.DataFrame(
        [
            ["TST", "Test Corp", "AF", 10, 8.0, "USD", 85.0],
            ["TST", "Test Corp", "AF", 30, 8.0, "USD", 75.0],
            ["TST", "Test Corp", "ASK", 5, 8.0, "USD", None],
        ],
        columns=["ticker", "name", "account", "shares", "cost_basis", "currency", "cost_nok"],
    ).to_csv(path, index=False)
    (holding,), _ = load_portfolio(path)
    assert [(p.account, p.cost_nok) for p in holding.positions] == [("AF", 77.5), ("ASK", None)]


# ==================== End to end (fake market) ====================


@pytest.fixture
def rebalance_market(fake_market, price_factory):
    days = 520
    fx = price_factory("USDNOK=X", days=days, seed=1)
    fx["Close"] = 10.0
    fake_market.price_overrides.update(
        {
            "USDNOK=X": fx,
            **{
                t: price_factory(t, days=days, seed=i)
                for i, t in enumerate(("BIG.OL", "TST", "NEW", "ACWI", "OSEBX.OL"))
            },
        }
    )
    fake_market.info_overrides.update(
        {
            "BIG.OL": {"sector": "Energy", "country": "Norway"},
            "TST": {"currentPrice": 50.0},
            "NEW": {"country": "United States"},
        }
    )
    return fake_market


def test_rebalance_portfolio_end_to_end(rebalance_market, tmp_path):
    fetcher = DataFetcher(cache_dir=str(tmp_path))
    options = AnalysisOptions(include_context=False)
    settings = TargetSettings(limits=Limits(max_position=1.0, max_sector=1.0, min_trade=0.0))
    holdings = [
        Holding(
            "BIG.OL", "Big Energy", 100, 80.0, "NOK", ["ASK"], [AccountPosition("ASK", 100, 80.0)]
        ),
        Holding("TST", "Test Corp", 20, 40.0, "USD", ["AF"], [AccountPosition("AF", 20, 40.0)]),
    ]
    review = review_portfolio(
        holdings,
        fetcher=fetcher,
        options=options,
        workers=1,
        data_dir=str(tmp_path),
        targets=settings,
    )
    proposal = rebalance_portfolio(
        review,
        ["NEW", "BIG.OL"],
        settings,
        cash=5000.0,
        fetcher=fetcher,
        options=options,
        workers=1,
        data_dir=str(tmp_path),
    )

    data = proposal.to_dict()
    assert data["cash_left"] == pytest.approx(5000.0 + data["proceeds"] - data["spent"])
    assert data["before"]["volatility"] > 0
    # Every review action has its trade, and the candidate is bought or explained
    exits = {r.holding.ticker for r in review.holdings if r.action == EXIT}
    assert exits <= {t.ticker for t in proposal.trades if t.side == SELL}
    assert "NEW" in {t.ticker for t in proposal.trades} or any(
        n.startswith("NEW:") for n in proposal.notes
    )
    # A held ticker isn't a candidate, and the notes say so
    assert "NEW" not in {r.holding.ticker for r in review.holdings}
    big = next(r for r in review.holdings if r.holding.ticker == "BIG.OL")
    held_note = f"BIG.OL: not bought as a new name (already held; its action is {big.action})"
    assert held_note in proposal.notes
    assert "BIG.OL" not in {t.ticker for t in proposal.trades if t.new}
    text = render_proposal_text(data)
    assert "REBALANCE PROPOSAL" in text and "BEFORE / AFTER" in text and "NOTES" in text
    json.dumps(data, default=str)


def test_cli_rebalance(rebalance_market, tmp_path):
    portfolio = tmp_path / "portfolio.csv"
    pd.DataFrame(
        [
            ["BIG.OL", "Big Energy", "ASK", 100, 80.0, "NOK"],
            ["TST", "Test Corp", "AF", 20, 40.0, "USD"],
        ],
        columns=["ticker", "name", "account", "shares", "cost_basis", "currency"],
    ).to_csv(portfolio, index=False)
    result = CliRunner().invoke(
        cli,
        [
            "--output-dir",
            str(tmp_path / "data"),
            "rebalance",
            str(portfolio),
            "--cash",
            "5000",
            "--candidates",
            "NEW",
            "--targets",
            str(tmp_path / "none.toml"),
            "--workers",
            "1",
            "--save",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "REBALANCE PROPOSAL" in result.output
    saved = json.loads((tmp_path / "rebalance.json").read_text(encoding="utf-8"))
    assert saved["cash"] == 5000.0
    assert (tmp_path / "rebalance.md").exists()


def test_after_trade_weights_include_the_cash_left():
    from src.portfolio.rebalance import CASH, _after_trades, _with_cash

    reviews = [_r("A", value=5000.0, sector="Energy"), _r("B", value=5000.0, sector="Tech")]
    after = _after_trades(reviews, {"A": 50, "B": 25}, cash=2500.0)
    # 5000 + 2500 + 2500 cash: the same basis as the limits in propose_trades
    assert [r.weight for r in after] == pytest.approx([0.5, 0.25])
    summary = _with_cash({"by_sector": [{"name": "Energy", "weight": 0.5, "risk": 0.6}]}, 0.25)
    assert summary["by_sector"][-1] == {"name": CASH, "weight": 0.25, "risk": 0.0}
    assert _with_cash({"by_sector": []}, 0.0001) == {"by_sector": []}


def test_mix_lines_skip_moves_that_round_away():
    from src.portfolio.render import _mix_changes

    before = [{"name": "Fund", "weight": 0.112}, {"name": "Energy", "weight": 0.21}]
    after = [{"name": "Fund", "weight": 0.108}, {"name": "Energy", "weight": 0.17}]
    assert _mix_changes(before, after) == [("Energy", 0.21, 0.17)]


def test_cash_in_an_account_only_buys_what_that_account_can_hold():
    holdings = [
        _r("A", value=10_000.0, positions=[AccountPosition("ASK", 100, 100.0)]),
        _r("B", value=10_000.0, positions=[AccountPosition("AF", 100, 100.0)]),
    ]
    candidates = [
        _candidate("US", 75.0, country="United States"),
        _candidate("NO", 70.0, country="Norway"),
    ]
    settings = TargetSettings(limits=Limits(**{**LOOSE, "min_trade": 1000}), costs=FREE)
    p = propose_trades(holdings, candidates, settings, account_cash={"ask": 8000.0})
    assert p.cash == 8000.0
    assert list(_trades(p, BUY)) == ["NO"]
    assert (_trades(p)["NO"].account, _trades(p)["NO"].amount) == ("ASK", 8000.0)
    assert "US: new: Look deeper 75/100, but too little cash is left in AF" in p.notes


def test_an_eea_buy_in_af_notes_that_ask_would_defer_its_tax():
    holdings = [
        _r("A", value=10_000.0, positions=[AccountPosition("ASK", 100, 100.0)]),
        _r("B", value=10_000.0, positions=[AccountPosition("AF", 100, 100.0)]),
    ]
    candidates = [
        _candidate("NO", 75.0, country="Norway"),
        _candidate("US", 70.0, country="United States"),
    ]
    settings = TargetSettings(limits=Limits(**{**LOOSE, "min_trade": 1000}), costs=FREE)
    p = propose_trades(holdings, candidates, settings, account_cash={"AF": 8000.0})
    assert _trades(p)["NO"].account == "AF"
    assert (
        "NO: bought in AF with its cash; in ASK its dividends and gains would be taxed only "
        "on withdrawal, so move the cash to ASK first (a withdrawal and a deposit; no tax on "
        "cash) and buy it there" in p.notes
    )
    # Not for a share ASK can't hold
    assert not any(n.startswith("US: bought in AF") for n in p.notes)


def test_parse_cash():
    from src.cli.portfolio import _parse_cash

    assert _parse_cash(()) == (0.0, {})
    assert _parse_cash(("5000", "ASK=8000", "ASK=1000", " AF = 2 ")) == (
        5000.0,
        {"ASK": 9000.0, "AF": 2.0},
    )
    with pytest.raises(click.BadParameter, match="ASK=lots"):
        _parse_cash(("ASK=lots",))
    with pytest.raises(click.BadParameter):
        _parse_cash(("-5",))


class TestPhase16:
    """A written thesis before a new name, slots per account, and the core fund."""

    def test_a_candidate_without_a_written_thesis_is_not_bought(self):
        holdings = [_r("A", value=10_000.0)]
        p = _propose(holdings, [_candidate("NEW", 75.0, thesis=None)], cash=5000.0)
        assert p.trades == []
        assert p.notes == [
            "NEW: not bought (no written thesis: add one on the watchlist or in the journal)"
        ]

    def test_new_name_slots_are_shared_over_the_accounts_with_cash(self):
        # Three Norwegian names outscore the US one, but AF has cash of its own
        holdings = [
            _r("A", value=10_000.0, positions=[AccountPosition("ASK", 100, 100.0)]),
            _r("B", value=10_000.0, positions=[AccountPosition("AF", 100, 100.0)]),
        ]
        candidates = [
            *(
                _candidate(t, s, country="Norway")
                for t, s in (("N1", 80.0), ("N2", 78.0), ("N3", 76.0))
            ),
            _candidate("US", 70.0, country="United States"),
        ]
        settings = TargetSettings(limits=Limits(**{**LOOSE, "max_new": 2}), costs=FREE)
        p = propose_trades(
            holdings, candidates, settings, account_cash={"ASK": 6000.0, "AF": 5000.0}
        )
        buys = _trades(p, BUY)
        assert set(buys) == {"N1", "US"}
        assert (buys["N1"].account, buys["N1"].amount) == ("ASK", 6000.0)
        assert (buys["US"].account, buys["US"].amount) == ("AF", 5000.0)
        assert "N2: not bought (already 1 new names in ASK)" in p.notes

    def _accounts(self):
        return [
            _r("A", value=10_000.0, positions=[AccountPosition("ASK", 100, 100.0)]),
            _r("B", value=10_000.0, positions=[AccountPosition("AF", 100, 100.0)]),
        ]

    def _core(self, held=0.0):
        positions = [AccountPosition("ASK", held / 300.0, 300.0)] if held else []
        core = _r("CORE", value=held, price=300.0, sector="Fund", positions=positions,
                  is_fund=True, mutual_fund=True, is_core=True)  # fmt: skip
        if not held:
            core.holding.shares, core.value = 0.0, None
        return core

    def test_the_cash_left_in_ask_buys_the_core_fund_in_units(self):
        costs = Costs(home_min=29.0, foreign_min=49.0, max_share=0.01)  # fund_min stays 0
        settings = TargetSettings(
            limits=Limits(**{**LOOSE, "min_trade": 1000}), costs=costs, core="CORE"
        )
        p = propose_trades(
            self._accounts(), [], settings, account_cash={"ASK": 5000.0, "AF": 3000.0},
            core=self._core(),
        )  # fmt: skip
        (trade,) = p.trades
        assert (trade.ticker, trade.account, trade.new) == ("CORE", "ASK", True)
        assert trade.shares == pytest.approx(16.6666) and trade.cost == 0.0
        assert not trade.from_score and trade.reason == "core fund: the cash left in ASK"
        assert p.notes == [
            "CORE: not bought with the 3,000 left in AF; the core fund belongs in ASK, "
            "so move the cash there (a withdrawal and a deposit; no tax on cash)"
        ]

    def test_new_names_come_before_the_core_fund(self):
        settings = TargetSettings(limits=Limits(**LOOSE), costs=FREE, core="CORE")
        p = propose_trades(
            [*self._accounts(), self._core(held=6000.0)],
            [_candidate("NO", 75.0, country="Norway")],
            settings,
            account_cash={"ASK": 4000.0},
        )
        assert list(_trades(p, BUY)) == ["NO"]
        assert _trades(p)["NO"].amount == 4000.0

    def test_a_held_core_fund_above_the_position_limit_is_kept_and_topped_up(self):
        limits = Limits(**{**LOOSE, "max_position": 0.1})
        settings = TargetSettings(limits=limits, costs=FREE, core="CORE")
        # A and B have caps of their own, so only the core fund is over 10%
        settings.tickers.update(A=TickerTarget(max=1.0), B=TickerTarget(max=1.0))
        p = propose_trades(
            [*self._accounts(), self._core(held=9000.0)], [], settings, account_cash={"ASK": 3000.0}
        )
        assert [(t.ticker, t.side, t.amount) for t in p.trades] == [("CORE", BUY, 3000.0)]
