"""
Tests for the portfolio fit in `quant vet` (src/portfolio/fit.py). Holdings
are made up; real holdings never go in tests.
"""

import json

import pandas as pd
import pytest
from click.testing import CliRunner

from src.cli import cli
from src.data_fetcher import DataFetcher
from src.portfolio import Holding, portfolio_fit
from src.vetting.render import fit_line, render_text

DAYS = 520  # two years of bars: the risk numbers' minimum history


@pytest.fixture
def fit_market(fake_market, price_factory):
    # USDNOK = 10. TWIN.OL is an exact copy of BIG.OL; NEW.OL moves on its own.
    fx = price_factory("USDNOK=X", days=DAYS, seed=1)
    fx["Close"] = 10.0
    big = price_factory("BIG.OL", days=DAYS, seed=11)
    fake_market.price_overrides.update(
        {
            "USDNOK=X": fx,
            "BIG.OL": big,
            "TWIN.OL": big.copy(),
            "NEW.OL": price_factory("NEW.OL", days=DAYS, seed=23),
            "TST": price_factory("TST", days=DAYS, seed=5),
            "YOUNG": price_factory("YOUNG", days=120, seed=8),
            "ACWI": price_factory("ACWI", days=DAYS, seed=2),
            "OSEBX.OL": price_factory("OSEBX.OL", days=DAYS, seed=7),
        }
    )
    norway = {"country": "Norway"}
    fake_market.info_overrides.update(
        {
            "BIG.OL": {**norway, "sector": "Energy"},
            "TWIN.OL": {**norway, "sector": "Energy"},
            "NEW.OL": {**norway, "sector": "Utilities"},
            "TST": {"country": "United States", "sector": "Technology"},
            "YOUNG": {"country": "United States", "sector": "Healthcare"},
        }
    )
    return fake_market


def _holdings():
    return [
        Holding("BIG.OL", "Big Energy", 100, 80.0, "NOK", ["ASK"]),
        Holding("TST", "Test Corp", 20, 40.0, "USD", ["AF"]),
    ]


def _fit(tmp_path, ticker, **kwargs):
    return portfolio_fit(ticker, _holdings(), DataFetcher(cache_dir=str(tmp_path)), **kwargs)


def test_a_copy_of_a_holding_is_close_to_buying_more_of_it(fit_market, tmp_path):
    fit = _fit(tmp_path, "TWIN.OL", amount=5000.0)

    assert fit is not None and fit.holdings == 2
    assert fit.closest is not None and fit.closest[0] == "BIG.OL"
    assert fit.closest[1] == pytest.approx(1.0)
    data = fit.to_dict()
    assert data["closest"]["redundant"] is True
    sector = next(m for m in fit.mix if m["kind"] == "Sector")
    assert sector["name"] == "Energy" and sector["after"] > sector["before"] > 0
    assert fit.account == "ASK or AF"
    # A copy is the same bet: its diversification is that of buying more of BIG.OL
    more = _fit(tmp_path, "BIG.OL", amount=5000.0)
    assert more is not None
    assert fit.after["diversification"] == pytest.approx(more.after["diversification"])
    assert fit.after["volatility"] == pytest.approx(more.after["volatility"], rel=0.05)

    text = render_text({"ticker": "TWIN.OL", "header": {}, "fit": data})
    assert "PORTFOLIO FIT" in text
    assert "!! Moves most with BIG.OL" in text and "close to buying more of BIG.OL" in text
    assert "not a forecast" in text


def test_a_name_in_a_new_sector_spreads_the_risk(fit_market, tmp_path):
    fit = _fit(tmp_path, "NEW.OL")

    assert fit is not None
    # Default size: the median holding's value (BIG.OL and TST are the two)
    values = sorted(
        [
            100 * float(fit_market.price_overrides["BIG.OL"]["Close"].iloc[-1]),
            20 * float(fit_market.price_overrides["TST"]["Close"].iloc[-1]) * 10,
        ]
    )
    assert fit.amount == pytest.approx(sum(values) / 2, rel=1e-6)
    total = sum(values)
    assert fit.weight_after == pytest.approx(fit.amount / (total + fit.amount), rel=1e-6)
    sector = next(m for m in fit.mix if m["kind"] == "Sector")
    assert (sector["name"], sector["before"]) == ("Utilities", 0.0)
    assert fit.after["diversification"] > fit.before["diversification"]
    assert fit.risk_share_after is not None and 0 < fit.risk_share_after < 1
    assert fit.closest is not None and fit.closest[1] < 0.8
    assert {b["benchmark"] for b in fit.after["betas"]} == {"Oslo", "World"}


