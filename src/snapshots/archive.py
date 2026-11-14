"""
Snapshot Archive

Yahoo serves only the latest restated statements, with no publication dates,
and only today's ratios and analyst consensus. So a score can't be recomputed
for a past date, and no free source has point-in-time fundamentals for Oslo
or the other Nordic exchanges. This archive builds that record from now on:
once a month it saves, per ticker, what Yahoo showed that day. A later
backtest that reads month M's captures uses nothing published after M.

Per ticker: Yahoo's whole `info` dict (price, market cap, shares, ratios,
analyst targets), the annual and quarterly statements in their reporting
currency, the earnings history and dates, and the analyst estimates. Prices
and dividends are left out: Yahoo keeps their history.

Layout under the archive folder:

    2026-11/_manifest.json     the month's companies and each one's status
    2026-11/EQNR.OL.json.gz    one capture

The manifest lists every company of the universe that month, captured or not,
so the archive also records which companies were listed then (today's index
lists only have the survivors). Only companies are captured: a line that
turns out to be a bond, a fund or a second order-book line is noted in the
manifest's `other_lines`, so it isn't asked for again that month, and nothing
is stored for it.

A run is resumable: a ticker that is complete for the month is skipped, so
the daily task can call it every day and only the first run of a month (or
what an interrupted or throttled run left) does any fetching. The archive
can't be fetched again later: keep it somewhere that is backed up.
"""

import gzip
import json
import logging
import random
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from ..data_fetcher import (
    EARNINGS_KEYS,
    ESTIMATE_KEYS,
    STATEMENT_KEYS,
    DataFetcher,
    deserialize_frames,
    is_rate_limit,
    serialize_records,
    serialize_statements,
)
from ..utils.concurrency import run_concurrently
from ..utils.files import atomic_write, atomic_write_text, ticker_dir

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
MANIFEST = "_manifest.json"

# Yahoo throttles long runs; two threads keep a whole exchange under its limit
DEFAULT_WORKERS = 2
# Tries per month for a ticker with no info or no statements, a day apart with
# the daily task. Some listings never have statements; they stay partial
MAX_ATTEMPTS = 3
# A cached resource counts as this month's when it was fetched within this many
# days (the statements' cache lifetime). Anything older is the expired cache
# the fetcher falls back to when a refresh fails, and is left out
MAX_AGE_DAYS = 7
# This many companies in a row without statements, each on its first try, means
# Yahoo is throttling (it answers with empty statements, not an error). The
# run stops and those tries don't count. Tickers are shuffled, so the listings
# that really have no statements don't line up
THROTTLE_STREAK = 10
# Left out of the stored info: officers' names and pay, of no use here
DROPPED_INFO_KEYS = ("companyOfficers",)

PENDING, COMPLETE, PARTIAL, FAILED = "pending", "complete", "partial", "failed"
OTHER = "other"  # not a company: reported to `progress`, never a manifest status
_ANNUAL_STATEMENTS = tuple(k for k in STATEMENT_KEYS if k.endswith("_annual"))
_MONTH_DIR = re.compile(r"^\d{4}-\d{2}$")


