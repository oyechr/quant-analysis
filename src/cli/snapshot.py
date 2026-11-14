"""The snapshot archive: a monthly record of what Yahoo showed."""

from datetime import datetime
from pathlib import Path

import click

from ..config import get_config
from ..data_fetcher import DataFetcher
from ..paths import SNAPSHOTS
from .common import echo_progress, echo_status, to_json

PROGRESS_EVERY = 25


@click.command()
@click.argument("universe", nargs=-1)
@click.option(
    "--dir",
    "snapshot_dir",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="Archive folder (default: snapshot_dir in config.json, else <output-dir>/_snapshots).",
)
@click.option(
    "--workers",
    default=None,
    type=click.IntRange(1, 8),
    help="Tickers fetched in parallel (default: 2; more gets throttled).",
)
@click.option("--status", "status_only", is_flag=True, help="List the months archived and exit.")
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
@click.pass_context
def snapshot(ctx, universe, snapshot_dir, workers, status_only, as_json):
    """Save this month's point-in-time snapshot of a universe.

    Yahoo shows only the latest restated statements and today's ratios and
    analyst estimates, so what it showed on a past date can't be fetched
    later. This saves it, once a month per ticker: Yahoo's full info, the
    statements, the earnings history and the analyst estimates. After a year
    or two that is a point-in-time record for testing the fundamental and
    valuation scores on markets no free source covers. Only companies are
    saved: bonds, funds and duplicate lines are left out.

    UNIVERSE is resolved like `quant screen` (oslo, stockholm, nordic, obx,
    a ticker file, tickers); without one, `snapshot_universes` from
    config.json is used (default: oslo). A ticker already complete for the
    month is skipped, so the command is safe to run every day: only the first
    run of a month, or what an interrupted or throttled run left, fetches
    anything.

    The archive can't be rebuilt. Set `snapshot_dir` in config.json to a
    folder that is backed up or synced.

    \b
    Examples:
      quant snapshot                 # the configured universes (default: oslo)
      quant snapshot nordic
      quant snapshot --status
    """
    from ..screening import resolve_universe
    from ..snapshots import DEFAULT_WORKERS, FAILED, PARTIAL, archive_status, take_snapshot

    output_dir = ctx.obj["output_dir"]
    config = get_config()
    root = snapshot_dir or Path(config.snapshot_dir or Path(output_dir) / SNAPSHOTS)

    if status_only:
        rows = archive_status(root)
        if as_json:
            click.echo(to_json(rows))
        elif not rows:
            click.echo(f"  No snapshots in {root} yet. Take the first with: quant snapshot")
        else:
            click.echo(f"\n  Snapshot archive: {root}\n")
            click.echo(
                f"  {'Month':<9} {'Companies':>9} {'Complete':>9} {'Partial':>8} "
                f"{'Failed':>7} {'Pending':>8} {'Left':>5}  Universes"
            )
            for row in rows:
                click.echo(
                    f"  {row['month']:<9} {row['tickers']:>9} {row['complete']:>9} "
                    f"{row['partial']:>8} {row['failed']:>7} {row['pending']:>8} "
                    f"{row['left']:>5}  {', '.join(row['universes'])}"
                )
            click.echo(
                "\n  Complete: with statements. Partial: no statements (yet)."
                " Pending: not reached.\n  Left: still to be tried this month.\n"
            )
        return

    specs = list(universe) or list(config.snapshot_universes)
    if not specs:
        raise click.UsageError("No UNIVERSE given and snapshot_universes in config.json is empty.")
    now = datetime.now()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    try:
        resolved = resolve_universe(
            specs,
            data_dir=output_dir,
            use_cache=ctx.obj["use_cache"],
            watchlist_path=ctx.obj["watchlist_file"],
            # This month's listing: last month's would miss the new listings
            max_age_hours=(now - month_start).total_seconds() / 3600,
        )
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    if not resolved.tickers:
        raise click.ClickException("The universe has no tickers.")

    done = 0

    def progress(ticker: str, status: str, detail: str | None) -> None:
        nonlocal done
        done += 1
        if status == FAILED:
            echo_progress(ticker, detail or status)
        elif status == PARTIAL:
            echo_status(f"  - {ticker}: {detail or status}")
        if done % PROGRESS_EVERY == 0:
            echo_status(f"  {done} done")

    if not as_json:
        echo_status(f"  Snapshot of {resolved.label}: {len(resolved.tickers)} ticker(s)...")
    run = take_snapshot(
        resolved.tickers,
        fetcher=DataFetcher(cache_dir=output_dir),
        root=root,
        universe=resolved.label,
        use_cache=ctx.obj["use_cache"],
        workers=workers or DEFAULT_WORKERS,
        today=now.date(),
        progress=None if as_json else progress,
    )

    data = run.to_dict()
    if as_json:
        click.echo(to_json(data))
    else:
        click.echo(
            f"  Snapshot {run.month} ({run.universe}): {data['complete']} complete, "
            f"{data['partial']} without statements, {data['failed']} failed, "
            f"{data['pending']} not reached, of {run.total} companies"
            + (f"; {run.other_lines} other lines left out" if run.other_lines else "")
        )
        click.echo(f"  Saved {run.captured} this run; {run.left} left to try. Folder: {run.folder}")
    if run.throttled:
        raise click.ClickException(
            f"Yahoo is throttling; stopped with {run.left} ticker(s) left. "
            "Run `quant snapshot` again later (the daily task does)."
        )
