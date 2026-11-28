"""Signal backtests: backtest."""

import sys
from contextlib import nullcontext

import click

from ..data_fetcher import DataFetcher
from .common import (
    config_option,
    echo_status,
    get_scoring_config,
    to_json,
    workers_option,
)


def _parse_horizons(ctx, param, value):
    if value is None:
        return None  # the default depends on --fundamentals
    try:
        horizons = sorted({int(h) for h in value.split(",") if h.strip()})
    except ValueError as e:
        raise click.BadParameter("use whole months, e.g. 1,3,6") from e
    if not horizons or horizons[0] < 1 or horizons[-1] > 24:
        raise click.BadParameter("use months between 1 and 24, e.g. 1,3,6")
    return horizons


@click.command()
@click.argument("universe", nargs=-1, required=True)
@click.option(
    "--years", default=5, show_default=True, type=click.IntRange(1, 15), help="Years to test."
)
@click.option(
    "--horizons",
    default=None,
    callback=_parse_horizons,
    help="Forward return horizons in months.  [default: 1,3,6; 1,3,6,12 with --fundamentals]",
)
@click.option(
    "--fundamentals",
    is_flag=True,
    help="Test the fundamental and valuation measures on SEC filings as they were (US only).",
)
@click.option(
    "--price-scores",
    is_flag=True,
    help="With --fundamentals: also the technical and risk scores and the full composite.",
)
@config_option()
@workers_option()
@click.option("--json", "as_json", is_flag=True, help="Print the summary as JSON.")
@click.option("--save/--no-save", default=True, show_default=True, help="Write results files.")
@click.pass_context
def backtest(
    ctx, universe, years, horizons, fundamentals, price_scores, config_name, workers, as_json, save
):
    """How well did the signals predict the next months?

    Walks through every month-end of the last --years years. At each one, it
    scores every ticker using only what was known that day, then measures the
    returns over the next --horizons months.

    Without --fundamentals, the price signals: the technical and risk
    dimensions, the composite of the two (with the preset's score bands,
    Strong to Poor), 12-1 momentum, and low volatility, against each ticker's
    home benchmark. Reports the rank IC, the top-minus-bottom quintile spread,
    the hit rate, and the returns per band, with 95% intervals. Yahoo's
    statements are restated and undated, so they can't be tested this way.

    With --fundamentals, the measures the fundamental and valuation
    dimensions are built on, the dimension scores, the screen's factor
    composite and the red flags, from the annual reports each company had
    filed with the SEC by that month-end. US filers only. For sp500 the
    universe is the index as it was each month, former members included; any
    other universe is today's list. Each measure gets the rank IC within its
    sector and an outcome under the decision rule in docs/ROADMAP.md.

    UNIVERSE works as in `screen` (sp100, obx, watchlist, a file, tickers).
    The first run downloads up to 10 years of prices per ticker (the whole
    history with --fundamentals, about 1 MB per ticker).

    \b
    Examples:
      quant backtest sp100
      quant backtest obx --years 3 --horizons 1,3
      quant backtest sp100 --config growth --no-save
      quant backtest sp500 --fundamentals --years 14
      quant backtest sp500 --fundamentals --years 14 --price-scores
    """
    from ..backtest import DEFAULT_HORIZONS, FUNDAMENTAL_HORIZONS, render_text, save_backtest

    if price_scores and not fundamentals:
        raise click.UsageError("--price-scores goes with --fundamentals.")
    horizons = horizons or list(FUNDAMENTAL_HORIZONS if fundamentals else DEFAULT_HORIZONS)
    run = _run_fundamentals if fundamentals else _run_prices
    result, data = run(ctx, universe, years, horizons, config_name, workers, as_json, price_scores)

    if as_json:
        click.echo(to_json(data))
    else:
        click.echo(render_text(data))
    if save:
        for path in save_backtest(result, data, ctx.obj["output_dir"]):
            echo_status(f"  Saved: {path}")


def _resolve(ctx, universe):
    from ..screening import resolve_universe

    try:
        resolved = resolve_universe(
            list(universe),
            data_dir=ctx.obj["output_dir"],
            use_cache=ctx.obj["use_cache"],
            watchlist_path=ctx.obj["watchlist_file"],
        )
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    if not resolved.tickers:
        raise click.ClickException("Universe is empty.")
    return resolved


def _progress_bar(count: int, as_json: bool):
    if as_json:
        return nullcontext(None)
    return click.progressbar(length=count, label="  Tickers", file=sys.stderr)


def _run_prices(ctx, universe, years, horizons, config_name, workers, as_json, price_scores):
    from ..backtest import backtest_to_dict, run_backtest

    resolved = _resolve(ctx, universe)
    if not as_json:
        echo_status(f"  Backtesting {len(resolved.tickers)} tickers over {years} years...")
    with _progress_bar(len(resolved.tickers), as_json) as bar:
        result = run_backtest(
            resolved.tickers,
            fetcher=DataFetcher(cache_dir=ctx.obj["output_dir"]),
            years=years,
            horizons=horizons,
            config=get_scoring_config(config_name),
            use_cache=ctx.obj["use_cache"],
            workers=workers,
            universe_label=resolved.label,
            progress=lambda ticker, error: bar.update(1) if bar else None,
        )
    return result, backtest_to_dict(result)


def _run_fundamentals(ctx, universe, years, horizons, config_name, workers, as_json, price_scores):
    from ..backtest import fundamentals_to_dict, past_universe, run_fundamentals_backtest
    from ..screening import BUILTIN_INDEXES, INDEXES_WITH_HISTORY, load_index_history

    output_dir = ctx.obj["output_dir"]
    use_cache = ctx.obj["use_cache"]
    index = universe[0].strip().lower() if len(universe) == 1 else ""
    if index in INDEXES_WITH_HISTORY:
        # The index as it was: its members each month, former ones included
        try:
            history = load_index_history(BUILTIN_INDEXES[index], output_dir, use_cache)
        except ValueError as e:
            raise click.ClickException(str(e)) from e
        past = past_universe(index, years, index_history=history)
    else:
        resolved = _resolve(ctx, universe)
        past = past_universe(resolved.label, years, tickers=resolved.tickers)
    if not past.months:
        raise click.ClickException("No test months: the index's change log starts too late.")

    if not as_json:
        members = "members as they were" if past.as_it_was else "today's list"
        echo_status(
            f"  Backtesting {len(past.tickers)} tickers ({members}) over "
            f"{len(past.months)} months from SEC filings..."
        )
    try:
        with _progress_bar(len(past.tickers), as_json) as bar:
            result = run_fundamentals_backtest(
                past,
                fetcher=DataFetcher(cache_dir=output_dir),
                horizons=horizons,
                config=get_scoring_config(config_name),
                use_cache=use_cache,
                workers=workers,
                price_scores=price_scores,
                progress=lambda ticker, error: bar.update(1) if bar else None,
            )
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    return result, fundamentals_to_dict(result)
