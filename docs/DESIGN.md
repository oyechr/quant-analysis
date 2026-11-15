# Design notes

What is built, the decisions behind it, and its known limits, by area. For the plan ahead see [ROADMAP.md](ROADMAP.md); for setup, conventions and the module map see [DEVELOPMENT.md](DEVELOPMENT.md); for using the tool see the [README](../README.md).

Each note is the current state, not the story of how it got there. The phase-by-phase build log up to 14 November 2026 is in git (`git show e60dabf:docs/ROADMAP.md`), and the findings of the November 2026 code review are in [REVIEW-2026-11.md](REVIEW-2026-11.md).

## Phases

| Phase | What it added | Finished |
|-------|---------------|----------|
| 0 | Compute/render split (`pipeline.analyze_ticker`), cache expiry, home benchmarks | 2026-09 |
| 1 | `quant screen`: universes, two-stage screen | 2026-09 |
| 2, 2b-2d | `quant vet`: red flags, peers, 13F ownership, verdict, currency conversion, the DCF rewrite | 2026-10-22 |
| 3 | `quant import-portfolio`, `quant review` | 2026-10-22 |
| 4 | Watchlist, score history, `quant changes` | 2026-10-24 |
| 5 | Price-only backtest; the signal bands documented as rules of thumb | 2026-10-23 |
| 6, 6b | Cleanup; a correctness review of the decision code (10 fixes) | 2026-10-24 |
| 7 | Exposure, equal-risk targets, `quant rebalance` | 2026-10-25 |
| S1 | Daily `changes` task with a notification; the decision journal | 2026-11-05 |
| R | Best-practice review, batches A-I (about 100 findings) | 2026-11-14 |
| S2 | Snapshot archive, exchange-wide universes | 2026-11-14 |
| 8a | SEC company facts, statements as of a date (`quant statements`) | 2026-11-14 |
| 8b | Fundamentals backtest on the S&P 500 as it was (`quant backtest --fundamentals`) | built 2026-11-15; live check pending |

## Data

