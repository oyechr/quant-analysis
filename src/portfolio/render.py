"""
Rendering for `quant review`

Leads with the action table (one row per holding; Review and Trim first, since
they don't rest on the score, and score-driven actions marked *), then the
portfolio-level view, then details for every holding whose action isn't Hold. Works from
`PortfolioReview.to_dict()` and reuses the vet renderer's layout.
"""

from typing import Any

from ..vetting.render import (
    Block,
    Section,
    Table,
    sections_to_markdown,
    sections_to_text,
)
from .tax import HARVEST_NOTES, NOT_WORTH_IT

REASON_WIDTH = 60
TOP_PAIRS = 8

# Under a table with score-driven rows (Exit, Add, new names): see scoring.bands
SCORE_ACTION_NOTE = "* From the score alone: a summary of quality, price and risk, not a forecast."

CAVEATS = [
    "Rule-based suggestions from free Yahoo data, not advice.",
    "Taxes are ignored apart from the AF/ASK note, the AF harvest line and the ASK placement "
    "line; selling outside an ASK realizes gains.",
    "Risk, beta and correlations use two years of weekly returns in the base currency.",
    "Factor tilts describe the stocks held (weighted medians); they are not regression loadings.",
    "DCF limits from `quant vet` apply (cyclicals at a capex peak look expensive).",
]


def build_sections(data: dict[str, Any]) -> list[Section]:
    return [
        _summary_section(data),
        _portfolio_section(data),
        _details_section(data),
        _notes_section(data),
    ]


def render_text(data: dict[str, Any]) -> str:
    return sections_to_text(build_sections(data))


def render_markdown(data: dict[str, Any]) -> str:
    return sections_to_markdown(build_sections(data))


# ==================== Sections ====================


def _summary_section(data: dict[str, Any]) -> Section:
    summary = data.get("summary") or {}
    ccy = data.get("base_currency") or ""
    actions = summary.get("actions") or {}
    title = f"PORTFOLIO REVIEW  {summary.get('holdings', 0)} holdings, preset {data.get('preset')}"
    blocks: list[Block] = [
        "  ".join(f"{action.upper()} {n}" for action, n in actions.items()),
        f"Value {_money(summary.get('total_value'), ccy)}"
        + (
            f"   Gain {_pct(summary.get('gain_pct'))}"
            if summary.get("gain_pct") is not None
            else ""
        )
        + (
            f"   Weighted score {summary['weighted_score']:.0f}"
            if summary.get("weighted_score") is not None
            else ""
        ),
        "",
    ]
    rows = []
    for h in data.get("holdings") or []:
        checked = h["action"] != "Check"
        verdict = ((h.get("verdict") or {}).get("call") or "") if checked else ""
        if h.get("is_fund") and checked:
            verdict = "(fund)"
        rows.append(
            [
                h["ticker"],
                h["action"].upper() + ("*" if h.get("from_score") else ""),
                _share(h.get("weight")),
                _share(h.get("risk_share")),
                _share(h.get("target_weight")),
                _pct(h.get("gain_pct"), 0),
                f"{h['score']:.0f}" if h.get("score") is not None and checked else "",
                verdict,
                _short((h.get("reasons") or [""])[0]),
            ]
        )
    blocks.append(
        Table(
            [
                "Ticker",
                "Action",
                "Weight",
                "Risk",
                "Target",
                "Gain",
                "Score",
                "Verdict",
                "Main reason",
            ],
            rows,
            "llrrrrrll",
        )
    )
    if any(h.get("from_score") for h in data.get("holdings") or []):
        blocks.append(SCORE_ACTION_NOTE)
    return Section(title, blocks)


