"""
Tests for the Composite Scoring Engine
Tests dimension scorers, composite scoring, configuration, and output formatting.
"""

import json
from pathlib import Path

import pytest

from src.scoring import (
    FundamentalScorer,
    RiskScorer,
    ScoringConfig,
    StockScorer,
    TechnicalScorer,
    ValuationScorer,
)
from src.scoring.config import DimensionWeight
from src.scoring.dimensions import DimensionResult, SubScore, _clamp, _piecewise
from src.scoring.scorer import ScoringResult
from src.utils.financial import finite_float

# ============================================================
# Test Fixtures
# ============================================================


def _load_sample_report(sample_data_dir: Path, ticker: str = "AAPL") -> dict:
    """Load a sample full report (built by the `sample_data_dir` fixture)"""
    return _load_analysis_json(sample_data_dir, ticker, "full_report")


def _load_analysis_json(sample_data_dir: Path, ticker: str, analysis_type: str) -> dict:
    """Load a specific analysis JSON file from the sample reports"""
    path = sample_data_dir / ticker / "reports" / f"{analysis_type}.json"
    return json.loads(path.read_text(encoding="utf-8"))


# ============================================================
# Test Utility Functions
# ============================================================


class TestUtilityFunctions:
    """Tests for helper functions in dimensions module"""

    def test_finite_float_with_number(self):
        assert finite_float(42.5) == 42.5

    def test_finite_float_with_int(self):
        assert finite_float(7) == 7.0

    def test_finite_float_with_none(self):
        assert finite_float(None) is None

    def test_finite_float_with_none_and_default(self):
        assert finite_float(None, 50.0) == 50.0

    def test_finite_float_with_nan(self):
        assert finite_float(float("nan")) is None

    def test_finite_float_with_inf(self):
        assert finite_float(float("inf")) is None

    def test_finite_float_with_string(self):
        assert finite_float("not a number") is None

    def test_finite_float_with_numeric_string(self):
        assert finite_float("42.5") == 42.5

    def test_clamp_within_range(self):
        assert _clamp(50.0) == 50.0

    def test_clamp_below_range(self):
        assert _clamp(-10.0) == 0.0

    def test_clamp_above_range(self):
        assert _clamp(150.0) == 100.0

    def test_clamp_at_boundaries(self):
        assert _clamp(0.0) == 0.0
        assert _clamp(100.0) == 100.0

    @pytest.mark.parametrize(
        ("x", "expected"),
        [
            (-50.0, 10.0),  # flat before the first point
            (0.0, 10.0),
            (5.0, 30.0),  # halfway along the first segment
            (10.0, 50.0),
            (15.0, 45.0),  # a falling segment
            (20.0, 40.0),
            (99.0, 40.0),  # flat after the last point
        ],
    )
    def test_piecewise(self, x, expected):
        assert _piecewise(x, [(0.0, 10.0), (10.0, 50.0), (20.0, 40.0)]) == pytest.approx(expected)

    def test_piecewise_has_no_jumps(self):
        """Either side of a point the score differs by almost nothing."""
        points = [(0.0, 35.0), (25.0, 60.0), (40.0, 85.0)]
        for x, _ in points:
            assert abs(_piecewise(x + 1e-9, points) - _piecewise(x - 1e-9, points)) < 1e-6


# ============================================================
# Test Scoring Configuration
# ============================================================


class TestScoringConfig:
    """Tests for ScoringConfig dataclass"""

    def test_default_weights_sum_to_one(self):
        config = ScoringConfig()
        total = (
            config.weights.technical
            + config.weights.fundamental
            + config.weights.risk
            + config.weights.valuation
        )
        assert abs(total - 1.0) < 0.01

    def test_invalid_weights_raises(self):
        with pytest.raises(ValueError, match=r"must sum to 1\.0"):
            DimensionWeight(technical=0.5, fundamental=0.5, risk=0.5, valuation=0.5)

    def test_signal_thresholds(self):
        config = ScoringConfig()
        assert config.get_signal(90.0) == "Strong"
        assert config.get_signal(70.0) == "Sound"
        assert config.get_signal(55.0) == "Mixed"
        assert config.get_signal(40.0) == "Weak"
        assert config.get_signal(20.0) == "Poor"

    def test_signal_boundary_strong_buy(self):
        config = ScoringConfig()
        assert config.get_signal(80.0) == "Strong"

    def test_signal_boundary_buy(self):
        config = ScoringConfig()
        assert config.get_signal(65.0) == "Sound"

    def test_signal_boundary_hold(self):
        config = ScoringConfig()
        assert config.get_signal(50.0) == "Mixed"

    def test_signal_boundary_sell(self):
        config = ScoringConfig()
        assert config.get_signal(35.0) == "Weak"

    def test_value_investor_preset(self):
        config = ScoringConfig.value_investor()
        assert config.weights.fundamental > config.weights.technical
        assert config.weights.valuation > config.weights.technical

    def test_growth_investor_preset(self):
        config = ScoringConfig.growth_investor()
        assert config.weights.technical > config.weights.risk

    def test_income_investor_preset(self):
        config = ScoringConfig.income_investor()
        assert config.weights.risk > config.weights.technical

    def test_preset_weights_sum_to_one(self):
        for preset in [
            ScoringConfig.value_investor(),
            ScoringConfig.growth_investor(),
            ScoringConfig.income_investor(),
        ]:
            total = (
                preset.weights.technical
                + preset.weights.fundamental
                + preset.weights.risk
                + preset.weights.valuation
            )
            assert abs(total - 1.0) < 0.01

    def test_save_and_load_config(self, tmp_path):
        config = ScoringConfig.value_investor()
        config_file = tmp_path / "scoring_config.json"
        config.save_to_file(config_file)

        loaded = ScoringConfig.load_from_file(config_file)
        assert loaded.weights.technical == config.weights.technical
        assert loaded.weights.fundamental == config.weights.fundamental

    def test_load_missing_file_returns_default(self, tmp_path):
        config = ScoringConfig.load_from_file(tmp_path / "nonexistent.json")
        assert config.weights.technical == 0.25  # default


