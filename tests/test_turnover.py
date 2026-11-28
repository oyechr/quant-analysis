"""
Tests for Phase 10, turnover: the band buffer (ScoringConfig.get_signal with
the band recorded on an earlier day), trading costs in `rebalance`, the
symmetric no-trade band in `review`, and the fund skip in `changes`.
"""

from datetime import date, timedelta

import pytest

from src.data_fetcher import DataFetcher
from src.pipeline import AnalysisOptions, analyze_ticker
from src.portfolio import Holding, HoldingReview, Limits, TargetSettings, propose_trades
from src.portfolio.rebalance import is_home_market
from src.portfolio.render import render_proposal_text
from src.portfolio.review import (
    ADD,
    EXIT,
    HOLD,
    TRIM,
    AccountPosition,
    decide_action,
    is_overweight,
    is_underweight,
)
from src.portfolio.targets import Costs, load_targets
from src.scoring import ScoringConfig
from src.scoring.bands import BANDS
from src.tracking.changes import build_sections
from src.tracking.history import history_row, previous_band, record_scores
from tests.helpers import make_report, make_scoring

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)


# ==================== The band buffer ====================


class TestBandBuffer:
    config = ScoringConfig()

    def test_without_a_previous_band_the_score_decides(self):
        assert self.config.get_signal(64) == "Mixed"
        assert self.config.get_signal(65) == "Sound"

    def test_a_band_holds_within_the_buffer(self):
        get = self.config.get_signal
        # Sound starts at 65: once Sound, it holds down to 62
        assert get(62, "Sound") == "Sound"
        assert get(61, "Sound") == "Mixed"
        # ... and Mixed (50-65) holds up to 67, and down to 47
        assert get(67, "Mixed") == "Mixed"
        assert get(68, "Mixed") == "Sound"
        assert get(47, "Mixed") == "Mixed"
        assert get(46, "Mixed") == "Weak"

    def test_a_big_move_goes_straight_to_its_band(self):
        assert self.config.get_signal(30, "Sound") == "Poor"
        assert self.config.get_signal(85, "Mixed") == "Strong"

    def test_old_band_names_and_unknown_ones(self):
        assert self.config.get_signal(63, "Buy") == "Sound"  # old name for Sound
        assert self.config.get_signal(63, "nonsense") == "Mixed"

    def test_no_buffer_no_memory(self):
        config = ScoringConfig()
        config.signals.buffer = 0
        assert config.get_signal(64, "Sound") == "Mixed"

    def test_the_note_says_where_a_kept_band_changes(self):
        assert self.config.band_note(63, "Sound") == "Sound kept: it turns Mixed below 62"
        assert self.config.band_note(66, "Mixed") == "Mixed kept: it turns Sound at 68"
        assert self.config.band_note(70, "Sound") is None

    def test_every_band_has_a_range(self):
        ranges = [self.config.band_range(b) for b in BANDS]
        assert ranges[0][1] == float("inf") and ranges[-1][0] == float("-inf")
        # Adjacent, best first: each band starts where the next one ends
        assert all(ranges[i][0] == ranges[i + 1][1] for i in range(len(ranges) - 1))


def _row(ticker, band, day, score=66.0, preset="default"):
    row = history_row(
        make_report(10.0),
        make_scoring(ticker=ticker, score=score, signal=band, preset=preset),
        "test",
        [],
        day,
    )
    assert row is not None
    return row


class TestPreviousBand:
    def test_the_latest_earlier_day_and_never_today(self, tmp_path):
        record_scores(
            [
                _row("AAA", "Mixed", YESTERDAY - timedelta(days=3)),
                _row("AAA", "Sound", YESTERDAY),
                _row("AAA", "Weak", TODAY),  # a run earlier today doesn't count
                _row("AAA", "Poor", YESTERDAY, preset="value"),
            ],
            str(tmp_path),
        )
        assert previous_band(str(tmp_path), "aaa", "default") == "Sound"
        assert previous_band(str(tmp_path), "AAA", "value") == "Poor"
        assert previous_band(str(tmp_path), "BBB", "default") is None

    def test_a_new_row_is_seen_once_the_file_changes(self, tmp_path):
        record_scores([_row("AAA", "Mixed", YESTERDAY - timedelta(days=2))], str(tmp_path))
        assert previous_band(str(tmp_path), "AAA", "default") == "Mixed"
        record_scores([_row("AAA", "Sound", YESTERDAY)], str(tmp_path))
        assert previous_band(str(tmp_path), "AAA", "default") == "Sound"

    def test_no_history(self, tmp_path):
        assert previous_band(str(tmp_path), "AAA", "default") is None