def _portfolio_section(data: dict[str, Any]) -> Section:
    summary = data.get("summary") or {}
    exposure = summary.get("exposure") or {}
    blocks: list[Block] = []

    risk = []
    if exposure.get("volatility") is not None:
        risk.append(f"Volatility {exposure['volatility']:.1%}/yr")
    betas = [b for b in exposure.get("betas") or [] if b.get("beta") is not None]
    if betas:
        risk.append("Beta " + ", ".join(f"{b['beta']:.2f} vs {b['benchmark']}" for b in betas))
    if exposure.get("effective_positions") is not None:
        line = f"Effective positions {exposure['effective_positions']:.0f}"
        if exposure.get("effective_risk_positions") is not None:
            line += f" (by risk {exposure['effective_risk_positions']:.0f})"
        risk.append(line)
    if risk:
        blocks.append("   ".join(risk))

    facts = []
    if exposure.get("top5") is not None:
        facts.append(f"Top 5 {exposure['top5']:.0%}, top 10 {exposure['top10']:.0%}")
    largest = summary.get("largest") or {}
    if largest.get("weight") is not None:
        facts.append(f"Largest {largest['ticker']} {largest['weight']:.1%}")
    if summary.get("diversification_score") is not None:
        facts.append(
            f"Diversification {summary['diversification_score']}/100 "
            f"(average correlation {summary.get('average_correlation', 0):.2f})"
        )
    if facts:
        blocks.append("   ".join(facts))

    for flag in summary.get("concentration_flags") or []:
        blocks.append(f"!  {flag}")
    small = summary.get("small_positions") or []
    if small:
        listed = ", ".join(f"{s['ticker']} {s['weight']:.1%}" for s in small)
        blocks.append(
            f"Small (under {summary.get('min_position', 0):.0%}): {listed}; top up or consolidate"
        )
    harvests = [h for h in summary.get("harvest") or [] if h.get("verdict") != NOT_WORTH_IT]
    if harvests:
        listed = ", ".join(f"{h['ticker']} {h['net']:,.0f}" for h in harvests)
        blocks.append(
            f"Tax-loss harvest in AF (net after costs, {data.get('base_currency')}): {listed}; "
            "see quant harvest"
        )
    placements = [p for p in summary.get("placement") or [] if p.get("verdict") != NOT_WORTH_IT]
    if placements:
        listed = ", ".join(_placement_item(p) for p in placements)
        blocks.append(
            f"Cheaper in ASK (AF tax a year deferred, {data.get('base_currency')}): {listed}; "
            "moving is a sale in AF and a buy in ASK"
        )

    groups = [
        (label, exposure.get(key) or [])
        for label, key in (
            ("By sector", "by_sector"),
            ("By country", "by_country"),
            ("By currency", "by_currency"),
        )
    ]
    if any(rows for _, rows in groups):
        blocks += ["", "Share of value / share of risk:"]
        blocks += [f"  {label}: {_groups(rows)}" for label, rows in groups if rows]

    factors = exposure.get("factors") or []
    if factors:
        blocks += ["", "Factor tilts (stocks only, weighted median):"]
        blocks.append(
            Table(
                ["Factor", "Measure", "Median", "Lowest", "Highest", "Coverage"],
                [
                    [
                        f["factor"],
                        _MEASURES.get(f["measure"], f["measure"]),
                        _factor_value(f["measure"], f.get("median")),
                        f"{f['low']['ticker']} {_factor_value(f['measure'], f['low']['value'])}",
                        f"{f['high']['ticker']} {_factor_value(f['measure'], f['high']['value'])}",
                        f"{f['coverage']:.0%}" if f.get("coverage") is not None else "",
                    ]
                    for f in factors
                ],
                "llrllr",
            )
        )
    dims = {k: v for k, v in (exposure.get("dimensions") or {}).items() if v is not None}
    if dims:
        blocks.append(
            "Vet dimensions (weighted, 50 = neutral): "
            + ", ".join(f"{name} {score:.0f}" for name, score in dims.items())
        )

    pairs = summary.get("correlated_pairs") or []
    if pairs:
        blocks += ["", f"Move together (weekly-return correlation >= 0.80), {len(pairs)} pair(s):"]
        blocks += [
            f"  {p['pair'][0]} / {p['pair'][1]}  {p['correlation']:.2f}" for p in pairs[:TOP_PAIRS]
        ]
        if len(pairs) > TOP_PAIRS:
            blocks.append(f"  ... and {len(pairs) - TOP_PAIRS} more (see --json)")

    if exposure.get("weeks"):
        note = (
            f"Risk numbers: {exposure['weeks']} weeks of {data.get('base_currency')} returns "
            f"to {exposure.get('end')}, covering {exposure.get('coverage', 0):.0%} of the value"
        )
        if exposure.get("shrinkage") is not None:
            note += f"; covariance shrinkage {exposure['shrinkage']:.2f}"
        blocks += ["", note]
    stale = exposure.get("stale") or []
    short = [t for t in exposure.get("excluded") or [] if t not in stale]
    if short:
        blocks.append("Too little history for the risk numbers: " + ", ".join(short))
    if stale:
        blocks.append(
            "Left out of the risk numbers, no recent price or a price that never moves "
            "(suspended, delisted or stale; check the ticker): " + ", ".join(stale)
        )
    return Section("PORTFOLIO", blocks or ["No holdings could be valued"])


