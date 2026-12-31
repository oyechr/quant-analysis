"""
Tests for `quant review`. Portfolios here are synthetic (made-up tickers,
names and amounts); real holdings never go in tests.
"""

import json
from datetime import date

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
    decide_action,
    load_portfolio,
    render_text,
    review_portfolio,
)
from src.portfolio.review import (
    ACTION_ORDER,
    ADD,
    CHECK,
    EXIT,
    HOLD,
    REVIEW,
    TRIM,
    is_fund,
    is_overweight,
    summarize_portfolio,
)
from src.tracking import Decision


def _write_portfolio(path, rows):
    pd.DataFrame(
        rows, columns=["ticker", "name", "account", "shares", "cost_basis", "currency"]
    ).to_csv(path, index=False)
    return path


# ==================== Input ====================


def test_load_portfolio_combines_accounts(tmp_path):
    path = _write_portfolio(
        tmp_path / "portfolio.csv",
        [
            ["SMB.OL", "Sample Bank", "ASK", 10, 100.0, "NOK"],
            ["SMB.OL", "Sample Bank", "AF", 30, 200.0, "NOK"],
            ["TST", "Test Corp", "AF", 5, 50.0, "USD"],
            ["", "Unknown Fund", "AF", 1, 1.0, "EUR"],
        ],
    )

    holdings, unmapped = load_portfolio(path)

    by_ticker = {h.ticker: h for h in holdings}
    assert set(by_ticker) == {"SMB.OL", "TST"}
    bank = by_ticker["SMB.OL"]
    assert bank.shares == 40
    assert bank.cost_basis == pytest.approx(175.0)  # (10*100 + 30*200) / 40
    assert bank.accounts == ["ASK", "AF"]
    assert unmapped == ["Unknown Fund"]


def test_load_portfolio_keeps_numeric_account_labels(tmp_path):
    path = _write_portfolio(tmp_path / "p.csv", [["TST", "Test Corp", "0012345", 1, None, "USD"]])
    holdings, _ = load_portfolio(path)
    assert holdings[0].accounts == ["0012345"]
    assert holdings[0].cost_basis is None


# ==================== Rules ====================


def _review(call="Watch", score=55.0, weight=0.05, target=0.05, **kwargs):
    """A reviewed holding; a "Pass" call comes with a Weak band unless flags are given."""
    holding = Holding(
        ticker=kwargs.pop("ticker", "TST"),
        name="Test Corp",
        shares=10,
        cost_basis=100.0,
        currency="USD",
        accounts=kwargs.pop("accounts", ["AF"]),
    )
    flags = kwargs.pop("flags", [])
    signal = kwargs.pop("signal", "Weak" if call == "Pass" and not flags else "Mixed")
    vet = {
        "header": {"score": score, "signal": signal},
        "verdict": {"call": call, "reasons": [f"{signal} {score}/100", "no red flags"]},
        "red_flags": [{"severity": "high", "title": title} for title in flags],
    }
    kwargs.setdefault("price", 120.0)
    return HoldingReview(holding=holding, vet=vet, weight=weight, target_weight=target, **kwargs)


class TestKept:
    """keep = true in targets.toml: held by choice, e.g. employee shares."""

    def test_a_weak_band_holds_instead_of_exiting(self):
        review = _review(call="Pass", score=40.0, kept=True)
        action, reasons = decide_action(review)
        assert action == HOLD
        assert reasons == ["kept by choice (keep in targets.toml)", "Weak 40.0/100"]

    def test_a_high_red_flag_is_still_review(self):
        review = _review(call="Pass", flags=["Altman Z-Score in distress zone"], kept=True)
        assert decide_action(review)[0] == REVIEW

    def test_the_caps_still_trim(self):
        review = _review(call="Pass", score=40.0, weight=0.12, target=0.04, kept=True)
        assert decide_action(review)[0] == TRIM

    def test_only_the_score_breaks_of_a_thesis_are_dropped(self):
        from src.portfolio.review import _find_broken_theses

        today = date.today()
        decision = Decision("ABC.OL", today, "buy", stop=150.0, min_score=50.0, preset="default")
        row = {
            "date": today.isoformat(),
            "ticker": "ABC.OL",
            "preset": "default",
            "price": 137.0,
            "score": 46.0,
            "signal": "Weak",
        }
        kept = _review(ticker="ABC.OL", kept=True)
        other = _review(ticker="ABC.OL")
        _find_broken_theses({"ABC.OL": kept}, [decision], [row])
        _find_broken_theses({"ABC.OL": other}, [decision], [row])
        assert kept.thesis_broken == ["below stop 150 (price 137.00)"]
        assert len(other.thesis_broken) == 3  # stop, minimum score and band


