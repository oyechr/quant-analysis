"""
Tests for tax in AF and ASK (src/portfolio/tax.py): the AF gain, trade costs
and loss harvesting. Tickers, amounts and accounts are made up; real holdings
never go in tests.
"""

import json

import pandas as pd
import pytest
from click.testing import CliRunner

from src.cli import cli
from src.portfolio import Holding, HoldingReview, load_targets
from src.portfolio.render import render_harvest_markdown, render_harvest_text, render_text
from src.portfolio.review import AccountPosition, apply_info
from src.portfolio.targets import Costs
from src.portfolio.tax import (
    AF_TAX_RATE,
    FOREIGN_WITHHOLDING,
    HARVEST,
    MARGINAL,
    MOVE,
    NOT_WORTH_IT,
    SHIELDING_RATE,
    af_gain,
    find_harvests,
    find_placements,
    trade_cost,
    yearly_af_saving,
)

NORDNET = Costs()  # Mini: 29 / 0.15% home, 49 / 0.2% foreign, 0.25% exchange


def _held(ticker, positions, price_base, currency="NOK", cost_price=None, **kwargs):
    """A priced holding: `price_base` a share in NOK, `cost_price` in the cost currency."""
    shares = sum(p.shares for p in positions)
    holding = Holding(
        ticker,
        f"{ticker} Corp",
        shares,
        positions[0].cost_basis,
        currency,
        accounts=[p.account for p in positions],
        positions=positions,
    )
    return HoldingReview(
        holding=holding,
        price_base=price_base,
        cost_price=price_base if cost_price is None else cost_price,
        listing_currency=currency,
        value=shares * price_base,
        **kwargs,
    )


def _find(reviews, min_loss=0.0, costs=NORDNET):
    return {h.ticker: h for h in find_harvests(reviews, costs, "NOK", min_loss)}


class TestAfGain:
    def test_a_cost_in_another_currency_is_converted_at_todays_rate(self):
        # 400 NOK a share = 40 USD today; cost 50 USD -> 500 NOK: a 100 NOK loss a share
        position = AccountPosition("AF", 10, 50.0)
        r = _held("US", [position], 400.0, "USD", cost_price=40.0)
        assert af_gain(r, 10, position, "NOK") == pytest.approx(-1000.0)

    def test_nordnets_nok_cost_wins_over_todays_rate(self):
        # Bought when 50 USD was 450 NOK (cost_nok): the loss is 50 NOK a share, not 100
        position = AccountPosition("AF", 10, 50.0, cost_nok=450.0)
        r = _held("US", [position], 400.0, "USD", cost_price=40.0)
        assert af_gain(r, 10, position, "NOK") == pytest.approx(-500.0)
        # ... but only in NOK: another base falls back to today's rate
        assert af_gain(r, 10, position, "EUR") == pytest.approx(-1000.0)

    def test_none_without_a_cost_or_a_price(self):
        position = AccountPosition("AF", 10, None)
        r = _held("X", [position], 100.0)
        r.holding.cost_basis = None
        assert af_gain(r, 10, position, "NOK") is None
        r.price_base = None
        assert af_gain(r, 10, AccountPosition("AF", 10, 50.0), "NOK") is None


class TestTradeCost:
    def test_home_market_in_nok_pays_the_home_minimum_and_no_exchange(self):
        r = _held("ABC.OL", [AccountPosition("AF", 10, 100.0)], 100.0)
        assert trade_cost(NORDNET, r, 5000.0, "NOK") == pytest.approx(29.0)

    def test_foreign_listing_pays_commission_and_exchange(self):
        r = _held("US", [AccountPosition("AF", 10, 100.0)], 100.0, "USD")
        assert trade_cost(NORDNET, r, 10_000.0, "NOK") == pytest.approx(49.0 + 25.0)

    def test_a_mutual_fund_pays_no_commission(self):
        r = _held("FUND", [AccountPosition("AF", 10, 100.0)], 100.0, mutual_fund=True)
        assert trade_cost(NORDNET, r, 10_000.0, "NOK") == 0.0


