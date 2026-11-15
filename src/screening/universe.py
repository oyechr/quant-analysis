"""
Ticker Universes

Resolves what to screen: built-in index lists (fetched from Nasdaq's
constituent API or Wikipedia, then cached), whole exchanges (Yahoo's
screener), the latest `quant discover` consensus picks, a ticker file, or
literal tickers.

`load_index_history` also reads an index's change log, which gives its
members on any past date (`IndexHistory.members_at`): a backtest on today's
members only would test the survivors.
"""

import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from io import StringIO
from pathlib import Path

import pandas as pd
import requests

from ..config import get_config
from ..data_fetcher import exchange_listing
from ..tracking.watchlist import DEFAULT_WATCHLIST, load_watchlist
from ..utils.files import atomic_write_text

logger = logging.getLogger(__name__)

_WIKIPEDIA_HEADERS = {"User-Agent": "quant-analysis/0.1 (personal research tool)"}
# api.nasdaq.com rejects requests without browser-like headers
_NASDAQ_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
}
NASDAQ_LIST_URL = "https://api.nasdaq.com/api/quote/list-type/{list_type}"
_US_SHARE_CLASS = re.compile(r"^[A-Z]{1,5}\.[A-Z]$")  # BRK.B -> BRK-B on Yahoo
_CUSIP = re.compile(r"^[0-9A-Z]{9}$")
# What a change log's ticker cell may hold besides tickers: stray table markup
_TICKER_TOKEN = re.compile(r"^[A-Za-z0-9]{1,6}([.\-][A-Za-z]{1,2})?$")


@dataclass(frozen=True)
class IndexSource:
    """
    Where an index's constituents come from.

    Sources are tried in order: Nasdaq's constituent API (when `nasdaq_list`
    is set), then the Wikipedia table at `url`.
    """

    name: str
    description: str
    url: str  # Wikipedia page with a constituents table
    column_candidates: tuple[str, ...]
    yahoo_suffix: str = ""  # appended to each symbol, e.g. ".OL"
    us_listing: bool = True  # convert share-class dots to Yahoo dashes
    min_expected: int = 10  # sanity check against grabbing the wrong table
    nasdaq_list: str | None = None  # list-type for api.nasdaq.com, e.g. "nasdaq100"
    # Wikipedia page with the index's change table (date, added, removed), if any
    changes_url: str | None = None


BUILTIN_INDEXES: dict[str, IndexSource] = {
    "sp500": IndexSource(
        name="sp500",
        description="S&P 500 constituents",
        url="https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
        column_candidates=("Symbol", "Ticker"),
        min_expected=400,
        changes_url="https://en.wikipedia.org/wiki/Historical_components_of_the_S%26P_500",
    ),
    "nasdaq100": IndexSource(
        name="nasdaq100",
        description="Nasdaq-100 constituents",
        url="https://en.wikipedia.org/wiki/Nasdaq-100",
        column_candidates=("Ticker", "Symbol"),
        min_expected=90,
        nasdaq_list="nasdaq100",
    ),
    "sp100": IndexSource(
        name="sp100",
        description="S&P 100 constituents (fast US large-cap screen)",
        url="https://en.wikipedia.org/wiki/S%26P_100",
        column_candidates=("Symbol", "Ticker"),
        min_expected=90,
    ),
    "obx": IndexSource(
        name="obx",
        description="OBX (Oslo Børs 25 most traded) constituents",
        url="https://en.wikipedia.org/wiki/OBX_Index",
        column_candidates=("Ticker", "Symbol", "Ticker symbol"),
        yahoo_suffix=".OL",
        us_listing=False,
        min_expected=15,
    ),
}


@dataclass(frozen=True)
class ExchangeSource:
    """A whole exchange, as Yahoo's screener lists it (region and exchange are Yahoo's codes)."""

    name: str
    description: str
    region: str
    exchange: str
    yahoo_suffix: str
    min_expected: int  # sanity check against a truncated listing