# ============================================================
# Test SubScore and DimensionResult
# ============================================================


class TestSubScore:
    """Tests for SubScore dataclass"""

    def test_weighted_score(self):
        s = SubScore(name="Test", score=80.0, weight=0.25)
        assert s.weighted_score() == 20.0

    def test_weighted_score_unavailable(self):
        s = SubScore(name="Test", score=80.0, weight=0.25, available=False)
        assert s.weighted_score() == 0.0


class TestDimensionResult:
    """Tests for DimensionResult dataclass"""

    def test_to_dict_structure(self):
        result = DimensionResult(
            dimension="Technical",
            score=72.5,
            sub_scores=[
                SubScore(name="RSI", score=65.0, weight=0.2, raw_value=45.0, label="Neutral")
            ],
            data_coverage=1.0,
            strengths=["test strength"],
            concerns=["test concern"],
        )
        d = result.to_dict()
        assert d["dimension"] == "Technical"
        assert d["score"] == 72.5
        assert d["data_coverage"] == 1.0
        assert len(d["sub_scores"]) == 1
        assert d["sub_scores"][0]["name"] == "RSI"
        assert d["strengths"] == ["test strength"]
        assert d["concerns"] == ["test concern"]


# ============================================================
# Test Technical Scorer
# ============================================================


class TestTechnicalScorer:
    """Tests for TechnicalScorer"""

    def _make_tech_data(self, **overrides):
        """Build a technical analysis data dict with defaults"""
        indicators = {
            "RSI": 50.0,
            "MACD_diff": 1.0,
            "SMA_20": 100.0,
            "SMA_50": 95.0,
            "SMA_200": 90.0,
            "ADX": 30.0,
            "MFI": 50.0,
            "BB_upper": 110.0,
            "BB_lower": 90.0,
            "BB_middle": 100.0,
            "Williams_R": -50.0,
        }
        indicators.update(overrides.get("indicators", {}))
        return {
            "latest_values": {
                "close_price": overrides.get("close_price", 100.0),
                "indicators": indicators,
            },
            "state": overrides.get(
                "state", {"macd_cross": None, "ma_regime": "bullish", "ma_cross": None}
            ),
        }

    def test_score_returns_dimension_result(self):
        scorer = TechnicalScorer()
        result = scorer.score(self._make_tech_data())
        assert isinstance(result, DimensionResult)
        assert result.dimension == "Technical"

    def test_score_is_bounded(self):
        scorer = TechnicalScorer()
        result = scorer.score(self._make_tech_data())
        assert 0 <= result.score <= 100

    def test_data_coverage_with_all_data(self):
        scorer = TechnicalScorer()
        result = scorer.score(self._make_tech_data())
        assert result.data_coverage == 1.0

    def test_rsi_oversold_bullish(self):
        scorer = TechnicalScorer()
        data = self._make_tech_data(indicators={"RSI": 20.0})
        result = scorer.score(data)
        rsi_score = next(s for s in result.sub_scores if s.name == "RSI")
        assert rsi_score.score >= 70.0  # Oversold = bullish

    def test_rsi_overbought_bearish(self):
        scorer = TechnicalScorer()
        data = self._make_tech_data(indicators={"RSI": 80.0})
        result = scorer.score(data)
        rsi_score = next(s for s in result.sub_scores if s.name == "RSI")
        assert rsi_score.score <= 30.0  # Overbought = bearish

    def test_rsi_neutral(self):
        scorer = TechnicalScorer()
        data = self._make_tech_data(indicators={"RSI": 50.0})
        result = scorer.score(data)
        rsi_score = next(s for s in result.sub_scores if s.name == "RSI")
        assert 40.0 <= rsi_score.score <= 70.0

    def _sub(self, name, **indicators):
        result = TechnicalScorer().score(self._make_tech_data(indicators=indicators))
        return next(s for s in result.sub_scores if s.name == name)

    def test_mfi_score_falls_steadily_into_overbought(self):
        """No jump up when MFI crosses 80, matching RSI's shape."""
        scores = [self._sub("MFI", MFI=v).score for v in (50.0, 75.4, 79.9, 80.0, 95.0)]
        assert scores == sorted(scores, reverse=True)
        assert scores[0] == 65.0
        assert self._sub("MFI", MFI=75.4).label == "Neutral"
        assert self._sub("MFI", MFI=10.0).score >= 70.0

    def test_williams_r_score_falls_steadily_into_overbought(self):
        values = (-100.0, -85.0, -50.0, -21.0, -19.0, -1.5)
        scores = [self._sub("Williams %R", Williams_R=v).score for v in values]
        assert scores[2] == 65.0
        assert scores[2:] == sorted(scores[2:], reverse=True)  # -50 onwards: no jump at -20
        assert scores[0] > scores[1] >= 70.0  # deeper oversold scores higher

    def test_adx_label_matches_technical_signals(self):
        assert self._sub("ADX", ADX=23.5).label == "Moderate trend"
        assert self._sub("ADX", ADX=15.0).label == "Weak/no trend"
        assert self._sub("ADX", ADX=30.0).label == "Strong trend"

    def _named(self, name, **overrides):
        result = TechnicalScorer().score(self._make_tech_data(**overrides))
        return next(s for s in result.sub_scores if s.name == name)

    def test_macd_follows_the_histogram(self):
        up = self._named("MACD", indicators={"MACD_diff": 1.0})  # 1% of a 100 price
        down = self._named("MACD", indicators={"MACD_diff": -1.0})
        assert up.score == pytest.approx(70.0) and up.label == "Above signal line"
        assert down.score == pytest.approx(30.0) and down.label == "Below signal line"

    def test_macd_has_no_jump_at_a_zero_histogram(self):
        above = self._named("MACD", indicators={"MACD_diff": 0.001}).score
        below = self._named("MACD", indicators={"MACD_diff": -0.001}).score
        assert above - below < 0.1  # was 35 -> 65

    def test_a_macd_cross_scores_on_its_bar_only(self):
        state = {"macd_cross": "bullish", "ma_regime": "bullish", "ma_cross": None}
        crossed = self._named("MACD", indicators={"MACD_diff": 0.1}, state=state)
        plain = self._named("MACD", indicators={"MACD_diff": 0.1})
        assert crossed.score == pytest.approx(plain.score + 10.0)
        assert crossed.label == "Bullish crossover"

    def test_the_ma_regime_counts_once(self):
        # Price above SMA 20? no (equal), above 50 and 200, SMA 50 above 200: 3 of 4
        regime = self._named("MA Alignment")
        assert regime.score == pytest.approx(75.0)
        assert "Cross" not in regime.label
        state = {"macd_cross": None, "ma_regime": "bullish", "ma_cross": "golden"}
        golden = self._named("MA Alignment", state=state)
        assert golden.score == pytest.approx(85.0) and golden.label == "Golden Cross"

    def test_empty_data_returns_neutral(self):
        scorer = TechnicalScorer()
        result = scorer.score({})
        assert result.score == 50.0
        assert result.data_coverage == 0.0

    def test_with_sample_data(self, sample_data_dir):
        data = _load_analysis_json(sample_data_dir, "AAPL", "technical_analysis")
        scorer = TechnicalScorer()
        result = scorer.score(data)
        assert 0 <= result.score <= 100
        assert result.data_coverage > 0


