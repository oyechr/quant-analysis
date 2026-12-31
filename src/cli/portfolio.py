"""Your holdings: import-portfolio, review, rebalance, harvest, performance."""

from datetime import date
from pathlib import Path

import click

from ..data_fetcher import DataFetcher
from ..paths import ISIN_MAP, PORTFOLIO, TARGETS, TICKER_MAP
from ..pipeline import AnalysisOptions
from ..utils.files import atomic_write_text
from .common import (
    NON_NEGATIVE_FLOAT,
    config_option,
    echo_progress,
    echo_status,
    get_scoring_config,
    journal_option,
    record_history,
    to_json,
    workers_option,
)


@click.command("import-portfolio")
@click.argument("exports", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--map",
    "map_path",
    default=TICKER_MAP,
    show_default=True,
    help="CSV mapping Nordnet names to Yahoo tickers (columns: name,ticker).",
)
@click.option(
    "--out",
    "out_path",
    default=PORTFOLIO,
    show_default=True,
    help="Combined portfolio file to write.",
)
@click.option(
    "--label",
    "labels",
    multiple=True,
    help="Account label, e.g. --label 12345678=ASK (default: the account number).",
)
@click.option("--verify", is_flag=True, help="Look up each ticker on Yahoo and show its name.")
@click.pass_context
def import_portfolio(ctx, exports, map_path, out_path, labels, verify):
    """Combine Nordnet holdings exports into one portfolio file.

    EXPORTS are Nordnet holdings exports, one per account ("Beholdningstabell
    eksport, kontono. <number>, <date>.csv", or the older
    "aksjelister_konto-<number>_<date>.csv"). Names are mapped
    to Yahoo tickers with --map; unmapped names are listed so you can add
    them and rerun. Keep real holdings in the gitignored portfolio/ folder.

    \b
    Example:
      quant import-portfolio "~/Downloads/Beholdningstabell eksport*.csv" --label 12345678=ASK --verify
    """
    from ..portfolio import (
        account_from_filename,
        combine_holdings,
        load_ticker_map,
        write_portfolio,
    )

    label_map = dict(label.split("=", 1) for label in labels if "=" in label)

    def account_for(path: str) -> str | None:
        number = account_from_filename(Path(path))
        return label_map.get(number) if number else None

    try:
        holdings, unmapped = combine_holdings(
            [(Path(p), account_for(p)) for p in exports], load_ticker_map(Path(map_path))
        )
        write_portfolio(holdings, Path(out_path))
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"  Wrote {len(holdings)} holdings from {len(exports)} account(s) to {out_path}")
    if unmapped:
        click.echo(f"  No ticker for {len(unmapped)} name(s); add them to {map_path}:")
        for name in unmapped:
            click.echo(f"    {name}")

    if verify:
        from ..utils.fx import major_currency

        fetcher = DataFetcher(cache_dir=ctx.obj["output_dir"])
        width = max([6, *(len(t) for t in holdings["ticker"])])
        click.echo(f"\n  {'Ticker':<{width}} {'Nordnet name':<32} {'Yahoo name':<32} Currency")
        unique = holdings.drop_duplicates("ticker")
        for ticker, name, currency in zip(
            unique["ticker"].astype(str),
            unique["name"].astype(str),
            unique["currency"].astype(str),
            strict=True,
        ):
            if not ticker:
                continue
            info = fetcher.get_ticker_info(ticker)
            yahoo_ccy = info.get("currency") or "?"
            same = major_currency(yahoo_ccy)[0] == major_currency(currency)[0]
            click.echo(
                f"  {ticker:<{width}} {name[:32]:<32} {str(info.get('name') or 'NOT FOUND')[:32]:<32} "
                f"{currency}/{yahoo_ccy}{'' if same else '  <- check'}"
            )


TARGETS_OPTION = click.option(
    "--targets",
    "targets_file",
    default=TARGETS,
    show_default=True,
    type=click.Path(dir_okay=False),
    help="Limits and per-ticker targets (optional; defaults apply without it).",
)