# Small and mid caps included, which the index lists leave out
EXCHANGE_LISTS: dict[str, ExchangeSource] = {
    "oslo": ExchangeSource("oslo", "Every share Yahoo lists in Oslo", "no", "OSL", ".OL", 100),
    "stockholm": ExchangeSource(
        "stockholm", "Every share Yahoo lists in Stockholm", "se", "STO", ".ST", 200
    ),
    "copenhagen": ExchangeSource(
        "copenhagen", "Every share Yahoo lists in Copenhagen", "dk", "CPH", ".CO", 80
    ),
    "helsinki": ExchangeSource(
        "helsinki", "Every share Yahoo lists in Helsinki", "fi", "HEL", ".HE", 80
    ),
}
UNIVERSE_GROUPS: dict[str, tuple[str, ...]] = {
    "nordic": ("oslo", "stockholm", "copenhagen", "helsinki"),
}

DISCOVER_UNIVERSE = "discover"
WATCHLIST_UNIVERSE = "watchlist"


@dataclass
class Universe:
    """Resolved list of tickers plus where they came from."""

    tickers: list[str]
    sources: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return "+".join(self.sources) if self.sources else "custom"


def list_universes() -> dict[str, str]:
    """Built-in universe names and descriptions (for --help / listings)."""
    names = {name: src.description for name, src in BUILTIN_INDEXES.items()}
    names.update({name: src.description for name, src in EXCHANGE_LISTS.items()})
    names.update({name: " + ".join(members) for name, members in UNIVERSE_GROUPS.items()})
    names[DISCOVER_UNIVERSE] = "Consensus picks from the latest `quant discover` run"
    names[WATCHLIST_UNIVERSE] = f"Tickers in {DEFAULT_WATCHLIST} (`quant watchlist add`)"
    return names


def resolve_universe(
    specs: list[str],
    data_dir: str = "data",
    use_cache: bool = True,
    fetch_text: Callable[[str], str] | None = None,
    watchlist_path: Path = Path(DEFAULT_WATCHLIST),
    max_age_hours: float | None = None,
) -> Universe:
    """
    Resolve universe specs into a de-duplicated ticker list (order preserved).

    Each spec is one of:
      - a built-in index name (sp500, sp100, nasdaq100, obx)
      - a whole exchange (oslo, stockholm, copenhagen, helsinki) or "nordic" for all four
      - "discover": overlap tickers from data/_discovery/discovery_result.json
      - "watchlist": the tickers in `watchlist_path`
      - a path to a ticker file (one per line or comma-separated; '#' comments;
        CSV with a ticker/symbol column also works)
      - otherwise, a literal ticker symbol

    Args:
        max_age_hours: Refetch an index or exchange list cached longer ago
            than this, even within the 'universe' TTL (the monthly snapshot
            wants this month's listing)

    Raises:
        ValueError: If a built-in or discover universe can't be loaded
    """
    tickers: list[str] = []
    sources: list[str] = []
    literals: list[str] = []

    for spec in specs:
        key = spec.strip().lower()
        if key in BUILTIN_INDEXES:
            tickers.extend(
                load_index(
                    BUILTIN_INDEXES[key],
                    data_dir,
                    use_cache,
                    fetch_text=fetch_text,
                    max_age_hours=max_age_hours,
                )
            )
            sources.append(key)
        elif key in EXCHANGE_LISTS or key in UNIVERSE_GROUPS:
            for name in UNIVERSE_GROUPS.get(key, (key,)):
                tickers.extend(
                    load_exchange(EXCHANGE_LISTS[name], data_dir, use_cache, max_age_hours)
                )
            sources.append(key)
        elif key == DISCOVER_UNIVERSE:
            tickers.extend(load_discover_tickers(data_dir))
            sources.append(key)
        elif key == WATCHLIST_UNIVERSE:
            watched = list(load_watchlist(Path(watchlist_path)))
            if not watched:
                raise ValueError(
                    f"No tickers in {watchlist_path}. Add some with `quant watchlist add`."
                )
            tickers.extend(watched)
            sources.append(key)
        elif Path(spec).is_file():
            tickers.extend(load_ticker_file(Path(spec)))
            sources.append(Path(spec).stem)
        else:
            literals.append(spec.strip().upper())

    tickers.extend(literals)
    if literals:
        sources.append("tickers")
    return Universe(tickers=list(dict.fromkeys(t for t in tickers if t)), sources=sources)


