"""Point-in-time statements from SEC filings: statements."""

from datetime import date

import click

from ..data_fetcher import DataFetcher
from .common import echo_status, to_json


@click.command()
@click.argument("ticker")
@click.option(
    "--as-of",
    "as_of",
    type=click.DateTime(formats=["%Y-%m-%d"]),
    default=None,
    help="Only filings made on or before this date count (default: today).",
)
@click.option(
    "--no-splits",
    is_flag=True,
    help="Leave share and per-share figures as filed (no Yahoo split history).",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
@click.pass_context
def statements(ctx, ticker, as_of, no_splits, as_json):
    """A US company's annual statements as its SEC filings showed them on a date.

    Yahoo serves only the latest restated statements. SEC EDGAR keeps every
    figure with the date it was filed, so this rebuilds the statements an
    investor could read on --as-of: the newest five fiscal years from the
    annual reports filed by then. A restatement filed later doesn't show.

    Compare the output with the company's 10-K of that time to check it.
    US filers only (the SEC has no statements for Oslo). Free, no key; set
    `edgar_user_agent` in config.json to your name and email, as the SEC asks.

    \b
    Examples:
      quant statements AAPL
      quant statements AAPL --as-of 2019-12-31
      quant statements KO --as-of 2015-03-01 --json
    """
    from ..edgar import FactsStore, shares_as_of, split_events, statements_as_of
    from ..edgar.render import render_text, to_dict

    ticker = ticker.upper()
    output_dir = ctx.obj["output_dir"]
    use_cache = ctx.obj["use_cache"]
    when = as_of.date() if as_of else date.today()

    try:
        facts = FactsStore(output_dir).company_facts(ticker, use_cache=use_cache)
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    if facts is None:
        raise click.ClickException(
            f"The SEC has no filed figures for {ticker}. Only US filers are covered, "
            "and a company that has since been delisted is no longer in its ticker list."
        )

    splits = []
    if not no_splits:
        frames = DataFetcher(cache_dir=output_dir).fetch_dividends(ticker, use_cache=use_cache)
        splits = split_events(frames.get("splits"))
        if not as_json:
            echo_status(
                f"  {len(splits)} split(s) in Yahoo's history"
                + (": " + ", ".join(f"{d} {r:g}:1" for d, r in splits) if splits else "")
            )

    filed = statements_as_of(facts, when, splits)
    shares = shares_as_of(facts, when, splits)
    if as_json:
        click.echo(to_json(to_dict(ticker, facts.get("entity"), filed, shares)))
    else:
        click.echo(render_text(ticker, facts.get("entity"), filed, shares, not no_splits))
    if filed.empty:
        raise click.ClickException(f"No annual report filed by {when.isoformat()} for {ticker}.")
