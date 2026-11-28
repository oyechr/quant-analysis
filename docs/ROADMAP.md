# Roadmap

Goal: make `quant` a tool that improves real decisions about a private portfolio. Phase 8 tested whether its scores predict returns and found no evidence that they do, so the goal is stated without that claim: **know what you own** (vetting), **control risk** (exposure, sizing), **trade less and cheaper** (rules decided beforehand), and **measure honestly** whether picking stocks beats holding an index fund.

This file is the handoff between sessions and looks ahead: read "Next" first, and update the status table when something lands. What is already built, and why it is built that way, is in [DESIGN.md](DESIGN.md). How to work on the code is in [DEVELOPMENT.md](DEVELOPMENT.md).

## Next (updated 2026-11-28)

1. **Commit** the Phase 8 outcomes (README, DESIGN.md, this file). That closes Phase 8.
2. **Phase 9a: say what the score is.** Small, and first because it is about what the output claims.
3. **Phase 14: portfolio fit in `vet`.** What buying a candidate does to the portfolio, as arithmetic instead of a forecast.
4. **Phase 10: turnover.** Fewer, cheaper trades.
5. **Phase 11: measure yourself.** Starts as soon as the user sends a sample of Nordnet's transaction export; it moves ahead of 3 and 4 then, since it decides how much stock picking the portfolio should have.
6. **Phase 15: tax-loss harvesting in AF.** After Phase 10, because it needs the trading costs.
7. **Phase 9b: apply the outcomes to the weights.** Last of these: it changes inputs that showed no edge either way.
8. **1 December 2026:** the first unattended monthly snapshot. Afterwards `quant snapshot --status` should show a December row of about 280 companies, and `data/_universes/oslo.json` should say how many of Yahoo's rows had a market cap.
9. **Decide (the user):** whether to add Stockholm, Copenhagen and Helsinki to the snapshots now (`"snapshot_universes": ["nordic"]`). A month not captured can't be fetched later, and Phase 13 is the only test left where a selection edge could show.

Small open items are listed under "Open follow-ups" at the end.

## Status

Phase numbers are names, not the order; the order is in "Next".

| Phase | Theme | Status |
|-------|-------|--------|
| 0-7, S1, R | Find, vet, review, track, price-only backtest, portfolio construction, daily habit, best-practice review | Done ([DESIGN.md](DESIGN.md)) |
| S2 | Snapshot archive: a monthly point-in-time record for Oslo | Done 2026-11-14 ([DESIGN.md](DESIGN.md)); the first month is captured |
| 8 | Evidence: point-in-time fundamentals backtest on US data | Built and run 2026-11-15: nothing confirmed, nothing contradicted |
| 9a | Say what the score is: wording, no forecast claims | Next |
| 14 | Portfolio fit in `vet`: a candidate's effect on risk, overlap and mix | Outline |
| 10 | Turnover: signal hysteresis, trading costs in `rebalance` | Outline |
| 11 | Measure yourself: portfolio return against an index fund | Outline; needs Nordnet's transaction export |
| 15 | Tax-loss harvesting in AF | Outline; after Phase 10 |
| 9b | Apply the Phase 8 outcomes to the weights | Outline |
| 13 | Nordic backtest on the snapshot archive | Not before late 2027 (needs 12+ months of snapshots) |
| 12 | Insider cluster buys (SEC Form 4) | Parked until Phase 11 says stock picking earns its keep |

## What the tool is for

Rewritten 2026-11-15, when the Phase 8 results were in. This is the reasoning behind the order of the phases.

**What Phase 8 showed.** On the S&P 500 as it was, November 2012 to October 2026, no measure the scorer uses, no dimension score, no factor composite and no price signal predicted the next month's return within its sector: every rank IC is within about 0.01 of zero. Nothing was contradicted either. The sample can only see an IC of about 0.02 to 0.04, which is more than the published premia amount to in large caps, so it rules out a large edge and not a small one. Phase 5 said the same of the price-based score on five years.