class TestDecideAction:
    def test_low_band_exits(self):
        review = _review(call="Pass", score=40.0)
        action, reasons = decide_action(review)
        assert action == EXIT
        assert reasons[0] == "Weak 40.0/100"
        review.action = action
        assert review.from_score and review.to_dict()["from_score"] is True

    def test_red_flag_with_mixed_band_is_review(self):
        review = _review(call="Pass", flags=["Altman Z-Score in distress zone"])
        action, reasons = decide_action(review)
        assert action == REVIEW
        assert reasons[0] == "red flag: altman z-score in distress zone"
        assert reasons[-1] == "Mixed 55.0/100; look into the flag before selling"
        review.action = action
        assert not review.from_score

    def test_low_band_with_red_flag_exits(self):
        review = _review(call="Pass", signal="Weak", flags=["Negative free cash flow"])
        assert decide_action(review)[0] == EXIT

    def test_broken_thesis_is_review(self):
        review = _review(thesis_broken=["below stop 90 (price 85.00)"])
        action, reasons = decide_action(review)
        assert action == REVIEW
        assert reasons[0] == "your thesis broke: below stop 90 (price 85.00)"
        assert reasons[-1] == "Mixed 55.0/100; look into the thesis before selling"

    def test_broken_thesis_is_named_on_an_exit(self):
        review = _review(call="Pass", score=40.0, thesis_broken=["score 40 under the minimum 50"])
        action, reasons = decide_action(review)
        assert action == EXIT
        assert "your thesis broke: score 40 under the minimum 50" in reasons

    def test_broken_thesis_on_a_fund_is_review_but_its_flags_are_not(self):
        broken = _review(is_fund=True, thesis_broken=["below stop 90 (price 85.00)"])
        assert decide_action(broken)[0] == REVIEW
        flagged = _review(is_fund=True, flags=["Altman Z-Score in distress zone"])
        assert decide_action(flagged)[0] == HOLD

    def test_review_beats_trim(self):
        review = _review(call="Pass", flags=["Share count dilution"], weight=0.2, target=0.05)
        assert decide_action(review)[0] == REVIEW

    def test_overweight_trims(self):
        action, reasons = decide_action(_review(weight=0.12, target=0.05))
        assert action == TRIM
        assert "12.0% vs target 5.0%" in reasons[0]

    def test_slightly_over_target_holds(self):
        # 1.5x the target but less than 2 points above it: noise, not a trim
        assert decide_action(_review(weight=0.03, target=0.019))[0] == HOLD

    def test_moving_with_a_larger_holding_trims(self):
        action, reasons = decide_action(_review(moves_with=("BIG", 0.91)))
        assert action == TRIM
        assert "moves with BIG" in reasons[0]

    def test_look_deeper_below_target_adds(self):
        action, reasons = decide_action(_review(call="Look deeper", weight=0.02, target=0.05))
        assert action == ADD
        assert reasons[0] == "weight 2.0% vs target 5.0%"

    def test_look_deeper_at_target_holds(self):
        assert decide_action(_review(call="Look deeper", weight=0.05, target=0.05))[0] == HOLD

    def test_look_deeper_but_redundant_trims(self):
        review = _review(call="Look deeper", weight=0.02, target=0.05, moves_with=("BIG", 0.85))
        assert decide_action(review)[0] == TRIM

    def test_exit_beats_trim(self):
        review = _review(call="Pass", weight=0.2, target=0.05, moves_with=("BIG", 0.9))
        assert decide_action(review)[0] == EXIT

    def test_watch_holds(self):
        action, reasons = decide_action(_review(call="Watch"))
        assert action == HOLD
        assert reasons == ["Mixed 55.0/100", "no red flags"]

    def test_no_data_is_check(self):
        review = HoldingReview(
            holding=Holding("BAD", "Bad", 1, None, "NOK"), error="No data returned"
        )
        action, reasons = decide_action(review)
        assert action == CHECK
        assert "No data returned" in reasons[0]

    def test_fund_is_never_exit_review_or_add(self):
        assert decide_action(_review(call="Pass", is_fund=True))[0] == HOLD
        assert decide_action(_review(call="Pass", flags=["No score"], is_fund=True))[0] == HOLD
        assert (
            decide_action(_review(call="Look deeper", weight=0.01, target=0.05, is_fund=True))[0]
            == HOLD
        )
        assert decide_action(_review(call="Pass", is_fund=True, weight=0.3, target=0.05))[0] == TRIM

    def test_tax_note_when_selling_at_a_gain(self):
        _, reasons = decide_action(_review(call="Pass", gain_pct=40.0, accounts=["AF"]))
        assert reasons[-1] == "selling realizes a 40% gain in AF"
        _, reasons = decide_action(_review(call="Pass", gain_pct=40.0, accounts=["ASK", "AF"]))
        assert reasons[-1].startswith("sell from the ASK first")
        _, reasons = decide_action(_review(call="Pass", gain_pct=-10.0, accounts=["AF"]))
        assert not any("gain" in r for r in reasons)


