"""
Watchlist

Tickers you are following, kept in `watchlist.toml` in the repo root
(gitignored: it's personal). One table per ticker:

    ["EQNR.OL"]
    thesis = "Cheap vs peers if oil holds above $70"
    added = 2026-10-22
    target = 450.0
    stop = 380.0

Target and stop are prices in the listing currency. The file is meant to be
editable by hand; `quant watchlist add/rm` rewrite it in the same layout.

A thesis `screen --add-to-watchlist` fills in ("screen oslo (default): 75
Sound") records where the name came from, not a reason to buy it, so
`rebalance` doesn't count it as written (`is_written`).
"""

import json
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..paths import WATCHLIST
from ..utils.files import atomic_write_text
from ..vetting.render import Section, Table, sections_to_text
from .history import Row

DEFAULT_WATCHLIST = WATCHLIST

_SCREEN_THESIS = re.compile(r"^screen .+ \([^()]+\): \d+ \S")


def screen_thesis(universe: str, preset: str, score: float, signal: str | None) -> str:
    """The thesis `screen --add-to-watchlist` fills in: where the name came from."""
    return f"screen {universe} ({preset}): {score:.0f} {signal}"


def is_written(thesis: str | None) -> bool:
    """A thesis the user wrote, not the text a screen filled in."""
    return bool(thesis and thesis.strip()) and not _SCREEN_THESIS.match(thesis or "")


@dataclass
class WatchItem:
    ticker: str
    added: date
    thesis: str | None = None
    target: float | None = None
    stop: float | None = None


def load_watchlist(path: Path) -> dict[str, WatchItem]:
    """Watchlist entries by ticker, in file order; empty if the file doesn't exist."""
    if not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"Can't read {path}: {e}") from e

    items: dict[str, WatchItem] = {}
    for ticker, entry in data.items():
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: '{ticker}' should be a table, e.g. [\"{ticker}\"]")
        added = entry.get("added")
        items[ticker.upper()] = WatchItem(
            ticker=ticker.upper(),
            added=added if isinstance(added, date) else date.today(),
            thesis=entry.get("thesis") or None,
            target=_price(entry.get("target")),
            stop=_price(entry.get("stop")),
        )
    return items


def save_watchlist(items: dict[str, WatchItem], path: Path) -> None:
    lines: list[str] = []
    for item in items.values():
        lines.append(f"[{_toml_string(item.ticker)}]")
        if item.thesis:
            lines.append(f"thesis = {_toml_string(item.thesis)}")
        lines.append(f"added = {item.added.isoformat()}")
        if item.target is not None:
            lines.append(f"target = {item.target!r}")
        if item.stop is not None:
            lines.append(f"stop = {item.stop!r}")
        lines.append("")
    atomic_write_text(path, "\n".join(lines))


def add_to_watchlist(
    path: Path,
    tickers: Iterable[str],
    thesis: str | None = None,
    target: float | None = None,
    stop: float | None = None,
    today: date | None = None,
) -> tuple[list[str], list[str]]:
    """
    Add tickers, or update the given fields of ones already listed (their
    added date is kept). Returns (added, updated).
    """
    items = load_watchlist(path)
    added: list[str] = []
    updated: list[str] = []
    for ticker in dict.fromkeys(t.strip().upper() for t in tickers if t.strip()):
        item = items.get(ticker)
        if item is None:
            items[ticker] = WatchItem(ticker, today or date.today(), thesis, target, stop)
            added.append(ticker)
            continue
        if thesis is not None:
            item.thesis = thesis or None
        if target is not None:
            item.target = target
        if stop is not None:
            item.stop = stop
        updated.append(ticker)
    save_watchlist(items, path)
    return added, updated


def remove_from_watchlist(path: Path, tickers: Iterable[str]) -> tuple[list[str], list[str]]:
    """Remove tickers. Returns (removed, not_found)."""
    items = load_watchlist(path)
    removed: list[str] = []
    missing: list[str] = []
    for ticker in dict.fromkeys(t.strip().upper() for t in tickers if t.strip()):
        if items.pop(ticker, None) is None:
            missing.append(ticker)
        else:
            removed.append(ticker)
    if removed:
        save_watchlist(items, path)
    return removed, missing


def render_watchlist(path: Path, items: dict[str, WatchItem], last_rows: dict[str, Row]) -> str:
    """The watchlist as a table, with each ticker's last history row (by ticker)."""
    rows = []
    for item in items.values():
        row = last_rows.get(item.ticker) or {}
        rows.append(
            [
                item.ticker,
                f"{row['score']:.0f} {row['signal']}" if row.get("score") is not None else "",
                f"{row['price']:,.2f}" if row.get("price") else "",
                f"{item.target:g}" if item.target is not None else "",
                f"{item.stop:g}" if item.stop is not None else "",
                row.get("date") or "",
                item.added.isoformat(),
                item.thesis or "",
            ]
        )
    table = Table(
        ["Ticker", "Last score", "Price", "Target", "Stop", "Scored", "Added", "Thesis"],
        rows,
        "llrrrlll",
    )
    return sections_to_text([Section(f"WATCHLIST  {path}  ({len(items)})", [table])])


def _toml_string(value: str) -> str:
    # A JSON string (escapes and all) is a valid TOML basic string
    return json.dumps(value, ensure_ascii=False)


def _price(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)