def load_index(
    source: IndexSource,
    data_dir: str = "data",
    use_cache: bool = True,
    fetch_text: Callable[[str], str] | None = None,
    max_age_hours: float | None = None,
) -> list[str]:
    """
    Load index constituents, using a cached copy when younger than the
    'universe' TTL. Tries each configured source in turn, and falls back to an
    expired cache if all of them fail.

    Args:
        fetch_text: Override for HTTP GET (url -> body); used by tests.
        max_age_hours: A tighter age limit than the TTL, if given.
    """
    cache_file = Path(data_dir) / "_universes" / f"{source.name}.json"
    cached = _read_universe_cache(cache_file)
    if use_cache and cached and _is_current(cached, max_age_hours):
        return list(cached["tickers"])

    attempts: list[tuple[str, Callable[[str, IndexSource], list[str]]]] = []
    if source.nasdaq_list:
        attempts.append((NASDAQ_LIST_URL.format(list_type=source.nasdaq_list), parse_nasdaq_list))
    attempts.append((source.url, parse_constituents))

    failures: list[str] = []
    for url, parse in attempts:
        try:
            tickers = parse((fetch_text or _http_get)(url), source)
        except Exception as e:
            logger.info(f"{source.name}: {url} failed ({e})")
            failures.append(f"{url}: {e}")
            continue

        _write_universe_cache(cache_file, url, tickers)
        return tickers

    if cached:
        logger.warning(f"Could not refresh {source.name}; using cached list")
        return list(cached["tickers"])
    raise ValueError(
        f"Could not load the {source.name} universe:\n  "
        + "\n  ".join(failures)
        + "\nPass a ticker file instead, e.g. `quant screen my_tickers.txt`."
    )


def load_exchange(
    source: ExchangeSource,
    data_dir: str = "data",
    use_cache: bool = True,
    max_age_hours: float | None = None,
) -> list[str]:
    """
    Every share on an exchange, from Yahoo's screener, cached like the index
    lists ('universe' TTL, and an expired cache when the refresh fails).

    Left out: Yahoo's rows that aren't equities, that carry another
    exchange's suffix, or that have no market cap (bonds and duplicate lines).
    """
    cache_file = Path(data_dir) / "_universes" / f"{source.name}.json"
    cached = _read_universe_cache(cache_file)
    if use_cache and cached and _is_current(cached, max_age_hours):
        return list(cached["tickers"])

    try:
        quotes = exchange_listing(source.region, source.exchange)
        equities = [q for q in quotes if q.get("quoteType", "EQUITY") == "EQUITY"]
        # Yahoo lists bonds and second order-book lines as equities too (two
        # thirds of Oslo's rows); only a company has a market cap. Should the
        # screener stop sending the field, every row is kept.
        companies = [q for q in equities if (q.get("marketCap") or 0) > 0]
        rows = companies if len(companies) >= source.min_expected else equities
        symbols = [str(quote["symbol"]).upper() for quote in rows]
        tickers = list(dict.fromkeys(s for s in symbols if s.endswith(source.yahoo_suffix)))
        if len(tickers) < source.min_expected:
            raise ValueError(f"expected at least {source.min_expected} shares, got {len(tickers)}")
    except Exception as e:
        if cached:
            logger.warning(f"Could not refresh {source.name} ({e}); using cached list")
            return list(cached["tickers"])
        raise ValueError(
            f"Could not load the {source.name} universe from Yahoo's screener: {e}\n"
            "Pass a ticker file instead, e.g. `quant screen my_tickers.txt`."
        ) from e

    _write_universe_cache(
        cache_file,
        f"Yahoo screener {source.region}/{source.exchange} "
        f"({len(companies)} of {len(equities)} rows with a market cap)",
        tickers,
    )
    return tickers