def _details_section(data: dict[str, Any]) -> Section:
    flagged = [h for h in data.get("holdings") or [] if h["action"] != "Hold"]
    if not flagged:
        return Section("DETAILS", ["Every holding is a Hold"])
    blocks: list[Block] = []
    for h in flagged:
        accounts = ", ".join(h.get("accounts") or [])
        blocks.append(
            f"{h['action'].upper()}{'*' if h.get('from_score') else ''} {h['ticker']}  "
            f"{h.get('name') or ''}" + (f"  [{accounts}]" if accounts else "")
        )
        for reason in h.get("reasons") or []:
            blocks.append(f"  - {reason}")
        price = h.get("price")
        if price is not None:
            line = f"  Price {price:,.2f} {h.get('listing_currency') or ''}"
            if h.get("cost_basis"):
                line += f", cost {h['cost_basis']:,.2f} {h.get('cost_currency') or ''}"
            blocks.append(line)
        flip = (h.get("verdict") or {}).get("flip")
        if flip and flip.get("price") is not None:
            word = "at or below" if flip["direction"] == "up" else "at or above"
            blocks.append(
                f"  Band turns {flip['signal']} {word} {flip['price']:,.2f} "
                f"({_pct(flip.get('change_pct'))})"
            )
        flags = [f for f in h.get("red_flags") or [] if f.get("severity") in ("high", "medium")]
        if flags:
            blocks.append("  Red flags: " + "; ".join(f["title"] for f in flags))
        blocks.append("")
    blocks.append("For the full picture on one holding: quant vet TICKER")
    return Section("DETAILS", blocks)


def _notes_section(data: dict[str, Any]) -> Section:
    blocks: list[Block] = [_targets_note((data.get("summary") or {}).get("targets") or {})]
    blocks += CAVEATS
    unmapped = data.get("unmapped") or []
    if unmapped:
        blocks.append(
            f"No ticker for {len(unmapped)} name(s), left out: {', '.join(unmapped)}. "
            "Add them to portfolio/tickers.csv and rerun import-portfolio."
        )
    return Section("NOTES", blocks)


def _targets_note(notes: dict[str, Any]) -> str:
    """How the Target column was set, in one line."""
    if not notes:
        return "No targets (no price history)."
    limits = notes.get("limits") or {}
    text = (
        "Targets: equal risk contribution (each holding the same share of risk), "
        f"positions up to {limits.get('max_position', 0):.0%}, "
        f"sectors up to {limits.get('max_sector', 0):.0%}"
        + (f" (from {notes['source']})" if notes.get("source") else " (defaults)")
        + ". Exits get 0; Review holdings and short histories keep their weight"
    )
    if notes.get("fixed"):
        text += "; fixed: " + ", ".join(notes["fixed"])
    if notes.get("core"):
        cap = notes.get("core_max")
        text += f"; core fund {notes['core']} keeps its weight, " + (
            f"bought up to {cap:.0%}" if cap is not None else "with no position cap"
        )
    if notes.get("capped"):
        text += "; capped: " + ", ".join(notes["capped"])
    if notes.get("unallocated", 0) > 0.0005:
        text += f"; {notes['unallocated']:.1%} unallocated (every holding at its cap)"
    return text + "."


# ==================== Formatting ====================


_MEASURES = {
    "earnings_yield": "earnings yield",
    "roe": "ROE",
    "momentum": "12-1 month return",
    "volatility": "volatility",
}


