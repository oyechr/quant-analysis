"""
SEC EDGAR: a paced client, the XBRL company facts, and annual statements
rebuilt from them as they were known on any past date. (`render` is
imported where it is used: it pulls in the vetting package, which imports
the 13F source, which imports this package's client.)
"""

from .client import SecClient
from .facts import ANNUAL_FORMS, PREDECESSOR_CIKS, FactsStore, merge_facts, slim_facts
from .statements import (
    FiledStatements,
    ShareCount,
    shares_as_of,
    split_events,
    split_factor,
    statements_as_of,
)

__all__ = [
    "ANNUAL_FORMS",
    "PREDECESSOR_CIKS",
    "FactsStore",
    "FiledStatements",
    "SecClient",
    "ShareCount",
    "merge_facts",
    "shares_as_of",
    "slim_facts",
    "split_events",
    "split_factor",
    "statements_as_of",
]
