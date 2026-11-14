# Roadmap

Goal: make `quant` a tool that improves real decisions: **finding** candidates, **vetting** a ticker, **reviewing and restructuring** the portfolio, and **tracking** picks, with picks and trades that rest on evidence rather than on rules of thumb.

This file is the handoff between sessions and looks ahead: read "Next" first, and update the status table when something lands. What is already built, and why it is built that way, is in [DESIGN.md](DESIGN.md). How to work on the code is in [DEVELOPMENT.md](DEVELOPMENT.md).

## Next (updated 2026-11-14)

1. **Finish S2 (snapshot archive, live-checked 2026-11-14, uncommitted):** run `quant snapshot` once more for the 172 tickers the throttled run left, sign in to OneDrive so the archive folder is really backed up, and commit. Details under S2 below.
2. **Phase 8a:** point-in-time statements from SEC EDGAR.
3. Then 8b, 8c, and the phases after them in the order of the status table. Phase 10 (hysteresis and trading costs) doesn't depend on Phase 8 and can be taken earlier as a short session.

Small open items are listed under "Open follow-ups" at the end.

## Status

| Phase | Theme | Status |
|-------|-------|--------|
| 0-7, S1, R | Find, vet, review, track, price-only backtest, portfolio construction, daily habit, best-practice review | Done ([DESIGN.md](DESIGN.md)) |
| S2 | Snapshot archive: a monthly point-in-time record for Oslo and the Nordics | Built and live-checked 2026-11-14; November's run to finish |
| 8 | Evidence: point-in-time fundamentals backtest on US data | Planned in detail (revised 2026-11-14); next: 8a |
| 9 | Act on the evidence: weights, relative ranks as the signal | Outline; waits for 8c |
| 10 | Turnover: signal hysteresis, trading costs in `rebalance` | Outline; independent of 8 |
| 11 | Measure yourself: portfolio return against an index fund | Outline; needs Nordnet's transaction export |
| 12 | Insider cluster buys (SEC Form 4) | Outline |
| 13 | Nordic backtest on the snapshot archive | Not before late 2027 (needs 12+ months of snapshots) |

## Where an edge can realistically come from

Written 2026-11-14, after a review of the repo and the Phase 8 plan. This is the reasoning behind the order of the phases; revisit it when the Phase 8 results are in.

**What will not work.** No free-data tool out-picks professionals in US large caps: that is the most analysed market there is, and Phase 5 already showed that the price-only half of our score has no edge there. Technical-indicator thresholds (RSI, MACD, ADX) have no support in published research. Copying 13F filings is idea generation at best: the filings are 45 days old when they arrive.

**What a small private investor has that funds don't:**

- **Size.** A fund can't take a meaningful position in an Oslo small cap. The documented anomalies are larger in small, illiquid stocks, and that is where fewer professionals look.
- **No benchmark and no clients.** No forced selling, no career risk in looking wrong for two years. Most factor premia are paid for sitting through such stretches.
- **Tax deferral in the ASK.** Rebalancing inside it costs no tax, which a taxable investor pays on every switch.

**Return sources with long out-of-sample evidence**, across markets and decades. These are tilts worth a few percent a year at best, not a way to pick winners:

- Value (earnings yield, FCF yield, book-to-market).
- Momentum (12-1 month return) and its relatives: post-earnings drift and analyst estimate revisions.
- Profitability and quality (gross profitability, ROE, Piotroski, low accruals).
- Low investment (low asset growth) and low net share issuance. Dilution is one of the most reliable negative signals.
- Insider cluster buying, strongest in small caps.
- Low risk (low volatility, low beta): evidence as a return source is mixed, and it lost in our own sample. It is better used for sizing (the ERC targets) than for selection.

They work as **cross-sectional ranks**, a stock against its market and sector, and best **in combination** (cheap, good and improving at once). Absolute cutoffs such as "P/E under 15" or "margin over 40%" mostly sort sectors, not stocks.

**Loss sources, which matter more than any signal** for a private investor: trading too often (commission, and about 0.25% per currency exchange at Nordnet; check the current price list), selling winners and keeping losers, concentration, and acting on a score that moved by noise. A tool removes these with rules that are decided beforehand: the decision journal, the equal-risk targets, a buffer before a signal flips, costs counted in every proposed trade, and an honest comparison with simply holding an index fund.

**The build list that follows from this**, in order:

