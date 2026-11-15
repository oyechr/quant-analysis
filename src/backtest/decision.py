"""
The Decision Rule

Applies the rule in docs/ROADMAP.md (Phase 8, "Decision rule"), which was
fixed before any results were seen, to the fundamentals backtest's
observations. Nothing here is fitted to the data.

Primary statistic: the sector-neutral rank IC against the 1-month forward
return, mean over months, with a 95% interval.

    confirmed       the interval is above zero, and the mean is positive in
                    both halves of the window
    contradicted    the interval is below zero
    not confirmed   anything else

A measure that is not confirmed keeps its weight only with published
out-of-sample support (`Measure.supported`, decided beforehand). A candidate,
which has that support and no weight yet, is added unless contradicted. A red flag
keeps its role unless flagged stocks did significantly better than the
others over the next 12 months.
"""

from collections.abc import Sequence
from typing import Any

import pandas as pd

from ..scoring.config import SignalThresholds
from .point_in_time import (
    CANDIDATE,
    FLAG_LABELS,
    GROUP_LABELS,
    MEASURES,
    SUB_SCORE,
    Measure,
)
from .stats import band_table, mean_ci, rank_ic

PRIMARY_HORIZON = 1  # months
FLAG_HORIZON = 12  # months; the longest tested horizon when 12 isn't among them
MIN_FLAGGED = 5  # flagged, and unflagged, stocks needed in a month to compare them

CONFIRMED, CONTRADICTED, NOT_CONFIRMED, NO_DATA = (
    "confirmed",
    "contradicted",
    "not confirmed",
    "no data",
)


def outcome(ci: dict[str, Any] | None, first_half: float | None, second_half: float | None) -> str:
    """The rule's three states, from the primary IC and its mean in each half of the window."""
    if ci is None:
        return NO_DATA
    if ci["high"] < 0:
        return CONTRADICTED
    if first_half is None or second_half is None:
        return NOT_CONFIRMED
    if ci["low"] > 0 and first_half > 0 and second_half > 0:
        return CONFIRMED
    return NOT_CONFIRMED


def action(measure: Measure, state: str) -> str:
    """What the rule says happens to a measure in that state."""
    if state == NO_DATA:
        return ""
    if measure.group == SUB_SCORE:
        return ""  # the curve check: the decision is on the raw measure
    if measure.group == CANDIDATE:
        # The standard of the supported measures: in, unless our sample speaks against it
        if state == CONTRADICTED:
            return "not added"
        return "added in Phase 9" + ("" if state == CONFIRMED else " (not confirmed in our sample)")
    if measure.supported is None:  # dimensions and composites: the state is the result
        return ""
    if state == CONTRADICTED:
        return "weight zero"
    if state == CONFIRMED:
        return "keeps its weight" + ("" if measure.supported else " (in our sample only)")
    if measure.supported:
        return "keeps its weight (not confirmed in our sample)"
    return "weight zero (no published support)"


def half_means(monthly: pd.Series) -> tuple[float | None, float | None]:
    """The mean of a monthly series in the first and in the second half of its months."""
    ordered = monthly.sort_index()
    middle = len(ordered) // 2
    halves = (ordered.iloc[:middle].dropna(), ordered.iloc[middle:].dropna())
    first, second = (float(half.mean()) if len(half) else None for half in halves)
    return first, second


def measure_rows(obs: pd.DataFrame, horizons: Sequence[int]) -> list[dict[str, Any]]:
    """
    One row per tested measure: the sector-neutral IC at each horizon, the
    plain and the beta-adjusted IC at the primary one, the two halves, and
    the outcome under the rule. ICs are of `sign * value`, so a positive IC
    always means the measure worked the way the scorer uses it.
    """
    primary = PRIMARY_HORIZON if PRIMARY_HORIZON in horizons else min(horizons)
    months = obs["month"].nunique()
    rows: list[dict[str, Any]] = []
    for measure in MEASURES:
        if measure.key not in obs:
            continue
        values = pd.to_numeric(obs[measure.key], errors="coerce") * measure.sign
        if not values.notna().any():
            continue
        frame = obs.assign(_signal=values)
        by_horizon: dict[str, dict[str, Any] | None] = {}
        first = second = None
        for h in horizons:
            monthly = rank_ic(frame, "_signal", f"ret_{h}m", within_sector=True)
            by_horizon[f"{h}m"] = mean_ci(monthly, h - 1)
            if h == primary:
                first, second = half_means(monthly)
        ci = by_horizon[f"{primary}m"]
        state = outcome(ci, first, second)
        rows.append(
            {
                "key": measure.key,
                "label": measure.label,
                "group": measure.group,
                "supported": measure.supported,
                "tickers_per_month": float(values.notna().sum()) / months if months else None,
                "ic": by_horizon,
                "first_half": first,
                "second_half": second,
                "plain": mean_ci(rank_ic(frame, "_signal", f"excess_{primary}m"), primary - 1),
                "beta_adjusted": mean_ci(
                    rank_ic(frame, "_signal", f"alpha_{primary}m"), primary - 1
                ),
                "outcome": state,
                "action": action(measure, state),
            }
        )
    return rows


