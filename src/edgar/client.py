"""
SEC EDGAR HTTP client

One paced, retrying session for every request to sec.gov: the 13F filings
(`discovery/sources/edgar_13f.py`) and the XBRL company facts (`facts.py`).
SEC allows 10 requests a second and asks for a User-Agent with a name and
contact (`edgar_user_agent` in config.json); it may block the placeholder.
"""

import threading
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from ..config import DEFAULT_EDGAR_USER_AGENT, get_config

# Polite pacing (SEC allows 10 requests/second) and retries for 429/5xx
MIN_REQUEST_INTERVAL = 0.12
RETRY = Retry(
    total=3,
    backoff_factor=1.0,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    respect_retry_after_header=True,
)
TIMEOUT_SECONDS = 30


class SecClient:
    """A paced GET session for sec.gov, safe to share between threads."""

    def __init__(self, user_agent: str | None = None) -> None:
        self.user_agent = user_agent or get_config().edgar_user_agent
        self.is_default_user_agent = self.user_agent == DEFAULT_EDGAR_USER_AGENT
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": self.user_agent, "Accept": "application/json"})
        self.session.mount("https://", HTTPAdapter(max_retries=RETRY))
        self._lock = threading.Lock()
        self._last_request_time = 0.0

    def _pace(self) -> None:
        with self._lock:
            wait = MIN_REQUEST_INTERVAL - (time.monotonic() - self._last_request_time)
            if wait > 0:
                time.sleep(wait)
            self._last_request_time = time.monotonic()

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        """A paced GET, retried on 429 and 5xx; raises for any other error status."""
        self._pace()
        response = self.session.get(url, timeout=TIMEOUT_SECONDS, **kwargs)
        response.raise_for_status()
        return response