1. **Snapshot archive (S2, built).** Our own point-in-time data for Oslo and the Nordics, which nobody offers free. Every month not captured is lost.
2. **Evidence before weights (Phase 8).** Test what we score on the one market with free point-in-time data, with a rule fixed in advance.
3. **Relative ranks as the driver (Phase 9).** Value, quality and momentum ranked within market and sector, in place of absolute thresholds.
4. **Hysteresis and costs (Phase 10).** Fewer, cheaper trades.
5. **Portfolio return against an index fund (Phase 11).** Whether the stock picking adds anything at all.
6. **New signals (Phases 8, 9 and 12).** Net issuance and asset growth, tested in Phase 8 and scored in Phase 9; then insider cluster buys.

## S2: Snapshot archive (built and live-checked 2026-11-14)

`quant snapshot [UNIVERSE...]` saves, once a month per ticker, what Yahoo shows that day: its whole `info` dict, the annual and quarterly statements, the earnings history and dates, and the analyst estimates. A manifest per month lists the universe's companies. The design is in [DESIGN.md](DESIGN.md), "Snapshot archive".

- New universes for `screen`, `backtest` and `snapshot`: `oslo`, `stockholm`, `copenhagen`, `helsinki` and `nordic`, from Yahoo's screener.
- The default universe is `oslo` (`snapshot_universes` in config.json). `scripts/daily.ps1` runs `quant -q snapshot` after `changes`; it fetches only on the first run of a month, or what a throttled run left.
- The archive is in the user's OneDrive folder, `OneDrive/quant-snapshots` (`snapshot_dir` in config.json).

**What the first live runs showed (2026-11-14), and what changed:**

- Yahoo's screener works as built, and returned 543 Oslo rows. Only about a third are companies: the rest are bonds (`TINE33-PRO.OL`) and second order-book lines of the same company (`AKRBPO.OL`), all typed as equities. They have a price but no market cap, sector or statements.
- So a **company is a share with a market cap** (`snapshots.is_company`). Of the 374 lines captured, all 191 with statements had one, and 180 of the 183 without statements had none. The archive holds companies only: for any other line one info request tells, nothing is stored, and the manifest notes it under `other_lines` so it isn't asked for again that month. The listing itself now leaves such rows out, from the next time it is fetched (December).
- Yahoo throttled each run after about 200 tickers. With two thirds of the lines down from about twelve requests to one, a month should now take one or two runs. A throttled run stops, and the next one continues.
- A company's capture is about 10 KB, so Oslo is about 2-3 MB a month.
- November as it stands: 191 companies with statements and 3 without (OMC.OL, PLCAN.OL, VLCC.OL, still being retried). The 180 bond and duplicate-line captures from the first runs were deleted and noted as other lines. 169 lines were not reached; most of them will turn out to be other lines too.

**Left to do:**