# ============================================================
# Test Fundamental Scorer
# ============================================================


class TestFundamentalScorer:
    """Tests for FundamentalScorer"""

    def _make_fund_data(self, **overrides):
        """Build fundamental analysis data with defaults"""
        data = {
            "analysis": {
                "quality_scores": {
                    "piotroski_f": overrides.get("f_score", 7),
                    "altman_z": overrides.get("z_score", 5.0),
                },
                "growth_rates": {
                    "revenue": {"1y": overrides.get("rev_growth", 10.0), "3y_cagr": 8.0},
                    "earnings": {"1y": overrides.get("earn_growth", 15.0), "3y_cagr": 10.0},
                },
                "margins": {
                    "current": {
                        "gross_margin": overrides.get("gross_margin", 40.0),
                        "operating_margin": overrides.get("operating_margin", 20.0),
                    }
                },
                "dupont": {"roe_reported": overrides.get("roe", 15.0)},
            }
        }
        return data

    def test_score_returns_dimension_result(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data())
        assert isinstance(result, DimensionResult)

    def _roe(self, info, **overrides):
        result = FundamentalScorer().score(self._make_fund_data(**overrides), info)
        return next(s for s in result.sub_scores if s.name == "ROE")

    def test_yahoo_roe_is_a_decimal_even_above_100_percent(self):
        roe = self._roe({"roe": 1.49})  # AAPL: 149%
        assert roe.raw_value == pytest.approx(149.0)
        assert roe.label == "Excellent"
        assert self._roe({"roe": 0.21}).raw_value == pytest.approx(21.0)

    def test_dupont_roe_is_already_percent(self):
        assert self._roe(None, roe=0.5).raw_value == pytest.approx(0.5)

    def test_negative_equity_roe_is_left_out(self):
        data = self._make_fund_data()
        data["analysis"]["margins"]["current"]["net_margin"] = 30.0
        result = FundamentalScorer().score(data, {"roe": -1.2})  # profitable, negative equity
        roe = next(s for s in result.sub_scores if s.name == "ROE")
        assert not roe.available and roe.label == "Negative equity"
        assert not any("Negative ROE" in c for c in result.concerns)
        assert result.dimension == "Fundamental"

    def test_a_loss_over_negative_equity_isnt_an_excellent_roe(self):
        data = self._make_fund_data()
        data["analysis"]["margins"]["current"]["net_margin"] = -15.0
        result = FundamentalScorer().score(data, {"roe": 0.86})  # loss / negative equity
        roe = next(s for s in result.sub_scores if s.name == "ROE")
        assert not roe.available and roe.label == "Negative equity"
        assert not any("excellent return on equity" in s for s in result.strengths)

    def test_score_is_bounded(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data())
        assert 0 <= result.score <= 100

    def test_strong_f_score_high_result(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data(f_score=9))
        f_sub = next(s for s in result.sub_scores if s.name == "Piotroski F-Score")
        assert f_sub.score >= 90.0

    def test_weak_f_score_low_result(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data(f_score=2))
        f_sub = next(s for s in result.sub_scores if s.name == "Piotroski F-Score")
        assert f_sub.score <= 30.0

    def test_z_score_safe_zone(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data(z_score=4.0))
        z_sub = next(s for s in result.sub_scores if s.name == "Altman Z-Score")
        assert z_sub.score >= 70.0
        assert "Safe" in z_sub.label

    def test_z_score_distress(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data(z_score=1.5))
        z_sub = next(s for s in result.sub_scores if s.name == "Altman Z-Score")
        assert z_sub.score <= 40.0
        assert "Distress" in z_sub.label

    def test_financials_skip_altman(self):
        result = FundamentalScorer().score(
            self._make_fund_data(z_score=0.5), {"sector": "Financial Services"}
        )
        subs = {s.name: s for s in result.sub_scores}
        assert not subs["Altman Z-Score"].available
        assert subs["Piotroski F-Score"].available

    def test_strong_growth(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data(rev_growth=25.0, earn_growth=30.0))
        rev_sub = next(s for s in result.sub_scores if s.name == "Revenue Growth")
        assert rev_sub.score >= 75.0

    def test_declining_revenue_penalized(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data(rev_growth=-10.0))
        rev_sub = next(s for s in result.sub_scores if s.name == "Revenue Growth")
        assert rev_sub.score <= 30.0

    def test_excellent_margins(self):
        scorer = FundamentalScorer()
        result = scorer.score(self._make_fund_data(gross_margin=50.0, operating_margin=25.0))
        prof_sub = next(s for s in result.sub_scores if s.name == "Profitability")
        assert prof_sub.score >= 75.0

    def test_with_sample_data(self, sample_data_dir):
        data = _load_analysis_json(sample_data_dir, "AAPL", "fundamental_analysis")
        scorer = FundamentalScorer()
        result = scorer.score(data)
        assert 0 <= result.score <= 100
        assert result.data_coverage > 0