def parse_nasdaq_list(text: str, source: IndexSource) -> list[str]:
    """
    Parse api.nasdaq.com list-type JSON.

    The payload nests rows under data.data.rows (layout has shifted over time),
    so this takes the largest list of objects that have a 'symbol' field.
    """
    rows = max(_symbol_rows(json.loads(text)), key=len, default=[])
    symbols = [_to_yahoo(str(row["symbol"]).replace("/", "."), source) for row in rows]
    tickers = list(dict.fromkeys(s for s in symbols if s))
    if len(tickers) < source.min_expected:
        raise ValueError(f"expected at least {source.min_expected} symbols, got {len(tickers)}")
    return tickers


def _symbol_rows(node: object) -> list[list[dict]]:
    """All lists of dicts with a 'symbol' key anywhere in a JSON document."""
    found: list[list[dict]] = []
    if isinstance(node, list):
        if node and all(isinstance(x, dict) and "symbol" in x for x in node):
            found.append(node)
        for item in node:
            found.extend(_symbol_rows(item))
    elif isinstance(node, dict):
        for value in node.values():
            found.extend(_symbol_rows(value))
    return found


def parse_constituents(html: str, source: IndexSource) -> list[str]:
    """
    Read constituents from a Wikipedia page; normalize to Yahoo symbols.

    Uses the first table with a ticker column and enough rows. Some pages split
    the list across several tables (e.g. by sector), so if no single table is
    big enough, all tables with a ticker column are combined.
    """
    tables = pd.read_html(StringIO(html))
    wanted = [c.lower() for c in source.column_candidates]
    seen: list[str] = []
    ticker_columns: list[pd.Series] = []
    for table in tables:
        if _is_changes_table(table):
            continue
        columns = {_clean_header(c): c for c in table.columns}
        column = next((columns[w] for w in wanted if w in columns), None)
        if len(table) >= source.min_expected:
            seen.append(f"{len(table)} rows: {', '.join(list(columns)[:8])}")
        if column is None:
            continue
        values = table[column]
        if isinstance(values, pd.DataFrame):  # duplicated header across levels
            values = values.iloc[:, 0]
        if len(table) >= source.min_expected:
            return _normalize_symbols(values, source)
        ticker_columns.append(values)

    if ticker_columns and sum(len(v) for v in ticker_columns) >= source.min_expected:
        combined = _normalize_symbols(pd.concat(ticker_columns, ignore_index=True), source)
        if len(combined) >= source.min_expected:
            return combined

    raise ValueError(
        f"No table with a {'/'.join(source.column_candidates)} column "
        f"and at least {source.min_expected} rows. "
        f"Tables found: {' | '.join(seen) or 'none large enough'}"
    )


def _normalize_symbols(values: pd.Series, source: IndexSource) -> list[str]:
    symbols = [_to_yahoo(str(s), source) for s in values.dropna()]
    return list(dict.fromkeys(s for s in symbols if s))


def _is_changes_table(table: pd.DataFrame) -> bool:
    """
    An index's change log ("Added" / "Removed", each with its own Ticker
    column under a two-row header), not its constituents.
    """
    groups = {
        re.sub(r"\[[^\]]*\]", "", str(column[0])).strip().lower()
        for column in table.columns
        if isinstance(column, tuple)
    }
    return bool(groups & {"added", "removed"})


# ==================== The index as it was ====================

# A change table names each company by its ticker at the time. These have
# changed ticker since and are still (or were later removed) under the new
# one, so the log is read with today's: index -> {ticker then: ticker now}.
# Without it, undoing the addition finds nothing to remove and the company
# counts as a member from the start. Add a pair when a run's report lists an
# unmatched step that is a rename.
RENAMED_SINCE: dict[str, dict[str, str]] = {
    "sp500": {
        "FB": "META",  # Facebook, 2022
        "FLT": "CPAY",  # Fleetcor to Corpay, 2024
        "RE": "EG",  # Everest Re to Everest Group, 2023
        "DLPH": "APTV",  # Delphi Automotive to Aptiv, 2017
        "KORS": "CPRI",  # Michael Kors to Capri Holdings, 2019
        "PCLN": "BKNG",  # Priceline to Booking Holdings, 2018
        "SATS": "ECHO",  # EchoStar, 2026
    },
}

