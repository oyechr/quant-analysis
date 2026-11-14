"""Backoff on Yahoo's rate limit (HTTP 429, `YFRateLimitError`) in the data fetcher."""

import os
import time
from pathlib import Path
from typing import Any

import pytest
from yfinance.exceptions import YFRateLimitError

from src import data_fetcher
from src.data_fetcher import DataFetcher, RateLimitBackoff


class FakeClock:
    """A clock that only moves when something sleeps on it."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


def _backoff(clock: FakeClock, rng: float = 0.5, retries: int = 3) -> RateLimitBackoff:
    return RateLimitBackoff(retries=retries, sleep=clock.sleep, clock=clock.clock, rng=lambda: rng)


class Flaky:
    """Raises YFRateLimitError the first `failures` times, then returns `value`."""

    def __init__(self, failures: int, value: Any = "ok") -> None:
        self.failures = failures
        self.value = value
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        if self.calls <= self.failures:
            raise YFRateLimitError()
        return self.value


class TestRateLimitBackoff:
    @pytest.mark.parametrize(
        ("attempt", "rng", "expected"),
        [(0, 0.0, 2.5), (0, 1.0, 5.0), (1, 0.0, 5.0), (2, 1.0, 20.0), (10, 1.0, 60.0)],
    )
    def test_delay_doubles_with_equal_jitter_and_a_cap(self, attempt, rng, expected):
        backoff = RateLimitBackoff(rng=lambda: rng)

        assert backoff.delay(attempt) == pytest.approx(expected)

    def test_retries_until_the_call_succeeds(self):
        clock = FakeClock()
        flaky = Flaky(failures=2)

        assert _backoff(clock).call(flaky, "AAPL prices") == "ok"
        assert flaky.calls == 3
        # rng 0.5: 3.75s, then 7.5s
        assert clock.sleeps == pytest.approx([3.75, 7.5])

    def test_gives_up_after_the_last_retry(self):
        clock = FakeClock()
        flaky = Flaky(failures=10)

        with pytest.raises(YFRateLimitError):
            _backoff(clock, retries=3).call(flaky, "AAPL prices")
        assert flaky.calls == 4
        assert len(clock.sleeps) == 3

    def test_other_errors_are_not_retried(self):
        clock = FakeClock()
        calls = []

        def broken() -> None:
            calls.append(1)
            raise ConnectionError("down")

        with pytest.raises(ConnectionError):
            _backoff(clock).call(broken, "AAPL prices")
        assert len(calls) == 1
        assert clock.sleeps == []

    def test_a_rate_limit_pauses_the_next_call_too(self):
        # Another thread's next request waits out the same pause
        clock = FakeClock()
        backoff = _backoff(clock, rng=1.0, retries=0)
        with pytest.raises(YFRateLimitError):
            backoff.call(Flaky(failures=1), "AAPL prices")

        assert backoff.call(lambda: "ok", "MSFT prices") == "ok"
        assert clock.sleeps == pytest.approx([5.0])

    def test_no_pause_once_it_has_passed(self):
        clock = FakeClock()
        backoff = _backoff(clock, rng=1.0, retries=0)
        with pytest.raises(YFRateLimitError):
            backoff.call(Flaky(failures=1), "AAPL prices")
        clock.now += 6.0

        backoff.call(lambda: "ok", "MSFT prices")

        assert clock.sleeps == []

    def test_retry_is_logged_as_warning(self, caplog):
        with caplog.at_level("WARNING", logger="src.data_fetcher"):
            _backoff(FakeClock()).call(Flaky(failures=1), "AAPL prices")

        assert "rate limit on AAPL prices" in caplog.text
        assert "(1/3)" in caplog.text


# ============================================================
# DataFetcher
# ============================================================


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    """The fetcher's shared backoff, on a fake clock."""
    fake = FakeClock()
    monkeypatch.setattr(data_fetcher, "_yahoo", _backoff(fake))
    return fake