# ============================================================
# Test Risk Scorer
# ============================================================


class TestRiskScorer:
    """Tests for RiskScorer"""

    def _make_risk_data(self, **overrides):
        """Build risk analysis data with defaults"""
        return {
            "sharpe_ratio": overrides.get("sharpe", 1.0),
            "sortino_ratio": overrides.get("sortino", 1.5),
            "drawdown": {
                "max_drawdown": overrides.get("max_dd", -0.15),
            },
            "market_risk": {
                "beta": overrides.get("beta", 1.0),
            },
            "volatility": {
                "annualized_volatility": overrides.get("volatility", 0.20),
            },
            "var_95": {
                "var_historical": overrides.get("var_95", -0.025),
            },
        }

    def test_score_returns_dimension_result(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data())
        assert isinstance(result, DimensionResult)
        assert result.dimension == "Risk"

    def test_score_is_bounded(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data())
        assert 0 <= result.score <= 100

    def test_excellent_sharpe(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data(sharpe=2.5))
        sharpe_sub = next(s for s in result.sub_scores if s.name == "Sharpe Ratio")
        assert sharpe_sub.score >= 85.0

    def test_negative_sharpe(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data(sharpe=-0.5))
        sharpe_sub = next(s for s in result.sub_scores if s.name == "Sharpe Ratio")
        assert sharpe_sub.score <= 30.0

    def test_low_drawdown_good_score(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data(max_dd=-0.05))
        dd_sub = next(s for s in result.sub_scores if s.name == "Max Drawdown")
        assert dd_sub.score >= 80.0

    def test_severe_drawdown_bad_score(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data(max_dd=-0.45))
        dd_sub = next(s for s in result.sub_scores if s.name == "Max Drawdown")
        assert dd_sub.score <= 35.0

    def test_moderate_beta_good_score(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data(beta=1.0))
        beta_sub = next(s for s in result.sub_scores if s.name == "Beta")
        assert beta_sub.score >= 70.0

    def test_high_beta_lower_score(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data(beta=2.0))
        beta_sub = next(s for s in result.sub_scores if s.name == "Beta")
        assert beta_sub.score <= 60.0

    def test_low_volatility_high_score(self):
        scorer = RiskScorer()
        result = scorer.score(self._make_risk_data(volatility=0.10))
        vol_sub = next(s for s in result.sub_scores if s.name == "Volatility")
        assert vol_sub.score >= 85.0

    def test_with_sample_data(self, sample_data_dir):
        data = _load_analysis_json(sample_data_dir, "AAPL", "risk_analysis")
        scorer = RiskScorer()
        result = scorer.score(data)
        assert 0 <= result.score <= 100
        assert result.data_coverage > 0


# ============================================================
# Test Valuation Scorer
# ============================================================


