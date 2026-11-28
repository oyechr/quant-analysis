"""
Score History

Every scoring run (`report`, `score`, `vet`, `screen` stage 2, `changes`)
appends one row per ticker to `<data>/_history/scores.csv`, keeping one row
per ticker, preset and day (the latest run that day wins). `flags` lists every
red flag's title, `high_flags` the high-severity ones (rows from before
2026-11 have none recorded). `signal` is the score's band (scoring.bands);
older rows' Buy/Hold/Sell names are read as the new ones.

The score recorded is the composite with the standard valuation cutoffs.
`vet` also rescales P/E against peers, but that score isn't stored, so rows
from every command compare like with like.
"""

import csv
import logging
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from ..scoring.bands import band_name
from ..scoring.scorer import ScoringResult
from ..utils.files import atomic_write
from ..vetting.red_flags import RedFlag
from ..vetting.verdict import current_price

logger = logging.getLogger(__name__)

HISTORY_COLUMNS = [
    "date",
    "ticker",
    "preset",
    "source",
    "score",
    "technical",
    "fundamental",
    "risk",
    "valuation",
    "signal",
    "confidence",
    "price",
    "currency",
    "red_flags",
    "flags",
    "high_flags",
]
DIMENSIONS = ("technical", "fundamental", "risk", "valuation")
_NUMERIC = {"score", "price", *DIMENSIONS}
_FLAG_SEPARATOR = " | "

Row = dict[str, Any]


def history_path(data_dir: str = "data") -> Path:
    return Path(data_dir) / "_history" / "scores.csv"


def history_row(
    report: dict[str, Any],
    scoring: ScoringResult | None,
    source: str,
    red_flags: list[RedFlag] | None = None,
    today: date | None = None,
) -> Row | None:
    """
    One history row from a report and its score. None if nothing was scored or
    there's no price: an unknown symbol still gets a meaningless score.
    """
    price = current_price(report)
    if scoring is None or price is None:
        return None
    if red_flags is None:
        from ..vetting.red_flags import find_red_flags

        red_flags = find_red_flags(report)
    # One rule can fire several times (e.g. one "Stale data" flag per warning)
    titles = list(dict.fromkeys(f.title for f in red_flags))
    high = list(dict.fromkeys(f.title for f in red_flags if f.severity == "high"))

    def _dim(name: str) -> float | None:
        dim = getattr(scoring, name)
        return round(dim.score, 1) if dim is not None else None

    return {
        "date": (today or date.today()).isoformat(),
        "ticker": scoring.ticker.upper(),
        "preset": scoring.config_name,
        "source": source,
        "score": round(scoring.composite_score, 1),
        **{name: _dim(name) for name in DIMENSIONS},
        "signal": scoring.signal,
        "confidence": scoring.confidence,
        "price": round(price, 4),
        "currency": (report.get("info") or {}).get("currency"),
        "red_flags": len(red_flags),
        "flags": _FLAG_SEPARATOR.join(titles),
        "high_flags": _FLAG_SEPARATOR.join(high) or None,
    }


def record_scores(rows: Iterable[Row | None], data_dir: str = "data") -> Path | None:
    """Append rows, replacing any row for the same date, ticker and preset."""
    new = [row for row in rows if row]
    if not new:
        return None
    path = history_path(data_dir)
    keys = {_key(row) for row in new}
    kept = [row for row in load_history(data_dir) if _key(row) not in keys]
    merged = sorted(kept + new, key=lambda r: r["date"])  # stable: run order within a day

    def write(tmp: Path) -> None:
        with tmp.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=HISTORY_COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows({k: "" if v is None else v for k, v in row.items()} for row in merged)

    atomic_write(path, write)
    return path


def load_history(
    data_dir: str = "data",
    ticker: str | None = None,
    preset: str | None = None,
) -> list[Row]:
    """History rows, oldest first, optionally for one ticker and/or preset."""
    path = history_path(data_dir)
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        # Line 1 is the header
        parsed = [_parse(raw, path, line) for line, raw in enumerate(csv.DictReader(f), 2)]
    return [
        row
        for row in parsed
        if row is not None
        and (ticker is None or row["ticker"] == ticker.upper())
        and (preset is None or row["preset"] == preset)
    ]


_BANDS_CACHE: dict[Path, tuple[tuple[int, int], dict[tuple[str, str], list[tuple[str, str]]]]] = {}


def previous_band(data_dir: str, ticker: str, preset: str, today: date | None = None) -> str | None:
    """
    The band of the ticker's latest row from an earlier day: the memory the
    band's buffer works from (ScoringConfig.get_signal). Rows from today are
    left out, so a second run in a day sees the same band as the first.

    The file is parsed once per version (size and modification time), since
    a screen asks for hundreds of tickers.
    """
    path = history_path(data_dir)
    try:
        stat = path.stat()
    except OSError:
        return None
    version = (stat.st_mtime_ns, stat.st_size)
    cached = _BANDS_CACHE.get(path)
    if cached is None or cached[0] != version:
        bands: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for row in load_history(data_dir):
            if row["signal"]:
                bands.setdefault((row["ticker"], row["preset"]), []).append(
                    (row["date"], row["signal"])
                )
        cached = (version, bands)
        _BANDS_CACHE[path] = cached
    day = (today or date.today()).isoformat()
    earlier = [band for d, band in cached[1].get((ticker.upper(), preset), []) if d < day]
    return earlier[-1] if earlier else None


def flag_titles(row: Row | None, column: str = "flags") -> list[str]:
    """Red flag titles in a row: all of them, or the high ones with column="high_flags"."""
    if not row or not row.get(column):
        return []
    return [t for t in str(row[column]).split(_FLAG_SEPARATOR) if t]


def _key(row: Row) -> tuple[str, str, str]:
    return row["date"], row["ticker"], row["preset"]


def _parse(raw: dict[str, str], path: Path, line: int) -> Row | None:
    """
    One row from the CSV. A cell that isn't a number is read as missing, and
    a row without a date, ticker or preset is skipped: one hand-edited or
    half-written line shouldn't stop every command that reads the history.
    """
    row: Row = {}
    for column in HISTORY_COLUMNS:
        value = (raw.get(column) or "").strip()
        try:
            if column in _NUMERIC:
                row[column] = float(value) if value else None
            elif column == "red_flags":
                row[column] = int(value) if value else 0
            else:
                row[column] = value or None
        except ValueError:
            logger.warning(f"{path}, line {line}: {column} {value!r} isn't a number; ignored")
            row[column] = 0 if column == "red_flags" else None
    if not (row["date"] and row["ticker"] and row["preset"]):
        logger.warning(f"{path}, line {line}: no date, ticker or preset; row skipped")
        return None
    # Rows before 2026-11 have the old band names (Buy, Hold, ...)
    row["signal"] = band_name(row["signal"])
    return row