@click.command()
@click.argument(
    "portfolio_file",
    default=PORTFOLIO,
    type=click.Path(exists=True, dir_okay=False),
)
@config_option()
@workers_option()
@click.option("--base", default="NOK", show_default=True, help="Currency to value holdings in.")
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
@click.option(
    "--save", is_flag=True, help="Also write review.json and review.md next to the portfolio file."
)
@TARGETS_OPTION
@journal_option()
@click.pass_context
def review(
    ctx, portfolio_file, config_name, workers, base, as_json, save, targets_file, journal_file
):
    """Review the holdings in a portfolio file: Review / Trim / Exit / Add / Hold.

    Runs `vet` on every holding, values them in --base, and compares each
    weight to its target: equal risk contribution (every holding the same
    share of portfolio risk), within the limits in --targets. The rules:

    \b
      Review a high-severity red flag, or a journal thesis that broke: look into it
      Trim   weight >= 1.5x target (and 2+ points over), or moves with a
             larger holding (weekly-return correlation >= 0.80)
      Exit*  a Weak or Poor score band
      Add*   vet verdict Look deeper, weight <= target / 1.5 (and 2+ points
             under), no overlap
      Hold   everything else (funds are only ever Trim or Hold)
      Check  no price data (usually a wrong ticker in the map)

    * rests on the score alone, which summarizes quality, price and risk;
    the backtest found it doesn't predict returns.

    PORTFOLIO_FILE comes from `quant import-portfolio` (default:
    portfolio/portfolio.csv). The first run fetches every holding and its
    peers, so it takes a few minutes; later runs use the cache.

    \b
    Examples:
      quant review
      quant review --config value --save
      quant review portfolio/portfolio.csv --json
    """
    from ..portfolio import render_markdown, render_text

    result, _ = _run_review(
        ctx, portfolio_file, config_name, workers, base, targets_file, journal_file, as_json
    )
    data = result.to_dict()
    click.echo(to_json(data) if as_json else render_text(data))
    if save:
        _save(Path(portfolio_file).parent, "review", data, render_markdown(data))


@click.command()
@click.argument(
    "portfolio_file",
    default=PORTFOLIO,
    type=click.Path(exists=True, dir_okay=False),
)
@click.option(
    "--cash",
    "cash_args",
    multiple=True,
    callback=lambda ctx, param, value: _parse_cash(value),
    help="Cash to invest, in --base, on top of what the sales raise: 50000 for new money "
    "(either account), or ASK=8000 for cash already in an account. Repeatable.",
)
@click.option(
    "--candidates",
    default="",
    help="New names to consider: 'watchlist' (quant --watchlist) or tickers, comma-separated.",
)
@TARGETS_OPTION
@config_option()
@workers_option()
@click.option("--base", default="NOK", show_default=True, help="Currency to value holdings in.")
@click.option("--json", "as_json", is_flag=True, help="Print the proposal as JSON.")
@click.option(
    "--save",
    is_flag=True,
    help="Also write rebalance.json and rebalance.md next to the portfolio file.",
)
@journal_option()
@click.pass_context
def rebalance(
    ctx,
    portfolio_file,
    cash_args,
    candidates,
    targets_file,
    config_name,
    workers,
    base,
    as_json,
    save,
    journal_file,
):
    """Propose trades: sell Exits, trim, add, and buy new candidates.

    Runs `review`, then turns its actions into trades, in this order:

    \b
      1. Exit: sell everything
      2. Review / Check: no trade
      3. Trim, or above the position limit: sell down to target or cap
      4. Sector above its limit: sell its lowest-scoring stocks
      5. Add: buy up to target, from --cash plus what the sales raised
      6. Candidates with a Look deeper verdict, a thesis you wrote (on
         the watchlist or in the journal) and no overlap with a holding:
         best score first, max_new slots shared over the accounts with
         cash, splitting the cash left in the account they go into
         (fewer, larger buys if a split is too small or too costly)
      7. The core fund ([core] in --targets): the cash left in ASK
      8. Whole shares (fund units for mutual funds); trades under
         min_trade are dropped

    Sales come from ASK first; AF sales at a gain show the estimated tax.
    Cash stays in its account: ASK cash buys EEA companies only, so
    non-EEA buys use AF cash; --cash can go to either. Limits (max_position,
    max_sector, cash_reserve, min_trade, max_new) come from --targets.

    \b
    Examples:
      quant rebalance
      quant rebalance --cash 50000 --candidates watchlist
      quant rebalance --cash ASK=8000 --candidates watchlist
      quant rebalance --candidates "EQNR.OL,AAPL" --save
    """
    cash, account_cash = cash_args
    from ..portfolio import (
        rebalance_portfolio,
        render_proposal_markdown,
        render_proposal_text,
    )

    result, targets = _run_review(
        ctx, portfolio_file, config_name, workers, base, targets_file, journal_file, as_json
    )
    tickers = _candidate_tickers(candidates, ctx.obj["watchlist_file"])
    theses = _written_theses(ctx.obj["watchlist_file"], Path(journal_file))
    if tickers and not as_json:
        echo_status(f"  Vetting {len(tickers)} candidate(s)...")
    proposal = rebalance_portfolio(
        result,
        tickers,
        targets,
        cash=cash,
        account_cash=account_cash,
        fetcher=DataFetcher(cache_dir=ctx.obj["output_dir"]),
        options=_options(ctx, config_name),
        workers=workers,
        data_dir=ctx.obj["output_dir"],
        progress=None if as_json else echo_progress,
        theses=theses,
    )
    data = proposal.to_dict()
    click.echo(to_json(data) if as_json else render_proposal_text(data))
    if save:
        _save(Path(portfolio_file).parent, "rebalance", data, render_proposal_markdown(data))


