"""
SEC XBRL company facts

EDGAR's company facts file holds every figure a company has tagged in its
filings since about 2009, each with the period it covers and the date it was
filed, which is the date it became public. That makes it a free point-in-time
source for US filers (`statements.py` reads it).

    https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json

A fact looks like:

    {"start": "2023-10-01", "end": "2024-09-28", "val": 391035000000,
     "form": "10-K", "filed": "2024-11-01", "accn": "0000320193-24-000123"}

Instants (balance sheet items, share counts) have no `start`.

The raw file is several megabytes per company, mostly quarterly filings and
label text. The cache keeps what the annual statements need: the facts from
annual reports, plus the share counts from every filing (a quarterly cover
page has a fresher count than the last annual report). That is a fraction of
the size, stored gzipped under `data/_edgar/facts/`.
"""

import gzip
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import get_config
from ..utils.files import atomic_write, atomic_write_text
from .client import SecClient

logger = logging.getLogger(__name__)

COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
EDGAR_DIR = "_edgar"  # under the data folder
TTL_RESOURCE = "edgar_facts"  # key in config.cache_ttl_hours

# Bump when `slim_facts` keeps more, so older cache files are refetched
FACTS_CACHE_VERSION = 1

# Annual reports, their amendments, and transition-period reports
ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "10-KT", "10-KT/A"})
# (taxonomy, concept) kept from every form, for the share count at a date
SHARE_COUNT_CONCEPTS = (
    ("dei", "EntityCommonStockSharesOutstanding"),
    ("us-gaap", "CommonStockSharesOutstanding"),
    ("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
    ("us-gaap", "WeightedAverageNumberOfSharesOutstandingBasic"),
)
_FACT_KEYS = ("start", "end", "val", "form", "filed", "accn")


def slim_facts(raw: dict[str, Any]) -> dict[str, Any]:
    """The part of a company facts file the cache keeps (see the module docstring)."""
    facts: dict[str, dict[str, dict[str, list[dict[str, Any]]]]] = {}
    for taxonomy, concepts in (raw.get("facts") or {}).items():
        for concept, body in (concepts or {}).items():
            every_form = (taxonomy, concept) in SHARE_COUNT_CONCEPTS
            for unit, entries in ((body or {}).get("units") or {}).items():
                kept = [
                    {key: entry[key] for key in _FACT_KEYS if key in entry}
                    for entry in entries or []
                    if every_form or entry.get("form") in ANNUAL_FORMS
                ]
                if kept:
                    facts.setdefault(taxonomy, {}).setdefault(concept, {})[unit] = kept
    return {
        "cache_version": FACTS_CACHE_VERSION,
        "cik": raw.get("cik"),
        "entity": raw.get("entityName"),
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "facts": facts,
    }


class FactsStore:
    """Fetches and caches the ticker-to-CIK map and each company's facts."""

    def __init__(self, data_dir: str | Path = "data", client: SecClient | None = None) -> None:
        self.root = Path(data_dir) / EDGAR_DIR
        self._client = client
        self._ciks: dict[str, int] | None = None

    @property
    def client(self) -> SecClient:
        if self._client is None:
            self._client = SecClient()
            if self._client.is_default_user_agent:
                logger.warning(
                    "SEC asks for a real contact in the User-Agent and may block the default. "
                    'Set "edgar_user_agent": "Your Name your@email" in config.json.'
                )
        return self._client

    # ==================== Ticker -> CIK ====================

    def cik(self, ticker: str, use_cache: bool = True) -> int | None:
        """
        The SEC's company number for a ticker (Yahoo's spelling: BRK-B), or
        None for a company the SEC doesn't list: foreign listings, and
        companies that have since been delisted.
        """
        if self._ciks is None:
            self._ciks = self._load_ciks(use_cache)
        return self._ciks.get(ticker.upper())

    def _load_ciks(self, use_cache: bool) -> dict[str, int]:
        path = self.root / "company_tickers.json"
        cached = _read_json(path)
        if use_cache and cached is not None and _is_fresh(path):
            return _cik_map(cached)
        try:
            data = self.client.get(COMPANY_TICKERS_URL).json()
            ciks = _cik_map(data)
            if not ciks:
                raise ValueError("no tickers in the SEC's list")
            atomic_write_text(path, json.dumps(data))
            return ciks
        except Exception as e:
            if cached is not None:
                logger.warning(f"Could not refresh the SEC ticker list ({e}); using the cached one")
                return _cik_map(cached)
            raise ValueError(f"Could not load the SEC ticker list: {e}") from e

    # ==================== Company facts ====================

    def facts_path(self, cik: int) -> Path:
        return self.root / "facts" / f"CIK{cik:010d}.json.gz"

    def company_facts(self, ticker: str, use_cache: bool = True) -> dict[str, Any] | None:
        """
        A company's slimmed facts (`slim_facts`), or None when the SEC has no
        such ticker or no XBRL facts for it. A failed refresh falls back to
        the cached file, however old.
        """
        cik = self.cik(ticker, use_cache)
        if cik is None:
            return None
        path = self.facts_path(cik)
        cached = _read_gzip_json(path)
        if cached is not None and cached.get("cache_version") != FACTS_CACHE_VERSION:
            cached = None
        if use_cache and cached is not None and _is_fresh(path):
            return cached
        try:
            slim = slim_facts(self.client.get(COMPANY_FACTS_URL.format(cik=cik)).json())
        except Exception as e:
            if cached is not None:
                logger.warning(f"Could not refresh SEC facts for {ticker} ({e}); using the cache")
                return cached
            logger.warning(f"No SEC facts for {ticker} (CIK {cik}): {e}")
            return None
        text = json.dumps(slim, separators=(",", ":"))

        def write(tmp: Path) -> None:
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                f.write(text)

        atomic_write(path, write)
        return slim


def _cik_map(data: Any) -> dict[str, int]:
    """{"0": {"cik_str": 320193, "ticker": "AAPL", ...}, ...} -> {"AAPL": 320193}."""
    rows = data.values() if isinstance(data, dict) else data if isinstance(data, list) else []
    ciks: dict[str, int] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("ticker") and row.get("cik_str") is not None:
            # The SEC lists a company's main ticker first; later rows don't replace it
            ciks.setdefault(str(row["ticker"]).upper(), int(row["cik_str"]))
    return ciks


def _is_fresh(path: Path) -> bool:
    ttl_hours = (get_config().cache_ttl_hours or {}).get(TTL_RESOURCE, 0)
    if ttl_hours <= 0:
        return True
    return (datetime.now().timestamp() - path.stat().st_mtime) / 3600 < ttl_hours


def _read_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"Unreadable cache file {path}: {e}")
        return None


def _read_gzip_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, OSError, EOFError) as e:
        logger.warning(f"Unreadable cache file {path}: {e}")
        return None