def test_sector_flag_uses_the_limit_from_the_targets_file():
    reviews = [_review(ticker="A", value=3000.0), _review(ticker="B", value=7000.0)]
    exposure = {"by_sector": [{"name": "Energy", "weight": 0.3}, {"name": "Fund", "weight": 0.7}]}
    default = summarize_portfolio(reviews, pd.DataFrame(), "NOK", exposure)
    assert default["concentration_flags"] == []  # 30% is under the default 35%
    strict = summarize_portfolio(reviews, pd.DataFrame(), "NOK", exposure, sector_limit=0.25)
    assert strict["concentration_flags"] == ["Energy is 30% of the portfolio (limit 25%)"]


def test_accounts_without_a_type_are_flagged():
    labelled = _review(ticker="A", value=5000.0, accounts=["ASK"])
    bare = _review(ticker="B", value=5000.0, accounts=["12345678", "AF", ""])
    flags = summarize_portfolio([labelled, bare], pd.DataFrame(), "NOK")["concentration_flags"]
    assert len(flags) == 1
    assert flags[0].startswith("account 12345678 has no type")
    assert "--label 12345678=ASK" in flags[0]


def test_is_overweight_needs_both_ratio_and_gap():
    assert is_overweight(0.10, 0.05)
    assert not is_overweight(0.06, 0.05)  # under 1.5x
    assert not is_overweight(0.015, 0.005)  # 3x but only 1 point over
    assert not is_overweight(None, 0.05)


def test_is_fund():
    assert is_fund({"quote_type": "ETF"})
    assert not is_fund({"quote_type": "EQUITY"}, "Some UCITS ETF")  # quote type wins
    assert is_fund({}, "Vanguard FTSE All-World UCITS ETF")
    assert not is_fund({}, "Sample Bank")


# ==================== End to end (fake market) ====================


@pytest.fixture
def review_market(fake_market, price_factory):
    # USDNOK = 10; TWIN.OL is an exact copy of BIG.OL's prices (correlation 1).
    # Two years of bars, so the risk numbers have their minimum history.
    days = 520
    fx = price_factory("USDNOK=X", days=days, seed=1)
    fx["Close"] = 10.0
    big = price_factory("BIG.OL", days=days, seed=11)
    fake_market.price_overrides.update(
        {
            "USDNOK=X": fx,
            "BIG.OL": big,
            "TWIN.OL": big.copy(),
            **{t: price_factory(t, days=days, seed=i) for i, t in enumerate(("TST", "ACWI"))},
            "OSEBX.OL": price_factory("OSEBX.OL", days=days, seed=7),
        }
    )
    fake_market.info_overrides.update(
        {
            "BIG.OL": {"currentPrice": float(big["Close"].iloc[-1]), "sector": "Energy"},
            "TWIN.OL": {"currentPrice": float(big["Close"].iloc[-1]), "sector": "Energy"},
            "TST": {"currentPrice": 50.0, "beta": 1.2},
            "FUND.DE": {"quoteType": "ETF", "currency": "EUR", "currentPrice": 30.0},
        }
    )
    fake_market.failing.add("BAD.OL")
    return fake_market