@pytest.fixture
def throttle(fake_market, monkeypatch):
    """
    Make the next `n` reads of a Ticker attribute raise YFRateLimitError:
    throttle("history", 2). Counts every yf.Ticker built.
    """
    remaining: dict[str, int] = {}
    built: list[str] = []

    class ThrottledTicker:
        def __init__(self, symbol: str) -> None:
            built.append(symbol)
            self._ticker = fake_market.ticker(symbol)

        def __getattr__(self, name: str) -> Any:
            if remaining.get(name, 0) > 0:
                remaining[name] -= 1
                fake_market.calls[(name, self._ticker.symbol)] += 1
                raise YFRateLimitError()
            return getattr(self._ticker, name)

    monkeypatch.setattr("src.data_fetcher.yf.Ticker", ThrottledTicker)

    def set_throttle(attr: str, n: int) -> list[str]:
        remaining[attr] = n
        return built

    return set_throttle


def _age_file(path: Path, hours: float) -> None:
    old = time.time() - hours * 3600
    os.utime(path, (old, old))


class TestFetcherBackoff:
    def test_prices_are_refetched_after_a_rate_limit(self, fake_market, throttle, clock, tmp_path):
        throttle("history", 2)

        prices = DataFetcher(cache_dir=str(tmp_path)).fetch_ticker("AAPL", period="1y")

        assert not prices.empty
        assert fake_market.calls[("history", "AAPL")] == 3
        assert len(clock.sleeps) == 2

    def test_persistent_rate_limit_without_cache_is_a_clear_error(
        self, fake_market, throttle, clock, tmp_path
    ):
        throttle("history", 10)

        with pytest.raises(RuntimeError, match="rate limit exceeded"):
            DataFetcher(cache_dir=str(tmp_path)).fetch_ticker("AAPL", period="1y")
        assert fake_market.calls[("history", "AAPL")] == 4

    def test_persistent_rate_limit_falls_back_to_expired_cache(
        self, fake_market, throttle, clock, tmp_path
    ):
        fetcher = DataFetcher(cache_dir=str(tmp_path))
        original = fetcher.fetch_ticker("AAPL", period="1y")
        _age_file(tmp_path / "AAPL" / "cache" / "prices_1y_1d.csv", hours=48)
        throttle("history", 10)

        fallback = fetcher.fetch_ticker("AAPL", period="1y")

        assert len(fallback) == len(original)

    def test_info_retry_uses_a_new_ticker(self, fake_market, throttle, clock, tmp_path):
        # yfinance marks a Ticker's info as fetched even when the fetch failed
        built = throttle("info", 1)

        info = DataFetcher(cache_dir=str(tmp_path)).get_ticker_info("AAPL")

        assert info["symbol"] == "AAPL"
        assert built == ["AAPL", "AAPL"]

    def test_statements_are_refetched_after_a_rate_limit(
        self, fake_market, throttle, clock, tmp_path
    ):
        throttle("income_stmt", 1)

        DataFetcher(cache_dir=str(tmp_path)).fetch_fundamentals("AAPL")

        assert fake_market.calls[("income_stmt", "AAPL")] == 2
        assert len(clock.sleeps) == 1

    def test_peer_lookup_is_refetched_after_a_rate_limit(
        self, fake_market, clock, tmp_path, monkeypatch
    ):
        fake_market.industries["software"] = ["MSFT", "ORCL"]
        flaky = Flaky(failures=1)

        def industry(key: str) -> Any:
            flaky()
            return fake_market.industry(key)

        monkeypatch.setattr("src.data_fetcher.yf.Industry", industry)

        peers = DataFetcher(cache_dir=str(tmp_path)).get_industry_peers("software")

        assert peers == ["MSFT", "ORCL"]
        assert flaky.calls == 2

    def test_rate_limit_error_is_recognised_by_type(self):
        error = DataFetcher._fetch_error("AAPL", YFRateLimitError())

        assert isinstance(error, RuntimeError)
        assert "rate limit" in str(error)