def _groups(rows: list[dict[str, Any]], limit: int = 6) -> str:
    """'Energy 20%/31%, ...': value weight / risk share (risk left out when unknown)."""
    parts = []
    for r in rows[:limit]:
        risk = f"/{r['risk']:.0%}" if r.get("risk") is not None else ""
        parts.append(f"{r['name']} {r['weight']:.0%}{risk}")
    return ", ".join(parts) + (", ..." if len(rows) > limit else "")


def _factor_value(measure: str, value: Any) -> str:
    if value is None:
        return ""
    return f"{float(value):+.1%}" if measure == "momentum" else f"{float(value):.1%}"


def _share(value: Any) -> str:
    return f"{float(value):.1%}" if value is not None else ""


def _pct(value: Any, decimals: int = 1) -> str:
    return f"{float(value):+.{decimals}f}%" if value is not None else ""


def _placement_item(p: dict[str, Any]) -> str:
    """'ABC 420/yr, pays back in 1.4 years' for the review's ASK line."""
    years = p.get("break_even_years")
    back = "a loss covers the move" if years is None else f"pays back in {years:.1f} years"
    return f"{p['ticker']} {p['yearly_saving']:,.0f}/yr, {back}"


def _money(value: Any, ccy: str) -> str:
    return f"{float(value):,.0f} {ccy}" if value is not None else "N/A"


def _short(text: str) -> str:
    return text if len(text) <= REASON_WIDTH else text[: REASON_WIDTH - 3] + "..."


# ==================== Rebalance proposal ====================

REBALANCE_CAVEATS = [
    "Rule-based suggestions from free Yahoo data, not advice.",
    "Costs are estimates: commission and currency exchange from [costs] in targets.toml "
    "(Nordnet's Mini price class by default; set yours). Spreads aren't included; prices "
    "are the latest close.",
    "Risk numbers use two years of weekly returns in the base currency.",
    "AF tax is 37.84% of the gain, and a loss deducts at the same rate from ordinary income "
    "in the year of the trade; the cost is Nordnet's NOK cost when imported (else at today's "
    "FX rate), with no shielding deduction (skjermingsfradrag).",
    "ASK eligibility is judged from Yahoo's headquarters country, which isn't always the domicile.",
]


def build_proposal_sections(data: dict[str, Any]) -> list[Section]:
    return [_trades_section(data), _before_after_section(data), _proposal_notes(data)]


def render_proposal_text(data: dict[str, Any]) -> str:
    return sections_to_text(build_proposal_sections(data))


def render_proposal_markdown(data: dict[str, Any]) -> str:
    return sections_to_markdown(build_proposal_sections(data))


def _trades_section(data: dict[str, Any]) -> Section:
    ccy = data.get("base_currency") or ""
    trades = data.get("trades") or []
    blocks: list[Block] = [proposal_headline(data), ""]
    if not trades:
        blocks.append("No trades: every holding is within its target and limits.")
        return Section("REBALANCE PROPOSAL", blocks)
    rows = [
        [
            t["side"].upper() + ("*" if t.get("from_score") else ""),
            t["ticker"] + (" (new)" if t.get("new") else ""),
            f"{t['shares']:,.0f}" if float(t["shares"]).is_integer() else f"{t['shares']:,.4f}",
            f"{t['amount']:,.0f}",
            t.get("account") or "",
            f"{t['cost']:,.0f}" if t.get("cost") else "",
            f"{t['tax']:+,.0f}" if t.get("tax") else "",
            _short(t.get("reason") or ""),
        ]
        for t in trades
    ]
    blocks.append(
        Table(
            [
                "Side",
                "Ticker",
                "Shares",
                f"Amount ({ccy})",
                "Account",
                "Cost",
                "Est. tax",
                "Reason",
            ],
            rows,
            "llrrlrrl",
        )
    )
    if any(t.get("from_score") for t in trades):
        blocks.append(SCORE_ACTION_NOTE)
    return Section("REBALANCE PROPOSAL", blocks)