# Indexes with a change table (date, added, removed) on Wikipedia
INDEXES_WITH_HISTORY = tuple(name for name, source in BUILTIN_INDEXES.items() if source.changes_url)


@dataclass(frozen=True)
class IndexChange:
    """One row of an index's change log: who joined and who left on a date."""

    effective: date
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()


@dataclass
class IndexHistory:
    """
    Today's members and the changes that led to them, so the membership on
    any earlier date follows by undoing the changes after it.

    The change table names each company by its ticker at the time. A company
    that has since changed ticker (FB to META) is in today's list under the
    new one, so undoing its addition finds nothing to remove and it counts as
    a member from the start; `unmatched_steps` lists those.
    """

    name: str
    tickers: list[str]
    changes: list[IndexChange]  # newest first
    fetched_at: str = ""

    @property
    def first_change(self) -> date | None:
        """The oldest change on record; membership before it is unknown."""
        return self.changes[-1].effective if self.changes else None

    def members_at(self, when: date) -> frozenset[str]:
        """The members at the close of `when` (a change counts from its effective date)."""
        return self._walk([when])[0][when]

    def members_by_month(self, months: Sequence[pd.Period]) -> dict[pd.Period, frozenset[str]]:
        """The members on the last day of each month."""
        ends = {month: month.end_time.date() for month in months}
        by_date = self._walk(list(ends.values()))[0]
        return {month: by_date[end] for month, end in ends.items()}

    def unmatched_steps(self, since: date | None = None) -> list[str]:
        """
        Additions and removals that didn't fit the list when undone, as
        "2013-12-23 +FB" (mostly tickers renamed since), newest first.

        Args:
            since: Only the changes effective on or after this date
        """
        return [
            f"{when.isoformat()} {step}"
            for when, step in self._walk([])[1]
            if since is None or when >= since
        ]

    @property
    def unmatched(self) -> int:
        return len(self.unmatched_steps())

    def changes_per_year(self) -> dict[int, int]:
        counts: dict[int, int] = {}
        for change in self.changes:
            counts[change.effective.year] = counts.get(change.effective.year, 0) + 1
        return dict(sorted(counts.items()))

    def _walk(
        self, dates: Sequence[date]
    ) -> tuple[dict[date, frozenset[str]], list[tuple[date, str]]]:
        """Membership at each date, undoing the changes from today backwards."""
        members = set(self.tickers)
        unmatched: list[tuple[date, str]] = []
        result: dict[date, frozenset[str]] = {}
        pending = sorted(set(dates), reverse=True)
        for change in self.changes:
            while pending and change.effective <= pending[0]:
                result[pending.pop(0)] = frozenset(members)
            for ticker in change.added:
                if ticker in members:
                    members.discard(ticker)
                else:
                    unmatched.append((change.effective, f"+{ticker}"))
            for ticker in change.removed:
                if ticker in members:
                    unmatched.append((change.effective, f"-{ticker}"))
                members.add(ticker)
        for when in pending:
            result[when] = frozenset(members)
        return result, unmatched