def test_the_pipeline_scores_with_the_recorded_band(fake_market, tmp_path):
    fetcher = DataFetcher(cache_dir=str(tmp_path))
    config = ScoringConfig()
    plain = analyze_ticker("AAPL", fetcher, AnalysisOptions(band_memory=False)).scoring
    assert plain is not None
    shown = round(plain.composite_score)
    for band in BANDS:
        record_scores([_row("AAPL", band, YESTERDAY)], str(tmp_path))
        scoring = analyze_ticker("AAPL", fetcher, AnalysisOptions()).scoring
        assert scoring is not None
        assert scoring.signal == config.get_signal(shown, band)
        assert scoring.band_note == config.band_note(shown, scoring.signal)


# ==================== Costs ====================


class TestCosts:
    costs = Costs()

    def test_commission_and_exchange(self):
        assert self.costs.of(10_000, home_market=True, other_currency=False) == 29.0
        assert self.costs.of(50_000, home_market=True, other_currency=False) == pytest.approx(75.0)
        # Foreign: 49 or 0.2%, plus 0.25% to exchange
        assert self.costs.of(10_000, home_market=False, other_currency=True) == pytest.approx(74.0)
        assert self.costs.of(0, home_market=True, other_currency=False) == 0.0

    def test_home_markets(self):
        assert is_home_market("EQNR.OL") and is_home_market("saab-b.st")
        assert not is_home_market("AAPL") and not is_home_market("VGWD.DE")

    def test_the_targets_file_sets_them(self, tmp_path):
        path = tmp_path / "targets.toml"
        path.write_text("[costs]\nhome_min = 79\nhome_rate = 0.00049\n", encoding="utf-8")
        costs = load_targets(path).costs
        assert (costs.home_min, costs.home_rate, costs.foreign_min) == (79.0, 0.00049, 49.0)

    def test_the_targets_file_rejects_unknown_or_bad_costs(self, tmp_path):
        path = tmp_path / "targets.toml"
        path.write_text("[costs]\ncomission = 29\n", encoding="utf-8")
        with pytest.raises(ValueError, match="unknown cost 'comission'"):
            load_targets(path)
        path.write_text("[costs]\nmax_share = 2\n", encoding="utf-8")
        with pytest.raises(ValueError, match="max_share"):
            load_targets(path)


def _holding(ticker, action=HOLD, value=10_000.0, target=None, positions=None, currency="NOK"):
    shares = value / 100.0
    review = HoldingReview(
        holding=Holding(
            ticker,
            ticker,
            shares,
            100.0,
            currency,
            accounts=[p.account for p in positions or []],
            positions=positions or [],
        ),
        action=action,
        reasons=[f"{action} reason"],
        vet={"header": {"score": 55.0, "signal": "Mixed"}, "verdict": {"call": "Watch"}},
        sector=f"Sector {ticker}",
        price=100.0,
        price_base=100.0,
        cost_price=100.0,
        value=value,
        target_weight=target,
        listing_currency=currency,
    )
    return review


def _settings(**costs):
    limits = Limits(max_position=1.0, max_sector=1.0, min_trade=0.0, max_new=3)
    return TargetSettings(limits=limits, costs=Costs(**costs))