def proposal_headline(data: dict[str, Any]) -> str:
    """'4 sells (82,000 NOK), 3 buys (75,000 NOK), cash left 7,000 NOK; volatility ...'"""
    ccy = data.get("base_currency") or ""
    trades = data.get("trades") or []
    sells = {t["ticker"] for t in trades if t["side"] == "Sell"}
    buys = {t["ticker"] for t in trades if t["side"] == "Buy"}
    left = f"cash left {_money(data.get('cash_left'), ccy)}"
    by_account = data.get("cash_by_account") or {}
    if set(by_account) - {"new cash"}:  # per account only when the file has accounts
        left += " (" + ", ".join(f"{a} {v:,.0f}" for a, v in by_account.items()) + ")"
    parts = [
        f"{len(sells)} sell(s) ({_money(data.get('proceeds'), ccy)}), "
        f"{len(buys)} buy(s) ({_money(data.get('spent'), ccy)}), {left}"
    ]
    if data.get("costs"):
        parts.append(f"costs about {_money(data.get('costs'), ccy)}")
    taxes = [t["tax"] for t in trades if t.get("tax")]
    if taxes:
        gains = sum(t for t in taxes if t > 0)
        losses = sum(t for t in taxes if t < 0)
        text = f"estimated AF tax {_money(data.get('tax'), ccy)}"
        if gains and losses:
            text += f" ({gains:+,.0f} on gains, {losses:+,.0f} from losses)"
        parts.append(text)
    before, after = data.get("before") or {}, data.get("after") or {}
    if before.get("volatility") is not None and after.get("volatility") is not None:
        parts.append(f"volatility {before['volatility']:.1%} -> {after['volatility']:.1%}")
    moves = _mix_changes(before.get("by_sector") or [], after.get("by_sector") or [])
    if moves:
        name, old, new = moves[0]
        parts.append(f"{name} {old:.0%} -> {new:.0%}")
    return "; ".join(parts)


def _before_after_section(data: dict[str, Any]) -> Section:
    before, after = data.get("before") or {}, data.get("after") or {}
    if not before or not after:
        return Section("BEFORE / AFTER", ["No risk numbers (no price history)"])

    def beta(summary: dict[str, Any], label: str) -> Any:
        return next(
            (b["beta"] for b in summary.get("betas") or [] if b["benchmark"] == label), None
        )

    rows = [
        ["Volatility", _share(before.get("volatility")), _share(after.get("volatility"))],
        *(
            [f"Beta vs {b['benchmark']}", _num(b.get("beta")), _num(beta(after, b["benchmark"]))]
            for b in before.get("betas") or []
        ),
        [
            "Effective positions",
            _num(before.get("effective_positions"), 0),
            _num(after.get("effective_positions"), 0),
        ],
        [
            "Effective positions by risk",
            _num(before.get("effective_risk_positions"), 0),
            _num(after.get("effective_risk_positions"), 0),
        ],
        ["Top 5 weight", _share(before.get("top5")), _share(after.get("top5"))],
    ]
    blocks: list[Block] = [Table(["", "Before", "After"], rows, "lrr")]
    for label, key in (
        ("By sector", "by_sector"),
        ("By country", "by_country"),
        ("By currency", "by_currency"),
    ):
        moves = _mix_changes(before.get(key) or [], after.get(key) or [])
        if moves:
            text = ", ".join(f"{n} {old:.0%} -> {new:.0%}" for n, old, new in moves[:6])
            blocks.append(f"{label}: {text}")
    return Section("BEFORE / AFTER", blocks)


def _proposal_notes(data: dict[str, Any]) -> Section:
    blocks: list[Block] = [f"!  {warning}" for warning in data.get("warnings") or []]
    blocks += [f"Not traded: {note}" for note in data.get("notes") or []]
    if data.get("reserve"):
        blocks.append(
            f"Cash reserve kept: {_money(data['reserve'], data.get('base_currency') or '')}"
        )
    return Section("NOTES", [*blocks, *REBALANCE_CAVEATS])