def parse_index_changes(html: str, source: IndexSource) -> list[IndexChange]:
    """
    An index's change log from its Wikipedia page, newest first: the table
    with "Added" and "Removed" groups, each with a ticker column, and a date
    column. Rows without a readable date or without any ticker are left out.
    """
    for table in pd.read_html(StringIO(html)):
        if not _is_changes_table(table):
            continue
        columns = {
            (_header_part(column[0]), _header_part(column[-1])): column for column in table.columns
        }
        date_column = next((c for (group, _), c in columns.items() if "date" in group), None)
        added = next(
            (c for (g, sub), c in columns.items() if g == "added" and sub in ("ticker", "symbol")),
            None,
        )
        removed = next(
            (
                c
                for (g, sub), c in columns.items()
                if g == "removed" and sub in ("ticker", "symbol")
            ),
            None,
        )
        if date_column is None or (added is None and removed is None):
            continue

        changes: list[IndexChange] = []
        for _, row in table.iterrows():
            when = pd.to_datetime(
                re.sub(r"\[[^\]]*\]", "", str(row[date_column])).strip(), errors="coerce"
            )
            if pd.isna(when):
                continue
            joined = _change_tickers(row[added], source) if added is not None else ()
            left = _change_tickers(row[removed], source) if removed is not None else ()
            if joined or left:
                changes.append(IndexChange(when.date(), joined, left))
        if changes:
            # Stable, so rows of one date keep the page's order
            return sorted(changes, key=lambda change: change.effective, reverse=True)
    raise ValueError("No change table (date, added, removed) on the page")


def _header_part(value: object) -> str:
    return re.sub(r"\[[^\]]*\]", "", str(value)).strip().lower()


def _change_tickers(cell: object, source: IndexSource) -> tuple[str, ...]:
    if cell is None or (isinstance(cell, float) and pd.isna(cell)):
        return ()
    text = re.sub(r"\[[^\]]*\]", "", str(cell))
    symbols = (
        _to_yahoo(part, source) for part in re.split(r"[,/\s]+", text) if _TICKER_TOKEN.match(part)
    )
    renamed = RENAMED_SINCE.get(source.name, {})
    return tuple(renamed.get(s, s) for s in symbols if s)


def load_index_history(
    source: IndexSource,
    data_dir: str = "data",
    use_cache: bool = True,
    fetch_text: Callable[[str], str] | None = None,
    max_age_hours: float | None = None,
) -> IndexHistory:
    """
    An index's members and its change log, fetched together (so the list
    is the one the log leads to) and cached like the index lists, in
    `<name>_history.json`. The log is on `source.changes_url`, or on the
    constituents' page when the source names no other. An expired cache is
    used when the refresh fails.

    Raises:
        ValueError: If the page can't be loaded or has no change table
    """
    cache_file = Path(data_dir) / "_universes" / f"{source.name}_history.json"
    cached = _read_universe_cache(cache_file)
    if use_cache and cached and _is_current(cached, max_age_hours):
        return _history_from_cache(source.name, cached)

    try:
        fetch = fetch_text or _http_get
        html = fetch(source.url)
        changes_url = source.changes_url or source.url
        history = IndexHistory(
            name=source.name,
            tickers=parse_constituents(html, source),
            changes=parse_index_changes(
                html if changes_url == source.url else fetch(changes_url), source
            ),
            fetched_at=datetime.now().isoformat(),
        )
    except Exception as e:
        if cached:
            logger.warning(f"Could not refresh the {source.name} change log ({e}); using the cache")
            return _history_from_cache(source.name, cached)
        raise ValueError(f"Could not load the {source.name} change log: {e}") from e

    cache_file.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        cache_file,
        json.dumps(
            {
                "source": source.url,
                "fetched_at": history.fetched_at,
                "tickers": history.tickers,
                "changes": [
                    {
                        "date": change.effective.isoformat(),
                        "added": list(change.added),
                        "removed": list(change.removed),
                    }
                    for change in history.changes
                ],
            },
            indent=1,
        ),
    )
    return history


def _history_from_cache(name: str, cached: dict) -> IndexHistory:
    return IndexHistory(
        name=name,
        tickers=list(cached["tickers"]),
        changes=[
            IndexChange(
                date.fromisoformat(change["date"]),
                tuple(change.get("added") or ()),
                tuple(change.get("removed") or ()),
            )
            for change in cached.get("changes") or []
        ],
        fetched_at=str(cached.get("fetched_at") or ""),
    )