class TestValuationScorer:
    """Tests for ValuationScorer"""

    def _make_val_data(self, **overrides):
        """Build valuation analysis data with defaults"""
        return {
            "dcf_valuation": {
                "discount_premium_pct": overrides.get("dcf_premium", -20.0),
                "error": overrides.get("dcf_error"),
            },
            "dividend_analysis": {
                "pays_dividends": overrides.get("pays_dividends", True),
                "sustainability_score": overrides.get("div_sustainability", 75.0),
            },
            "earnings_analysis": {
                "earnings_quality": {
                    "score": overrides.get("earnings_quality", 70.0),
                },
                "surprise_stats": {
                    "beat_rate": overrides.get("beat_rate", 75.0),
                },
            },
        }

    def _make_ticker_info(self, **overrides):
        return {
            "pe_ratio": overrides.get("pe", 20.0),
            "peg_ratio": overrides.get("peg", 1.5),
        }

    def test_score_returns_dimension_result(self):
        scorer = ValuationScorer()
        result = scorer.score(self._make_val_data(), self._make_ticker_info())
        assert isinstance(result, DimensionResult)
        assert result.dimension == "Valuation"

    def test_earnings_quality_strength_names_both_parts(self):
        # 90 and 55 (a 50% beat rate) average to "high": the note says which part carried it
        result = ValuationScorer().score(
            self._make_val_data(earnings_quality=90.0, beat_rate=50.0), self._make_ticker_info()
        )
        assert (
            "High earnings quality  -  cash-flow quality 90/100, beat rate 50%" in result.strengths
        )
        assert not any("consistent beats" in s for s in result.strengths)

    def test_low_earnings_quality_names_its_parts(self):
        result = ValuationScorer().score(
            self._make_val_data(earnings_quality=20.0, beat_rate=30.0), self._make_ticker_info()
        )
        assert "Low earnings quality  -  cash-flow quality 20/100, beat rate 30%" in result.concerns

    def test_financials_skip_cash_flow_measures(self):
        """Banks/insurers: no FCF DCF; earnings quality from beat rate only."""
        info = {**self._make_ticker_info(), "sector": "Financial Services"}
        result = ValuationScorer().score(self._make_val_data(earnings_quality=10.0), info)
        subs = {s.name: s for s in result.sub_scores}
        assert not subs["DCF Valuation"].available
        assert subs["Earnings Quality"].score == 80.0  # beat rate 75% -> 80, cash ratio ignored

    def test_fcf_yield_scored_when_given(self):
        result = ValuationScorer().score(
            self._make_val_data(), self._make_ticker_info(), fcf_yield=6.0
        )
        fcf = next(s for s in result.sub_scores if s.name == "FCF Yield")
        assert fcf.available and fcf.raw_value == 6.0 and fcf.score == 82.0

    def test_financials_skip_fcf_yield(self):
        info = {**self._make_ticker_info(), "sector": "Financial Services"}
        result = ValuationScorer().score(self._make_val_data(), info, fcf_yield=6.0)
        assert not next(s for s in result.sub_scores if s.name == "FCF Yield").available

    def test_stock_scorer_reads_fcf_yield_from_fundamentals(self):
        """FCF yield is computed in the fundamental analysis, not the valuation one."""
        report = {
            "ticker": "T",
            "info": self._make_ticker_info(),
            "fundamental_analysis": {"analysis": {"fcf_metrics": {"fcf_yield": 4.0}}},
            "valuation_analysis": self._make_val_data(),
        }
        result = StockScorer().score(report)
        fcf = next(s for s in result.valuation.sub_scores if s.name == "FCF Yield")
        assert fcf.available and fcf.raw_value == 4.0

    def test_score_is_bounded(self):
        scorer = ValuationScorer()
        result = scorer.score(self._make_val_data(), self._make_ticker_info())
        assert 0 <= result.score <= 100

    def test_deeply_undervalued_dcf(self):
        scorer = ValuationScorer()
        result = scorer.score(self._make_val_data(dcf_premium=-40.0), self._make_ticker_info())
        dcf_sub = next(s for s in result.sub_scores if s.name == "DCF Valuation")
        assert dcf_sub.score >= 85.0

    def test_overvalued_dcf(self):
        scorer = ValuationScorer()
        result = scorer.score(self._make_val_data(dcf_premium=100.0), self._make_ticker_info())
        dcf_sub = next(s for s in result.sub_scores if s.name == "DCF Valuation")
        assert dcf_sub.score <= 30.0

    def test_low_pe_attractive(self):
        scorer = ValuationScorer()
        result = scorer.score(self._make_val_data(), self._make_ticker_info(pe=10.0))
        pe_sub = next(s for s in result.sub_scores if s.name == "P/E Ratio")
        assert pe_sub.score >= 75.0

    def test_high_pe_expensive(self):
        scorer = ValuationScorer()
        result = scorer.score(self._make_val_data(), self._make_ticker_info(pe=50.0))
        pe_sub = next(s for s in result.sub_scores if s.name == "P/E Ratio")
        assert pe_sub.score <= 30.0

    def test_low_peg_undervalued(self):
        scorer = ValuationScorer()
        result = scorer.score(self._make_val_data(), self._make_ticker_info(peg=0.8))
        peg_sub = next(s for s in result.sub_scores if s.name == "PEG Ratio")
        assert peg_sub.score >= 80.0

    def test_no_dividend_neutral_score(self):
        scorer = ValuationScorer()
        result = scorer.score(self._make_val_data(pays_dividends=False), self._make_ticker_info())
        div_sub = next(s for s in result.sub_scores if s.name == "Dividend Sustainability")
        assert div_sub.score == 50.0
        assert div_sub.available

    def test_missing_or_failed_dividend_analysis_is_unknown(self):
        # Not "No dividend": a neutral 50 that counts would undo the composite's
        # rule that a dimension without data doesn't score (Phase 6b fix 7)
        for analysis in (None, {}, {"pays_dividends": False, "error": "boom"}):
            data = self._make_val_data()
            data["dividend_analysis"] = analysis
            result = ValuationScorer().score(data, self._make_ticker_info())
            div_sub = next(s for s in result.sub_scores if s.name == "Dividend Sustainability")
            assert not div_sub.available
            assert div_sub.label != "No dividend"

    def test_dcf_error_unavailable(self):
        scorer = ValuationScorer()
        result = scorer.score(
            self._make_val_data(dcf_error="No FCF data"), self._make_ticker_info()
        )
        dcf_sub = next(s for s in result.sub_scores if s.name == "DCF Valuation")
        assert not dcf_sub.available

    def test_with_sample_data(self, sample_data_dir):
        data = _load_analysis_json(sample_data_dir, "AAPL", "valuation_analysis")
        scorer = ValuationScorer()
        info = _load_sample_report(sample_data_dir, "AAPL").get("info", {})
        result = scorer.score(data, info)
        assert 0 <= result.score <= 100


# ============================================================
# Test Composite StockScorer
# ============================================================


