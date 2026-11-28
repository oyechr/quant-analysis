"""
Rendering for `quant vet`

Builds the sections once from `VetResult.to_dict()` as lines and tables,
then formats them for the terminal or as Markdown.
"""

from dataclasses import dataclass, field
from typing import Any

from ..markets import benchmark_name
from ..utils.report import get_currency_symbol

WIDTH = 70

# Under every verdict: what the call is, and what it isn't (scoring.bands)
VERDICT_NOTE = (
    "Triage, not a forecast: the score summarizes quality, price and risk, "
    "and the backtest found no link to later returns."
)

_SEVERITY_MARK = {"high": "!!", "medium": "! ", "low": "- "}
_BASIS_LABEL = {
    "yahoo_industry": "Yahoo industry list, similar size",
    "yahoo_industry_sector": "Yahoo industry list topped up from its sector list, similar size",
    "yahoo_sector": "Yahoo sector list, similar size",
    "explicit": "your --peers",
}
_PEAD_LABEL = {
    "strong_buy": "strongly positive",
    "buy": "positive",
    "slight_positive": "slightly positive",
    "neutral": "neutral",
    "slight_negative": "slightly negative",
    "sell": "negative",
    "strong_sell": "strongly negative",
}
_DIM_ABBR = {"technical": "Tech", "fundamental": "Fund", "risk": "Risk", "valuation": "Val"}
_ACTION_LABEL = {
    "new": "new position",
    "add": "added",
    "trim": "trimmed",
    "hold": "held",
    "exit": "exited",
}


@dataclass
class Table:
    headers: list[str]
    rows: list[list[str]]
    align: str = ""  # per column: "l" or "r"; default left for the first, right for the rest


Block = str | Table


@dataclass
class Section:
    title: str
    blocks: list[Block] = field(default_factory=list)


def build_sections(data: dict[str, Any], brief: bool = False) -> list[Section]:
    header = data.get("header") or {}
    sym = get_currency_symbol(header.get("currency") or "USD")
    steps = Section("NEXT STEPS", [f"-> {s}" for s in data.get("next_steps") or []])
    fit = data.get("fit")
    if brief:
        head = _header_section(data, header, sym)
        if fit:
            head.blocks.append(f"Fit: {fit_line(fit)}")
        return [head, steps]
    return [
        _header_section(data, header, sym),
        _red_flags_section(data),
        *([_fit_section(fit)] if fit else []),
        _peers_section(data),
        _signals_section(data),
        _funds_section(data),
        _verdict_section(data, sym),
        _strengths_section(data),
        steps,
    ]


def render_text(data: dict[str, Any], brief: bool = False) -> str:
    return sections_to_text(build_sections(data, brief))


def render_markdown(data: dict[str, Any]) -> str:
    return sections_to_markdown(build_sections(data))


def sections_to_text(sections: list[Section]) -> str:
    """Terminal layout: the first section is the boxed title, the rest are ruled."""
    out: list[str] = []
    for i, section in enumerate(sections):
        if i == 0:
            out += ["=" * WIDTH, f"  {section.title}", "=" * WIDTH]
        else:
            out += ["", "-" * WIDTH, f"  {section.title}", "-" * WIDTH]
        for block in section.blocks:
            if isinstance(block, Table):
                out += ["  " + line for line in _text_table(block)]
            else:
                out.append(f"  {block}" if block else "")
    out.append("")
    return "\n".join(out)