def _clean_header(column: object) -> str:
    """
    Normalize a table header for matching.

    Handles two-row headers (tuples from pandas), footnote markers such as
    "Symbol[a]" or "Symbol[12]", and stray whitespace.
    """
    if isinstance(column, tuple):
        column = next((c for c in reversed(column) if not str(c).startswith("Unnamed")), column[-1])
    return re.sub(r"\[[^\]]*\]", "", str(column)).strip().lower()


def load_discover_tickers(data_dir: str = "data") -> list[str]:
    """Consensus tickers from the most recent `quant discover` run, strongest first."""
    path = Path(data_dir) / "_discovery" / "discovery_result.json"
    if not path.exists():
        raise ValueError(f"No discovery results at {path}. Run `quant discover` first.")
    result = json.loads(path.read_text(encoding="utf-8"))
    tickers: list[str] = []
    for signal in result.get("overlap_signals", []):
        ticker = str(signal.get("ticker") or "").upper()
        if not ticker or (_CUSIP.match(ticker) and any(ch.isdigit() for ch in ticker)):
            continue  # unresolved CUSIP, not a tradable symbol
        tickers.append(_US_SHARE_CLASS.sub(lambda m: m.group(0).replace(".", "-"), ticker))
    return list(dict.fromkeys(tickers))


def load_ticker_file(path: Path) -> list[str]:
    """
    Read tickers from a text or CSV file.

    Text: one or more tickers per line separated by commas/whitespace; '#' starts a comment.
    CSV: if the header has a 'ticker' or 'symbol' column, that column is used.
    """
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    header = [h.strip().lower() for h in lines[0].split(",")] if lines else []
    for name in ("ticker", "symbol"):
        if name in header:
            column = header.index(name)
            rows = [line.split(",") for line in lines[1:] if line.strip()]
            return [row[column].strip().upper() for row in rows if len(row) > column]

    tickers: list[str] = []
    for line in lines:
        line = line.split("#", 1)[0]
        tickers.extend(t.strip().upper() for t in re.split(r"[,\s]+", line) if t.strip())
    return tickers


def _to_yahoo(symbol: str, source: IndexSource) -> str:
    symbol = symbol.strip().upper()
    if not symbol or symbol == "NAN":
        return ""
    symbol = symbol.split(":")[-1].strip()  # "NYSE: MMM" / "OSE: EQNR" -> bare symbol
    if source.yahoo_suffix:
        return symbol if symbol.endswith(source.yahoo_suffix) else symbol + source.yahoo_suffix
    if source.us_listing and _US_SHARE_CLASS.match(symbol):
        return symbol.replace(".", "-")
    return symbol


def _http_get(url: str) -> str:
    headers = _NASDAQ_HEADERS if "nasdaq.com" in url else _WIKIPEDIA_HEADERS
    response = requests.get(url, headers=headers, timeout=20)
    response.raise_for_status()
    return response.text


def _write_universe_cache(cache_file: Path, source: str, tickers: list[str]) -> None:
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        cache_file,
        json.dumps(
            {"source": source, "fetched_at": datetime.now().isoformat(), "tickers": tickers},
            indent=2,
        ),
    )


def _read_universe_cache(cache_file: Path) -> dict | None:
    if not cache_file.exists():
        return None
    try:
        data: dict = json.loads(cache_file.read_text(encoding="utf-8"))
        return data
    except json.JSONDecodeError, OSError:
        return None


def _is_current(cached: dict, max_age_hours: float | None = None) -> bool:
    """Within the 'universe' TTL (0 = never expires) and `max_age_hours`, if given."""
    ttl_hours = (get_config().cache_ttl_hours or {}).get("universe", 0)
    limit = min(ttl_hours or float("inf"), float("inf") if max_age_hours is None else max_age_hours)
    return _cache_age_hours(cached) < limit


def _cache_age_hours(cached: dict) -> float:
    try:
        fetched = datetime.fromisoformat(cached["fetched_at"])
    except KeyError, ValueError:
        return float("inf")
    return (datetime.now() - fetched).total_seconds() / 3600