def test_buying_more_of_a_holding(fit_market, tmp_path):
    fit = _fit(tmp_path, "TST", amount=1000.0)

    assert fit is not None and fit.held_value > 0
    assert fit.closest is None or fit.closest[0] != "TST"  # never itself
    assert "held now" in render_text({"ticker": "TST", "header": {}, "fit": fit.to_dict()})


def test_a_short_history_is_named_not_measured(fit_market, tmp_path):
    fit = _fit(tmp_path, "YOUNG", amount=1000.0)

    assert fit is not None and fit.risk_share_after is None
    assert any("less than 78 weeks" in note for note in fit.notes)
    assert fit.account == "AF only (not EEA)"
    # No "unchanged" before/after for a candidate that isn't in the risk numbers
    assert fit.after["volatility"] is None and fit.after["diversification"] is None
    text = render_text({"ticker": "YOUNG", "header": {}, "fit": fit.to_dict()})
    assert "Volatility" not in text and "Diversification ratio" not in text
    assert "Adds to: sector Healthcare" in text


def test_a_stale_price_is_named_as_such(fit_market, price_factory, tmp_path):
    stale = price_factory("OLD", days=DAYS, seed=9).iloc[:-15]  # stopped three weeks ago
    fit_market.price_overrides["OLD"] = stale
    fit = _fit(tmp_path, "OLD", amount=1000.0)
    assert fit is not None
    assert any("stop before the holdings'" in note for note in fit.notes)


def test_nothing_to_measure_against(fit_market, tmp_path):
    fit_market.failing.update({"BIG.OL", "TST"})
    assert _fit(tmp_path, "NEW.OL") is None


def test_brief_line():
    fit = {
        "before": {"volatility": 0.12, "diversification": 1.8},
        "after": {"volatility": 0.125, "diversification": 1.75},
        "closest": {"ticker": "BIG.OL", "correlation": 0.91, "redundant": True},
        "account": "ASK or AF",
    }
    assert fit_line(fit) == (
        "volatility 12.0% -> 12.5%; diversification 1.80 -> 1.75; "
        "!! moves with BIG.OL (0.91); ASK or AF"
    )
    assert fit_line({}) == "not measurable (see the full vet)"


def _write_portfolio(path):
    pd.DataFrame(
        [
            ["BIG.OL", "Big Energy", "ASK", 100, 80.0, "NOK"],
            ["TST", "Test Corp", "AF", 20, 40.0, "USD"],
        ],
        columns=["ticker", "name", "account", "shares", "cost_basis", "currency"],
    ).to_csv(path, index=False)
    return path


def test_cli_vet_shows_the_fit_with_a_portfolio(fit_market, tmp_path):
    portfolio = _write_portfolio(tmp_path / "portfolio.csv")
    base = ["--output-dir", str(tmp_path / "data"), "vet", "TWIN.OL", "--portfolio", str(portfolio)]

    shown = CliRunner().invoke(cli, [*base, "--amount", "5000"])
    assert shown.exit_code == 0, shown.output
    assert "PORTFOLIO FIT" in shown.output and "Buying TWIN.OL for 5,000 NOK" in shown.output

    brief = CliRunner().invoke(cli, [*base, "--brief"])
    assert brief.exit_code == 0, brief.output
    assert "Fit: " in brief.output and "moves with BIG.OL" in brief.output

    off = CliRunner().invoke(cli, [*base, "--no-fit"])
    assert off.exit_code == 0 and "PORTFOLIO FIT" not in off.output

    as_json = CliRunner().invoke(cli, [*base, "--json"])
    assert json.loads(as_json.output)["fit"]["closest"]["ticker"] == "BIG.OL"


def test_cli_vet_without_a_portfolio_has_no_fit(fit_market, tmp_path):
    result = CliRunner().invoke(cli, ["--output-dir", str(tmp_path / "data"), "vet", "NEW.OL"])
    assert result.exit_code == 0, result.output
    assert "PORTFOLIO FIT" not in result.output


def test_diversification_ratio():
    from src.portfolio.exposure import diversification_ratio

    cov = pd.DataFrame([[0.04, 0.0], [0.0, 0.04]], index=["A", "B"], columns=["A", "B"])
    # Two equal, uncorrelated holdings: sum of vols 0.2 over portfolio vol 0.2/sqrt(2)
    assert diversification_ratio(pd.Series({"A": 1.0, "B": 1.0}), cov) == pytest.approx(2**0.5)
    assert diversification_ratio(pd.Series({"A": 1.0}), cov) == pytest.approx(1.0)
    assert diversification_ratio(pd.Series({"C": 1.0}), cov) is None