def _holdings():
    return [
        Holding("BIG.OL", "Big Energy", 100, 80.0, "NOK", ["ASK"]),
        Holding("TWIN.OL", "Twin Energy", 10, 80.0, "NOK", ["AF"]),
        Holding("TST", "Test Corp", 20, 40.0, "USD", ["AF"]),
        Holding("BAD.OL", "Broken Ticker", 5, 10.0, "NOK", ["AF"]),
    ]


def test_review_portfolio_end_to_end(review_market, tmp_path):
    fetcher = DataFetcher(cache_dir=str(tmp_path))
    result = review_portfolio(
        _holdings(),
        fetcher=fetcher,
        options=AnalysisOptions(include_context=False),
        workers=1,
        data_dir=str(tmp_path),
        targets=TargetSettings(limits=Limits(max_position=1.0, max_sector=1.0)),
    )
    by_ticker = {r.holding.ticker: r for r in result.holdings}

    # Valued in NOK: TST is 20 shares x $50 x 10 NOK/USD
    assert by_ticker["TST"].value == pytest.approx(10_000.0)
    assert by_ticker["TST"].gain_pct == pytest.approx(25.0)  # $50 vs $40 cost
    valued = [r for r in result.holdings if r.weight is not None]
    assert sum(r.weight for r in valued) == pytest.approx(1.0)

    # The smaller of two identical price series is redundant
    assert by_ticker["TWIN.OL"].moves_with[0] == "BIG.OL"
    assert by_ticker["TWIN.OL"].action in (TRIM, EXIT, REVIEW)
    assert by_ticker["BIG.OL"].moves_with is None

    assert by_ticker["BAD.OL"].action == CHECK
    summary = result.summary
    assert summary["correlated_pairs"][0]["pair"] == ["BIG.OL", "TWIN.OL"]
    assert summary["actions"][CHECK] == 1

    # Exposure, from weekly NOK returns
    exposure = summary["exposure"]
    assert exposure["by_currency"][0]["name"] in ("NOK", "USD")
    assert exposure["volatility"] > 0
    assert {b["benchmark"] for b in exposure["betas"]} == {"Oslo", "World"}
    assert sum(r.risk_share or 0.0 for r in result.holdings) == pytest.approx(1.0)
    assert by_ticker["TST"].beta is not None  # vs ACWI in NOK, not Yahoo's 1.2
    assert by_ticker["TST"].beta != 1.2

    # Targets: equal risk contribution over what Exits and frozen holdings leave
    assert sum(r.target_weight for r in valued) == pytest.approx(1.0)
    assert all(r.target_weight == 0.0 for r in valued if r.action == EXIT)
    assert summary["targets"]["method"] == "equal risk contribution"

    # What doesn't rest on the score leads; the order is in ACTION_ORDER
    order = [h["action"] for h in result.to_dict()["holdings"]]
    assert order == sorted(order, key=ACTION_ORDER.index)
    assert ACTION_ORDER[:3] == [REVIEW, TRIM, EXIT]

    text = render_text(result.to_dict())
    assert "Targets: equal risk contribution" in text
    assert text.index("PORTFOLIO REVIEW") < text.index("PORTFOLIO\n") < text.index("NOTES")
    assert "BAD.OL" in text
    assert "Volatility" in text and "Factor tilts" in text and "By country" in text


def test_a_broken_journal_thesis_makes_a_review(review_market, tmp_path):
    # A stop far above any price breaks the thesis on TST
    journal = [Decision("TST", date(2026, 1, 5), "buy", thesis="test", stop=1_000_000.0)]
    result = review_portfolio(
        _holdings(),
        fetcher=DataFetcher(cache_dir=str(tmp_path)),
        options=AnalysisOptions(include_context=False),
        workers=1,
        data_dir=str(tmp_path),
        targets=TargetSettings(limits=Limits(max_position=1.0, max_sector=1.0)),
        journal=journal,
    )
    tst = next(r for r in result.holdings if r.holding.ticker == "TST")
    assert tst.thesis_broken and tst.thesis_broken[0].startswith("below stop 1e+06")
    if tst.action != EXIT:  # a Weak score would make it an Exit, with the thesis named
        assert tst.action == REVIEW
    assert any(r.startswith("your thesis broke: below stop") for r in tst.reasons)
    others = [r for r in result.holdings if r.holding.ticker != "TST"]
    assert not any(r.thesis_broken for r in others)