@click.command()
@click.argument(
    "portfolio_file",
    default=PORTFOLIO,
    type=click.Path(exists=True, dir_okay=False),
)
@TARGETS_OPTION
@click.option(
    "--min-loss",
    type=NON_NEGATIVE_FLOAT,
    default=None,
    help="Smallest AF loss to list, in --base (default: min_harvest in --targets, 500).",
)
@workers_option()
@click.option("--base", default="NOK", show_default=True, help="Currency to value holdings in.")
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
@click.option(
    "--save",
    is_flag=True,
    help="Also write harvest.json and harvest.md next to the portfolio file.",
)
@click.pass_context
def harvest(ctx, portfolio_file, targets_file, min_loss, workers, base, as_json, save):
    """Tax-loss harvesting in AF: which losses are worth realising this year.

    Lists every position in an AF account with a loss of at least --min-loss:
    the tax value of selling it (37.84% of the loss, deducted from ordinary
    income), the cost of selling and of buying it back after a few trading
    days (from [costs] in --targets), and the net. ASK is never listed: a
    loss there isn't deductible until the account is closed.

    \b
      Harvest       the net keeps at least half the tax value
      Marginal      the net is above zero, but less than half
      Not worth it  the costs take the whole tax value

    Only prices the AF holdings (no vetting), so it is quick. The rules and
    their sources are in docs/DESIGN.md ("Tax").

    \b
    Examples:
      quant harvest
      quant harvest --min-loss 1000 --save
    """
    from ..portfolio import load_portfolio, load_targets
    from ..portfolio.render import render_harvest_markdown, render_harvest_text
    from ..portfolio.review import price_holdings
    from ..portfolio.tax import TAXABLE_ACCOUNTS, find_harvests

    try:
        holdings, _ = load_portfolio(Path(portfolio_file))
        targets = load_targets(Path(targets_file))
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e)) from e
    taxable = [
        h for h in holdings if any(p.account.upper() in TAXABLE_ACCOUNTS for p in h.positions)
    ]
    if not as_json:
        echo_status(f"  Pricing {len(taxable)} AF holding(s)...")
    priced = price_holdings(
        taxable,
        DataFetcher(cache_dir=ctx.obj["output_dir"]),
        base_currency=base.upper(),
        use_cache=ctx.obj["use_cache"],
        workers=workers,
    )
    floor = targets.limits.min_harvest if min_loss is None else min_loss
    today = date.today()
    data = {
        "base_currency": base.upper(),
        "min_loss": floor,
        "year": today.year,
        "days_left": (date(today.year, 12, 31) - today).days,
        "harvests": [h.to_dict() for h in find_harvests(priced, targets.costs, base, floor)],
        "unpriced": [r.holding.ticker for r in priced if r.value is None],
    }
    click.echo(to_json(data) if as_json else render_harvest_text(data))
    if save:
        _save(Path(portfolio_file).parent, "harvest", data, render_harvest_markdown(data))


