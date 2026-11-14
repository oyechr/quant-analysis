"""The snapshot archive: exchange-wide universes, monthly captures, resumable runs."""

import json
import os
import time
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from click.testing import CliRunner

from src.cli import cli
from src.config import AnalysisConfig, set_config
from src.data_fetcher import DataFetcher
from src.screening import resolve_universe
from src.screening.universe import EXCHANGE_LISTS, load_exchange
from src.snapshots import (
    COMPLETE,
    FAILED,
    MAX_ATTEMPTS,
    OTHER,
    PARTIAL,
    PENDING,
    Capture,
    archive_status,
    capture_ticker,
    load_manifest,
    read_snapshot,
    snapshot_months,
    take_snapshot,
)
from src.snapshots.archive import THROTTLE_STREAK
from tests.helpers import make_context, make_statements

NOVEMBER = date(2026, 11, 2)
DECEMBER = date(2026, 12, 1)


def _keep_order(tickers: list[str]) -> None:
    """No shuffle, so a test decides the order."""


def _with_statements(market, *symbols: str) -> None:
    for symbol in symbols:
        market.attribute_overrides[symbol] = {**make_statements(), **make_context(symbol)}


def _snap(tickers, tmp_path: Path, today: date = NOVEMBER, **kwargs):
    kwargs.setdefault("workers", 1)
    kwargs.setdefault("shuffle", _keep_order)
    return take_snapshot(
        tickers,
        fetcher=DataFetcher(cache_dir=str(tmp_path / "data")),
        root=tmp_path / "archive",
        today=today,
        **kwargs,
    )


def _entry(tmp_path: Path, ticker: str, month: str = "2026-11") -> dict:
    return load_manifest(tmp_path / "archive", month)["tickers"][ticker]


def _listing(count: int, suffix: str = ".OL") -> list[dict]:
    return [{"symbol": f"T{i:03d}{suffix}", "quoteType": "EQUITY"} for i in range(count)]


# ==================== Exchange-wide universes ====================


class TestExchangeUniverse:
    def test_reads_every_page_of_the_listing(self, fake_market, tmp_path):
        fake_market.listings["OSL"] = _listing(320)

        tickers = load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))

        assert len(tickers) == 320
        assert tickers[0] == "T000.OL" and tickers[-1] == "T319.OL"
        assert fake_market.calls[("screen", "OSL")] == 2  # 250 + 70

    def test_leaves_out_funds_and_other_exchanges(self, fake_market, tmp_path):
        fake_market.listings["OSL"] = [
            *_listing(120),
            {"symbol": "FUND.OL", "quoteType": "ETF"},
            {"symbol": "ELSEWHERE.ST", "quoteType": "EQUITY"},
        ]

        tickers = load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))

        assert len(tickers) == 120
        assert "FUND.OL" not in tickers and "ELSEWHERE.ST" not in tickers

    def test_leaves_out_lines_without_a_market_cap(self, fake_market, tmp_path):
        """Yahoo lists bonds and second order-book lines as equities; a company has a cap."""
        companies = [{**row, "marketCap": 1e9} for row in _listing(110)]
        bonds = [{"symbol": f"BOND{i:02d}-PRO.OL", "quoteType": "EQUITY"} for i in range(200)]
        fake_market.listings["OSL"] = [*companies, *bonds]

        tickers = load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))

        assert len(tickers) == 110
        assert not any("PRO" in ticker for ticker in tickers)

    def test_keeps_every_row_when_too_few_have_a_market_cap(self, fake_market, tmp_path):
        """If the screener stops sending the field, the listing isn't emptied."""
        rows = _listing(120)
        rows[0]["marketCap"] = 1e9
        fake_market.listings["OSL"] = rows

        assert len(load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))) == 120

    def test_second_load_uses_the_cache(self, fake_market, tmp_path):
        fake_market.listings["OSL"] = _listing(120)
        load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))
        load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))

        assert fake_market.calls[("screen", "OSL")] == 1

    def test_max_age_refetches_a_listing_within_its_ttl(self, fake_market, tmp_path):
        fake_market.listings["OSL"] = _listing(120)
        load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))
        fake_market.listings["OSL"] = _listing(121)

        tickers = load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path), max_age_hours=0)

        assert len(tickers) == 121

    def test_truncated_listing_keeps_the_cached_one(self, fake_market, tmp_path):
        fake_market.listings["OSL"] = _listing(120)
        load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))
        fake_market.listings["OSL"] = _listing(5)

        tickers = load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path), use_cache=False)

        assert len(tickers) == 120

    def test_failure_without_a_cache_is_a_clear_error(self, fake_market, tmp_path):
        fake_market.failing.add("OSL")

        with pytest.raises(ValueError, match="Could not load the oslo universe"):
            load_exchange(EXCHANGE_LISTS["oslo"], str(tmp_path))

    def test_resolve_universe_knows_exchanges_and_the_nordic_group(self, fake_market, tmp_path):
        fake_market.listings["OSL"] = _listing(120)
        fake_market.listings["STO"] = _listing(220, ".ST")
        fake_market.listings["CPH"] = _listing(90, ".CO")
        fake_market.listings["HEL"] = _listing(90, ".HE")

        oslo = resolve_universe(["oslo"], data_dir=str(tmp_path))
        nordic = resolve_universe(["nordic"], data_dir=str(tmp_path))

        assert oslo.label == "oslo" and len(oslo.tickers) == 120
        assert nordic.label == "nordic" and len(nordic.tickers) == 520