def test_score_driven_actions_are_marked_in_the_table():
    data = {
        "preset": "default",
        "base_currency": "NOK",
        "summary": {"holdings": 2, "actions": {EXIT: 1, TRIM: 1}},
        "holdings": [
            {"ticker": "FAT", "action": TRIM, "from_score": False, "reasons": ["weight"]},
            {"ticker": "OUT", "action": EXIT, "from_score": True, "reasons": ["Weak 40/100"]},
        ],
    }
    text = render_text(data)
    assert "EXIT*" in text and "TRIM*" not in text
    assert "* From the score alone" in text
    data["holdings"] = data["holdings"][:1]
    assert "* From the score alone" not in render_text(data)


def test_cli_review(review_market, tmp_path):
    portfolio = _write_portfolio(
        tmp_path / "portfolio.csv",
        [
            ["BIG.OL", "Big Energy", "ASK", 100, 80.0, "NOK"],
            ["TST", "Test Corp", "AF", 20, 40.0, "USD"],
            ["", "Unmapped Thing", "AF", 1, 1.0, "NOK"],
        ],
    )

    targets = tmp_path / "targets.toml"
    targets.write_text("[limits]\nmax_position = 0.6\n", encoding="utf-8")

    result = CliRunner().invoke(
        cli,
        [
            "--output-dir",
            str(tmp_path / "data"),
            "review",
            str(portfolio),
            "--save",
            "--workers",
            "1",
            "--targets",
            str(targets),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "PORTFOLIO REVIEW" in result.output
    assert "positions up to 60%, sectors up to 35% (from" in result.output
    # Scores go into the history, like vet's (before the peer rescale)
    history = pd.read_csv(tmp_path / "data" / "_history" / "scores.csv")
    assert set(history["ticker"]) == {"BIG.OL", "TST"}
    assert set(history["source"]) == {"review"}
    assert "Unmapped Thing" in result.output
    saved = json.loads((tmp_path / "review.json").read_text(encoding="utf-8"))
    assert {h["ticker"] for h in saved["holdings"]} == {"BIG.OL", "TST"}
    assert (tmp_path / "review.md").exists()


def test_cli_review_rejects_a_bad_targets_file(review_market, tmp_path):
    portfolio = _write_portfolio(tmp_path / "p.csv", [["TST", "Test Corp", "AF", 1, None, "USD"]])
    targets = tmp_path / "targets.toml"
    targets.write_text("[limits]\nmax_positon = 0.1\n", encoding="utf-8")
    result = CliRunner().invoke(cli, ["review", str(portfolio), "--targets", str(targets)])
    assert result.exit_code != 0
    assert "unknown limit 'max_positon'" in result.output


class TestCoreFund:
    def test_holds_even_when_it_moves_with_a_larger_holding(self):
        core = _review(is_fund=True, is_core=True, moves_with=("BIG", 0.9))
        assert decide_action(core) == (HOLD, ["core fund: takes the cash left in ASK"])
        # Another fund moving with it is still a Trim
        other = _review(is_fund=True, moves_with=("CORE", 0.89))
        assert decide_action(other)[0] == TRIM

    def test_small_positions_are_listed_except_exits(self):
        reviews = [
            _review(ticker="BIG", value=9000.0, weight=0.9),
            _review(ticker="TINY", value=50.0, weight=0.005),
            _review(ticker="GOING", value=80.0, weight=0.008),
        ]
        reviews[2].action = EXIT
        summary = summarize_portfolio(reviews, pd.DataFrame(), "NOK", min_position=0.01)
        assert summary["small_positions"] == [{"ticker": "TINY", "weight": 0.005}]
        text = render_text({"holdings": [], "summary": summary})
        assert "Small (under 1%): TINY 0.5%; top up or consolidate" in text