- **One source:** Yahoo Finance through yfinance. The free tiers of FMP, Finnhub and Alpha Vantage cover Oslo poorly; Børsdata and EODHD need a paid plan; SEC XBRL is free but US-only (Phase 8 uses it). Nordnet's API is closed to private customers, so holdings come from its export files.
- **Cache:** `data/TICKER/cache/`, with an expiry per resource (`cache_ttl_hours`). A failed refresh falls back to the expired cache, and `fetcher.freshness(ticker)` reports each resource's real fetch time, so stale data is flagged and never silent.
- **Empty is usually failure.** Throttled, yfinance returns empty statements or a near-empty `info` instead of raising. An all-empty refresh keeps the older cache; an all-empty first fetch is trusted for only 12 hours. (Seen live: one throttled run scored all 37 holdings without fundamentals.)
- **Rate limits:** every Yahoo call goes through one shared `RateLimitBackoff`: 3 retries on HTTP 429, exponential with jitter, and one pause shared by all threads.
- **Price bars:** daily bars carry tz-naive trading dates on both the fresh and the cached path (`normalize_bar_index`). A bar with a non-positive Open/High/Low takes its Close; one without a positive Close is dropped (funds' NAV series).
- **Currencies:** statements are converted into the listing currency once, in the pipeline (`utils/fx.py`); the cache keeps the original. Yahoo's own ratios mix currencies (a NOK market cap over USD revenue), so `adjust_info_ratios` corrects them for the target and for every peer. London listings: prices in pence, Yahoo's market cap in pounds (`market_cap_in_listing_units`). Yahoo's `freeCashflow` is never corrected, because its currency isn't consistent.
- **Units:** Yahoo's `debtToEquity` and dividend yield are percentages. ROE can exceed 100%; it is never guessed from its size.
- **Symbols and files:** `utils.files.ticker_dir` is the one way from a symbol to a folder (it rejects path characters). Every write is atomic (`atomic_write_text`).
- **Universes** (`screening/universe.py`): index lists from Nasdaq's API or Wikipedia (`sp500`, `sp100`, `nasdaq100`, `obx`); whole exchanges from Yahoo's screener (`oslo`, `stockholm`, `copenhagen`, `helsinki`, `nordic`), keeping only rows with a market cap, since Yahoo also lists bonds and second order-book lines as equities; `discover`, `watchlist`, ticker files and literal tickers. Lists are cached for 30 days.

## Scoring

- **Composite:** four dimensions (default weights: technical 25%, fundamental 30%, risk 20%, valuation 25%), each a weighted set of sub-scores on 0-100. A dimension with no data is left out; one with under half its inputs counts proportionally less (`coverage_weight`). The signal comes from the score rounded to whole points.
- **Bands are rules of thumb** (Buy from 65, Hold from 50, Sell from 35). Phase 5 found no edge in the price-only half; the other half is untested until Phase 8. The `SignalThresholds` docstring says so.
- **Curves:** every sub-score goes through `dimensions._piecewise` (linear between points, flat beyond), so there are no jumps at a threshold.
- **Which models apply** is one function, `applicable_quality_models`, shared by the scorer and the red flags: banks and insurers get Piotroski only and skip every cash-flow measure; utilities skip Altman. Altman's original Z is used for industrials, materials and energy, and Z'' for the rest. Beneish is skipped when sales more than tripled, and a partial Beneish (under 5 of 8 inputs) is unscored.
- **Free cash flow** has one definition, `utils.financial.free_cash_flow` (Yahoo's row, else operating cash flow minus capex).
- **Technical:** a cross (MACD, SMA 50/200) scores on the bar it happens, not for as long as the state lasts. Indicator columns have stable keys (`RSI`, not `RSI_14`).
- **Errors are recorded,** not swallowed: `ScoringResult.errors` names a dimension the scorer failed on, and `vet` shows it.
- **Peer-relative P/E:** only `vet` rescales the P/E cutoffs around the peer median (4 or more peers). `VetResult.base_scoring` keeps the score from before that, and it is what the score history stores, so every row is comparable.

## Valuation

- **DCF** (`dcf_enterprise_value`, shared by the DCF, the Monte Carlo and the reverse DCF): starting FCF growth is the 3-year CAGR clamped to -10%..+20%, fading linearly to 2.5% over 10 years, then a Gordon terminal value. The discount rate is a WACC: CAPM cost of equity (risk-free rate, 5% equity premium, Blume-adjusted beta) and after-tax cost of debt. Net debt comes from the balance sheet.
- **Reverse DCF:** the starting growth that the price implies; `vet` prints it.
- **DDM:** Gordon growth at the cost of equity, growth capped at 4%. A dividend not paid within 1.5 of its usual intervals counts as suspended.
- **Banks and insurers:** no DCF or Monte Carlo anywhere (fair value, trade levels, scoring); analyst targets and the DDM only.
- **Known limits:** the latest FCF is the base (cyclicals at a capex peak look expensive); Yahoo's FCF is after interest under US GAAP, so leveraged companies come out slightly low; the DDM is shown even where the payout is small.

## Vetting

- **Red flags** (`vetting/red_flags.py`): one function per rule, each with a test. A share count that jumped once and was otherwise flat is a medium "one-off issuance" (a merger), not high dilution.
- **Peers:** one rule. `--peers` if given; otherwise Yahoo's industry list, filled from its sector list, limited to companies within 0.1x-10x of the target's size, other listings of the same company dropped. Yahoo's lists are mostly US, so Oslo comparisons want `--peers`.
- **Verdict:** Pass (a high red flag, or a Sell signal), Look deeper (a Buy signal with at least Medium confidence), otherwise Watch. Reasons are short phrases, most decisive first.
- **Signal flip prices** come from bisection over a repriced report (`verdict.reprice_report`).
- **13F ownership** reads the `discover` cache; no network.

## Portfolio

- **Input:** `portfolio/portfolio.csv`, one row per account and instrument, built from Nordnet's holdings exports with `quant import-portfolio` and a name-to-ticker map. Gitignored, like everything under `portfolio/`.
- **Actions** (`review.decide_action`, a pure function): Check (no data) > Exit (a Sell signal) > Review (a high red flag with a Hold or Buy signal: look into it before selling, because Altman and Beneish have known false positives) > Trim (overweight, or moving with a larger holding at 0.80 correlation or more) > Add (Look deeper and under target) > Hold. A fund is never Exit or Add.
- **Exposure** (`exposure.py`): two years of weekly returns in NOK (daily closes in Oslo and New York aren't simultaneous, which understates their correlation), Ledoit-Wolf shrinkage towards constant correlation, risk contributions, beta against OSEBX and ACWI in NOK, and holdings-based factor tilts as weighted medians. A listing with under 78 weeks of history is left out and named.
- **Targets** (`targets.py`): equal risk contribution over the free holdings, then position and sector caps from `portfolio/targets.toml` (10% and 35% by default), with per-ticker fixed targets and caps. Exits get 0; Review and Check holdings keep their weight.
- **Rebalance** (`rebalance.propose_trades`, pure, in explicit steps): sell Exits, trim, fit the sector cap, buy Adds, then buy candidates that are Look deeper and don't move with a holding. Whole shares; trades under `min_trade` are dropped; each trade not made is noted with its reason.
- **Accounts:** sales come from the ASK first; a buy of a non-EEA company is AF-only; a sale in the AF shows the estimated tax at 37.84% (signed, so losses offset gains; the shielding deduction is ignored). An account with no known type gets a warning, not a silent default.
- **Not modelled:** trading costs and a no-trade band (Phase 10).

## Tracking

- **Watchlist:** `watchlist.toml`, one table per ticker (thesis, added, target, stop). Gitignored.
- **Score history:** `data/_history/scores.csv`, one row per date, ticker and preset; written by every command that scores. No row without both a score and a price.
- **`quant changes`:** rescoring against the latest row from an earlier day: signal changes, a score move of 3 or more, a dimension move of 5 or more, new or cleared red flags, price against target and stop, earnings within 14 days. Without tickers it covers the watchlist, the holdings and the open journal theses.
- **Daily task:** `scripts/daily.ps1` on weekdays at 07:30 (`changes --save --notify`, then `snapshot`), with a Windows toast only when something is new.
- **Journal:** `portfolio/journal.toml`, one `[[decision]]` per buy, add, trim or sell, with the score, signal and red flags at the time. A thesis is *broken* below its stop, under its minimum score, or on a Sell signal or high flag that wasn't there at the decision; *check* at its target or review date, or after a 10-point score drop. `journal lookback` compares each decision with its home benchmark.

## Backtest (price-only)

- **Method:** at each month-end, each ticker is scored on the 252 bars up to that day with the real `TechnicalAnalyzer`, `RiskMetrics` and `StockScorer`; forward returns run month-end to month-end, raw, against the home benchmark, and beta-adjusted. A test checks that later prices can't change earlier signals.
- **Statistics:** per-month cross-sections first, then the mean over months with Newey-West errors: rank IC, top-minus-bottom quintile spread, hit rate, and returns per signal band.
- **Result (sp100 and OBX, October 2021 to October 2026):** no edge in the composite, the technical or the risk score; momentum leaned positive within noise; low volatility lost, partly through low beta in a rising market. The weights were left unchanged then; Phase 8 reruns these signals under its decision rule.
- **Limits:** today's index members (survivorship), no costs, and no fundamentals or valuation.

## Backtest (fundamentals)

`quant backtest UNIVERSE --fundamentals`. The decision rule it serves is in [ROADMAP.md](ROADMAP.md), Phase 8.

- **The index as it was** (`screening.load_index_history`, `IndexHistory`): today's S&P 500 list from its Wikipedia page and the change table from "Historical components of the S&P 500" (`IndexSource.changes_url`; Wikipedia moved the table there), fetched together and cached in `data/_universes/sp500_history.json`. Membership on a date follows by undoing the changes after it; a change counts from its effective date. The table names tickers as they were, so a company renamed since (FB to META) is not found when its addition is undone and counts as a member from the start; the report lists those steps for the test window. Months before the table's first change are left out.
- **The table as of 15 November 2026:** 415 changes back to 1976, complete enough from 2011 (16-30 a year; 8-13 a year for 2007-2010, a handful before). Undone from today's 503 tickers it gives 504-508 members at each year-end from 2011, and 781 tickers for a 14-year window. Nine steps in that window don't fit (FB, FLT, RE, DLPH, KORS, FOX, UA.C, AGN, SATS), which leaves about five of today's members (META, CPAY, EG, APTV among them) counted for some months before they joined.
- **Prices:** `fetch_ticker(auto_adjust=False)` gives the quoted close and an `Adj Close` column, cached in its own file (`prices_max_1d_raw.csv`). The quoted close is for the market cap; `adjusted_bars` turns the same frame into the dividend-adjusted one for returns, and its `Stock Splits` column is the split history. The whole history is fetched, so every split is in it. The benchmark is `^SP500TR`, because returns include dividends (falling back to `^GSPC` with a note).
- **What was known** (`backtest.point_in_time.FiledHistory`): a filing counts from the day after its date, since most annual reports come after the close. Statements more than 550 days past their fiscal year-end are not used (the company stopped filing), and the same for the share count. Statements are rebuilt only when a new annual report or a split has come.
- **Share count:** the count on file (`edgar.shares_as_of`) when it was filed within 550 days. A company with several share classes reports it per class, which company facts leave out, so there is none, or an old one from before the classes were reported apart (2010 for Visa, Mastercard, Comcast, UPS and Accenture). The latest annual report's diluted average then stands in. On the S&P 100 that left two tickers without a count (BRK-B and V) and none outside the 15% check.
- **Market cap:** Yahoo's unadjusted close is still split-adjusted, so a past close is in the shares of the newest bar. The share count known on the date is put on that basis, and a later split changes neither the cap nor a ratio built on it (tested). The latest cap is checked against Yahoo's; outside 15%, every measure built on the cap is left out for that ticker.
- **The real code runs:** `FundamentalAnalyzer` on the filed statements with a rebuilt info dict (Yahoo's units), `StockScorer` on its output, and five red-flag rules. Valuation is the P/E and the FCF yield only; the scorer rescales over what it has. The bank, insurer and utility rules apply through today's sector.
- **Factor composite:** the screen's stage-1 ranking uses Yahoo's info only, so `FactorRanker` gets the rebuilt info fields plus momentum and volatility from the price window, ranked within each month's members.
- **Statistics** (`stats.rank_ic`): ranks within sector and month, centred, pooled into one correlation per month; a sector needs 10 tickers that month. Mean over months with Newey-West errors (h-1 lags). `backtest.decision` applies the rule: outcome from the 1-month IC and its mean in each half of the window, the action from `Measure.supported`, the red flags from the 12-month return of flagged stocks minus the others (5 or more of each in a month).
- **Curve check:** a sub-score's rank IC equals its raw measure's unless the curve is flat or runs the other way. The flat share is the share of observations whose score is shared by one with a different input.
- **Candidates:** the rule's "keeps its weight" has no meaning for a measure that has none, so a candidate passes only when confirmed.
- **Speed:** about 10 ms per ticker-month (half of it `FundamentalAnalyzer`), so about 15 minutes for 500 members over 14 years after the downloads; `--price-scores` adds about 50 ms per ticker-month.
- **Tests:** later filings, later prices, later splits and later index changes leave earlier signals unchanged.
- **Live check (2026-11-15, `sp100`, 3 years):** all 101 tickers ran. Apple's market cap at the end of June 2024 came out at 3.23 trillion with a 44.1% gross margin from the 2023 report, as filed. No decision comes from that run (today's list, 36 months); it did show what survivorship does: the dilution flag looked like a buy signal, because today's list holds the heavy issuers that went on to rise (PLTR, AMD, AVGO, TSLA).
- **Known gaps, seen in that run:**
  - A company that reorganised under a new holding company has a new SEC number, and its earlier filings stay under the old one: ExxonMobil (2026) had no annual report at all, BlackRock (2024) none before 2025. Alphabet (2015), Disney (2019), Cigna (2018) and Linde (2018) are likely the same further back. The coverage table's "With filings" column shows the size per year.
  - Gross profit exists for about 60 of 100 companies. The rest report no cost of revenue (banks, and companies such as Disney, McDonald's, Oracle, RTX and the telecoms, which tag only total costs and expenses), so gross margin and gross profit over assets are tested on the companies that report one. Yahoo shows a gross profit for these of its own making.
  - The accruals sub-score is a step function with four values, so all of its observations are on a flat part; the raw accrual ratio is what the rule judges.

## Discover (13F)

- Eight filers' 13F-HR filings from SEC EDGAR. A quarter is its newest complete filing plus later "new holdings" amendments; the two latest quarters are compared. Rows are summed per CUSIP; options and bonds are dropped; a sold position counts as a sell, never as a holding.
- CUSIPs map to tickers through OpenFIGI, with hits and dated misses cached. The filing cache is checked against EDGAR's filing list once a day.
- Treat the output as idea generation: the data is 1-4 months old.

## Chat

- The model name picks the provider: `gemini-*` and `gemma-*` go to Google's OpenAI-compatible endpoint (the free default), `claude-*` to Anthropic, anything else to OpenAI. A failed or empty reply prints a readable error and is kept out of the history.
- The context is one ticker's report, red flags, saved peers and last 12 score rows. Holdings are never sent.

## SEC filings: statements as of a date

- **Why:** Yahoo's statements are the latest restated ones, with no publication dates. EDGAR's XBRL company facts carry, for every figure, the period it covers and the day it was filed. That is free point-in-time data for US filers from about 2009, and the basis of the Phase 8 backtest.
- **The rule** (`edgar.statements_as_of`): for each fiscal year, the value from the latest annual report (10-K, 10-K/A, 10-KT) filed on or before the date; two filings on one day go by accession number. Fiscal years are found from the facts' own start and end dates (a duration of 350-380 days), never from EDGAR's `fy`/`fp`, which describe the filing. The newest five are kept; year-ends closer than 300 days are one year.
- **Rows:** each Yahoo row has an ordered list of us-gaap concepts. For a fiscal year the concept filed last wins, so a year recast under a newer concept replaces the original; within one filing the list's order decides (`Revenues` before the contract-revenue concept, which can be a part of it). Gross profit, EBIT, EBITDA, depreciation, total liabilities, long-term and total debt, cash with short-term investments, shares outstanding, the diluted share average and free cash flow are built from parts when not reported. Payments are negative, as Yahoo shows them.
- **Layout:** the data fetcher's dict of frames (the quarterly ones empty), so `FundamentalAnalyzer` and the scorers take it unchanged. A test runs the real analyzer on it.
- **Splits:** a figure filed before a split is in pre-split shares, while the years restated after it are not. Given Yahoo's split history, share rows are multiplied and per-share rows divided by the splits between the figure's filing and the date. The cover-page share count (`shares_as_of`) is adjusted from its own date.
- **Share count:** the cover-page count from any filing (quarterly ones included), then the balance sheet's, then the weighted averages. Company facts leave out per-class figures, so it can be one class only for multi-class companies; the fundamentals backtest checks the market cap against Yahoo's.
- **Cache** (`edgar.FactsStore`): a company's facts file is several megabytes, mostly quarterly filings and label text. The cache keeps the facts from annual reports plus every share count, gzipped under `data/_edgar/facts/`, for a week (`edgar_facts` TTL). A cache version forces a refetch when more is kept.
- **Live check (2026-11-14):** AAPL as of December 2019 and June 2021, and KO as of March 2015, matched the 10-Ks on revenue, net income, total assets, liabilities, debt, cash flow and shares, with Apple's pre-split years correctly put on the post-split basis. It also showed three gaps, now filled from parts: shares outstanding as shares issued less treasury shares (Coca-Cola), depreciation as depreciation plus amortization of intangibles (Alphabet), and the diluted share average as net income over diluted EPS when it is reported per class (Alphabet before 2022). The cache is about 60 KB per company.
- **Not built:** quarterly and trailing-twelve-month figures, non-USD filers, companies no longer in the SEC's ticker list.

## Snapshot archive

- **Why:** Yahoo serves only the latest restated statements and today's ratios and estimates. No free source has point-in-time fundamentals for Oslo or the Nordics, so the archive records them from now on, for the backtest in Phase 13.
- **What a capture holds** (`snapshots.Capture`): Yahoo's whole `info` dict (not the subset `get_ticker_info` keeps; officers' names are dropped), the six statements in their reporting currency, the earnings history and dates, and the analyst estimates (`fetch_estimates`: EPS and revenue estimates, the EPS trend, revisions, growth). `fetched_at` gives each resource's real fetch time, which is its point-in-time date. Prices and dividends are left out: Yahoo keeps their history.
- **Layout:** `<archive>/YYYY-MM/TICKER.json.gz` and `<archive>/YYYY-MM/_manifest.json`. The manifest lists every company of the month's universe with a status, so it also records who was listed. The statements are stored in the cache's shape and read back into the same frames the analyzers get.
- **Companies and other lines:** a company is a share with a market cap (`is_company`). On the first Oslo run, all 191 lines with statements had one and 180 of the 183 without statements had none (bonds, second order-book lines). The archive holds companies only: for anything else one info request tells, nothing is stored, and the ticker goes to the manifest's `other_lines`, so later runs that month skip it. Funds are left out the same way.
- **One capture per ticker per month, resumable:** *complete* tickers are skipped. A company without statements is *partial* (its info is stored) and is retried on up to `MAX_ATTEMPTS` (3) runs; a retry replaces the file only if statements turned up. A resource the fetcher could only serve from an expired cache (older than 7 days) is stored as missing, since it isn't this month's.
- **Throttling stops the run** and doesn't use up tries: a rate-limit error that outlasts the backoff, or `THROTTLE_STREAK` (10) companies in a row without statements on their first try. The work is shuffled, so the listings that truly have no statements don't line up.
- **Listing:** the run asks for a universe listing fetched this month (`resolve_universe(max_age_hours=...)`), so new listings aren't a month late.
- **Location:** `data/_snapshots`, or `snapshot_dir` in config.json (set, to a OneDrive folder). Unlike the rest of `data/`, it can't be regenerated.
- **First month (November 2026, Oslo):** Yahoo listed 543 lines; 283 are companies (280 captured with statements, 3 without) and 260 are other lines. 2.9 MB, about 10 KB per company. Yahoo throttled the first runs after about 200 tickers each, when every bond still cost a dozen requests; the run after the fix finished without a stop.
- **Not built on purpose:** anything that reads the archive beyond `read_snapshot` (Phase 13), and delisting detection (a company that leaves Yahoo's listing simply stops appearing in the manifests).

## Tooling

- **Checks:** ruff (E, F, W, I, B, C4, NPY, RUF, SIM, UP), mypy with `check_untyped_defs`, pytest with `strict` and `filterwarnings = ["error"]`. CI runs them on Ubuntu and Windows with `constraints.txt`.
- **Tests are offline by construction:** an autouse fixture gives every test its own working directory and blocks Yahoo and sockets; `fake_market` supplies a synthetic Yahoo.
- **Measuring what a scoring change does:** score the holdings from the cache (TTLs set to 0, no network, no history writes) with a scratchpad script, once in the working tree and once in a `git worktree` of the previous commit with `PYTHONPATH` set to it, and diff the two. Every scoring change since Batch C records its effect this way.
- **Pre-commit** is a local-only config (ruff from the venv, a grep for Google API keys). It clones and builds nothing, because the first, standard setup set off the antivirus.