**What follows.** A score-based pick in US large caps is not shown to be better than a random one, and a score of 62 against 58 is not a forecast. That was the expected result (most professional funds don't beat that index after costs), and it is now measured, not assumed. A small edge that can't be verified is nothing to trade on.

**What does not depend on predicting returns,** and is where the tool can earn its keep:

- **Risk and sizing.** Concentration, the correlation between holdings, currency and country exposure, and the equal-risk targets are arithmetic on what is owned. Volatility and correlation are far more stable than returns.
- **Costs and behaviour.** Private investors lose mainly by trading too often (commission, and about 0.25% per currency exchange at Nordnet; check the current price list), selling winners and keeping losers, and acting on a score that moved by noise. Rules decided beforehand work against that: the decision journal, a buffer before a signal flips, costs counted in every proposed trade.
- **Knowing what you own.** `vet` puts dilution, debt, cash flow, dividend cover and peers in front of you before a purchase. That is due diligence, not a forecast. The red flags were not shown to predict worse returns in Phase 8, in a sample that is missing the companies that failed.
- **An honest comparison with an index fund.** Nothing computes it today, and it decides how much of the portfolio stock picking should have.
- **Fit and tax.** Whether a candidate adds risk the portfolio already has (Phase 14), and realising losses in AF for the deduction (Phase 15). Both are arithmetic on what is owned.

**Why a weak signal can't help a portfolio of this size.** As a rule of thumb, an active manager's risk-adjusted edge is about the signal's IC times the square root of the number of independent bets a year. Quant funds make a weak signal pay by applying it to thousands of stocks every month. About 40 holdings, changed a few times a year, would hide even a real IC of 0.02 under noise, before costs. A factor premium, if wanted, is cheaper to hold through a factor fund than to pick by hand.

**What is still open.** Oslo small caps are untested: published research finds larger effects in small, thinly followed stocks, and a private investor's size is an advantage there (a fund can't take a meaningful position), as are having no benchmark or clients and the tax deferral in the ASK. That is a hope until the snapshot archive can test it (Phase 13). Every month not captured is lost; Stockholm, Copenhagen and Helsinki can be added with `"snapshot_universes": ["nordic"]`, at several times the requests.

## Phase 8: Evidence (point-in-time fundamentals)

Built and run. How it works, the live checks and the known gaps are in [DESIGN.md](DESIGN.md) ("SEC filings" and "Backtest (fundamentals)"); the command is `quant backtest sp500 --fundamentals --years 14 --price-scores`. What stays here is the rule, because the outcomes below are read against it, and the outcomes.

### What the result can and can't say

The test runs on US large caps from 2012, because that is where free point-in-time data exists. That is the most efficient market, and one regime (growth beat value for most of it). A measure that fails here has not been shown useless in Oslo small caps, and one that passes has passed a hard test. The decision rule is built around that asymmetry. Oslo stays heuristic until Phase 13.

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
- **Candidates (decided by the user 2026-11-15, before any results):** the table above says a candidate is scored in Phase 9 "if it passes" without saying what passing is. A candidate is **added unless contradicted**, the standard the supported measures are held to: all three have published support, and a sample that can't confirm a small premium can't be asked to confirm these either. Confirmed or not confirmed, it is scored in Phase 9 (the latter labelled "not confirmed in our sample"); contradicted, it is not added.
- **Sub-scores** get an outcome in the table for the curve check, but the decision is on the raw measure.

### Outcomes

Final run on 15 November 2026: `quant backtest sp500 --fundamentals --years 14 --price-scores`, 2012-11 to 2026-10, 598 tickers with data, 73,929 ticker-months. The full table is in [DESIGN.md](DESIGN.md), "Backtest (fundamentals)".

**All 35 rows are not confirmed: none confirmed, none contradicted.** Every rank IC within sector against the 1-month return is within 0.01 of zero, with 95% intervals of about ±0.01 to ±0.03.