class TestStockScorer:
    """Tests for the main StockScorer composite scorer"""

    def test_format_score_table_keeps_order_and_marks_errors(self, sample_data_dir):
        from src.scoring import format_score_table

        result = StockScorer().score(_load_sample_report(sample_data_dir, "AAPL"))
        table = format_score_table({"MSFT": None, "AAPL": result}, "value")

        assert "STOCK SCORES  (preset: value)" in table
        assert table.index("MSFT") < table.index("AAPL")
        assert "MSFT        ERROR" in table
        assert f"AAPL     {result.composite_score:>5.0f}  {result.signal}" in table

    def test_score_full_report(self, sample_data_dir):
        report = _load_sample_report(sample_data_dir, "AAPL")
        scorer = StockScorer()
        result = scorer.score(report)
        assert 0 <= result.composite_score <= 100
        assert result.signal in ["Strong", "Sound", "Mixed", "Weak", "Poor"]
        assert result.confidence in ["High", "Medium", "Low"]
        assert result.ticker == "AAPL"

    def test_score_all_sample_tickers(self, sample_data_dir):
        """Test scoring works for all sample tickers"""
        for ticker in ["AAPL", "EXE.TO", "GJF.OL"]:
            report = _load_sample_report(sample_data_dir, ticker)
            scorer = StockScorer()
            result = scorer.score(report)
            assert 0 <= result.composite_score <= 100, f"Failed for {ticker}"
            assert result.dimensions_available >= 1, f"No dimensions for {ticker}"

    def test_dimensions_available(self, sample_data_dir):
        report = _load_sample_report(sample_data_dir, "AAPL")
        scorer = StockScorer()
        result = scorer.score(report)
        assert result.dimensions_available >= 3  # At least tech, fund, risk
        assert result.dimensions_total == 4

    def test_confidence_with_full_data(self, sample_data_dir):
        report = _load_sample_report(sample_data_dir, "AAPL")
        scorer = StockScorer()
        result = scorer.score(report)
        assert result.confidence_score >= 0.5

    def test_empty_report_neutral(self):
        scorer = StockScorer()
        result = scorer.score({"ticker": "TEST"})
        assert result.composite_score == 50.0
        assert result.confidence == "Low"
        assert result.dimensions_available == 0

    def test_partial_data_still_scores(self, sample_data_dir):
        """Test that scorer works with only some dimensions available"""
        report = _load_sample_report(sample_data_dir, "AAPL")
        # Remove some data
        report.pop("risk_analysis", None)
        report.pop("valuation_analysis", None)
        scorer = StockScorer()
        result = scorer.score(report)
        assert 0 <= result.composite_score <= 100
        assert result.risk is None
        assert result.valuation is None
        assert result.technical is not None

    def test_score_from_analyses(self, sample_data_dir):
        """Test scoring from individual analysis files"""
        tech = _load_analysis_json(sample_data_dir, "AAPL", "technical_analysis")
        fund = _load_analysis_json(sample_data_dir, "AAPL", "fundamental_analysis")
        risk = _load_analysis_json(sample_data_dir, "AAPL", "risk_analysis")
        val = _load_analysis_json(sample_data_dir, "AAPL", "valuation_analysis")
        info = _load_sample_report(sample_data_dir, "AAPL").get("info", {})

        scorer = StockScorer()
        result = scorer.score_from_analyses(
            technical_data=tech,
            fundamental_data=fund,
            risk_data=risk,
            valuation_data=val,
            ticker_info=info,
            ticker="AAPL",
        )
        assert 0 <= result.composite_score <= 100
        assert result.ticker == "AAPL"

    def test_different_configs_produce_different_scores(self, sample_data_dir):
        report = _load_sample_report(sample_data_dir, "AAPL")

        default_scorer = StockScorer()
        value_scorer = StockScorer(ScoringConfig.value_investor())
        growth_scorer = StockScorer(ScoringConfig.growth_investor())

        default_result = default_scorer.score(report)
        value_result = value_scorer.score(report)
        growth_result = growth_scorer.score(report)

        # Different weights should produce different composite scores
        scores = {
            default_result.composite_score,
            value_result.composite_score,
            growth_result.composite_score,
        }
        # At least 2 distinct scores (could be same if dimension scores are identical)
        assert len(scores) >= 2


# ============================================================
# Test Output Formatting
# ============================================================


class TestOutputFormatting:
    """Tests for scoring result output formats"""

    def _get_result(self, sample_data_dir) -> ScoringResult:
        report = _load_sample_report(sample_data_dir, "AAPL")
        scorer = StockScorer()
        return scorer.score(report)

    def test_to_dict_structure(self, sample_data_dir):
        result = self._get_result(sample_data_dir)
        d = result.to_dict()
        assert "ticker" in d
        assert "composite_score" in d
        assert "signal" in d
        assert "confidence" in d
        assert "dimensions" in d
        assert "strengths" in d
        assert "concerns" in d
        assert "metadata" in d

    def test_to_dict_is_json_serializable(self, sample_data_dir):
        result = self._get_result(sample_data_dir)
        d = result.to_dict()
        # Should not raise
        json_str = json.dumps(d, default=str)
        assert len(json_str) > 0

    def test_format_scorecard(self, sample_data_dir):
        result = self._get_result(sample_data_dir)
        scorecard = result.format_scorecard()
        assert "STOCK SCORE: AAPL" in scorecard
        assert "Composite Score:" in scorecard
        assert "Confidence:" in scorecard
        assert "DIMENSION BREAKDOWN" in scorecard
        assert "Technical" in scorecard
        assert "Fundamental" in scorecard

    def test_format_for_toon(self, sample_data_dir):
        result = self._get_result(sample_data_dir)
        toon = result.format_for_toon()
        assert "composite_score" in toon
        assert "signal" in toon
        assert "confidence" in toon
        assert "dimension_scores" in toon

    def test_format_llm_context(self, sample_data_dir):
        result = self._get_result(sample_data_dir)
        llm = result.format_llm_context()
        assert "QUANTITATIVE ASSESSMENT:" in llm
        assert "Overall Score:" in llm
        assert "Confidence:" in llm

    def test_scorecard_includes_strengths(self, sample_data_dir):
        result = self._get_result(sample_data_dir)
        if result.strengths:
            scorecard = result.format_scorecard()
            assert "STRENGTHS" in scorecard

    def test_scorecard_includes_concerns(self, sample_data_dir):
        result = self._get_result(sample_data_dir)
        if result.concerns:
            scorecard = result.format_scorecard()
            assert "CONCERNS" in scorecard

    def test_score_bar_format(self):
        from src.scoring.scorer import ScoringResult

        bar = ScoringResult._score_bar(50.0, width=10)
        assert "#" in bar
        assert "-" in bar
        assert len(bar) == 12  # 10 chars + 2 brackets


# ============================================================
# Test Edge Cases
# ============================================================