@dataclass
class Capture:
    """What Yahoo showed for one ticker at `captured_at`."""

    ticker: str
    captured_at: str
    info: dict[str, Any]
    # resource -> when it was fetched from Yahoo (a cached copy can be days older
    # than the capture; that time is the point-in-time date for the resource)
    fetched_at: dict[str, str] = field(default_factory=dict)
    fundamentals: dict[str, pd.DataFrame] = field(default_factory=dict)
    earnings: dict[str, pd.DataFrame] = field(default_factory=dict)
    estimates: dict[str, pd.DataFrame] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)

    @property
    def is_company(self) -> bool:
        return is_company(self.info)

    @property
    def has_statements(self) -> bool:
        return any(not _empty(self.fundamentals.get(key)) for key in _ANNUAL_STATEMENTS)

    @property
    def status(self) -> str:
        """A company's status: complete with statements, partial without."""
        return COMPLETE if self.has_statements else PARTIAL

    def to_json(self) -> dict[str, Any]:
        return {
            "format": FORMAT_VERSION,
            "ticker": self.ticker,
            "captured_at": self.captured_at,
            "fetched_at": self.fetched_at,
            "missing": self.missing,
            "info": self.info,
            "fundamentals": serialize_statements(_frames(self.fundamentals, STATEMENT_KEYS)),
            "earnings": serialize_records(_frames(self.earnings, EARNINGS_KEYS)),
            "estimates": serialize_records(_frames(self.estimates, ESTIMATE_KEYS)),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Capture:
        return cls(
            ticker=str(data["ticker"]),
            captured_at=str(data["captured_at"]),
            info=dict(data.get("info") or {}),
            fetched_at=dict(data.get("fetched_at") or {}),
            fundamentals=deserialize_frames(data.get("fundamentals"), STATEMENT_KEYS),
            earnings=deserialize_frames(data.get("earnings"), EARNINGS_KEYS),
            estimates=deserialize_frames(data.get("estimates"), ESTIMATE_KEYS),
            missing=list(data.get("missing") or []),
        )


@dataclass
class SnapshotRun:
    """The outcome of one `take_snapshot` call, for the tickers it was given."""

    month: str
    folder: Path
    universe: str
    counts: dict[str, int]  # status -> companies
    captured: int  # files written by this run
    left: int  # tickers a later run will still try
    other_lines: int = 0  # given, but not companies: nothing stored
    throttled: bool = False

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "month": self.month,
            "folder": str(self.folder),
            "universe": self.universe,
            "tickers": self.total,
            **{status: self.counts.get(status, 0) for status in (COMPLETE, PARTIAL, FAILED)},
            "pending": self.counts.get(PENDING, 0),
            "other_lines": self.other_lines,
            "captured": self.captured,
            "left": self.left,
            "throttled": self.throttled,
        }


def _empty(frame: pd.DataFrame | None) -> bool:
    return frame is None or frame.empty


def is_company(info: dict[str, Any]) -> bool:
    """
    A listed company, which should have statements: a share with a market cap.

    Yahoo calls every line on an exchange an equity. Two thirds of Oslo's
    listing is bonds (TINE33-PRO.OL) and second order-book lines of the same
    company (AKRBPO.OL); those have a price but no market cap, share count,
    sector or statements. Funds and indexes have another quote type.
    """
    return bool(info.get("quoteType", "EQUITY") == "EQUITY" and info.get("marketCap"))


def _frames(frames: dict[str, pd.DataFrame], keys: Sequence[str]) -> dict[str, pd.DataFrame]:
    return {key: frames[key] if key in frames else pd.DataFrame() for key in keys}


def capture_ticker(ticker: str, fetcher: DataFetcher, use_cache: bool = True) -> Capture | None:
    """
    Fetch one ticker's capture; None when Yahoo has no info for the symbol.

    A resource that came back empty, or only from an expired cache, is listed
    under `missing` and stored empty. For a line that isn't a company (see
    `is_company`) only the info is fetched, enough to tell.

    Raises:
        YFRateLimitError: Yahoo is still throttling after the fetcher's retries
    """
    ticker = ticker.upper()
    info = fetcher.get_raw_info(ticker)
    if not info:
        return None
    now = datetime.now()
    resources: dict[str, dict[str, pd.DataFrame]] = {
        "fundamentals": {},
        "earnings": {},
        "estimates": {},
    }
    if is_company(info):
        resources = {
            "fundamentals": fetcher.fetch_fundamentals(ticker, use_cache=use_cache),
            "earnings": fetcher.fetch_earnings(ticker, use_cache=use_cache),
            "estimates": fetcher.fetch_estimates(ticker, use_cache=use_cache),
        }
    fetched = fetcher.freshness(ticker)
    fetched_at = {"info": now.isoformat(timespec="seconds")}
    missing: list[str] = []
    for name, frames in resources.items():
        when = fetched.get(name)
        max_age = timedelta(days=MAX_AGE_DAYS)
        if (
            when is not None
            and now - datetime.fromisoformat(when) <= max_age
            and not all(_empty(frame) for frame in frames.values())
        ):
            fetched_at[name] = when
        else:
            missing.append(name)
            resources[name] = {}
    return Capture(
        ticker=ticker,
        captured_at=now.isoformat(timespec="seconds"),
        info={k: v for k, v in info.items() if k not in DROPPED_INFO_KEYS},
        fetched_at=fetched_at,
        fundamentals=resources["fundamentals"],
        earnings=resources["earnings"],
        estimates=resources["estimates"],
        missing=missing,
    )