| Under the rule | Rows (IC) |
|----------------|-----------|
| Keeps its weight, labelled "not confirmed in our sample" (published support) | Piotroski F-Score (+0.005), Altman Z (Z'' outside manufacturing) (-0.005), Gross margin (-0.003), Operating margin (-0.008), Return on equity (+0.004), Accruals (low) (+0.005), Earnings yield (E/P) (+0.005), FCF yield (+0.005), Book-to-market (-0.004), Momentum 12-1 (+0.003), Low volatility (-0.008), Risk score (+0.005) |
| Weight zero (no published support) | Revenue growth, 1 year (+0.004), Revenue growth, 3-year CAGR (-0.000), Earnings growth, 1 year (-0.000), Earnings growth, 3-year CAGR (+0.000), Technical score (-0.001) |
| Added in Phase 9b (candidate, not contradicted) | Gross profit / assets (+0.007), Net share issuance, 1 year (low) (+0.009), Asset growth, 1 year (low) (-0.000) |
| No action attached (state only) | Fundamental dimension (-0.001), Valuation dimension (P/E, FCF yield) (+0.005), Factor composite (-0.000), Value factor (-0.000), Quality factor (-0.006), Composite (all four dimensions) (+0.004) |
| Red flags | All 7 keep their role: none of the flagged groups did significantly better over 12 months (differences from -2.9% to +1.9%, every interval spanning zero) |

- **The composite does not order returns.** Over 12 months against the benchmark: Buy -3.1% [-5.5%, -0.6%]*, Hold -2.1% [-4.2%, +0.1%], Sell +0.4% [-4.6%, +5.4%]; all rows -1.5% [-3.8%, +0.8%]. Useful bands would rise from Sell to Buy. (The average row trails the benchmark, most likely because rows count equally while the index was carried by its largest members.)
- **The fundamental and valuation dimensions are not contradicted,** so the rule's last clause (the composite stops driving actions) does not apply by the letter. Phase 9a goes further than the rule requires, on the grounds given in "What the tool is for".
- **Coverage:** 363 of 504 members had prices in 2012, 513 of 522 in 2026: the former members Yahoo has dropped are missing, mostly from the early years.
- **Rerun** in November 2027 with a year more of data; a row that changes state then is news.

**To close the phase:** the outcomes above recorded from the final run, and the table's consequences listed under Phase 9b.

## Phase 9a: Say what the score is

The composite is shown today as a Buy/Hold/Sell signal, and `review` and `rebalance` turn it into Exit, Trim and Add. Phase 8 gives no ground for reading it as a forecast.

- **Wording.** In `score`, `vet`, `review`, `changes`, the reports and the README: the composite is a summary of quality, price and risk as the scorer defines them. Where a band name is shown, say once what it is not. Decide with the user whether the bands keep their Buy/Sell names or get descriptive ones (for example Strong, Sound, Mixed, Weak).
- **Actions.** `review` leads with what does not rest on the score: red flags, overweight against the equal-risk target, and a broken journal thesis. A score-driven Exit or Add is labelled as the scorer's opinion, and is the part Phase 10's buffer applies to.
- **Chat context:** the same statement, so the model doesn't present the score as a prediction.
- Done when no output claims or implies that a higher score means a higher expected return.

## Phase 14: Portfolio fit in `vet`

Added 2026-11-28. `vet` judges a ticker on its own; whether it belongs in *this* portfolio is arithmetic on what is owned, and doesn't depend on predicting returns. `rebalance` already checks a candidate against the holdings (`_moves_with`) and shows before and after (`_after_trades`), but only inside a rebalance, and not when a ticker is first looked at.

- **When:** `vet TICKER` adds a FIT section when `portfolio/portfolio.csv` exists; `--no-fit` skips it, `--amount N` (base currency) sets the size. The default size is the median target weight, as `rebalance` uses for new names.
- **What it shows, before and after the purchase:** portfolio volatility, beta against OSEBX and ACWI, the effective number of positions by risk, the candidate's own share of the risk, and the sector, country and currency mix where it changes.
- **Overlap:** the holding it moves with most (weekly correlation in NOK), and a plain warning at 0.80 or more, the threshold `review` uses for Trim.
- **Account:** "ASK or AF" or "AF only (not EEA)", the same check as `rebalance` (`buy_account`).
- **Reuse, not a second engine:** the numbers come from `exposure.measure_exposure` on the holdings plus the candidate, with the code `rebalance` uses for its after-picture. A candidate with less than 78 weeks of history gets the mix and account lines and a note that its risk can't be measured yet.
- **Verdict:** the fit is information next to the verdict, not part of it. One line in `--brief`.
- **Privacy:** the FIT section names holdings, so `vet --save` files stay in the gitignored ticker folders, and tests use the fake portfolio only.
- **Done when** `vet` on a candidate that duplicates a holding says so, and one in an empty sector or currency shows the drop in risk concentration; tests on `fake_market`, then the user's live `vet` on one candidate of each kind.