def _mix_changes(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> list[tuple[str, float, float]]:
    """Groups whose value share moved, largest move first: (name, before, after)."""
    old = {g["name"]: g["weight"] or 0.0 for g in before}
    new = {g["name"]: g["weight"] or 0.0 for g in after}
    moves = [(n, old.get(n, 0.0), new.get(n, 0.0)) for n in {*old, *new}]
    # Only moves that show at whole percents ("11% -> 11%" says nothing)
    moves = [m for m in moves if f"{m[1]:.0%}" != f"{m[2]:.0%}"]
    return sorted(moves, key=lambda m: abs(m[2] - m[1]), reverse=True)


def _num(value: Any, decimals: int = 2) -> str:
    return f"{float(value):.{decimals}f}" if value is not None else ""


# ==================== Harvest ====================


def build_harvest_sections(data: dict[str, Any]) -> list[Section]:
    ccy = data.get("base_currency") or ""
    harvests = data.get("harvests") or []
    blocks: list[Block] = []
    worth = [h for h in harvests if h["verdict"] != NOT_WORTH_IT]
    if harvests:
        blocks.append(
            f"{len(worth)} of {len(harvests)} AF loss(es) of at least "
            f"{_money(data.get('min_loss'), ccy)} worth harvesting: tax value "
            f"{_money(sum(h['tax_value'] for h in worth), ccy)}, net after selling and buying "
            f"back {_money(sum(h['net'] for h in worth), ccy)}"
        )
        if data.get("days_left") is not None:
            blocks.append(f"{data['days_left']} day(s) left in {data.get('year')}")
        blocks += [
            "",
            Table(
                [
                    "Ticker",
                    "Shares",
                    f"Value ({ccy})",
                    "Loss",
                    "Tax value",
                    "Cost x2",
                    "Net",
                    "Net, no buy-back",
                    "Verdict",
                ],
                [
                    [
                        h["ticker"],
                        f"{h['shares']:,.0f}"
                        if float(h["shares"]).is_integer()
                        else f"{h['shares']:,.4f}",
                        f"{h['value']:,.0f}",
                        f"{-h['loss']:,.0f}",
                        f"{h['tax_value']:,.0f}",
                        f"{h['sell_cost'] + h['buy_back_cost']:,.0f}",
                        f"{h['net']:,.0f}",
                        f"{h['net_without_buy_back']:,.0f}",
                        h["verdict"],
                    ]
                    for h in harvests
                ],
                "lrrrrrrrl",
            ),
            "",
            "Harvest: the net keeps at least half the tax value. Marginal: above zero but "
            "less; the spread and the price risk while out may take the rest.",
        ]
    else:
        blocks.append(f"No AF position has a loss of at least {_money(data.get('min_loss'), ccy)}.")
    unpriced = data.get("unpriced") or []
    if unpriced:
        blocks.append("No price, left out: " + ", ".join(unpriced))
    return [
        Section("TAX-LOSS HARVEST (AF)", blocks),
        Section("NOTES", [*HARVEST_NOTES, "Rule-based estimates, not tax advice."]),
    ]


def render_harvest_text(data: dict[str, Any]) -> str:
    return sections_to_text(build_harvest_sections(data))


def render_harvest_markdown(data: dict[str, Any]) -> str:
    return sections_to_markdown(build_harvest_sections(data))


# ==================== Performance ====================

PERFORMANCE_NOTES = [
    "Return (TWR): the investments' return, chained between deposits and withdrawals, so the "
    "timing of your money doesn't count. MWR: the yearly rate your kroner earned, timing "
    "included. Per year only from a year.",
    "The same money in a benchmark: each deposit bought it on its day and each withdrawal sold "
    "it, so the values compare directly.",
    "Picks: everything but the core fund; buying the fund counts as money leaving the picks.",
    "A year or two can't tell skill from luck: with a tracking error of about 8% a year, a "
    "2%-a-year edge takes decades to show. Read it against the rule written down beforehand.",
    "Prices are Yahoo closes in NOK: holdings adjusted for splits only (their dividends are in "
    "the ledger), benchmarks with dividends reinvested. Costs and withholding tax are in.",
    "A holding priced from your own trades keeps each trade's price until the next, so its "
    "gain or loss shows on the day of the trade rather than along the way.",
]


def _signed_share(value: Any) -> str:
    return f"{float(value):+.1%}" if value is not None else ""


def performance_headline(data: dict[str, Any]) -> str:
    """The total (or the one account) against the first benchmark."""
    results = [r for r in data.get("results") or [] if not r.get("picks")]
    if not results:
        return "No transactions."
    r = results[-1]
    text = (
        f"{r['label']}: {_signed_share(r['twr'])} since {r['start']} "
        f"({r['years']:.1f} years), worth {_money(r['end_value'], data.get('base_currency', ''))}"
    )
    if r.get("benchmarks"):
        b = r["benchmarks"][0]
        gap = float(b["difference"])
        side = "less" if gap >= 0 else "more"
        text += (
            f"; {b['name']} {_signed_share(b['twr'])} over the same days, and the same deposits "
            f"in it would be worth {_money(b['end_value'], data.get('base_currency', ''))}, "
            f"{abs(gap):,.0f} {side} than yours"
        )
    return text


def build_performance_sections(data: dict[str, Any]) -> list[Section]:
    ccy = data.get("base_currency") or ""
    results = data.get("results") or []
    blocks: list[Block] = []
    unpriced = sorted(
        {t for r in results for t in r.get("missing_prices") or []}
        | set(data.get("price_failures") or {})
    )
    if unpriced:
        blocks += [
            f"INCOMPLETE: {len(unpriced)} ticker(s) without prices are valued at zero, so the "
            "returns below are wrong until they are priced (see the notes).",
            "",
        ]
    blocks.append(performance_headline(data))
    if results:
        blocks += [
            "",
            Table(
                [
                    "Portfolio",
                    "Since",
                    "Deposited",
                    "Withdrawn",
                    f"Value ({ccy})",
                    "Return",
                    "Per year",
                    "MWR",
                ],
                [
                    [
                        r["label"],
                        r["start"],
                        f"{r['deposits']:,.0f}",
                        f"{r['withdrawals']:,.0f}",
                        f"{r['end_value']:,.0f}",
                        _signed_share(r["twr"]),
                        _signed_share(r.get("twr_annual")),
                        _signed_share(r.get("mwr")),
                    ]
                    for r in results
                ],
                "llrrrrrr",
            ),
        ]
        rows = [
            [
                r["label"],
                b["name"],
                f"{b['end_value']:,.0f}",
                f"{b['difference']:+,.0f}",
                _signed_share(b["twr"]),
                _signed_share(b.get("twr_annual")),
            ]
            for r in results
            for b in r.get("benchmarks") or []
        ]
        if rows:
            blocks += [
                "",
                "The same money in a benchmark:",
                Table(
                    [
                        "Portfolio",
                        "Benchmark",
                        f"Value ({ccy})",
                        "Yours less it",
                        "Its return",
                        "Per year",
                    ],
                    rows,
                    "llrrrr",
                ),
            ]
    notes: list[Block] = []
    unmapped = data.get("unmapped") or {}
    if unmapped:
        listed = ", ".join(f"{isin} ({name})" for isin, name in unmapped.items())
        notes.append(
            f"No ticker for {len(unmapped)} ISIN(s), valued at zero while held: {listed}. "
            "Add them to portfolio/isins.csv (isin,ticker) and rerun."
        )
    failed = data.get("price_failures") or {}
    if failed:
        notes.append(
            "No prices: "
            + "; ".join(f"{t} ({reason.split('. ')[0]})" for t, reason in failed.items())
        )
    from_trades = data.get("trade_priced") or {}
    if from_trades:
        notes.append(
            "Priced from your own trades: "
            + "; ".join(f"{t} ({reason})" for t, reason in from_trades.items())
        )
    bench_failed = data.get("benchmark_failures") or {}
    if bench_failed:
        notes.append(
            "Benchmark left out, no prices: "
            + "; ".join(f"{t} ({reason.split('. ')[0]})" for t, reason in bench_failed.items())
        )
    for r in results:
        missing = [t for t in r.get("missing_prices") or [] if t not in failed]
        if missing:
            notes.append(
                f"{r['label']}: held without a price, valued at zero: {', '.join(missing)}"
            )
        notes += [f"{r['label']}: {n}" for n in r.get("notes") or []]
    return [
        Section("PERFORMANCE", blocks),
        Section("NOTES", [*notes, *PERFORMANCE_NOTES, "Rule-based estimates, not advice."]),
    ]


def render_performance_text(data: dict[str, Any]) -> str:
    return sections_to_text(build_performance_sections(data))


def render_performance_markdown(data: dict[str, Any]) -> str:
    return sections_to_markdown(build_performance_sections(data))