@click.command()
@click.argument("exports", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--map",
    "map_path",
    default=ISIN_MAP,
    show_default=True,
    help="CSV mapping ISINs to Yahoo tickers (columns: isin,ticker).",
)
@click.option(
    "--label",
    "labels",
    multiple=True,
    help="Account label, e.g. --label 12345678=ASK (default: the account number).",
)
@TARGETS_OPTION
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
@click.option(
    "--save",
    is_flag=True,
    help="Also write performance.json and performance.md next to the targets file.",
)
@click.pass_context
def performance(ctx, exports, map_path, labels, targets_file, as_json, save):
    """Your return against an index fund, from Nordnet's transaction export.

    Rebuilds each account from its transactions, values it every day at
    Yahoo's closes in NOK, and compares it with the same deposits and
    withdrawals put into a benchmark: the core fund ([core] in --targets),
    world equities (ACWI in NOK) and Oslo (OSEBX). Per account, in total,
    and for the picks without the core fund.

    \b
      Return  time-weighted: the investments, not the timing of your money
      MWR     money-weighted: what your kroner earned, timing included

    EXPORTS are Nordnet's transaction exports ("transactions-and-notes-
    export.csv"; in the web app: Transaksjoner og notaer, choose the
    accounts and the whole period, export). Instruments are matched by ISIN
    with --map; unmatched ones are listed so you can add them and rerun.
    One without Yahoo history, or whose Yahoo prices are more than 25% off
    your own trades, is priced from those trades instead.

    \b
    Examples:
      quant performance ~/Downloads/transactions-and-notes-export.csv --label 12345678=ASK
      quant performance export.csv --label 12345678=ASK --label 87654321=AF --save
    """
    from ..portfolio import load_targets
    from ..portfolio.nordnet import UNMAPPED_PREFIX, load_isin_map, read_nordnet_transactions
    from ..portfolio.performance import (
        TOTAL,
        load_prices,
        measure,
        measure_accounts,
        price_mismatches,
        trade_prices,
        with_trade_prices,
        without,
    )
    from ..portfolio.render import render_performance_markdown, render_performance_text

    names = dict(_parse_labels(labels))
    try:
        isin_map = load_isin_map(Path(map_path))
        targets = load_targets(Path(targets_file))
        ledger, unmapped = [], {}
        for export in exports:
            found, missing = read_nordnet_transactions(Path(export), isin_map, names)
            ledger += found
            unmapped.update(missing)
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e)) from e
    if not ledger:
        raise click.ClickException("No transactions in the export(s)")

    today = date.today()
    start = min(t.day for t in ledger)
    tickers = sorted({t.ticker for t in ledger if t.ticker and t.shares})
    priced = [t for t in tickers if not t.startswith(UNMAPPED_PREFIX)]
    fetcher = DataFetcher(cache_dir=ctx.obj["output_dir"])
    if not as_json:
        echo_status(f"  {len(ledger)} transactions from {start}; pricing {len(priced)} tickers...")
    use_cache = ctx.obj["use_cache"]
    prices, failed = load_prices(fetcher, dict.fromkeys(priced), start, today, use_cache=use_cache)
    trades = trade_prices(ledger)
    from_trades = {t: "no history on Yahoo" for t in failed if t in trades}
    from_trades.update(
        {
            t: f"Yahoo's price is {r:.2f}x your trades'"
            for t, r in price_mismatches(prices, trades).items()
        }
    )
    prices = with_trade_prices(prices, trades, from_trades)
    failed = {t: reason for t, reason in failed.items() if t not in from_trades}
    bench_symbols = {
        **({targets.core: None} if targets.core else {}),
        "ACWI": "USD",
        "OSEBX.OL": "NOK",
    }
    bench_prices, bench_failed = load_prices(
        fetcher, bench_symbols, start, today, use_cache=use_cache, total_return=True
    )
    bench_names = {
        targets.core: f"Core fund ({targets.core})",
        "ACWI": "World (ACWI)",
        "OSEBX.OL": "Oslo (OSEBX)",
    }
    benchmarks = {bench_names.get(s, s): bench_prices[s] for s in bench_prices.columns}

    try:
        results = [r.to_dict() for r in measure_accounts(ledger, prices, benchmarks, today)]
        if targets.core and any(t.ticker == targets.core for t in ledger):
            picks = measure(
                without(ledger, targets.core),
                prices,
                benchmarks,
                today,
                label="Picks (no core fund)",
            )
            results.append({**picks.to_dict(), "picks": True})
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    data = {
        "base_currency": "NOK",
        "end": today.isoformat(),
        "results": results,
        "unmapped": unmapped,
        "price_failures": failed,
        "benchmark_failures": bench_failed,
        "trade_priced": from_trades,
        "total_label": TOTAL,
    }
    click.echo(to_json(data) if as_json else render_performance_text(data))
    if save:
        _save(Path(targets_file).parent, "performance", data, render_performance_markdown(data))