def sections_to_markdown(sections: list[Section]) -> str:
    out: list[str] = []
    for i, section in enumerate(sections):
        out += [f"# {section.title}" if i == 0 else f"## {section.title.title()}", ""]
        for block in section.blocks:
            if isinstance(block, Table):
                # A table straight after a list item reads as part of it
                if out[-1] != "":
                    out.append("")
                out += [*_markdown_table(block), ""]
            elif block:
                out.append(block if block.startswith(("-", "|")) else f"- {block.strip()}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# ==================== Sections ====================


def _header_section(data: dict[str, Any], header: dict[str, Any], sym: str) -> Section:
    title = f"VET: {data.get('ticker')}"
    if header.get("name"):
        title += f"  {header['name']}"
    dims = header.get("dimensions") or {}
    dim_text = "  ".join(
        f"{_DIM_ABBR.get(k, k.title())} {v:.0f}" for k, v in dims.items() if v is not None
    )
    blocks: list[Block] = [*_verdict_lines(data.get("verdict") or {}, sym), ""]
    blocks += [
        f"{header.get('sector') or 'N/A'} / {header.get('industry') or 'N/A'}",
        f"Price: {_money(header.get('price'), sym)}   Preset: {data.get('preset')}",
    ]
    if dim_text:
        blocks.append(f"Score {_num(header.get('score'), 0)}/100:  {dim_text}")
    if data.get("next_earnings"):
        blocks.append(f"Next earnings: {data['next_earnings']}")
    errors = data.get("errors") or {}
    if errors:
        # A failed step leaves the score built from less than it should be
        blocks.append("Errors: " + "; ".join(f"{k} ({v})" for k, v in errors.items()))
    return Section(title, blocks)


def _verdict_lines(verdict: dict[str, Any], sym: str) -> list[str]:
    if not verdict:
        return []
    lines = [f"VERDICT: {verdict['call'].upper()}"]
    if verdict.get("reasons"):
        lines.append("  " + " | ".join(verdict["reasons"]))
    flip = verdict.get("flip")
    if flip:
        word = "at or below" if flip["direction"] == "up" else "at or above"
        lines.append(
            f"  Band turns {flip['signal']} {word} {_money(flip['price'], sym)} "
            f"({_pct(flip.get('change_pct'))}), all else equal"
        )
    lines.append(f"  {VERDICT_NOTE}")
    return lines


def _red_flags_section(data: dict[str, Any]) -> Section:
    flags = data.get("red_flags") or []
    if not flags:
        return Section("RED FLAGS", ["None found"])
    return Section(
        "RED FLAGS",
        [
            f"{_SEVERITY_MARK.get(f['severity'], '- ')} [{f['severity']}] {f['title']}: {f['detail']}"
            for f in flags
        ],
    )


def _fit_section(fit: dict[str, Any]) -> Section:
    """What buying it does to the portfolio (portfolio.fit), before -> after."""
    ccy = fit.get("base_currency") or ""
    before, after = fit.get("before") or {}, fit.get("after") or {}
    held = fit.get("held_value") or 0.0
    what = "more " if held else ""
    title_amount = f"{fit['amount']:,.0f} {ccy}"
    blocks: list[Block] = [
        f"Buying {what}{fit['ticker']} for {title_amount}, against {fit.get('holdings')} holdings: "
        f"{_share(fit.get('weight_after'))} of the portfolio after"
        + (f" (held now: {held:,.0f} {ccy})" if held else "")
    ]

    risk = []
    if before.get("volatility") is not None and after.get("volatility") is not None:
        risk.append(f"Volatility {before['volatility']:.1%} -> {after['volatility']:.1%}/yr")
    old_betas = {b["benchmark"]: b.get("beta") for b in before.get("betas") or []}
    for b in after.get("betas") or []:
        old = old_betas.get(b["benchmark"])
        if old is not None and b.get("beta") is not None:
            risk.append(f"beta vs {b['benchmark']} {old:.2f} -> {b['beta']:.2f}")
    if risk:
        blocks.append(", ".join(risk))
    spread = []
    old_d, new_d = before.get("diversification"), after.get("diversification")
    if old_d is not None and new_d is not None:
        spread.append(f"Diversification ratio {old_d:.2f} -> {new_d:.2f} (higher is more spread)")
    if fit.get("risk_share_after") is not None:
        spread.append(f"its share of the risk {fit['risk_share_after']:.1%}")
    if spread:
        blocks.append(", ".join(spread))

    closest = fit.get("closest")
    if closest:
        line = (
            f"Moves most with {closest['ticker']} (weekly correlation {closest['correlation']:.2f})"
        )
        if closest.get("redundant"):
            line = f"!! {line}: close to buying more of {closest['ticker']}"
        blocks.append(line)

    mix = [
        f"{m['kind'].lower()} {m['name']} {_share(m.get('before'))} -> {_share(m.get('after'))}"
        for m in fit.get("mix") or []
    ]
    if mix:
        blocks.append("Adds to: " + ", ".join(mix) + " (share of value)")
    if fit.get("account"):
        blocks.append(f"Account: {fit['account']}")
    blocks += list(fit.get("notes") or [])
    blocks.append("Arithmetic on what you own, not a forecast. --amount sets the size.")
    return Section("PORTFOLIO FIT", blocks)


def fit_line(fit: dict[str, Any]) -> str:
    """The fit in one line, for `vet --brief`."""
    before, after = fit.get("before") or {}, fit.get("after") or {}
    parts = []
    if before.get("volatility") is not None and after.get("volatility") is not None:
        parts.append(f"volatility {before['volatility']:.1%} -> {after['volatility']:.1%}")
    old_d, new_d = before.get("diversification"), after.get("diversification")
    if old_d is not None and new_d is not None:
        parts.append(f"diversification {old_d:.2f} -> {new_d:.2f}")
    closest = fit.get("closest")
    if closest:
        mark = "!! " if closest.get("redundant") else ""
        parts.append(f"{mark}moves with {closest['ticker']} ({closest['correlation']:.2f})")
    if fit.get("account"):
        parts.append(fit["account"])
    return "; ".join(parts) or "not measurable (see the full vet)"


def _share(value: Any) -> str:
    return f"{value:.1%}" if isinstance(value, int | float) else "N/A"


def _peers_section(data: dict[str, Any]) -> Section:
    peers = data.get("peer_valuation") or {}
    if not peers or not peers.get("peers"):
        missing = peers.get("missing") if peers else None
        note = "No peers with data"
        if missing:
            note += f" (no data for {', '.join(missing)})"
        return Section("PEER VALUATION", [note])

    basis = _BASIS_LABEL.get(peers.get("basis") or "", peers.get("basis"))
    group = f" in {peers['group']}" if peers.get("group") else ""
    names = ", ".join(peers["peers"][:8]) + (" ..." if len(peers["peers"]) > 8 else "")
    blocks: list[Block] = [f"{len(peers['peers'])} peers ({basis}{group}): {names}"]
    if peers.get("missing"):
        blocks.append(f"No data for: {', '.join(peers['missing'])}")

    rows = []
    for metric in (peers.get("metrics") or {}).values():
        cheap = metric.get("cheapness")
        rows.append(
            [
                metric["label"],
                _num(metric.get("value"), 1),
                _num(metric.get("median"), 1),
                f"{cheap:.0f}" if cheap is not None else "N/A",
                str(metric.get("n", 0)),
                _cheapness_label(cheap),
            ]
        )
    blocks.append(Table(["Metric", "Value", "Median", "Cheaper than %", "n", ""], rows, "lrrrrl"))
    blocks.append("'Cheaper than %': share of peers that are more expensive on that metric")
    return Section("PEER VALUATION", blocks)


def _signals_section(data: dict[str, Any]) -> Section:
    signals = data.get("signals") or {}
    blocks: list[Block] = []
    rs = signals.get("relative_strength")
    if rs:
        bench = benchmark_name(rs.get("benchmark")) if rs.get("benchmark") else "no benchmark"
        blocks.append(
            f"Relative strength: {rs.get('rs_rating')}/99 vs {bench}  "
            f"({_pct(rs.get('relative_return_pct'))} weighted excess return)  "
            f"{rs.get('interpretation', '')}"
        )
    pead = signals.get("pead")
    if pead:
        sue = pead.get("sue")
        streak = pead.get("streak")
        direction = pead.get("streak_direction")
        noun = (
            {"beat": "beats", "miss": "misses"}.get(direction or "", "")
            if streak != 1
            else direction
        )
        streak_text = f", {streak} {noun} in a row" if streak else ""
        drift = pead.get("post_earnings_return_pct")
        drift_text = f"; price {_pct(drift)} since the report" if drift is not None else ""
        # The label is the surprise, not the drift: a beat can be followed by a fall
        blocks.append(
            f"Earnings surprise: {_PEAD_LABEL.get(pead.get('signal') or '', pead.get('signal'))}"
            f" (SUE {_num(sue, 2)}{streak_text}{drift_text})"
        )
    return Section("SIGNALS", blocks or ["No signal data"])


def _funds_section(data: dict[str, Any]) -> Section:
    funds = data.get("fund_activity") or {}
    if not funds.get("cache_found"):
        return Section(
            "FUND ACTIVITY (13F)",
            ["No 13F cache. Run `quant discover` to fetch tracked funds' filings."],
        )
    positions = funds.get("positions") or []
    if not positions:
        return Section(
            "FUND ACTIVITY (13F)",
            [f"None of the {funds.get('funds_checked', 0)} tracked funds hold it"],
        )
    rows = [
        [
            p["fund"],
            _ACTION_LABEL.get(p["action"], p["action"]),
            _big(p.get("shares")),
            p.get("period") or "",
        ]
        for p in positions
    ]
    blocks: list[Block] = [
        f"{len(positions)} of {funds.get('funds_checked', 0)} tracked funds",
        Table(["Fund", "Latest action", "Shares", "As of"], rows, "llrl"),
    ]
    if any(p.get("matched_on") == "name" for p in positions):
        blocks.append(
            "Some positions matched by issuer name (e.g. a US ADR or another share class)"
        )
    return Section("FUND ACTIVITY (13F)", blocks)


def _verdict_section(data: dict[str, Any], sym: str) -> Section:
    fv = data.get("fair_value") or {}
    price = fv.get("current_price")
    upside = fv.get("upside_pct") or {}
    blocks: list[Block] = []

    rows = []
    analysts = fv.get("analysts") or {}
    if analysts:
        count = f" (n={analysts['count']})" if analysts.get("count") else ""
        rows.append(
            [
                f"Analyst target mean{count}",
                _money(analysts["mean"], sym),
                _pct(upside.get("analyst_mean")),
            ]
        )
        if analysts.get("low") is not None and analysts.get("high") is not None:
            rows.append(
                [
                    "Analyst target range",
                    f"{_money(analysts['low'], sym)} - {_money(analysts['high'], sym)}",
                    "",
                ]
            )
    mc = fv.get("monte_carlo") or {}
    if mc:
        rows.append(
            [
                "Monte Carlo 10-90%",
                f"{_money(mc.get('ci_10'), sym)} - {_money(mc.get('ci_90'), sym)}",
                "",
            ]
        )
        rows.append(
            ["Monte Carlo median", _money(mc.get("ci_50"), sym), _pct(upside.get("mc_median"))]
        )
    if fv.get("dcf") is not None:
        rows.append(["DCF", _money(fv["dcf"], sym), _pct(upside.get("dcf"))])
    if fv.get("ddm") is not None:
        rows.append(["DDM", _money(fv["ddm"], sym), _pct(upside.get("ddm"))])
    if rows:
        blocks.append(f"Fair value (price {_money(price, sym)}):")
        blocks.append(Table(["Model", "Value/share", "vs price"], rows, "lrr"))
        if analysts.get("recommendation"):
            blocks.append(
                f"Analyst consensus: {str(analysts['recommendation']).replace('_', ' ')}"
                + (
                    f" ({analysts['recommendation_mean']:.1f} on a 1 = strong buy to 5 = sell scale)"
                    if analysts.get("recommendation_mean") is not None
                    else ""
                )
            )
        if mc.get("probability_undervalued") is not None:
            blocks.append(f"P(undervalued) per Monte Carlo: {mc['probability_undervalued']:.0%}")
        dcf = fv.get("dcf_assumptions") or {}
        if dcf.get("growth_start") is not None and dcf.get("wacc") is not None:
            line = (
                f"DCF: FCF growth {dcf['growth_start']:+.1f}% fading to "
                f"{dcf.get('terminal_growth') or 0:.1f}% over {dcf.get('years')}y, "
                f"discounted at {dcf['wacc']:.1f}%"
            )
            if dcf.get("implied_growth") is not None:
                line += f"; the price implies {dcf['implied_growth']:+.1f}% starting growth"
            blocks.append(line)
        if fv.get("currency_note"):
            blocks.append(fv["currency_note"])
        if fv.get("model_note"):
            blocks.append(fv["model_note"])
    else:
        blocks.append("No model valuations available")

    flips = data.get("signal_flips") or {}
    if flips:
        blocks.append("")
        blocks.append(
            f"Band is {flips.get('current_signal')}. Holding everything but price constant:"
        )
        for direction in ("up", "down"):
            flip = flips.get(direction)
            if not flip:
                continue
            if flip.get("price") is None:
                blocks.append(f"  {flip['signal']}: {flip.get('note')}")
            else:
                word = "at or below" if direction == "up" else "at or above"
                blocks.append(
                    f"  {flip['signal']} {word} {_money(flip['price'], sym)} ({_pct(flip.get('change_pct'))})"
                )

    levels = data.get("trade_levels") or {}
    for scenario in ("bullish", "bearish"):
        lv = levels.get(scenario)
        if not lv or lv.get("target") is None:
            continue
        zone = lv.get("entry_zone") or {}
        entry = _money(zone.get("low"), sym)
        if zone.get("high") and zone.get("high") != zone.get("low"):
            entry += f"-{_money(zone.get('high'), sym)}"
        if scenario == "bullish":
            blocks.append("")
        blocks.append(
            f"{scenario.title()}: entry {entry}, target {_money(lv.get('target'), sym)}, "
            f"stop {_money(lv.get('stop_loss'), sym)} (R/R {_num(lv.get('reward_risk_ratio'), 2)})"
        )
    return Section("WHAT WOULD CHANGE THE VERDICT", blocks)


def _strengths_section(data: dict[str, Any]) -> Section:
    blocks: list[Block] = [f"+ {s}" for s in (data.get("strengths") or [])[:5]]
    blocks += [f"- {c}" for c in (data.get("concerns") or [])[:5]]
    return Section("STRENGTHS / CONCERNS", blocks or ["None noted"])


# ==================== Formatting ====================


def _text_table(table: Table) -> list[str]:
    cols = len(table.headers)
    widths = [max(len(str(row[i])) for row in [table.headers, *table.rows]) for i in range(cols)]
    align = table.align or ("l" + "r" * (cols - 1))

    def fmt(row: list[str]) -> str:
        cells = [
            str(cell).ljust(widths[i]) if align[i] == "l" else str(cell).rjust(widths[i])
            for i, cell in enumerate(row)
        ]
        return "  ".join(cells).rstrip()

    return [fmt(table.headers), "  ".join("-" * w for w in widths)] + [fmt(r) for r in table.rows]


def _markdown_table(table: Table) -> list[str]:
    align = table.align or ("l" + "r" * (len(table.headers) - 1))
    sep = ["---:" if a == "r" else "---" for a in align]
    lines = [
        "| " + " | ".join(h or " " for h in table.headers) + " |",
        "| " + " | ".join(sep) + " |",
    ]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in table.rows]
    return lines


def _cheapness_label(cheapness: float | None) -> str:
    if cheapness is None:
        return ""
    if cheapness >= 75:
        return "cheap vs peers"
    if cheapness <= 25:
        return "rich vs peers"
    return ""


def _num(value: Any, decimals: int = 1) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value):.{decimals}f}"
    except TypeError, ValueError:
        return str(value)


def _money(value: Any, sym: str) -> str:
    if value is None:
        return "N/A"
    return f"{sym}{float(value):,.2f}"


def _pct(value: Any) -> str:
    if value is None:
        return ""
    return f"{float(value):+.1f}%"


def _big(value: Any) -> str:
    if not value:
        return "-"
    value = float(value)
    for unit, size in (("T", 1e12), ("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(value) >= size:
            return f"{value / size:.1f}{unit}"
    return f"{value:.0f}"
