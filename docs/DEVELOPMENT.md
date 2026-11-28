# Development

For working on the code. Using the tool is covered in the [README](../README.md); the plan ahead is in [ROADMAP.md](ROADMAP.md), and what is built, with the decisions behind it, in [DESIGN.md](DESIGN.md).

## Setup and checks

```bash
pip install -e ".[all,dev]" -c constraints.txt
```

`constraints.txt` pins every package (dev tools included) to the versions the suite last passed with; pyproject.toml keeps loose floors. Its header says how to update it. Without `-c`, pip takes the latest releases, which is how to try an upgrade before updating the file.

CI (`.github/workflows/ci.yml`) runs these four on `ubuntu-latest` and `windows-latest`, with the same constraints, and all of them block a merge:

```bash
ruff check src tests
ruff format --check src tests
mypy src --ignore-missing-imports
pytest -q
```

pytest's settings are in pyproject.toml: `strict` (unknown markers and config keys are errors, a passing xfail fails) and `filterwarnings = ["error"]`, so a new deprecation warning, or a `ResourceWarning` from an unclosed socket or file, fails the test that triggers it. Silence one deliberately with `@pytest.mark.filterwarnings("ignore:...")` on that test, never globally.

Chain them with `&&` locally, so a failure stops the rest. `ruff check --fix` and `ruff format` fix most lint and format issues. The rules (in pyproject.toml) include bugbear and pyupgrade, so annotations use the modern forms: `list[str]`, `X | None`, `collections.abc.Callable`. mypy runs with `check_untyped_defs`, so the bodies of unannotated functions are checked too. mypy skips untyped libraries (yfinance, finta, toon, seaborn, matplotlib); `pandas-stubs` and `types-requests` come with the `dev` extra.

## Conventions

- **Tests run offline:**
  - The `fake_market` fixture in `tests/conftest.py` replaces `yfinance.Ticker`, `Industry`, `Sector` and `screen` with a synthetic market. You can configure its prices, info, statements, exchange listings, failures and rate limits, and it counts calls. With it, the real fetcher, cache, analyzers and scorer all run without the network.
  - The autouse `_isolated` fixture runs every test in its own `tmp_path` working directory with default settings, and blocks the network. yfinance's `Ticker`, `Industry`, `Sector` and `screen` raise until `fake_market` replaces them (yfinance goes through curl_cffi, which a socket block alone misses). Commands read `portfolio/`, `watchlist.toml` and `config.json` and write `data/` in the working directory; before this, a test run from the repo once wrote into the real score history.
  - Use `tmp_path` as the cache dir.
  - `sample_data_dir` builds full reports for a few tickers once per session.
  - Plain builders a test imports (`make_prices`, `make_statements`, `make_context`, `make_scoring`, `mock_report_data`, `steady_company` for SEC filings, ...) live in `tests/helpers.py`. Fixtures stay in `conftest.py`. No test imports `conftest` or another test module, and no test edits `sys.path` (`pythonpath = ["."]` in pyproject.toml).
- **Live checks:** run against Yahoo by hand, with the commands in the README. A refactor is checked with before/after snapshots of the help pages, the CLI output and the report files.
- **Private data stays out of git:**
  - Never put real holdings, amounts or account numbers in committed files: code, tests, docs or CLI help.
  - `portfolio/`, `watchlist.toml`, `config.json` and `data/` are gitignored.
  - Tests use made-up tickers and amounts.
- **Yahoo units:** `debtToEquity` is a percentage (150 = 1.5x), and `risk_free_rate` is a decimal (0.04). Market cap is in the major currency unit, even for a GBp listing.
- **Writing files:** go through `utils.files.atomic_write_text` (or `atomic_write` for `to_csv`): a unique temp file in the same folder, then `os.replace`. A crash or two writers at once never leave a truncated cache, history, watchlist, journal or portfolio file.
- **Empty results from yfinance:** yfinance hides most failures, throttling included, behind empty frames or a near-empty `info`. `DataFetcher` treats an all-empty refresh as a failure when a cached copy exists: it returns the expired cache and leaves the file's age alone, so the freshness warning shows. An all-empty result with no older copy is cached, but only trusted for `EMPTY_RESULT_TTL_HOURS` (12), so a throttled first fetch heals at the next daily run.
- **Cache version:** bump `INFO_CACHE_VERSION` in `data_fetcher.py` whenever `get_ticker_info` gains a field, so older cached info is refetched.
- **Style:** match the surrounding code. Decision rules are explicit, testable functions with their thresholds as module constants (see `vetting/red_flags.py`, `portfolio/review.py::decide_action` and `portfolio/rebalance.py::propose_trades`). Every rule gets a test with synthetic data.

## How the code fits together

- **`pipeline.analyze_ticker(ticker, fetcher, options) -> AnalysisBundle`** fetches, analyzes and scores one ticker, with no file I/O.
  - The bundle holds `.report` (the JSON-shaped dict), `.scoring` (a `ScoringResult`), the analyzer objects, `.errors` and `.freshness_warnings`.
  - Statements are converted into the listing currency here, once.