class TestEdgeCases:
    """Tests for edge cases and error handling"""

    def test_none_values_in_technical(self):
        scorer = TechnicalScorer()
        data = {
            "latest_values": {
                "close_price": None,
                "indicators": {
                    "RSI": None,
                    "MACD_diff": None,
                    "SMA_20": None,
                    "SMA_50": None,
                    "SMA_200": None,
                    "ADX": None,
                    "MFI": None,
                    "BB_upper": None,
                    "BB_lower": None,
                    "Williams_R": None,
                },
            },
            "signals": {},
        }
        result = scorer.score(data)
        assert result.score == 50.0
        assert result.data_coverage == 0.0

    def test_nan_values_in_risk(self):
        scorer = RiskScorer()
        data = {
            "sharpe_ratio": float("nan"),
            "sortino_ratio": float("nan"),
            "drawdown": {"max_drawdown": float("nan")},
            "market_risk": {"beta": float("nan")},
            "volatility": {"annualized_volatility": float("nan")},
            "var_95": {"var_historical": float("nan")},
        }
        result = scorer.score(data)
        assert result.score == 50.0

    def test_extreme_values(self):
        """Test scorer handles extreme but valid values"""
        scorer = RiskScorer()
        data = {
            "sharpe_ratio": 10.0,
            "sortino_ratio": 15.0,
            "drawdown": {"max_drawdown": -0.90},
            "market_risk": {"beta": 5.0},
            "volatility": {"annualized_volatility": 1.5},
            "var_95": {"var_historical": -0.20},
        }
        result = scorer.score(data)
        assert 0 <= result.score <= 100

    def test_negative_pe_handled(self):
        scorer = ValuationScorer()
        data = {
            "dcf_valuation": {"discount_premium_pct": None, "error": "No data"},
            "dividend_analysis": {"pays_dividends": False},
            "earnings_analysis": {},
        }
        info = {"pe_ratio": -5.0, "peg_ratio": -1.0}
        result = scorer.score(data, info)
        pe_sub = next(s for s in result.sub_scores if s.name == "P/E Ratio")
        assert not pe_sub.available  # Negative P/E should be marked unavailable

    def test_missing_nested_keys(self):
        """Test scorer handles missing nested dictionary keys gracefully"""
        scorer = FundamentalScorer()
        data = {"analysis": {}}
        result = scorer.score(data)
        assert 0 <= result.score <= 100


def test_dimension_without_data_is_left_out_of_the_composite():
    technical = {
        "latest_values": {
            "close_price": 100.0,
            "indicators": {"RSI": 50.0, "SMA_50": 95.0, "SMA_200": 90.0},
        },
        "state": {"macd_cross": None, "ma_regime": "bullish", "ma_cross": None},
    }
    alone = StockScorer().score_from_analyses(technical_data=technical)
    with_empty = StockScorer().score_from_analyses(
        technical_data=technical, fundamental_data={"analysis": {"quality_scores": {}}}
    )

    assert with_empty.fundamental is not None and with_empty.fundamental.data_coverage == 0
    assert with_empty.composite_score == pytest.approx(alone.composite_score)
    assert with_empty.dimensions_available == 1


def test_a_thin_dimension_counts_less_in_the_composite():
    from src.scoring.scorer import coverage_weight

    def dim(name, score, coverage):
        return (name, DimensionResult(dimension=name, score=score, data_coverage=coverage))

    scorer = StockScorer()
    t, f = scorer.config.weights.technical, scorer.config.weights.fundamental
    full = scorer._calculate_composite([dim("technical", 50.0, 1.0), dim("fundamental", 90.0, 1.0)])
    thin = scorer._calculate_composite(
        [dim("technical", 50.0, 1.0), dim("fundamental", 90.0, 0.25)]
    )
    assert full == pytest.approx((50.0 * t + 90.0 * f) / (t + f))
    # 25% coverage keeps half its weight
    assert thin == pytest.approx((50.0 * t + 90.0 * f / 2) / (t + f / 2))
    assert coverage_weight(0.5) == coverage_weight(0.8) == 1.0  # a bank's partial fundamentals
    assert coverage_weight(0.0) == 0.0


# ============================================================
# Trade levels from a report
# ============================================================


def _trade_report(sector, **info):
    return {
        "info": {"sector": sector, "currency": "USD", **info},
        "technical_analysis": {"latest_values": {"close_price": 100.0}},
        "valuation_analysis": {
            "dcf_valuation": {"intrinsic_value_per_share": 150.0},
            "ddm_valuation": {"intrinsic_value_per_share": 120.0},
            "monte_carlo_valuation": {"intrinsic_value_median": 140.0},
        },
    }