class TestFindHarvests:
    def test_a_foreign_loss_with_its_tax_value_costs_and_net(self):
        # 15 shares worth 9,000 NOK, bought for 12,000: a 3,000 loss
        r = _held("US", [AccountPosition("AF", 15, 80.0)], 600.0, "USD", cost_price=60.0)
        h = _find([r])["US"]
        cost = 49.0 + 0.0025 * 9000.0  # commission minimum + exchange, each way
        assert h.loss == pytest.approx(3000.0)
        assert h.tax_value == pytest.approx(3000.0 * AF_TAX_RATE)
        assert h.sell_cost == pytest.approx(cost) and h.buy_back_cost == pytest.approx(cost)
        assert h.net == pytest.approx(3000.0 * AF_TAX_RATE - 2 * cost)
        assert h.net_without_buy_back == pytest.approx(3000.0 * AF_TAX_RATE - cost)
        assert h.verdict == HARVEST

    def test_verdicts_follow_the_net_against_the_tax_value(self):
        # Losses of 500 (tax 189; net 189 - 2 x 50 = 89: Marginal) and 150 (tax 57; net < 0)
        marginal = _held("M", [AccountPosition("AF", 10, 100.0)], 50.0, "USD")
        hopeless = _held("H", [AccountPosition("AF", 10, 100.0)], 85.0, "USD")
        found = _find([marginal, hopeless])
        assert found["M"].verdict == MARGINAL
        assert found["H"].verdict == NOT_WORTH_IT

    def test_gains_small_losses_and_tax_free_accounts_are_left_out(self):
        reviews = [
            _held("GAIN", [AccountPosition("AF", 10, 50.0)], 100.0),
            _held("SMALL", [AccountPosition("AF", 10, 140.0)], 100.0),  # a 400 loss
            _held("ASK", [AccountPosition("ASK", 10, 500.0)], 100.0),
            _held("IPS", [AccountPosition("IPS", 10, 500.0)], 100.0),
        ]
        assert _find(reviews, min_loss=500.0) == {}
        assert set(_find(reviews)) == {"SMALL"}

    def test_a_holding_in_both_accounts_harvests_only_the_af_part_at_its_own_cost(self):
        positions = [AccountPosition("ASK", 50, 300.0), AccountPosition("AF", 10, 200.0)]
        h = _find([_held("BOTH.OL", positions, 100.0)])["BOTH.OL"]
        assert (h.account, h.shares, h.value) == ("AF", 10, 1000.0)
        assert h.loss == pytest.approx(10 * (200.0 - 100.0))

    def test_an_unpriced_holding_is_skipped(self):
        r = _held("NOPRICE", [AccountPosition("AF", 10, 500.0)], 100.0)
        r.price_base = None
        assert _find([r]) == {}

    def test_best_net_first(self):
        reviews = [
            _held("SMALLER.OL", [AccountPosition("AF", 10, 200.0)], 100.0),
            _held("BIGGER.OL", [AccountPosition("AF", 10, 400.0)], 100.0),
        ]
        found = find_harvests(reviews, NORDNET, "NOK", 0.0)
        assert [h.ticker for h in found] == ["BIGGER.OL", "SMALLER.OL"]
        json.dumps([h.to_dict() for h in found])


class TestSettings:
    def test_min_harvest_defaults_and_loads(self, tmp_path):
        assert load_targets(tmp_path / "none.toml").limits.min_harvest == 500.0
        path = tmp_path / "targets.toml"
        path.write_text("[limits]\nmin_harvest = 1000\n", encoding="utf-8")
        assert load_targets(path).limits.min_harvest == 1000.0

    def test_a_negative_min_harvest_is_refused(self, tmp_path):
        path = tmp_path / "targets.toml"
        path.write_text("[limits]\nmin_harvest = -1\n", encoding="utf-8")
        with pytest.raises(ValueError, match="negative"):
            load_targets(path)


class TestRendering:
    def _data(self, harvests):
        return {
            "base_currency": "NOK",
            "min_loss": 500.0,
            "year": 2026,
            "days_left": 14,
            "harvests": harvests,
            "unpriced": ["GONE"],
        }

    def test_the_report_has_the_table_totals_and_notes(self):
        r = _held("US", [AccountPosition("AF", 15, 80.0)], 600.0, "USD", cost_price=60.0)
        data = self._data([h.to_dict() for h in find_harvests([r], NORDNET, "NOK", 500.0)])
        text = render_harvest_text(data)
        assert "TAX-LOSS HARVEST (AF)" in text and "1 of 1 AF loss(es)" in text
        assert "14 day(s) left in 2026" in text and "Harvest" in text
        assert "No price, left out: GONE" in text
        assert "gjennomskjæring" in text  # the buy-back note
        assert "| US |" in render_harvest_markdown(data)

    def test_no_losses_says_so(self):
        text = render_harvest_text(self._data([]))
        assert "No AF position has a loss of at least 500 NOK" in text

    def test_review_lists_harvests_worth_doing(self):
        def harvest(ticker, net, verdict):
            return {"ticker": ticker, "net": net, "verdict": verdict}

        data = {
            "base_currency": "NOK",
            "summary": {
                "harvest": [
                    harvest("GOOD", 500.0, HARVEST),
                    harvest("SOSO", 40.0, MARGINAL),
                    harvest("NOPE", -30.0, NOT_WORTH_IT),
                ]
            },
            "holdings": [],
        }
        text = render_text(data)
        assert "Tax-loss harvest in AF (net after costs, NOK): GOOD 500, SOSO 40" in text
        assert "NOPE" not in text