## Phase 11: Measure yourself

Whether the portfolio beats simply holding an index fund is the most direct evidence there is, and nothing computes it today (`journal lookback` judges single decisions). After Phase 8 it is also what decides how much stock picking the portfolio should hold.

- Input: Nordnet's transaction export (buys, sells, dividends, deposits, withdrawals, fees), one file per account, imported like the holdings.
- Output: the time-weighted return per account and in total, in NOK, against a global index fund and against OSEBX over the same dates, after costs; and the money-weighted return (what the timing of deposits did).
- A standing line in `review`: the portfolio against the fund since the first transaction and over the last 12 months.
- **Reading it:** a year or two of returns can't tell skill from luck in either direction. Write down beforehand, with the user, what result over what period would move money from picks to the fund.
- Needs from the user: a sample export, to see its columns.

## Phase 10: Turnover

- **Hysteresis.** In the score history from 22 October to 14 November 2026, 22 of 200 ticker-days changed signal and 4 tickers changed twice or more, while the median daily score move was 0.7 points. An Exit triggers when a score crosses 50, so a holding near the line alternates between Exit and Hold. Give each band edge a buffer: for example a holding becomes Exit below 45 and returns to Hold only above 50; a candidate becomes Look deeper at 65 and falls back below 60. This needs the previous signal, which the score history has. `changes` then reports fewer, more meaningful flips.
- **Trading costs in `rebalance`.** Commission (Nordnet's minimum per trade) and the currency exchange fee for foreign listings, from `[costs]` in targets.toml. Each proposed trade shows its cost; a trade whose cost is more than a set share of its size is dropped, like `min_trade` today. The summary line shows the total.
- **No-trade band.** Trim and Add only when the weight is outside a band around the target (the overweight rule already has one; make it symmetric and state it once).

## Phase 15: Tax-loss harvesting in AF

Added 2026-11-28. A share sold at a loss in the AF account reduces tax by 37.84% of the loss (22% times the 1.72 factor for shares), against ordinary income in the same year. Buying back resets the cost price lower, so most of the gain is a deferral, not a gift: the deduction comes now, a larger taxable gain later. Robo-advisers do this routinely; nothing in `quant` does it today. `rebalance` already shows the signed AF tax on each sale.

- **Verify first, with the user and Skatteetaten's pages, before building:**
  - that Norway has no rule against selling and buying back straight away (no "wash sale" rule as in the US), and how the general anti-avoidance rule treats a same-day round trip;
  - what happens to an unused shielding deduction (skjermingsfradrag) on a sale at a loss. As far as I know it can't create or increase a loss, and it is lost on the sale, which is a cost to count;
  - the year boundary: a loss counts in the calendar year of the sale.
- **Command:** `quant rebalance --harvest` (or `review` lists candidates): AF positions with a loss of at least `min_harvest` (base currency, in targets.toml), each with the tax value, the trading costs from Phase 10, the shielding deduction lost, and the net.
- **The trade:** sell and buy back the same holding, or a close substitute (`--substitute TICKER=OTHER`), so the portfolio's exposure doesn't change. A harvest keeps the target weight; it is not a sell decision.
- **Timing:** shown all year, flagged in `changes` from 1 November, when there is still time to act before year-end.
- **Never** proposed for ASK (no tax on realisation there), and not where the net after costs and lost shielding is below a set share of the tax value.
- **Done when** the verified rules are written into DESIGN.md with their sources, and a harvest on the fake AF account shows tax value, costs and net that add up.

## Phase 9b: Apply the outcomes to the weights

What the rule commits to, from the outcomes table. It is cheap, and it changes inputs that showed no edge either way, so it comes after the phases above.

- **Weights:** apply the outcomes to the default preset in one commit, with before/after scores on the holdings (the scratchpad snapshot method in DESIGN.md). Measures at weight zero stay visible in `vet` as information.
- **Candidates** that were not contradicted are added: net share issuance, asset growth, gross profit over assets.
- **The technical dimension,** if its outcome is as in Phase 5: 12-1 momentum takes the place of the indicator thresholds, and the risk measures serve sizing.
- **Presets:** `value`, `growth` and `income` are then re-derived from the default or dropped.
- **Not planned:** ranking each measure within market and sector in place of absolute thresholds. The screen's factor composite does that, and it was not confirmed either; take it up again if Phase 13 finds something in Oslo.

## Phase 13: Nordic backtest on the snapshot archive (not before late 2027)

When the archive holds 12 or more months: the Phase 8 backtest reading statements and info from the snapshots in place of EDGAR, on `oslo` (or `nordic`), with each month's universe from its manifest, under the same rule. Twelve months gives 12 cross-sections, enough to see a direction and not to decide weights; 24-36 months is the realistic point for a first decision.

## Phase 12: Insider cluster buys (parked)

SEC Form 4 filings are free on EDGAR and arrive within two business days. Several insiders buying on the open market within a few weeks is a documented positive signal, strongest in small caps; sales say little. It would be one more signal for US listings, where Phase 8 found none that works, and for Oslo insider trades are announced on Newsweb, which has no free API. Take it up only if Phase 11 shows the picks earning their keep.

## Open follow-ups

Small items carried over from finished phases. None blocks a phase.

- **Live checks pending:** a plain `quant discover` after 16 November 2026 should pick up the Q3 13F filings through the accession check. `quant chat` has not yet had a live reply from Gemini (the free tier answered 503); chat is parked.
- **Pre-commit:** the slim local config is committed; the user runs `pre-commit` once themselves after updating the antivirus (it caused a crash once).
- **Peer table:** FCF yield shows N/A for a target whose statements are in another currency than its price (take it from the converted statements' `fcf_metrics`).
- **DCF:** the latest FCF is the base, so cyclicals at a capex peak look expensive (normalise over the cycle, or start from analyst growth); a proper FCFF from EBIT; the DDM is shown even for low-payout firms.
- **`review`:** a `--no-peers` option if the first run of a day is too slow; a `rebalance --fill` option to top up Holds below target with leftover cash (asked, never decided); a journal entry straight from a `rebalance` trade.
- **`screen`:** name the tickers the filters dropped, with the reason (now only in the saved JSON).
- **Backtest speed:** 54 ms per ticker-month for the price scores, 80% in `TechnicalAnalyzer`. Compute the indicators once over each ticker's history, then score in a process pool. Stay in Python (decided 2026-10-25). The price-only backtest still uses the price index as benchmark; the fundamentals one uses `^SP500TR`.
- **Fundamentals backtest coverage:** IQV counts as a member about five years before it joined (its old ticker Q has a new owner, so no rename can be read from the log); BRK-B and V have no share count in company facts, so no value measures; about 40% of companies report no gross profit.
- **Fundamentals backtest, market cap check:** it compares today's figure with Yahoo's and applies the verdict to every month, so a company that merged this year (Kimberly-Clark, Waters) loses its value measures for all 14 years. Seven members had prices but no annual report in use for a year or more (SW, DD, FTI, AA, MAA, REG, ICE): mergers where the earlier filer is a different company, or filings under a co-registrant.
- **Accruals sub-score:** a step function with four values, unlike the other curves; make it continuous in Phase 9b.
- **Hygiene:** the `_Book` refactor of `propose_trades`; moving the analyses' `format_markdown` ladders into `reporting`; the package is still called `src`; two processes recording score history in the same instant can lose one run's rows.

## Conventions

- **Tests run offline** on the `fake_market` fixture and synthetic data ([DEVELOPMENT.md](DEVELOPMENT.md)).
- **Live checks are the user's.** Python can't verify certificates from Claude's shell, so the tool itself can't reach Yahoo or the SEC there: give the user exact commands and ask for the output. What Claude can do: read the local `data/` folder, rerun a command from the cache (every `cache_ttl_hours` value at 0 never expires), and fetch a public page with `curl`.
- **Before finishing a phase:** `ruff check src tests`, `ruff format src tests`, `mypy src --ignore-missing-imports`, `pytest -q`, then update the README, DESIGN.md and this file. The user commits.
- **Never put real holdings, amounts, account numbers or the watchlist in committed files**, this one included.
- **A decision rule is written down before its results are seen**, and changed only with a dated note saying why.

## Starting a new session

Paste something like:

> Read docs/ROADMAP.md, starting with "Next", then continue with the first open item. Follow its conventions: offline tests with the fake_market fixture and synthetic data; give me live commands to run; never commit real holdings or the watchlist.