def flat_share(obs: pd.DataFrame, column: str) -> float | None:
    """
    The share of a sub-score's observations on a flat part of its curve:
    those whose score is shared by observations with a different input.
    Only there can the sub-score's IC differ from the raw measure's.
    """
    source = f"{column}_input"
    if column not in obs or source not in obs:
        return None
    pairs = obs[[column, source]].apply(pd.to_numeric, errors="coerce").dropna().round(6)
    if pairs.empty:
        return None
    inputs_per_score = pairs.groupby(column)[source].transform("nunique")
    return float((inputs_per_score > 1).mean())


def curve_rows(obs: pd.DataFrame, measures: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each sub-score next to the raw measure its curve is applied to."""
    by_key = {row["key"]: row for row in measures}
    primary = f"{PRIMARY_HORIZON}m"
    rows: list[dict[str, Any]] = []
    for measure in MEASURES:
        if measure.group != SUB_SCORE or measure.key not in by_key:
            continue
        raw = by_key.get(measure.raw or "")
        rows.append(
            {
                "key": measure.key,
                "label": measure.label,
                "raw_label": raw["label"] if raw else None,
                "score_ic": (by_key[measure.key]["ic"] or {}).get(primary),
                "raw_ic": (raw["ic"] or {}).get(primary) if raw else None,
                "flat_share": flat_share(obs, measure.key),
            }
        )
    return rows


def flag_rows(obs: pd.DataFrame, horizons: Sequence[int]) -> list[dict[str, Any]]:
    """
    Each red flag: how often it was raised, and the forward return of flagged
    stocks minus that of the others in the same month, averaged over months.
    """
    horizon = FLAG_HORIZON if FLAG_HORIZON in horizons else max(horizons)
    returns = f"ret_{horizon}m"
    rows: list[dict[str, Any]] = []
    for column, label in FLAG_LABELS.items():
        if column not in obs or returns not in obs:
            continue
        data = obs[["month", column, returns]].dropna()
        if data.empty:
            continue
        flagged = data[column].astype(bool)
        raised = obs[column].dropna().astype(bool)
        by_month = (
            data.assign(_flagged=flagged)
            .groupby(["month", "_flagged"])[returns]
            .agg(["mean", "size"])
        )
        mean = by_month["mean"].unstack("_flagged").reindex(columns=[False, True])
        size = by_month["size"].unstack("_flagged").reindex(columns=[False, True]).fillna(0)
        enough = (size[True] >= MIN_FLAGGED) & (size[False] >= MIN_FLAGGED)
        ci = mean_ci((mean[True] - mean[False]).where(enough), horizon - 1)
        better = ci is not None and ci["low"] > 0
        rows.append(
            {
                "key": column,
                "label": label,
                "horizon": horizon,
                "share_flagged": float(raised.mean()) if len(raised) else None,
                "flagged_observations": int(flagged.sum()),
                "difference": ci,
                "outcome": "contradicted: flagged stocks did better"
                if better
                else "keeps its role",
            }
        )
    return rows


def summarize_fundamentals(
    obs: pd.DataFrame,
    horizons: Sequence[int],
    thresholds: SignalThresholds | None = None,
) -> dict[str, Any]:
    """The decision table, the curve check, the red flags and (with price scores) the bands."""
    measures = measure_rows(obs, horizons)
    states = {row["key"]: row["outcome"] for row in measures}
    summary: dict[str, Any] = {
        "primary_horizon": PRIMARY_HORIZON if PRIMARY_HORIZON in horizons else min(horizons),
        "groups": GROUP_LABELS,
        "measures": measures,
        "curves": curve_rows(obs, measures),
        "flags": flag_rows(obs, horizons),
        # The rule's last clause: with both contradicted, the composite stops driving actions
        "composite_drives_actions": not (
            states.get("fundamental") == CONTRADICTED and states.get("valuation") == CONTRADICTED
        ),
    }
    if "signal" in obs and obs["signal"].notna().any():
        summary["bands"] = band_table(obs, horizons, thresholds, "excess")
    return summary