# ==================== Placement: AF or ASK ====================


def _eea(ticker, cost_nok, dividend_yield=0.06, country="Norway", account="AF", **kwargs):
    """100 shares at 100 NOK (10,000 NOK) bought at `cost_nok` a share."""
    position = AccountPosition(account, 100, cost_nok, cost_nok=cost_nok)
    return _held(
        ticker, [position], 100.0, country=country, dividend_yield=dividend_yield, **kwargs
    )


def _place(reviews, accounts=("ASK", "AF"), base="NOK"):
    return {p.ticker: p for p in find_placements(reviews, NORDNET, base, accounts)}


class TestYearlySaving:
    def test_home_dividend_above_the_shielding_is_taxed_in_af(self):
        assert yearly_af_saving(600.0, 288.0, 0.0) == pytest.approx(312.0 * AF_TAX_RATE)

    def test_a_dividend_within_the_shielding_saves_nothing(self):
        assert yearly_af_saving(250.0, 288.0, 0.0) == 0.0

    def test_foreign_withholding_is_paid_in_either_account(self):
        withheld = FOREIGN_WITHHOLDING * 600.0
        assert yearly_af_saving(600.0, 288.0, FOREIGN_WITHHOLDING) == pytest.approx(
            312.0 * AF_TAX_RATE - withheld
        )
        # The credit is capped at the Norwegian tax: below the withholding, nothing to save
        assert yearly_af_saving(600.0, 600.0, FOREIGN_WITHHOLDING) == 0.0