# ==================== Files ====================


def snapshot_file(root: Path, month: str, ticker: str) -> Path:
    """Where a ticker's capture for a month is stored (ValueError for a bad symbol)."""
    return Path(root) / month / f"{ticker_dir(Path(root) / month, ticker).name}.json.gz"


def write_capture(root: Path, month: str, capture: Capture) -> Path:
    path = snapshot_file(root, month, capture.ticker)
    text = json.dumps(capture.to_json(), separators=(",", ":"), default=str)

    def write(tmp: Path) -> None:
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            f.write(text)

    atomic_write(path, write)
    return path


def read_snapshot(root: Path, month: str, ticker: str) -> Capture | None:
    """One ticker's capture for a month ("2026-11"), or None if there is none."""
    try:
        path = snapshot_file(root, month, ticker)
    except ValueError:
        return None
    if not path.exists():
        return None
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return Capture.from_json(json.load(f))


def snapshot_months(root: Path) -> list[str]:
    """The months that have a manifest, oldest first."""
    root = Path(root)
    if not root.is_dir():
        return []
    return sorted(
        d.name for d in root.iterdir() if _MONTH_DIR.match(d.name) and (d / MANIFEST).is_file()
    )


def load_manifest(root: Path, month: str) -> dict[str, Any]:
    """A month's manifest; a new, empty one when the month hasn't started."""
    path = Path(root) / month / MANIFEST
    if path.is_file():
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(manifest, dict) and isinstance(manifest.get("tickers"), dict):
                manifest.setdefault("universes", [])
                manifest.setdefault("other_lines", [])
                return manifest
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Unreadable snapshot manifest {path} ({e}); starting it again")
    return {
        "format": FORMAT_VERSION,
        "month": month,
        "universes": [],
        "tickers": {},
        "other_lines": [],
    }


def _save_manifest(root: Path, manifest: dict[str, Any]) -> None:
    manifest["updated_at"] = datetime.now().isoformat(timespec="seconds")
    atomic_write_text(Path(root) / manifest["month"] / MANIFEST, json.dumps(manifest, indent=1))


def _new_entry() -> dict[str, Any]:
    return {"status": PENDING, "attempts": 0}


def _retryable(entry: dict[str, Any]) -> bool:
    return bool(entry["status"] != COMPLETE and entry.get("attempts", 0) < MAX_ATTEMPTS)


def archive_status(root: Path) -> list[dict[str, Any]]:
    """Per month: the universes captured and how many companies have each status."""
    rows: list[dict[str, Any]] = []
    for month in snapshot_months(root):
        manifest = load_manifest(root, month)
        entries = manifest["tickers"].values()
        counts = Counter(entry.get("status", PENDING) for entry in entries)
        rows.append(
            {
                "month": month,
                "universes": list(manifest.get("universes") or []),
                "tickers": len(manifest["tickers"]),
                **{s: counts.get(s, 0) for s in (COMPLETE, PARTIAL, FAILED, PENDING)},
                "left": sum(1 for entry in entries if _retryable(entry)),
                "other_lines": len(manifest["other_lines"]),
                "updated_at": manifest.get("updated_at"),
            }
        )
    return rows


# ==================== The run ====================