class TestCostsInRebalance:
    def test_each_trade_has_its_cost_and_the_cash_pays_them(self):
        holdings = [
            _holding("FAT.OL", TRIM, value=60_000.0, target=0.25),
            _holding("A.OL", value=40_000.0, target=0.5),
        ]
        p = propose_trades(holdings, [], _settings(), cash=0.0)
        (trim,) = p.trades
        assert trim.amount == 35_000.0 and trim.cost == pytest.approx(52.5)  # 0.15%
        assert p.costs == pytest.approx(52.5)
        assert p.cash_left == pytest.approx(35_000.0 - 52.5)

    def test_a_trade_that_costs_too_much_is_dropped(self):
        # A 1,000 NOK trim of a US stock: 49 + 2.50 exchange is about 5% of it
        holdings = [
            _holding("FAT", TRIM, value=11_000.0, target=0.5, currency="USD"),
            _holding("A.OL", value=9_000.0, target=0.5),
        ]
        p = propose_trades(holdings, [], _settings(), cash=0.0)
        assert p.trades == []
        assert any(
            "its cost (about 52, 5.1% of 1,000) is above the 1.0% limit" in n for n in p.notes
        )

    def test_an_exit_is_sold_whatever_it_costs(self):
        p = propose_trades(
            [_holding("OUT", EXIT, value=500.0, target=0.0, currency="USD"), _holding("A.OL")],
            [],
            _settings(),
        )
        (sale,) = p.trades
        assert sale.amount == 500.0 and sale.cost == pytest.approx(49.0 + 1.25)

    def test_a_sale_split_over_two_accounts_pays_two_commissions(self):
        positions = [AccountPosition("ASK", 300, 100.0), AccountPosition("AF", 300, 100.0)]
        holdings = [
            _holding("FAT.OL", TRIM, value=60_000.0, target=0.1, positions=positions),
            _holding("A.OL", value=40_000.0, target=0.9),
        ]
        p = propose_trades(holdings, [], _settings(), cash=0.0)
        assert [t.account for t in p.trades] == ["ASK", "AF"]
        assert all(t.cost >= 29.0 for t in p.trades)

    def test_a_buy_leaves_room_for_its_cost(self):
        holdings = [_holding("THIN.OL", ADD, value=1_000.0, target=0.9), _holding("A.OL")]
        holdings[0].vet["verdict"] = {"call": "Look deeper"}
        p = propose_trades(holdings, [], _settings(max_share=1.0), cash=10_000.0)
        (buy,) = p.trades
        assert buy.amount + buy.cost <= 10_000.0
        assert p.cash_left >= 0

    def test_the_output_shows_the_costs(self):
        holdings = [
            _holding("FAT.OL", TRIM, value=60_000.0, target=0.25),
            _holding("A.OL", value=40_000.0, target=0.5),
        ]
        text = render_proposal_text(propose_trades(holdings, [], _settings()).to_dict())
        assert "Cost" in text and "costs about 52 NOK" in text
        assert "Nordnet's Mini price class by default" in text


# ==================== The no-trade band ====================


def test_the_band_around_a_target_is_symmetric():
    assert is_overweight(0.10, 0.05) and is_underweight(0.02, 0.05)
    assert not is_underweight(0.04, 0.05)  # only 1 point under
    assert not is_underweight(0.035, 0.05)  # 1.5 points under, but more than 5% / 1.5
    assert not is_underweight(None, 0.05)


def test_look_deeper_within_the_band_holds():
    review = _holding("NEAR.OL", value=1.0)
    review.vet = {
        "header": {"score": 70.0, "signal": "Sound"},
        "verdict": {"call": "Look deeper", "reasons": ["score 70/100, Sound (High confidence)"]},
    }
    review.weight, review.target_weight = 0.04, 0.05
    action, reasons = decide_action(review)
    assert action == HOLD
    assert reasons[0].startswith("Look deeper, but within the band around its target")
    review.weight = 0.02
    assert decide_action(review)[0] == ADD


# ==================== changes ====================


def test_changes_never_suggests_vetting_a_fund():
    def change(ticker, fund):
        return {
            "ticker": ticker,
            "fund": fund,
            "current": {"score": 60.0, "signal": "Mixed", "price": 1.0},
            "previous": None,
            "notes": ["band Mixed -> Sound"],
        }

    data = {"date": "2026-11-30", "preset": "default", "changes": [change("FUND.DE", True)]}
    text = "\n".join(str(b) for s in build_sections(data) for b in s.blocks)
    assert "Dig in" not in text
    data["changes"].append(change("STOCK.OL", False))
    text = "\n".join(str(b) for s in build_sections(data) for b in s.blocks)
    assert "Dig in: quant vet STOCK.OL" in text