# ==================== One capture ====================


class TestCapture:
    def test_keeps_all_of_yahoos_info_except_the_officers(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL")
        fake_market.info_overrides["AAA.OL"] = {
            "floatShares": 123_456,  # not a field get_ticker_info extracts
            "companyOfficers": [{"name": "A. Person", "totalPay": 1}],
        }

        capture = capture_ticker("aaa.ol", DataFetcher(cache_dir=str(tmp_path)))

        assert capture is not None
        assert capture.ticker == "AAA.OL"
        assert capture.info["floatShares"] == 123_456
        assert "companyOfficers" not in capture.info
        assert capture.status == COMPLETE
        assert set(capture.fetched_at) == {"info", "fundamentals", "earnings"}
        assert capture.missing == ["estimates"]

    def test_near_empty_info_is_no_capture(self, fake_market, tmp_path, monkeypatch):
        """Yahoo answers an unknown or delisted symbol with a few fields, not an error."""
        monkeypatch.setattr(
            "src.data_fetcher.yf.Ticker",
            lambda symbol: type("Delisted", (), {"info": {"trailingPegRatio": None}})(),
        )

        assert capture_ticker("GONE.OL", DataFetcher(cache_dir=str(tmp_path))) is None
        run = _snap(["GONE.OL"], tmp_path)
        assert run.counts == {FAILED: 1} and run.left == 1
        assert _entry(tmp_path, "GONE.OL")["error"] == "no info from Yahoo"

    def test_estimates_are_captured(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL")
        fake_market.attribute_overrides["AAA.OL"]["eps_trend"] = pd.DataFrame(
            {"current": [1.5, 6.2], "30daysAgo": [1.4, 6.0]},
            index=pd.Index(["0q", "0y"], name="period"),
        )

        capture = capture_ticker("AAA.OL", DataFetcher(cache_dir=str(tmp_path)))

        assert capture is not None and "estimates" not in capture.missing
        # As stored: the period index becomes a column
        trend = Capture.from_json(capture.to_json()).estimates["eps_trend"]
        assert list(trend["period"]) == ["0q", "0y"]
        assert list(trend["30daysAgo"]) == [1.4, 6.0]

    def test_expired_cache_statements_are_not_this_months(self, fake_market, tmp_path):
        """A failed refresh makes the fetcher return its old cache; that isn't a new capture."""
        _with_statements(fake_market, "AAA.OL")
        fetcher = DataFetcher(cache_dir=str(tmp_path))
        fetcher.fetch_fundamentals("AAA.OL")
        cache_file = tmp_path / "AAA.OL" / "cache" / "fundamentals.json"
        long_ago = time.time() - 40 * 86400
        os.utime(cache_file, (long_ago, long_ago))
        fake_market.attribute_overrides["AAA.OL"] = {}  # Yahoo now answers with empty frames

        capture = capture_ticker("AAA.OL", DataFetcher(cache_dir=str(tmp_path)))

        assert capture is not None
        assert "fundamentals" in capture.missing
        assert not capture.has_statements and capture.status == PARTIAL

    def test_a_line_without_a_market_cap_is_not_a_company(self, fake_market, tmp_path):
        """A bond or a second order-book line: one info request tells, nothing more is asked."""
        fake_market.info_overrides["TINE33-PRO.OL"] = {"marketCap": None}

        capture = capture_ticker("TINE33-PRO.OL", DataFetcher(cache_dir=str(tmp_path)))

        assert capture is not None and not capture.is_company
        assert [attr for attr, _ in fake_market.calls] == ["info"]

    def test_a_fund_is_not_a_company(self, fake_market, tmp_path):
        fake_market.info_overrides["FUND.OL"] = {"quoteType": "ETF"}

        capture = capture_ticker("FUND.OL", DataFetcher(cache_dir=str(tmp_path)))

        assert capture is not None and not capture.is_company
        assert [attr for attr, _ in fake_market.calls] == ["info"]


# ==================== The monthly run ====================


class TestTakeSnapshot:
    def test_capture_round_trips_through_the_archive(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL")

        run = _snap(["AAA.OL"], tmp_path, universe="oslo")
        stored = read_snapshot(tmp_path / "archive", "2026-11", "AAA.OL")
        cached = DataFetcher(cache_dir=str(tmp_path / "data")).fetch_fundamentals("AAA.OL")

        assert run.month == "2026-11" and run.captured == 1 and run.left == 0
        assert run.counts == {COMPLETE: 1}
        assert stored is not None
        assert stored.info["longName"] == "AAA.OL Corp"
        # The same frames the analyzers get from the fetcher's cache
        for key, frame in cached.items():
            pd.testing.assert_frame_equal(stored.fundamentals[key], frame)
        assert len(stored.earnings["earnings_history"]) == 8
        assert _entry(tmp_path, "AAA.OL")["status"] == COMPLETE
        assert load_manifest(tmp_path / "archive", "2026-11")["universes"] == ["oslo"]

    def test_complete_tickers_are_skipped_for_the_rest_of_the_month(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL")
        _snap(["AAA.OL"], tmp_path)
        calls = sum(fake_market.calls.values())

        again = _snap(["AAA.OL"], tmp_path, today=date(2026, 11, 20))

        assert again.captured == 0 and again.left == 0
        assert sum(fake_market.calls.values()) == calls

    def test_a_new_month_is_a_new_capture(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL")
        _snap(["AAA.OL"], tmp_path)

        december = _snap(["AAA.OL"], tmp_path, today=DECEMBER)

        assert december.captured == 1
        assert snapshot_months(tmp_path / "archive") == ["2026-11", "2026-12"]

    def test_no_statements_is_partial_and_retried_up_to_the_limit(self, fake_market, tmp_path):
        first = _snap(["BBB.OL"], tmp_path)
        assert first.counts == {PARTIAL: 1} and first.left == 1
        assert read_snapshot(tmp_path / "archive", "2026-11", "BBB.OL") is not None  # info kept

        for _ in range(MAX_ATTEMPTS - 1):
            last = _snap(["BBB.OL"], tmp_path)

        assert _entry(tmp_path, "BBB.OL")["attempts"] == MAX_ATTEMPTS
        assert last.left == 0
        calls = sum(fake_market.calls.values())
        _snap(["BBB.OL"], tmp_path)
        assert sum(fake_market.calls.values()) == calls  # given up for this month

    def test_a_retry_that_finds_statements_replaces_the_partial(self, fake_market, tmp_path):
        _snap(["BBB.OL"], tmp_path)
        _with_statements(fake_market, "BBB.OL")

        retry = _snap(["BBB.OL"], tmp_path, use_cache=False)

        stored = read_snapshot(tmp_path / "archive", "2026-11", "BBB.OL")
        assert retry.counts == {COMPLETE: 1} and retry.captured == 1
        assert stored is not None and stored.has_statements

    def test_a_retry_without_statements_keeps_the_first_capture(self, fake_market, tmp_path):
        _snap(["BBB.OL"], tmp_path)
        first = read_snapshot(tmp_path / "archive", "2026-11", "BBB.OL")

        retry = _snap(["BBB.OL"], tmp_path)

        again = read_snapshot(tmp_path / "archive", "2026-11", "BBB.OL")
        assert retry.captured == 0
        assert first is not None and again is not None
        assert again.captured_at == first.captured_at

    def test_one_failing_ticker_does_not_stop_the_others(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL", "CCC.OL")
        fake_market.failing.add("BAD.OL")
        seen: list[tuple[str, str, str | None]] = []

        run = _snap(
            ["AAA.OL", "BAD.OL", "CCC.OL"],
            tmp_path,
            progress=lambda ticker, status, detail: seen.append((ticker, status, detail)),
        )

        assert run.counts == {COMPLETE: 2, FAILED: 1}
        assert run.left == 1 and not run.throttled
        assert "simulated outage" in _entry(tmp_path, "BAD.OL")["error"]
        assert [(t, s) for t, s, _ in seen] == [
            ("AAA.OL", COMPLETE),
            ("BAD.OL", FAILED),
            ("CCC.OL", COMPLETE),
        ]

    def test_a_bad_symbol_is_failed_and_never_fetched(self, fake_market, tmp_path):
        run = _snap(["../EVIL"], tmp_path)

        assert run.counts == {FAILED: 1} and run.left == 0
        assert not fake_market.calls

    def test_rate_limit_stops_the_run_without_using_up_tries(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL", "CCC.OL")
        fake_market.rate_limited.add("BBB.OL")

        run = _snap(["AAA.OL", "BBB.OL", "CCC.OL"], tmp_path)

        assert run.throttled
        assert run.counts == {COMPLETE: 1, PENDING: 2}
        assert run.left == 2
        assert _entry(tmp_path, "BBB.OL") == {"status": PENDING, "attempts": 0}
        assert ("info", "CCC.OL") not in fake_market.calls  # the queue was dropped

    def test_a_streak_of_empty_statements_is_throttling(self, fake_market, tmp_path):
        """Throttled, Yahoo answers with empty statements instead of an error."""
        tickers = [f"E{i:02d}.OL" for i in range(THROTTLE_STREAK + 5)]

        run = _snap(tickers, tmp_path)

        assert run.throttled
        assert run.left == len(tickers)
        for ticker in tickers[:THROTTLE_STREAK]:
            assert _entry(tmp_path, ticker)["attempts"] == 0  # the tries don't count
        assert _entry(tmp_path, tickers[-1]) == {"status": PENDING, "attempts": 0}

    def test_a_complete_capture_breaks_the_streak(self, fake_market, tmp_path):
        tickers = [f"E{i:02d}.OL" for i in range(THROTTLE_STREAK + 5)]
        _with_statements(fake_market, tickers[5])

        run = _snap(tickers, tmp_path)

        assert not run.throttled
        assert run.counts == {COMPLETE: 1, PARTIAL: len(tickers) - 1}

    def test_retries_of_known_partials_are_not_a_streak(self, fake_market, tmp_path):
        """Shares that had no statements yesterday are expected to have none today."""
        tickers = [f"E{i:02d}.OL" for i in range(THROTTLE_STREAK + 5)]
        _with_statements(fake_market, tickers[5])
        _snap(tickers, tmp_path)

        second = _snap(tickers, tmp_path)

        assert not second.throttled
        assert _entry(tmp_path, tickers[0])["attempts"] == 2

    def test_lines_that_are_not_companies_are_noted_and_not_stored(self, fake_market, tmp_path):
        bonds = [f"B{i:02d}-PRO.OL" for i in range(THROTTLE_STREAK + 2)]
        for bond in bonds:
            fake_market.info_overrides[bond] = {"marketCap": None}
        _with_statements(fake_market, "AAA.OL")
        seen: list[tuple[str, str]] = []

        run = _snap(
            [*bonds, "AAA.OL"],
            tmp_path,
            progress=lambda ticker, status, detail: seen.append((ticker, status)),
        )

        assert not run.throttled  # no statements, but none were expected
        assert run.counts == {COMPLETE: 1} and run.total == 1
        assert run.other_lines == len(bonds) and run.left == 0 and run.captured == 1
        manifest = load_manifest(tmp_path / "archive", "2026-11")
        assert set(manifest["tickers"]) == {"AAA.OL"}
        assert manifest["other_lines"] == sorted(bonds)
        assert read_snapshot(tmp_path / "archive", "2026-11", bonds[0]) is None
        assert (bonds[0], OTHER) in seen
        (row,) = archive_status(tmp_path / "archive")
        assert row["tickers"] == 1 and row["other_lines"] == len(bonds)

    def test_other_lines_are_not_asked_for_again_this_month(self, fake_market, tmp_path):
        fake_market.info_overrides["TINE33-PRO.OL"] = {"marketCap": None}
        _snap(["TINE33-PRO.OL"], tmp_path)
        calls = sum(fake_market.calls.values())

        again = _snap(["TINE33-PRO.OL"], tmp_path)
        december = _snap(["TINE33-PRO.OL"], tmp_path, today=DECEMBER)

        assert again.other_lines == 1 and again.total == 0
        assert december.other_lines == 1
        assert sum(fake_market.calls.values()) == calls + 1  # asked once more, in December

    def test_manifest_lists_the_whole_universe_before_any_fetch(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL")
        fake_market.rate_limited.add("AAA.OL")

        _snap(["AAA.OL", "BBB.OL"], tmp_path)

        manifest = load_manifest(tmp_path / "archive", "2026-11")
        assert set(manifest["tickers"]) == {"AAA.OL", "BBB.OL"}

    def test_status_counts_each_month(self, fake_market, tmp_path):
        _with_statements(fake_market, "AAA.OL")
        _snap(["AAA.OL", "BBB.OL"], tmp_path, universe="oslo")

        (row,) = archive_status(tmp_path / "archive")

        assert row["month"] == "2026-11" and row["universes"] == ["oslo"]
        assert (row["tickers"], row["complete"], row["partial"], row["left"]) == (2, 1, 1, 1)

    def test_runs_on_a_thread_pool_in_any_order(self, fake_market, tmp_path):
        tickers = [f"A{i}.OL" for i in range(8)]
        _with_statements(fake_market, *tickers)

        run = take_snapshot(
            tickers,
            fetcher=DataFetcher(cache_dir=str(tmp_path / "data")),
            root=tmp_path / "archive",
            today=NOVEMBER,
            workers=4,
        )

        assert run.counts == {COMPLETE: 8} and run.captured == 8


# ==================== CLI ====================


def _run(*args: str):
    return CliRunner().invoke(cli, list(args))


class TestSnapshotCommand:
    def test_snapshots_the_given_tickers(self, fake_market):
        _with_statements(fake_market, "AAA.OL", "BBB.OL")

        result = _run("snapshot", "AAA.OL", "BBB.OL")

        assert result.exit_code == 0, result.output
        assert "2 complete" in result.output
        (month,) = snapshot_months(Path("data/_snapshots"))
        assert read_snapshot(Path("data/_snapshots"), month, "AAA.OL") is not None

    def test_default_universe_and_folder_come_from_the_config(self, fake_market, tmp_path):
        fake_market.listings["OSL"] = _listing(120)
        _with_statements(fake_market, *(row["symbol"] for row in fake_market.listings["OSL"]))
        archive = tmp_path / "backed-up"
        set_config(AnalysisConfig(snapshot_dir=str(archive)))

        result = _run("snapshot")

        assert result.exit_code == 0, result.output
        assert "(oslo): 120 complete" in result.output
        (row,) = archive_status(archive)
        assert row["complete"] == 120 and row["universes"] == ["oslo"]

    def test_other_lines_are_counted_apart(self, fake_market):
        _with_statements(fake_market, "AAA.OL")
        fake_market.info_overrides["TINE33-PRO.OL"] = {"marketCap": None}

        result = _run("snapshot", "AAA.OL", "TINE33-PRO.OL")

        assert result.exit_code == 0, result.output
        assert "1 complete" in result.output and "of 1 companies" in result.output
        assert "1 other lines left out" in result.output

    def test_second_run_fetches_nothing(self, fake_market):
        _with_statements(fake_market, "AAA.OL")
        _run("snapshot", "AAA.OL")
        calls = sum(fake_market.calls.values())

        result = _run("snapshot", "AAA.OL")

        assert result.exit_code == 0
        assert "Saved 0 this run; 0 left" in result.output
        assert sum(fake_market.calls.values()) == calls

    def test_throttled_run_exits_1_and_says_to_rerun(self, fake_market):
        fake_market.rate_limited.add("AAA.OL")

        result = _run("snapshot", "AAA.OL")

        assert result.exit_code == 1
        assert "Yahoo is throttling" in result.output

    def test_status_lists_the_months(self, fake_market):
        _with_statements(fake_market, "AAA.OL")
        _run("snapshot", "AAA.OL")

        text = _run("snapshot", "--status")
        as_json = _run("snapshot", "--status", "--json")

        assert text.exit_code == 0 and "Companies" in text.output
        (row,) = json.loads(as_json.output)
        assert row["complete"] == 1

    def test_status_of_an_empty_archive(self):
        result = _run("snapshot", "--status")

        assert result.exit_code == 0
        assert "No snapshots" in result.output

    def test_json_output_is_only_json(self, fake_market):
        _with_statements(fake_market, "AAA.OL")

        result = CliRunner().invoke(cli, ["snapshot", "AAA.OL", "--json"])

        assert json.loads(result.stdout)["complete"] == 1