class TestPlacement:
    def test_a_gain_makes_the_move_cost_tax_and_two_trades(self):
        # Value 10,000, NOK cost 8,000: dividend 600, shielding 288, gain 2,000
        p = _place([_eea("EQ.OL", 80.0)])["EQ.OL"]
        assert p.dividend == pytest.approx(600.0)
        assert p.shielding == pytest.approx(8000.0 * SHIELDING_RATE)
        assert p.yearly_saving == pytest.approx((600.0 - 288.0) * AF_TAX_RATE)
        assert p.tax_on_move == pytest.approx(2000.0 * AF_TAX_RATE)
        assert (p.sell_cost, p.buy_cost) == (29.0, 29.0)  # home minimum each way
        assert p.one_off == pytest.approx(2000.0 * AF_TAX_RATE + 58.0)
        assert p.break_even_years == pytest.approx(p.one_off / p.yearly_saving)
        assert 3 < p.break_even_years < 10
        assert p.verdict == MARGINAL

    def test_a_loss_pays_for_the_move(self):
        p = _place([_eea("LOSS.OL", 120.0)])["LOSS.OL"]
        assert p.gain == pytest.approx(-2000.0)
        assert p.one_off < 0
        assert p.break_even_years is None
        assert p.verdict == MOVE

    def test_a_high_yield_without_a_gain_moves(self):
        p = _place([_eea("HIGH.OL", 100.0, dividend_yield=0.10)])["HIGH.OL"]
        assert p.break_even_years == pytest.approx(58.0 / ((1000.0 - 360.0) * AF_TAX_RATE))
        assert p.verdict == MOVE

    def test_a_large_gain_and_a_small_saving_is_not_worth_it(self):
        p = _place([_eea("RISEN.OL", 30.0, dividend_yield=0.03)])["RISEN.OL"]
        assert p.break_even_years > 10
        assert p.verdict == NOT_WORTH_IT

    def test_foreign_eea_dividends_count_the_withholding(self):
        p = _place([_eea("SE.ST", 80.0, country="Sweden")])["SE.ST"]
        assert p.withholding_rate == FOREIGN_WITHHOLDING
        assert p.yearly_saving == pytest.approx(312.0 * AF_TAX_RATE - 0.15 * 600.0)

    def test_what_is_left_out(self):
        reviews = [
            _eea("US", 80.0, country="United States"),  # ASK can't hold it
            _eea("INASK.OL", 80.0, account="ASK"),  # already there
            _eea("NODIV.OL", 80.0, dividend_yield=None),
            _eea("SMALL.OL", 80.0, dividend_yield=0.02),  # within the shielding
            _eea("FUND.OL", 80.0, is_fund=True),
            _eea("KEEP.OL", 80.0),
        ]
        assert list(_place(reviews)) == ["KEEP.OL"]

    def test_only_in_nok_and_with_an_ask(self):
        reviews = [_eea("EQ.OL", 80.0)]
        assert _place(reviews, accounts=("AF",)) == {}
        assert _place(reviews, base="EUR") == {}
        assert list(_place(reviews, accounts=("af", "ask"))) == ["EQ.OL"]

    def test_quickest_payback_first(self):
        reviews = [_eea("SLOW.OL", 80.0), _eea("LOSS.OL", 120.0), _eea("FAST.OL", 100.0, 0.1)]
        assert list(_place(reviews)) == ["LOSS.OL", "FAST.OL", "SLOW.OL"]

    def test_yahoos_percent_yield_becomes_a_fraction(self):
        r = _eea("EQ.OL", 80.0, dividend_yield=None)
        apply_info(r, {"dividend_yield": 5.2, "country": "Norway"})
        assert r.dividend_yield == pytest.approx(0.052)
        apply_info(r, {"dividend_yield": 0})
        assert r.dividend_yield is None

    def test_review_lists_moves_worth_doing(self):
        reviews = [_eea("LOSS.OL", 120.0), _eea("SLOW.OL", 80.0), _eea("RISEN.OL", 30.0, 0.03)]
        data = {
            "base_currency": "NOK",
            "summary": {
                "placement": [
                    p.to_dict() for p in find_placements(reviews, NORDNET, "NOK", ("ASK", "AF"))
                ]
            },
            "holdings": [],
        }
        text = render_text(data)
        assert "Cheaper in ASK (AF tax a year deferred, NOK): LOSS.OL 64/yr, a loss covers" in text
        assert "SLOW.OL 118/yr, pays back in 6.9 years" in text
        assert "RISEN.OL" not in text


# ==================== End to end (fake market) ====================


@pytest.fixture
def harvest_market(fake_market, price_factory):
    fx = price_factory("USDNOK=X", days=30, seed=1)
    fx["Close"] = 10.0
    fake_market.price_overrides["USDNOK=X"] = fx
    fake_market.info_overrides.update(
        {"LOSS": {"currentPrice": 50.0}, "GAIN.OL": {"currentPrice": 200.0}}
    )
    return fake_market


def test_cli_harvest(harvest_market, tmp_path):
    portfolio = tmp_path / "portfolio.csv"
    pd.DataFrame(
        [
            ["LOSS", "Loss Corp", "AF", 20, 80.0, "USD"],  # 10,000 NOK, bought for 16,000
            ["GAIN.OL", "Gain ASA", "AF", 10, 100.0, "NOK"],
            ["ASKONLY.OL", "In ASK", "ASK", 10, 900.0, "NOK"],  # never priced
        ],
        columns=["ticker", "name", "account", "shares", "cost_basis", "currency"],
    ).to_csv(portfolio, index=False)
    args = [
        "--output-dir",
        str(tmp_path / "data"),
        "harvest",
        str(portfolio),
        "--targets",
        str(tmp_path / "none.toml"),
        "--workers",
        "1",
    ]
    result = CliRunner().invoke(cli, [*args, "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert [h["ticker"] for h in data["harvests"]] == ["LOSS"]
    loss = data["harvests"][0]
    assert loss["loss"] == pytest.approx(6000.0)
    assert loss["tax_value"] == pytest.approx(6000.0 * AF_TAX_RATE)
    assert loss["verdict"] == HARVEST
    assert data["min_loss"] == 500.0

    saved = CliRunner().invoke(cli, [*args, "--save", "--min-loss", "7000"])
    assert saved.exit_code == 0, saved.output
    assert "No AF position has a loss of at least 7,000 NOK" in saved.output
    assert json.loads((tmp_path / "harvest.json").read_text(encoding="utf-8"))["harvests"] == []
    assert (tmp_path / "harvest.md").exists()