def _parse_labels(labels: tuple[str, ...]) -> list[tuple[str, str]]:
    """--label 12345678=ASK pairs."""
    pairs = []
    for label in labels:
        number, sep, name = label.partition("=")
        if not sep or not number.strip() or not name.strip():
            raise click.BadParameter(f"{label!r}: use ACCOUNT=LABEL", param_hint="--label")
        pairs.append((number.strip(), name.strip()))
    return pairs


def _run_review(ctx, portfolio_file, config_name, workers, base, targets_file, journal_file, quiet):
    """Load the portfolio, the targets file and the journal, and review the holdings."""
    from ..portfolio import load_portfolio, load_targets, review_portfolio
    from ..tracking import load_journal

    try:
        holdings, unmapped = load_portfolio(Path(portfolio_file))
    except (ValueError, OSError) as e:
        raise click.ClickException(f"{portfolio_file}: {e}") from e
    try:
        targets = load_targets(Path(targets_file))
    except (ValueError, OSError) as e:
        raise click.ClickException(f"{targets_file}: {e}") from e
    try:
        journal = load_journal(Path(journal_file))
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    if not holdings:
        raise click.ClickException(f"No holdings with a ticker in {portfolio_file}")

    if not quiet:
        echo_status(f"  Reviewing {len(holdings)} holdings...")
    output_dir = ctx.obj["output_dir"]
    result = review_portfolio(
        holdings,
        fetcher=DataFetcher(cache_dir=output_dir),
        options=_options(ctx, config_name),
        base_currency=base.upper(),
        workers=workers,
        data_dir=output_dir,
        progress=None if quiet else echo_progress,
        targets=targets,
        journal=journal,
    )
    result.unmapped = unmapped
    record_history(output_dir, result.history_rows)
    return result, targets


def _parse_cash(values: tuple[str, ...]) -> tuple[float, dict[str, float]]:
    """--cash values: '50000' is new money, 'ASK=8000' cash already in an account."""
    new, by_account = 0.0, dict[str, float]()
    for value in values:
        account, _, amount = value.rpartition("=")
        try:
            number = NON_NEGATIVE_FLOAT.convert(amount.strip(), None, None)
        except click.BadParameter as e:
            raise click.BadParameter(f"{value!r}: {e.message}", param_hint="--cash") from e
        if account.strip():
            key = account.strip()
            by_account[key] = by_account.get(key, 0.0) + number
        else:
            new += number
    return new, by_account


def _candidate_tickers(candidates: str, watchlist_path: Path) -> list[str]:
    """'watchlist' -> the watchlist's tickers; otherwise a comma-separated list."""
    from ..tracking import load_watchlist

    tickers: list[str] = []
    for part in (p.strip() for p in candidates.split(",")):
        if part.lower() == "watchlist":
            try:
                tickers += list(load_watchlist(watchlist_path))
            except ValueError as e:
                raise click.ClickException(str(e)) from e
        elif part:
            tickers.append(part.upper())
    return list(dict.fromkeys(tickers))


def _written_theses(watchlist_path: Path, journal_path: Path) -> dict[str, str]:
    """The theses you wrote, by ticker: the journal's open buys, else the watchlist's."""
    from ..tracking import load_journal, load_watchlist, written_theses

    try:
        return written_theses(load_watchlist(watchlist_path), load_journal(journal_path))
    except ValueError as e:
        raise click.ClickException(str(e)) from e


def _options(ctx, config_name) -> AnalysisOptions:
    return AnalysisOptions(
        period=ctx.obj["period"],
        use_cache=ctx.obj["use_cache"],
        include_context=False,
        scoring_config=get_scoring_config(config_name),
    )


def _save(out_dir: Path, name: str, data, markdown: str) -> None:
    atomic_write_text((out_dir / f"{name}.json"), to_json(data))
    atomic_write_text((out_dir / f"{name}.md"), markdown)
    echo_status(f"  Saved: {out_dir / (name + '.json')}, {out_dir / (name + '.md')}")