- **`data_fetcher.DataFetcher`** has a cache expiry per resource. When a refresh fails, it falls back to the expired cache. `fetcher.freshness(ticker)` records when each resource was fetched.
- **`markets.benchmark_for(ticker)`** maps an exchange suffix to its home index. Use `utils.financial.trading_dates` / `align_daily_returns` whenever two price series from different exchanges are compared.
- **`reporting.ReportGenerator`** runs the pipeline, then writes the report files (`reporting/markdown.py` builds report.md).
- **`vetting.vet_ticker`** is the pipeline plus peers, red flags, 13F activity and the verdict. `VetResult.base_scoring` keeps the score before the peer rescale, and that is what the score history stores.
- **`portfolio`:**
  - `review_portfolio` vets every holding, values it in the base currency, and calls `exposure.measure_exposure` and `targets.target_weights`.
  - `rebalance.propose_trades` turns the review into trades.
  - `review.MarketData` memoizes FX rates and the 2-year closes for a run.
- **`screening.Screener`** ranks a universe with `discovery.FactorRanker`, then runs `analyze_ticker` on the top N.
- **`tracking`** holds the watchlist, the score history (`data/_history/scores.csv`), `track_changes` and the decision journal (`journal.check_thesis` holds the broken/recheck rules). `utils.notify.toast` sends the Windows notification for `changes --notify`.
- **`snapshots.take_snapshot`** saves a monthly capture per ticker (Yahoo's raw info, statements, earnings, estimates) under `data/_snapshots/YYYY-MM/`, with a manifest of the month's universe. `read_snapshot` returns the same frames the analyzers get from the cache. It is a record, not a cache: nothing may delete or rewrite an earlier month.
- **`edgar`** is everything from the SEC: `SecClient` (one paced, retrying session, also used by the 13F source), `FactsStore` (ticker to CIK, and each company's XBRL facts, slimmed and cached under `data/_edgar/`), and `statements_as_of(facts, date, splits)`, which rebuilds the annual statements known on a date in the data fetcher's layout, so the real analyzers run on them. The row-to-concept map is data (`INCOME_ROWS`, `BALANCE_ROWS`, `CASH_FLOW_ROWS` in `edgar/statements.py`); add a concept there, with a test.
- **`backtest.run_backtest`** scores price-only signals at past month-ends; `stats` computes IC, spreads and bands with Newey-West errors. **`backtest.run_fundamentals_backtest`** does the same for the fundamental and valuation measures of US filers, from SEC filings as they were (`point_in_time`), on the index as it was (`screening.load_index_history`); `decision` applies the rule in ROADMAP.md.
- **Concurrency:** `utils.concurrency.run_concurrently(fn, items, workers)` yields `(item, result, error)` and never raises.
- **Rendering:** each command's output is built as `vetting.render` sections (text and Markdown from the same `Section` list).

## Project structure

```
quant-analysis/
+-- src/
|   +-- cli/                         # `quant` group + one module per command group
|   |   +-- analyze.py               # report, score, vet, compare, watch
|   |   +-- find.py                  # screen, discover
|   |   +-- chat.py                  # chat
|   |   +-- portfolio.py             # import-portfolio, review, rebalance
|   |   +-- track.py                 # watchlist, changes, journal
|   |   +-- snapshot.py              # snapshot
|   |   +-- edgar.py                 # statements
|   |   +-- backtest.py              # backtest
|   |   +-- common.py                # shared options and helpers
|   +-- data_fetcher.py              # Yahoo Finance fetching, cache with expiry
|   +-- pipeline.py                  # fetch -> analyze -> score for one ticker
|   +-- markets.py                   # exchange suffix -> benchmark index
|   +-- config.py                    # config.json settings
|   +-- llm.py                       # chat: providers, context building
|   +-- analysis/
|   |   +-- technical.py             # indicators (finta)
|   |   +-- fundamental.py           # growth, margins, Piotroski, Altman, Beneish
|   |   +-- valuation.py             # DCF, reverse DCF, Monte Carlo, DDM, earnings
|   |   +-- risk.py                  # volatility, ratios, drawdowns, VaR, beta
|   +-- scoring/
|   |   +-- bands.py                 # band names (Strong..Poor), old-name mapping, the no-forecast notes
|   |   +-- config.py                # weights, thresholds, presets
|   |   +-- dimensions.py            # the four dimension scorers
|   |   +-- scorer.py                # StockScorer: composite, signal, strengths/concerns
|   |   +-- trade_levels.py          # entry, stop and target levels
|   +-- vetting/
|   |   +-- red_flags.py             # one function per rule
|   |   +-- peers.py                 # Yahoo industry/sector peers, percentiles
|   |   +-- ownership.py             # 13F fund activity from the discover cache
|   |   +-- verdict.py               # fair value range, signal flip prices
|   |   +-- vet.py                   # vet_ticker(), the verdict summary
|   |   +-- render.py                # sections -> text / Markdown
|   +-- portfolio/
|   |   +-- nordnet.py               # Nordnet exports -> portfolio.csv
|   |   +-- review.py                # review_portfolio(), decide_action()
|   |   +-- exposure.py              # weekly base-currency risk, beta, factor tilts
|   |   +-- targets.py               # equal-risk-contribution targets, targets.toml
|   |   +-- rebalance.py             # propose_trades(), accounts, AF tax
|   |   +-- fit.py                   # portfolio_fit(): a candidate's effect, for vet
|   |   +-- render.py                # review and rebalance output
|   +-- screening/
|   |   +-- universe.py              # index lists, whole exchanges, ticker files, discover picks
|   |   +-- screener.py              # two-stage screen
|   +-- discovery/
|   |   +-- models.py                # holdings, portfolios, signals
|   |   +-- analyzer.py              # cross-portfolio patterns
|   |   +-- enrichment.py            # CUSIP -> ticker (OpenFIGI), sector/industry
|   |   +-- factor_ranking.py        # cross-sectional factor ranking
|   |   +-- render.py                # discover output
|   |   +-- sources/                 # pluggable sources (base.py, edgar_13f.py)
|   +-- tracking/
|   |   +-- watchlist.py             # watchlist.toml
|   |   +-- history.py               # score history
|   |   +-- changes.py               # what moved since the last run
|   |   +-- journal.py               # decisions, thesis checks, look-back
|   +-- edgar/
|   |   +-- client.py                # paced, retrying session for sec.gov
|   |   +-- facts.py                 # ticker -> CIK, company facts cache
|   |   +-- statements.py            # annual statements and share count as of a date
|   |   +-- render.py                # `quant statements` output
|   +-- snapshots/
|   |   +-- archive.py               # monthly point-in-time captures, manifest, resumable run
|   +-- backtest/
|   |   +-- engine.py                # price signals at past month-ends, forward returns
|   |   +-- point_in_time.py         # one company on a past date, from its SEC filings
|   |   +-- fundamentals.py          # the fundamentals backtest on the index as it was
|   |   +-- stats.py                 # IC (also within sector), quintile spread, hit rate, bands
|   |   +-- decision.py              # the decision rule applied to the observations
|   |   +-- render.py                # output and saving
|   +-- comparison/
|   |   +-- comparator.py            # compare, correlations, inverse-volatility weights
|   |   +-- formatters.py            # tables, heatmap
|   +-- reporting/
|   |   +-- generator.py             # report files
|   |   +-- markdown.py              # report.md
|   |   +-- sections.py              # report sections
|   +-- utils/                       # concurrency, fx, financial maths, notify, serialization, TOON
+-- scripts/
|   +-- daily.ps1                    # the daily `changes` and `snapshot` run for Task Scheduler
+-- examples/
|   +-- python_api.py                # the Python API, end to end (see examples/README.md)
+-- tests/                           # one test_*.py per area; conftest.py has the fake market, helpers.py the builders
+-- docs/
    +-- ROADMAP.md                   # the plan ahead: status, next steps, open phases
    +-- DESIGN.md                    # what is built, the decisions behind it, known limits
    +-- REVIEW-2026-11.md            # findings of the November 2026 code review (closed)
    +-- DEVELOPMENT.md               # this file
```

## Python API

The CLI is the main interface. For notebooks and scripts, the same entry points are available directly; [examples/python_api.py](../examples/python_api.py) runs them end to end.

```python
from src.pipeline import AnalysisOptions, analyze_ticker
from src.scoring import ScoringConfig

# Compute only (no files written)
bundle = analyze_ticker("AAPL", options=AnalysisOptions(scoring_config=ScoringConfig.value_investor()))
print(f"{bundle.scoring.composite_score:.0f}/100  ({bundle.scoring.signal})")

# Compute and write report files
from src.reporting import ReportGenerator
report_data = ReportGenerator(output_dir="data").generate_full_report("AAPL", period="1y")

# Screen a universe
from src.screening import Screener, ScreenFilters, resolve_universe
universe = resolve_universe(["sp100"])
result = Screener().run(universe.tickers, ScreenFilters(min_market_cap=100e9), top_n=10)
for c in result.scored:
    print(c.ticker, c.scoring.composite_score, c.factor_rank)

# Vet one ticker
from src.vetting import render_text, vet_ticker
vet = vet_ticker("AAPL", peers=["MSFT", "GOOGL", "META"])
print(render_text(vet.to_dict()))

# Review a portfolio file and propose trades
from pathlib import Path
from src.portfolio import load_portfolio, load_targets, rebalance_portfolio, review_portfolio
holdings, _ = load_portfolio(Path("portfolio/portfolio.csv"))
settings = load_targets(Path("portfolio/targets.toml"))
review = review_portfolio(holdings, targets=settings)
proposal = rebalance_portfolio(review, ["AAPL"], settings, cash=10_000)
print(proposal.to_dict()["trades"])
```