def take_snapshot(
    tickers: Sequence[str],
    fetcher: DataFetcher,
    root: Path,
    universe: str = "custom",
    use_cache: bool = True,
    workers: int = DEFAULT_WORKERS,
    today: date | None = None,
    progress: Callable[[str, str, str | None], None] | None = None,
    shuffle: Callable[[list[str]], None] = random.shuffle,
) -> SnapshotRun:
    """
    Capture this month's snapshot for every ticker that doesn't have one yet.

    Each company ends the run as:
      - complete: info and statements stored. Skipped by later runs this month.
      - partial: info stored, no statements. Tried again by later runs, up to
        MAX_ATTEMPTS, and replaced if statements turn up.
      - failed: nothing from Yahoo, or an error. Tried again likewise.
      - pending: not reached (the run was interrupted or throttled).

    A ticker that isn't a company (`is_company`: a bond, a fund, a second
    order-book line) leaves the manifest's tickers for its `other_lines`:
    nothing is stored, and later runs this month skip it.

    The run stops early when Yahoo throttles: a rate-limit error that outlasts
    the fetcher's retries, or THROTTLE_STREAK companies in a row without
    statements on their first try. Tries made while throttled don't count.

    Args:
        root: The archive folder
        universe: Label recorded in the manifest (e.g. "oslo")
        today: Decides the month (default: today)
        progress: Called with (ticker, status, detail) after each ticker;
            the status is OTHER for a line that isn't a company
        shuffle: Orders the work in place; tests pass a no-op
    """
    root = Path(root)
    month = (today or date.today()).strftime("%Y-%m")
    manifest = load_manifest(root, month)
    manifest.setdefault("started_at", datetime.now().isoformat(timespec="seconds"))
    if universe not in manifest["universes"]:
        manifest["universes"].append(universe)
    entries: dict[str, dict[str, Any]] = manifest["tickers"]
    others: set[str] = set(manifest["other_lines"])

    wanted = list(dict.fromkeys(t.upper() for t in tickers if t))
    for ticker in wanted:
        if ticker in entries or ticker in others:
            continue
        entries[ticker] = _new_entry()
        try:
            snapshot_file(root, month, ticker)
        except ValueError as e:
            entries[ticker] = {"status": FAILED, "attempts": MAX_ATTEMPTS, "error": str(e)}
    _save_manifest(root, manifest)

    todo = [t for t in wanted if t in entries and _retryable(entries[t])]
    shuffle(todo)

    captured = 0
    throttled = False
    streak: list[tuple[str, dict[str, Any]]] = []  # (ticker, its entry before this run)
    results = run_concurrently(lambda t: capture_ticker(t, fetcher, use_cache), todo, workers)
    try:
        for ticker, capture, error in results:
            before = dict(entries[ticker])
            entry = {**before, "attempts": before.get("attempts", 0) + 1}
            entry.pop("error", None)
            detail: str | None = None
            if error is not None and is_rate_limit(error):
                throttled = True
                break
            if error is not None:
                detail = f"{type(error).__name__}: {error}"
                entry.update(status=FAILED, error=detail)
            elif capture is None:
                detail = "no info from Yahoo"
                entry.update(status=FAILED, error=detail)
            elif not capture.is_company:
                del entries[ticker]
                others.add(ticker)
                manifest["other_lines"] = sorted(others)
                _save_manifest(root, manifest)
                if progress:
                    progress(ticker, OTHER, None)
                continue
            else:
                # A retry that again finds no statements keeps the first capture
                if capture.status == COMPLETE or before.get("captured_at") is None:
                    write_capture(root, month, capture)
                    captured += 1
                    entry.update(captured_at=capture.captured_at, missing=capture.missing)
                entry["status"] = capture.status
                if capture.status == PARTIAL:
                    detail = "no statements"
            entries[ticker] = entry

            # Only first tries tell: a share that had no statements yesterday
            # is expected to have none today
            if capture is not None:
                if capture.has_statements:
                    streak = []
                elif before.get("attempts", 0) == 0:
                    streak.append((ticker, before))
            if len(streak) >= THROTTLE_STREAK:
                throttled = True
                for name, earlier in streak:
                    entries[name]["attempts"] = earlier.get("attempts", 0)
                _save_manifest(root, manifest)
                break
            _save_manifest(root, manifest)
            if progress:
                progress(ticker, entry["status"], detail)
    finally:
        results.close()  # drops the tickers still queued

    counts = Counter(entries[t]["status"] for t in wanted if t in entries)
    return SnapshotRun(
        month=month,
        folder=root / month,
        universe=universe,
        counts=dict(counts),
        captured=captured,
        left=sum(1 for t in wanted if t in entries and _retryable(entries[t])),
        other_lines=sum(1 for t in wanted if t in others),
        throttled=throttled,
    )
