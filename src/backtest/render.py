"""
Rendering and saving for `quant backtest`
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from ..utils.files import atomic_write, atomic_write_text
from ..vetting.render import Section, Table, sections_to_markdown, sections_to_text
from .decision import CONFIRMED, CONTRADICTED, NO_DATA, NOT_CONFIRMED, summarize_fundamentals
from .engine import BacktestResult
from .fundamentals import FundamentalsResult, members_without_filings
from .point_in_time import SUB_SCORE
from .stats import summarize

SIGNAL_LABELS = {
    "composite": "Composite (price-only)",
    "technical": "Technical score",
    "risk": "Risk score",
    "momentum": "Momentum 12-1",
    "low_vol": "Low volatility",
}

CAVEATS = [
    "Fundamental and valuation scores are not tested: Yahoo's statements are restated "
    "and undated, so they can't be used as of a past date. The composite here is the "
    "technical and risk dimensions only, put in the preset's score bands (Strong to Poor).",
    "Survivorship bias: the universe is today's constituents, so companies that were "
    "dropped or delisted along the way are missing. This flatters every signal a little.",
    "Trades at the signal day's close with no costs; returns include dividends.",
    "Overlapping 3- and 6-month windows: intervals use Newey-West errors, but a few "
    "years of months is still a small sample.",
]


def backtest_to_dict(result: BacktestResult) -> dict[str, Any]:
    obs = result.observations
    return {
        "meta": {
            "universe": result.universe,
            "preset": result.preset,
            "years": result.years,
            "horizons": list(result.horizons),
            "first_month": result.months[0] if result.months else None,
            "last_month": result.months[-1] if result.months else None,
            "tickers": result.tickers,
            "observations": len(obs),
            "generated_at": result.generated_at,
        },
        "summary": summarize(obs, result.horizons) if not obs.empty else None,
        "errors": result.errors,
    }


def build_sections(data: dict[str, Any]) -> list[Section]:
    meta = data["meta"]
    horizons = [f"{h}m" for h in meta["horizons"]]
    sections = [
        Section(
            f"BACKTEST  {meta['universe']}  {meta['first_month']} to {meta['last_month']}",
            [
                f"{meta['tickers']} tickers, {meta['observations']} ticker-months, "
                f"preset {meta['preset']}",
                "Returns are relative to each ticker's home benchmark; "
                "* marks a 95% interval that excludes zero",
            ],
        )
    ]
    summary = (data.get("summary") or {}).get("excess")
    if not summary:
        sections.append(Section("RESULTS", ["No observations: check the errors below."]))
    else:

        def table(stat: str, fmt, kind: str = "excess") -> Table:
            signals = data["summary"][kind]["signals"]
            rows = [
                [SIGNAL_LABELS.get(name, name), *(fmt(by_h[h][stat]) for h in horizons)]
                for name, by_h in signals.items()
            ]
            return Table(["Signal", *horizons], rows)

        sections += [
            Section(
                "RANK IC (Spearman, mean over months)",
                [table("ic", lambda ci: _ci(ci, "{:+.3f}"))],
            ),
            Section(
                "QUINTILE SPREAD (top fifth minus bottom fifth)",
                [table("spread", lambda ci: _ci(ci, "{:+.1%}"))],
            ),
            Section(
                "HIT RATE (months the top fifth beat the bottom fifth)",
                [table("hit_rate", lambda ci: _ci(ci, "{:.0%}", centre=0.5))],
            ),
        ]
        if "alpha" in data["summary"]:
            sections.append(
                Section(
                    "BETA-ADJUSTED (returns net of each stock's beta x benchmark)",
                    [
                        "Rank IC",
                        table("ic", lambda ci: _ci(ci, "{:+.3f}"), "alpha"),
                        "",
                        "Quintile spread",
                        table("spread", lambda ci: _ci(ci, "{:+.1%}"), "alpha"),
                        "",
                        "Where this differs from the tables above, the signal mostly picks",
                        "stocks that move more or less than the market, not better ones.",
                    ],
                )
            )
        sections += [
            Section(
                "SCORE BANDS (price-only composite)",
                [
                    Table(
                        ["Band", "Score", "Share", *horizons],
                        [_band_row(row, horizons) for row in summary["bands"]],
                        "llr" + "r" * len(horizons),
                    ),
                    "",
                    "Each cell: mean return vs benchmark per month, then the share of",
                    "ticker-months that beat it. Bands that forecast returns would rise from",
                    "Poor to Strong.",
                ],
            ),
        ]

    notes: list[str | Table] = list(CAVEATS)
    if data.get("errors"):
        failed = [f"{t} ({e})" for t, e in data["errors"].items()]
        notes.append(f"Not tested: {', '.join(failed[:10])}{' ...' if len(failed) > 10 else ''}")
    sections.append(Section("CAVEATS", notes))
    return sections


# ==================== The fundamentals backtest ====================

FUNDAMENTALS_CAVEATS = [
    "US large caps over one stretch of years, the most analysed market there is: a measure "
    "that fails here has not been shown useless in Oslo small caps.",
    "Annual figures only, so a signal is up to 15 months old. Sectors are today's (Yahoo).",
    "Not tested, for lack of a free point-in-time source: PEG, the earnings-beat rate, the "
    "DCF, dividend sustainability and Beneish. The valuation dimension here is the P/E and "
    "the FCF yield only.",
    "Trades at the signal day's close with no costs; returns include dividends.",
    "About 35 rows are tested, so one can be confirmed by chance; the both-halves condition "
    "is the guard.",
]
SURVIVOR_CAVEAT = (
    "Survivorship bias: the universe is today's list in every month, so companies that "
    "left along the way are missing and the ones that grew into it are in from the start. "
    "No decision comes from this run; use sp500, which has its change log."
)
FORMER_MEMBER_CAVEAT = (
    "Former members with no prices at Yahoo (acquired, bankrupt, renamed) are missing; see "
    "the coverage table. That still flatters low-quality and distressed stocks."
)


def fundamentals_to_dict(result: FundamentalsResult) -> dict[str, Any]:
    obs = result.observations
    checks = result.cap_checks
    return {
        "meta": {
            "kind": "fundamentals",
            "universe": result.universe,
            "as_it_was": result.as_it_was,
            "preset": result.preset,
            "years": result.years,
            "horizons": list(result.horizons),
            "first_month": result.months[0] if result.months else None,
            "last_month": result.months[-1] if result.months else None,
            "tickers": result.tickers,
            "observations": len(obs),
            "benchmark": result.benchmark,
            "price_scores": result.price_scores,
            "generated_at": result.generated_at,
        },
        "summary": summarize_fundamentals(obs, result.horizons) if not obs.empty else None,
        "coverage": result.coverage,
        "without_filings": members_without_filings(obs),
        "index_changes": {
            "per_year": {str(year): count for year, count in result.changes_per_year.items()},
            "unmatched": result.unmatched_changes,
        },
        "market_cap_check": {
            "ok": sum(1 for state, _ in checks.values() if state == "ok"),
            "unchecked": sorted(t for t, (state, _) in checks.items() if state == "unchecked"),
            "no_share_count": sorted(
                t for t, (state, _) in checks.items() if state == "no share count"
            ),
            "mismatch": {
                t: ratio for t, (state, ratio) in sorted(checks.items()) if state == "mismatch"
            },
        },
        "notes": result.notes,
        "errors": result.errors,
    }


def build_fundamentals_sections(data: dict[str, Any]) -> list[Section]:
    meta = data["meta"]
    horizons = [f"{h}m" for h in meta["horizons"]]
    membership = "members as they were each month" if meta["as_it_was"] else "today's list"
    sections = [
        Section(
            f"FUNDAMENTALS BACKTEST  {meta['universe']}  "
            f"{meta['first_month']} to {meta['last_month']}",
            [
                f"{meta['tickers']} tickers ({membership}), {meta['observations']} "
                f"ticker-months, preset {meta['preset']}, benchmark {meta['benchmark']}",
                "Signals from the annual reports filed with the SEC by each month-end; "
                "* marks a 95% interval that excludes zero",
                *data.get("notes", []),
            ],
        )
    ]
    summary = data.get("summary")
    if not summary:
        sections.append(Section("RESULTS", ["No observations: check the errors below."]))
    else:
        sections += _result_sections(summary, horizons)

    sections.append(_coverage_section(data))
    notes: list[str | Table] = [
        FORMER_MEMBER_CAVEAT if meta["as_it_was"] else SURVIVOR_CAVEAT,
        *FUNDAMENTALS_CAVEATS,
    ]
    if not meta["price_scores"]:
        notes.append(
            "The technical and risk scores and the composite of all four dimensions are "
            "left out; add --price-scores to test them on the same universe and window."
        )
    if data.get("errors"):
        failed = [f"{t} ({e})" for t, e in data["errors"].items()]
        notes.append(
            f"Not tested ({len(failed)}): {', '.join(failed[:10])}"
            f"{' ...' if len(failed) > 10 else ''}"
        )
    sections.append(Section("CAVEATS", notes))
    return sections


def _result_sections(summary: dict[str, Any], horizons: list[str]) -> list[Section]:
    primary = f"{summary['primary_horizon']}m"
    every = summary["measures"]
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in every:
        groups.setdefault(row["group"], []).append(row)

    decision: list[str | Table] = [
        f"Rank IC within sector against the {primary} forward return, mean over months. "
        "Positive: the measure worked the way the scorer uses it.",
    ]
    for group, rows in groups.items():
        decision += [
            "",
            summary["groups"].get(group, group),
            Table(
                ["Measure", f"IC {primary}", "1st half", "2nd half", "Outcome", "Under the rule"],
                [
                    [
                        row["label"],
                        _ci(row["ic"].get(primary), "{:+.3f}"),
                        _number(row["first_half"]),
                        _number(row["second_half"]),
                        row["outcome"],
                        row["action"],
                    ]
                    for row in rows
                ],
                "lrrrll",
            ),
        ]
    if not summary["composite_drives_actions"]:
        decision += [
            "",
            "Both the fundamental and the valuation dimension are contradicted: under the "
            "rule the composite stops driving actions.",
        ]

    sections = [
        _verdict_section(summary, primary),
        Section("DECISION TABLE (the rule in docs/ROADMAP.md)", decision),
        Section(
            f"OTHER VIEWS OF THE {primary.upper()} IC",
            [
                Table(
                    ["Measure", "Within sector", "Whole market", "Beta-adjusted", "Tickers"],
                    [
                        [
                            row["label"],
                            _ci(row["ic"].get(primary), "{:+.3f}"),
                            _ci(row["plain"], "{:+.3f}"),
                            _ci(row["beta_adjusted"], "{:+.3f}"),
                            f"{row['tickers_per_month']:.0f}"
                            if row["tickers_per_month"] is not None
                            else "",
                        ]
                        for row in every
                    ],
                ),
                "",
                "Whole market: ranked across all sectors, so it also counts picking the",
                "better sector. Tickers: the average number with a value in a month.",
            ],
        ),
        Section(
            "LONGER HORIZONS (IC within sector; description only, the windows overlap)",
            [
                Table(
                    ["Measure", *horizons],
                    [
                        [row["label"], *(_ci(row["ic"].get(h), "{:+.3f}") for h in horizons)]
                        for row in every
                    ],
                )
            ],
        ),
    ]
    if summary["curves"]:
        sections.append(
            Section(
                "CURVE CHECK (each sub-score against the measure it is built on)",
                [
                    Table(
                        ["Sub-score", "Its IC", "Raw measure", "Raw IC", "On a flat part"],
                        [
                            [
                                row["label"],
                                _ci(row["score_ic"], "{:+.3f}"),
                                row["raw_label"] or "",
                                _ci(row["raw_ic"], "{:+.3f}"),
                                f"{row['flat_share']:.0%}"
                                if row["flat_share"] is not None
                                else "n/a",
                            ]
                            for row in summary["curves"]
                        ],
                        "lrlrr",
                    ),
                    "",
                    "A rank IC is the same for any rising curve, so the two differ only where",
                    "the curve is flat (the last column) or runs the other way.",
                ],
            )
        )
    if summary["flags"]:
        horizon = summary["flags"][0]["horizon"]
        sections.append(
            Section(
                f"RED FLAGS ({horizon}-month return of flagged stocks minus the others)",
                [
                    Table(
                        ["Flag", "Flagged", "Difference", "Outcome"],
                        [
                            [
                                row["label"],
                                f"{row['share_flagged']:.1%}"
                                if row["share_flagged"] is not None
                                else "",
                                _ci(row["difference"], "{:+.1%}"),
                                row["outcome"],
                            ]
                            for row in summary["flags"]
                        ],
                        "lrrl",
                    ),
                    "",
                    "A flag loses its role only if flagged stocks did significantly better.",
                    "The companies that failed are missing, so a flag can't be shown harmless.",
                ],
            )
        )
    if summary.get("bands"):
        sections.append(
            Section(
                "SCORE BANDS (composite of all four dimensions)",
                [
                    Table(
                        ["Band", "Score", "Share", *horizons],
                        [_band_row(row, horizons) for row in summary["bands"]],
                        "llr" + "r" * len(horizons),
                    ),
                    "",
                    "Each cell: mean return vs benchmark per month, then the share of",
                    "ticker-months that beat it.",
                ],
            )
        )
    return sections


def _verdict_section(summary: dict[str, Any], primary: str) -> Section:
    """The outcomes in a few lines; sub-scores are left to the curve check."""
    judged = [row for row in summary["measures"] if row["group"] != SUB_SCORE]

    def names(rows: list[dict[str, Any]]) -> str:
        return ", ".join(row["label"] for row in rows) or "none"

    def having(state: str) -> list[dict[str, Any]]:
        return [row for row in judged if row["outcome"] == state]

    confirmed, contradicted = having(CONFIRMED), having(CONTRADICTED)
    open_rows = having(NOT_CONFIRMED)
    kept = [row for row in open_rows if row["action"].startswith("keeps")]
    dropped = [row for row in open_rows if row["action"].startswith("weight zero")]
    other = [row for row in open_rows if row not in kept and row not in dropped]
    blocks: list[str | Table] = [
        f"Confirmed ({len(confirmed)}): {names(confirmed)}",
        f"Contradicted ({len(contradicted)}): {names(contradicted)}",
        f"Not confirmed ({len(open_rows)}), on the {primary} return within sectors:",
        f"  weight kept on published support ({len(kept)}): {names(kept)}",
        f"  weight zero, no published support ({len(dropped)}): {names(dropped)}",
        f"  candidates and composites ({len(other)}): {names(other)}",
    ]
    no_data = having(NO_DATA)
    if no_data:
        blocks.append(f"No data ({len(no_data)}): {names(no_data)}")
    better = [row for row in summary["flags"] if row["outcome"].startswith("contradicted")]
    if summary["flags"]:
        blocks.append(
            f"Red flags: {names(better)} did better when flagged"
            if better
            else "Red flags: all keep their role"
        )
    if not summary["composite_drives_actions"]:
        blocks.append("The composite stops driving actions (both dimensions contradicted).")
    return Section("VERDICT", blocks)


def _coverage_section(data: dict[str, Any]) -> Section:
    changes = (data.get("index_changes") or {}).get("per_year") or {}
    blocks: list[str | Table] = [
        Table(
            ["Year", "Members", "With prices", "With filings", "Missing", "Index changes"],
            [
                [
                    str(row["year"]),
                    str(row["members"]),
                    str(row["with_prices"]),
                    str(row["with_filings"]),
                    str(row["missing"]),
                    str(changes.get(str(row["year"]), "")),
                ]
                for row in data.get("coverage") or []
            ],
            "lrrrrr",
        ),
        "",
        "Members: everyone in the universe at some month-end of the year. Missing: no prices.",
    ]
    unmatched = (data.get("index_changes") or {}).get("unmatched")
    if unmatched:
        blocks.append(
            f"{len(unmatched)} additions or removals in the window didn't fit the list when "
            f"undone (mostly tickers renamed since): {', '.join(unmatched)}"
        )
    without = data.get("without_filings") or {}
    if without:
        shown = [f"{ticker} ({months})" for ticker, months in list(without.items())[:25]]
        blocks += [
            "",
            f"{len(without)} members had prices but no annual report in use for 12 or more "
            "months (filings under an earlier SEC number, or no 10-K): "
            f"{', '.join(shown)}{' ...' if len(without) > 25 else ''}",
        ]
    check = data.get("market_cap_check") or {}
    mismatch = check.get("mismatch") or {}
    blocks += [
        "",
        f"Market cap check against Yahoo: {check.get('ok', 0)} within 15%, "
        f"{len(mismatch)} outside, {len(check.get('no_share_count') or [])} without a share "
        f"count, {len(check.get('unchecked') or [])} unchecked.",
    ]
    if mismatch:
        shown = [f"{t} ({ratio:.2f}x)" for t, ratio in list(mismatch.items())[:20]]
        blocks.append(
            "Outside, so without the measures built on market cap: "
            f"{', '.join(shown)}{' ...' if len(mismatch) > 20 else ''}"
        )
    return Section("COVERAGE", blocks)


def _number(value: float | None) -> str:
    return f"{value:+.3f}" if value is not None else "n/a"


def _sections(data: dict[str, Any]) -> list[Section]:
    if data["meta"].get("kind") == "fundamentals":
        return build_fundamentals_sections(data)
    return build_sections(data)


def render_text(data: dict[str, Any]) -> str:
    return sections_to_text(_sections(data))


def render_markdown(data: dict[str, Any]) -> str:
    return sections_to_markdown(_sections(data))


def save_backtest(result: BacktestResult, data: dict[str, Any], output_dir: str) -> list[Path]:
    """Summary (JSON, Markdown) and every observation (CSV) under <output_dir>/_backtests/."""
    out = Path(output_dir) / "_backtests"
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    kind = "fundamentals" if isinstance(result, FundamentalsResult) else "backtest"
    base = out / f"{kind}_{_slug(result.universe)}_{result.years}y_{stamp}"
    paths = [base.with_suffix(".json"), base.with_suffix(".md"), Path(f"{base}_observations.csv")]
    atomic_write_text(paths[0], json.dumps(data, indent=2, default=str))
    atomic_write_text(paths[1], render_markdown(data))
    atomic_write(paths[2], lambda tmp: result.observations.to_csv(tmp, index=False))
    return paths


def _ci(ci: dict[str, Any] | None, fmt: str, centre: float = 0.0) -> str:
    if not ci:
        return "n/a"
    star = "*" if ci["low"] > centre or ci["high"] < centre else " "
    return f"{fmt.format(ci['mean'])} [{fmt.format(ci['low'])}, {fmt.format(ci['high'])}]{star}"


def _band_row(row: dict[str, Any], horizons: list[str]) -> list[str]:
    cells = [row["band"], row["range"], f"{row['share']:.0%}" if row["share"] is not None else ""]
    for h in horizons:
        cell = row[h]
        mean = cell["mean"]
        if mean is None:
            cells.append("n/a")
            continue
        star = "*" if mean["low"] > 0 or mean["high"] < 0 else " "
        cells.append(f"{mean['mean']:+.1%}{star} ({cell['beat']:.0%})")
    return cells


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-") or "custom"