def _fair_value_used(monkeypatch, report):
    from src.scoring import trade_levels

    seen = {}

    def capture(**kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(trade_levels, "calculate_trade_levels", capture)
    trade_levels.compute_trade_levels_from_report(report)
    return seen


def test_trade_levels_use_ddm_only_for_banks(monkeypatch):
    # A free-cash-flow DCF says little about a bank, and vet leaves it out
    seen = _fair_value_used(monkeypatch, _trade_report("Financial Services"))
    assert (seen["fair_value"], seen["fair_value_source"]) == (120.0, "DDM")

    report = _trade_report("Financial Services")
    del report["valuation_analysis"]["ddm_valuation"]
    seen = _fair_value_used(monkeypatch, report)
    assert seen["fair_value"] is None  # not the Monte Carlo DCF either

    seen = _fair_value_used(monkeypatch, _trade_report("Technology"))
    assert (seen["fair_value"], seen["fair_value_source"]) == (150.0, "DCF")


def test_trade_levels_read_the_normalized_price(monkeypatch):
    # data_fetcher's info has current_price, not Yahoo's currentPrice
    seen = _fair_value_used(monkeypatch, _trade_report("Technology", current_price=101.5))
    assert seen["current_price"] == 101.5
    seen = _fair_value_used(monkeypatch, _trade_report("Technology"))
    assert seen["current_price"] == 100.0  # the close as fallback


def test_a_dimension_scorer_error_is_recorded(monkeypatch):
    # It used to be logged only, silently reweighting the composite
    from src.scoring import StockScorer

    scorer = StockScorer()

    def broken(*args, **kwargs):
        raise KeyError("sharpe_ratio")

    monkeypatch.setattr(scorer.risk_scorer, "score", broken)
    report = _trade_report("Technology")
    report["risk_analysis"] = {"sharpe_ratio": 1.0}
    result = scorer.score(report)
    assert result.risk is None
    assert result.errors == {"risk": "KeyError: 'sharpe_ratio'"}
    assert result.to_dict()["errors"] == result.errors
    assert "errors" not in StockScorer().score(_trade_report("Technology")).to_dict()


# ============================================================
# Review batch C, L rows
# ============================================================


@pytest.mark.parametrize(
    ("raw", "stored", "signal"),
    [(64.96, 65.0, "Sound"), (64.5, 64.5, "Mixed"), (64.4, 64.4, "Mixed"), (34.6, 34.6, "Weak")],
)
def test_signal_comes_from_the_score_as_shown(monkeypatch, raw, stored, signal):
    # 64.96 used to read "Hold 65": the signal came from the unrounded score.
    # Both round half to even, so 64.5 shows "64" and is Hold
    scorer = StockScorer()
    monkeypatch.setattr(scorer, "_calculate_composite", lambda dimensions: raw)
    result = scorer.score(_trade_report("Technology"))
    assert result.composite_score == stored
    assert result.signal == signal
    assert f"{result.composite_score:.0f}" == f"{round(result.composite_score)}"


def _sub(scorer_method, value, *extra):
    return scorer_method(value, *extra, [], []).score


@pytest.mark.parametrize(
    ("name", "score_at", "thresholds"),
    [
        ("ADX", lambda x: _sub(TechnicalScorer()._score_adx, x), (25.0, 40.0)),
        (
            "VaR",
            lambda x: _sub(RiskScorer()._score_var, -x),
            (0.02, 0.03, 0.05),
        ),
        ("FCF yield", lambda x: _sub(ValuationScorer()._score_fcf_yield, x), (0.0, 3.0, 5.0)),
        (
            "Beneish",
            lambda x: _sub(
                FundamentalScorer()._score_beneish, {"m_score": x, "components_available": 8}
            ),
            (-2.22, -1.78),
        ),
        (
            "gross margin",
            lambda x: _sub(FundamentalScorer()._score_profitability, x, None),
            (0.0, 25.0, 40.0),
        ),
        (
            "operating margin",
            lambda x: _sub(FundamentalScorer()._score_profitability, None, x),
            (0.0, 10.0, 20.0),
        ),
    ],
)
def test_former_step_scores_have_no_jumps(name, score_at, thresholds):
    # These were step functions: crossing a threshold moved the sub-score by
    # 10-35 points (ADX 60 -> 70 at 25, VaR 85 -> 65 past 2%, FCF yield 25 -> 10 below 0)
    for t in thresholds:
        assert abs(score_at(t + 1e-6) - score_at(t - 1e-6)) < 0.01, (name, t)


def test_former_step_scores_keep_their_order():
    adx = TechnicalScorer()._score_adx
    assert _sub(adx, 10.0) < _sub(adx, 25.0) == 60.0 < _sub(adx, 32.5) < _sub(adx, 40.0) == 85.0
    var = RiskScorer()._score_var
    assert _sub(var, -0.01) == 85.0 > _sub(var, -0.025) > _sub(var, -0.04) > _sub(var, -0.2) == 20.0
    fcf = ValuationScorer()._score_fcf_yield
    assert (_sub(fcf, -20.0), _sub(fcf, -2.5), _sub(fcf, 0.0)) == pytest.approx((10.0, 17.5, 25.0))
    beneish = FundamentalScorer()._score_beneish
    m = lambda x: _sub(beneish, {"m_score": x, "components_available": 8})  # noqa: E731
    assert (m(-3.0), m(-2.0), m(-1.0)) == pytest.approx((80.0, 47.5, 15.0))
    margins = FundamentalScorer()._score_profitability
    assert _sub(margins, 39.0, None) == pytest.approx(83.33, abs=0.01)  # was 60 below 40%
    assert _sub(margins, -30.0, None) == 10.0


# ============================================================
# Support and resistance
# ============================================================


def test_support_resistance_keeps_the_strongest_levels():
    # Three touches near 110 and one at 105: with room for one level, the
    # strongest is kept (it used to be the nearest, whatever its strength)
    import pandas as pd

    from src.scoring.trade_levels import calculate_support_resistance

    highs = [100, 100, 110, 100, 100, 105, 100, 100, 110, 100, 100, 110.5, 100, 100, 100]
    closes = [h - 1 for h in highs[:-1]] + [100.0]
    data = pd.DataFrame({"High": highs, "Low": [h - 2 for h in highs], "Close": closes})
    _, resistance = calculate_support_resistance(data, window=2, num_levels=1)
    assert resistance == [pytest.approx((110 + 110 + 110.5) / 3)]
    _, both = calculate_support_resistance(data, window=2, num_levels=2)
    assert both == [105.0, pytest.approx(110.1667, abs=1e-3)]  # closest first


def test_bear_target_fallback_takes_the_furthest_level():
    # Nothing 2% below the price: like the bullish side (the highest), the
    # furthest candidate, not whichever was listed last
    from src.scoring.trade_levels import calculate_trade_levels

    result = calculate_trade_levels(
        current_price=100.0, atr=2.0, support_levels=[98.5], fair_value=99.0, bb_lower=99.5
    )
    assert result is not None and result.bearish is not None
    assert (result.bearish.target, result.bearish.target_basis) == (98.5, "support")


def test_trade_levels_survive_failed_sections():
    """The pipeline stores a failed step as None (an unknown symbol fails them all)."""
    from src.scoring.trade_levels import compute_trade_levels_from_report

    report = {
        "info": {"current_price": 100.0},
        "technical_analysis": None,
        "valuation_analysis": None,
    }
    result = compute_trade_levels_from_report(report)
    assert result is None or result.current_price == 100.0