- `quant snapshot` once more (or let Monday's task do it) for the 172 tickers left; then `quant snapshot --status`.
- **Sign in to OneDrive.** The folder exists, but on 2026-11-14 OneDrive was not signed in or running on this computer, so nothing is synced yet. Until it is, the archive is no safer than `data/`, which was lost once already with the old laptop. Any other synced or backed-up folder works too: move the folder and change `snapshot_dir`.
- To confirm in December: the listing cache (`data/_universes/oslo.json`) should say how many rows had a market cap, and hold about 200 tickers.
- Decide whether to add `stockholm`, `copenhagen` and `helsinki` (`"snapshot_universes": ["nordic"]`): several times the requests, so several days of runs each month.

**Not built on purpose:** anything that reads the archive beyond `read_snapshot` (Phase 13), and delisting detection (a ticker that leaves Yahoo's listing simply stops appearing in the manifests).

## Phase 8: Evidence (point-in-time fundamentals)

Phase 5 showed that the price-only part of the composite (technical 25% + risk 20%) has no edge, and that fundamentals and valuation (30% + 25%) can't be tested honestly with Yahoo's restated statements. Every Exit, Trim and Add in `review` and `rebalance` comes from that composite, so this phase decides what keeps its weight.

**Planned 2026-11-14 and revised the same day** after a review of the plan. The user accepted the revisions: point-in-time index membership, 1-month returns as the primary test, sector-neutral ranks, a three-way decision rule (unsupported measures can drop to zero, the price signals are rerun, red flags stay unless contradicted), and more things tested.

### What the result can and can't say

The test runs on US large caps from about 2012, because that is where free point-in-time data exists. That is the most efficient market, and one regime (growth beat value for most of it). A measure that fails here has not been shown useless in Oslo small caps, and one that passes has passed a hard test. The decision rule below is built around that asymmetry. Oslo stays heuristic until Phase 13.

### Approach

- **Data:** SEC EDGAR's XBRL company facts (`https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`), free, one file per company. Each fact has `start`/`end`, `val`, `form`, `fy`/`fp` and `filed` (the date it became public). Ticker to CIK through `https://www.sec.gov/files/company_tickers.json`.
- **Point-in-time rule:** at month-end D, a figure for a fiscal period is the value from the latest filing with `filed` <= D. A restatement filed after D is invisible at D; one filed before D replaces the original, as it did for investors then. Periods are identified by their `start`/`end` dates, never by `fy`/`fp` (those describe the filing, not the fact). Annual figures only in v1: duration facts of about a year (350-380 days) from 10-K, 10-K/A or 10-KT, instants at the fiscal year-end. The newest 5 fiscal years known at D are kept, so the 3-year CAGRs work.
- **Test the real code:** build annual statements from those facts in Yahoo's layout (row names such as "Total Revenue", "Gross Profit", "Operating Cash Flow"; one column per fiscal year-end, newest first) plus a minimal point-in-time info dict (market cap, sector), and run the real `FundamentalAnalyzer` and the real `FundamentalScorer`/`ValuationScorer`. A row with several XBRL tags gets a fallback list, first match wins, e.g. revenue: `Revenues`, `RevenueFromContractWithCustomerExcludingAssessedTax`, `SalesRevenueNet`, `RevenueFromContractWithCustomerIncludingAssessedTax`; gross profit: `GrossProfit`, else revenue minus `CostOfRevenue`/`CostOfGoodsAndServicesSold`. One test per mapped row.
- **Market cap at D:** the unadjusted close at D times the latest share count filed by D, adjusted for splits between the share count's date and D (Yahoo's split series). Yahoo's default Close is adjusted for splits *and* dividends; against as-reported shares it would misprice every valuation ratio before a split. So `fetch_ticker` gets an `auto_adjust` option (its own cache file): the raw close for market cap, the adjusted close for returns.
- **Share count:** `dei:EntityCommonStockSharesOutstanding` first, else `WeightedAverageNumberOfDilutedSharesOutstanding`, else the basic average. Company facts leave out figures reported per share class, so the `dei` count is missing or covers one class for multi-class companies (GOOGL, BRK, META). Check: at the latest month, the computed market cap must be within 15% of Yahoo's; a ticker outside that is listed and left out of the valuation measures.
- **Sector:** today's Yahoo sector, for the same bank/insurer/utility rules as the live scorer (`is_financial`, `applicable_quality_models`) and for the sector-neutral ranks. Sectors rarely change; noted as a limit.
- **SEC access:** factor the session out of `discovery/sources/edgar_13f.py` (User-Agent from `edgar_user_agent`, 10 requests/s, urllib3 `Retry` on 429/5xx) into a shared helper, and cache the company facts under `data/_edgar/facts/` for 7 days. About 700 requests for the S&P 500 and its former members, under two minutes.

### Universe: the index as it was

Today's 500 members are the survivors and the climbers: companies that later grew into the index were, back in 2012, often small, expensive and unprofitable, and the ones that failed are gone. Testing on today's list biases against value and quality, and makes distress flags look harmless.

- **Membership at D:** start from today's S&P 500 list and walk Wikipedia's "Selected changes" table (date, added, removed) backwards. `screening/universe.py` already recognises that table (`_is_changes_table`, to skip it); parse it instead.
- A ticker is in month D's cross-section only if it was a member at D. A former member that still trades (moved to a smaller index) is included for its member months.
- **What remains:** former members with no Yahoo prices (acquired, bankrupt, renamed) are missing. The output counts them per year, and the caveat says that this still flatters low-quality and distressed stocks.
- **Live check in 8b:** the change table must reach back to 2011 with about 20-25 changes a year; if it doesn't, the window starts where it does.

### Measures

| Group | Measure | In the scorer today? |
|-------|---------|----------------------|
| Quality | Piotroski F, Altman Z (Z'' outside manufacturing), gross and operating margin, ROE (DuPont from statements), revenue and earnings growth (1y, 3y CAGR), accruals | Yes |
| Value | P/E (market cap / net income), FCF yield ((OCF - capex) / market cap) | Yes |
| Value, reference | Book-to-market | No |
| Candidates | Gross profitability (gross profit / assets), net share issuance (1y change in split-adjusted shares), asset growth (1y) | No; scored in Phase 9 if they pass |
| Dimensions | Fundamental and valuation dimension scores from the measures above (`_build_result` coverage weighting, as live) | Yes |
| Factor composite | The screen's `FactorRanker` composite (value, quality, momentum, low volatility as percentiles within the month) on point-in-time inputs | Yes (stage 1 of `screen`) |
| Price signals | Technical and risk scores, 12-1 momentum, low volatility: the Phase 5 signals, rerun on this universe and window | Yes |
| Red flags | The rules in `vetting/red_flags.py` that need only statements and price (Altman distress, negative FCF, dilution, and the like) | Yes |

**Not in v1 (no free point-in-time input):** PEG (past analyst estimates), the earnings-beat rate, dividend sustainability, DCF (needs point-in-time beta and WACC; possible in v2), Beneish (8 components, many tags; v2). They keep their weights and are labelled untested. TTM figures from 10-Qs (fresher than annual) are a v2 option.

### Backtest

- Reuse `backtest/engine.py` (month-ends, forward returns, beta, alpha) and `backtest/stats.py` (rank IC with Newey-West errors, quintile spread, hit rate, band tables). New in `stats`: ranks within sector.
- **Window:** from the first month-end with 2 fiscal years of XBRL for most of the universe (about 2011-12) to the last complete month, about 14 years, 168 months.
- **Returns:** the 1-month forward return is the primary one. The signal at D is the latest point-in-time annual figure, so it changes about once a year while the return is measured every month: 168 cross-sections that don't overlap. Horizons 3, 6 and 12 months are shown as description only. (The first plan used 12-month returns as primary: that leaves about 14 independent periods, and Newey-West intervals are too narrow in a sample that small.)
- **Sector-neutral ranks:** the primary IC ranks the measure and the return within each sector, per month, then pools them (a sector with fewer than 10 stocks that month is left out). Without this, a measure such as gross margin mostly says "software, not retail", and its IC records that tech beat everything from 2012 to 2024. The plain cross-sectional IC and the beta-adjusted one are shown next to it. (Subtracting the index return changes nothing in a rank IC within one benchmark, so "excess return" is not a separate test here.)
- **Curve check:** a rank IC is the same for any increasing curve, so the sub-score's IC only differs from the raw measure's where the curve is flat (saturated) or runs the wrong way. Report the share of observations on a flat part of each curve; that is what the comparison can show.
- **CLI:** `quant backtest sp500 --fundamentals [--years N] [--horizons 1,3,6,12]`; saved like the price backtest, with the caveats printed: missing former members, annual data up to 15 months old, current sectors, no costs, US large caps only.

### Decision rule (fixed before any results)

**Primary statistic:** the sector-neutral rank IC against the 1-month forward return, on the S&P 500 as it was, monthly cross-sections, mean over months with a 95% interval. sp100 is only the pipeline check; no decision comes from it.

Each measure, dimension and price signal ends in one of three states:

| Outcome | Condition | What happens |
|---------|-----------|--------------|
| **Confirmed** | IC positive, interval above zero, same sign in both halves of the window | Keeps its weight |
| **Contradicted** | IC negative, interval below zero | Weight zero in the default preset |
| **Not confirmed** | The interval spans zero | Keeps its weight **if** it has published out-of-sample support (list below), labelled "not confirmed in our sample" in the README and `scoring/config.py`. Weight zero if it has none |

- **Published support, decided now:**
  - Value: earnings yield and P/E, FCF yield, book-to-market.
  - Profitability and quality: gross profitability, ROE, gross and operating margin (gross margin is one of the profitability measures in Asness, Frazzini and Pedersen's quality factor), Piotroski F, accruals.
  - Distress: Altman Z (Dichev 1998 and later distress studies found that high bankruptcy risk is followed by lower returns).
  - Investment and issuance: net share issuance, asset growth.
  - Price: 12-1 momentum, low volatility. The risk score as a whole counts as a low-risk measure.
- **Without it:** the indicator thresholds in the technical score (RSI, MACD, ADX, stochastic, MFI, Williams %R, Bollinger position), and revenue and earnings growth rates (past growth has not been found to predict returns; high past sales growth has, if anything, been followed by lower ones).
- **Why not "no significance, no weight":** fourteen years of US large caps can't confirm a premium of a few percent a year with certainty, and 2012-2020 was among the worst stretches for value on record. Dropping a measure for failing that test would be a verdict on the period.
- **No fitting:** surviving measures keep their current relative weights. Nothing is reweighted to its point estimate.
- **Many tests:** with about 20 measures, one "confirmed" by chance is possible. The both-halves condition is the guard. A measure that is confirmed without published support keeps its weight, marked "in our sample only", and is the first thing to recheck when the backtest is rerun a year later.
- **The technical and risk dimensions** are judged by the same rule on the rerun price signals. Expected from Phase 5: the technical score's indicator part goes, and 12-1 momentum and relative strength take its place in Phase 9; the risk measures move from selection to sizing.
- **Vetted 2026-11-14** against the literature and the mechanics, at the user's request. Three corrections to the first draft: margins and Altman Z moved to the supported list (the draft had them without support, which was wrong); a confirmed measure keeps its weight whether or not it has published support (the draft would have zeroed it, which made no sense); and a sector needs 10 or more stocks in a month to be ranked.
- **If both the fundamental and the valuation dimension are contradicted**, the composite stops driving actions: `review` and `rebalance` lead with red flags and risk control (the ERC targets), and the score is shown as context.
- **Red flags** keep their Exit/Review role unless flagged stocks did significantly *better* than unflagged ones over the next 12 months. The sample is missing the companies that failed, so it can't show that a distress flag is harmless.

### Build order (a live check after each)

- **8a: company facts and point-in-time statements.** The shared SEC helper, `company_tickers.json` mapping, the facts cache, the tag map, and `statements_as_of(facts, date)` returning Yahoo-layout annual frames. Offline tests on fake company-facts files: a fact filed after D is invisible; a restatement filed after D doesn't change D's statements, one filed before D does; tag fallbacks; fiscal years that don't end in December; a 10-K/A; the share-count fallbacks. Live check: the user runs a small command that prints AAPL's and KO's statements as of two dates, to compare against the filings by eye.
- **8b: universe, signals and the backtest.** Point-in-time membership from the change table, the `auto_adjust` price option, market cap with splits and its check against Yahoo, the measures and candidates, scorer sub-scores and dimension scores per ticker-month, the factor composite, the red flags, sector-neutral ICs, `--fundamentals` in the CLI. Offline tests with `fake_market` and fake facts, including a no-look-ahead test (changing later filings, prices or index changes leaves earlier signals unchanged) and a split between the share count and D.
- **8c: live run and decision.** The user runs `quant backtest sp100 --fundamentals` (pipeline check), then `quant backtest sp500 --fundamentals`, then the price-only backtest on the same universe and window (about 75 minutes at today's 54 ms per ticker-month, unless the speed-up under "Open follow-ups" is done first). The rule is applied as written, and each measure's outcome is recorded in a table here.

**Done when:** the backtest runs offline in tests and live on the S&P 500 as it was, and every tested measure, dimension, price signal and red flag has a recorded outcome under the rule above.

## Phase 9: Act on the evidence (outline)

Planned in detail when 8c's table exists. Expected content:

- **Weights:** apply the outcomes to the default preset, in one commit, with before/after scores on the holdings (the scratchpad snapshot method in DESIGN.md).
- **Relative ranks as the signal.** Today a signal is an absolute score against fixed bands (65, 50, 35) built on absolute cutoffs. The evidence is for ranks within a market and sector. Options to decide then: (a) score each measure as a percentile within the ticker's universe and sector, needing a reference universe per market (`sp500`, `oslo`, `nordic` are now available, and the snapshot archive's manifests give Oslo's); (b) keep the absolute score for `vet` and use the factor rank for `review`'s Add and Exit. The peer-relative P/E in `vet` is a first step in this direction.
- **Momentum in place of indicators,** if Phase 8 goes as Phase 5 did: 12-1 momentum and relative strength become the technical dimension.
- **New measures** that passed: net share issuance, asset growth, gross profitability.
- **Presets:** `value`, `growth` and `income` are then re-derived from the default or dropped.

## Phase 10: Turnover (outline; independent of Phase 8)

- **Hysteresis.** In the score history from 22 October to 14 November 2026, 22 of 200 ticker-days changed signal and 4 tickers changed twice or more, while the median daily score move was 0.7 points. An Exit triggers when a score crosses 50, so a holding near the line alternates between Exit and Hold. Give each band edge a buffer: for example a holding becomes Exit below 45 and returns to Hold only above 50; a candidate becomes Look deeper at 65 and falls back below 60. This needs the previous signal, which the score history has. `changes` then reports fewer, more meaningful flips.
- **Trading costs in `rebalance`.** Commission (Nordnet's minimum per trade) and the currency exchange fee for foreign listings, from `[costs]` in targets.toml. Each proposed trade shows its cost; a trade whose cost is more than a set share of its size is dropped, like `min_trade` today. The summary line shows the total.
- **No-trade band.** Trim and Add only when the weight is outside a band around the target (the overweight rule already has one; make it symmetric and state it once).

## Phase 11: Measure yourself (outline)

Whether the portfolio beats simply holding an index fund is the most direct evidence there is, and nothing computes it today (`journal lookback` judges single decisions).

- Input: Nordnet's transaction export (buys, sells, dividends, deposits, withdrawals, fees), one file per account, imported like the holdings.
- Output: the time-weighted return per account and in total, in NOK, against a global index fund and against OSEBX over the same dates, after costs; and the money-weighted return (what the timing of deposits did).
- Needs from the user: a sample export, to see its columns.

## Phase 12: Insider cluster buys (outline)

SEC Form 4 filings are free on EDGAR and arrive within two business days. Several insiders buying on the open market within a few weeks is a documented positive signal, strongest in small caps; sales say little. Show it in `vet` and as a `screen` filter for US listings. For Oslo, insider trades are announced on Newsweb, which has no free API; check what Euronext offers before planning anything.

## Phase 13: Nordic backtest on the snapshot archive (not before late 2027)

When the archive holds 12 or more months: the Phase 8 backtest reading statements and info from the snapshots in place of EDGAR, on `oslo` (or `nordic`), with each month's universe from its manifest. Twelve months gives 12 cross-sections, enough to see a direction and not to decide weights; 24-36 months is the realistic point for a first decision.

## Open follow-ups

Small items carried over from finished phases. None blocks a phase.

- **Live checks pending:** a plain `quant discover` after 16 November 2026 should pick up the Q3 13F filings through the accession check. `quant chat` has not yet had a live reply from Gemini (the free tier answered 503); chat is parked.
- **Pre-commit:** the slim local config is committed; the user runs `pre-commit` once themselves after updating the antivirus (it caused a crash once).
- **Peer table:** FCF yield shows N/A for a target whose statements are in another currency than its price (take it from the converted statements' `fcf_metrics`).
- **DCF:** the latest FCF is the base, so cyclicals at a capex peak look expensive (normalise over the cycle, or start from analyst growth); a proper FCFF from EBIT; the DDM is shown even for low-payout firms.
- **`review`:** a `--no-peers` option if the first run of a day is too slow; a `rebalance --fill` option to top up Holds below target with leftover cash (asked, never decided); a journal entry straight from a `rebalance` trade.
- **`screen`:** name the tickers the filters dropped, with the reason (now only in the saved JSON).
- **Backtest speed:** 54 ms per ticker-month, 80% in `TechnicalAnalyzer`. Compute the indicators once over each ticker's history, then score in a process pool. Stay in Python (decided 2026-10-25). A total-return benchmark (`^SP500TR`) comes with Phase 8.
- **Hygiene:** the `_Book` refactor of `propose_trades`; moving the analyses' `format_markdown` ladders into `reporting`; the package is still called `src`; two processes recording score history in the same instant can lose one run's rows.

## Conventions

- **Tests run offline** on the `fake_market` fixture and synthetic data ([DEVELOPMENT.md](DEVELOPMENT.md)).
- **Claude's shell cannot reach Yahoo, Wikipedia or SEC.** For live checks, give the user exact commands to run and ask for the output. The local `data/` folder can be read afterwards.
- **Before finishing a phase:** `ruff check src tests`, `ruff format src tests`, `mypy src --ignore-missing-imports`, `pytest -q`, then update the README, DESIGN.md and this file. The user commits.
- **Never put real holdings, amounts, account numbers or the watchlist in committed files**, this one included.
- **A decision rule is written down before its results are seen**, and changed only with a dated note saying why.

## Starting a new session

Paste something like:

> Read docs/ROADMAP.md, starting with "Next", then continue with the first open item. Follow its conventions: offline tests with the fake_market fixture and synthetic data; give me live commands to run, since your shell can't reach Yahoo; never commit real holdings or the watchlist.
