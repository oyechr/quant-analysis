# Roadmap

Goal: make `quant` a tool that improves real decisions about a private portfolio. Phase 8 tested whether its scores predict returns and found no evidence that they do, so the goal is stated without that claim: **know what you own** (vetting), **control risk** (exposure, sizing), **trade less and cheaper** (rules decided beforehand), and **measure honestly** whether picking stocks beats holding an index fund.

This file is the handoff between sessions and looks ahead: read "Next" first, and update the status table when something lands. What is already built, and why it is built that way, is in [DESIGN.md](DESIGN.md). How to work on the code is in [DEVELOPMENT.md](DEVELOPMENT.md).

## Next (updated 2026-12-31)

1. **Phase 16 live check.** `quant rebalance` on the real portfolio: the core fund kept at its weight and bought with the cash left in ASK, a note for AF cash, watchlist names with only a screen's text skipped as "no written thesis", and small positions listed in `quant review`. Then `quant rebalance --candidates watchlist` with a thesis written for one name. The 31 December run proposed selling the employee shares on the score alone; `keep = true` per ticker (built the same day) stops that.
2. **Phase 15: the rest.** Placement is built and ran live on 31 December (nothing to move: AF holds no EEA shares). Left: the `changes` flag for harvesting from 1 November, and the checks under "Still to verify".
3. **Phase 17: exposure to oil, the krone and rates, with stress tests.** The largest risk in a Norway-heavy portfolio that `review` doesn't show; an income portfolio in Oslo leans further into it (the high yields are oil, shipping, salmon and banks).
4. **Phase 18: retail pitfalls left open.** Dividend traps in `vet`, where an idea came from in the journal, `changes` that speaks only when a rule fires, and spreads in the cost model.
5. **Phase 11 follow-ups:** the standing line in `review` and the 3-year window.
6. **Phase 9b: apply the outcomes to the weights.** Last of these: it changes inputs that showed no edge either way.
7. **January 2027:** `quant snapshot --status` should show December with all four Nordic exchanges (set 4 December), and January complete from its first runs.

Small open items are listed under "Open follow-ups" at the end.

## Status

Phase numbers are names, not the order; the order is in "Next".

| Phase | Theme | Status |
|-------|-------|--------|
| 0-7, S1, R | Find, vet, review, track, price-only backtest, portfolio construction, daily habit, best-practice review | Done ([DESIGN.md](DESIGN.md)) |
| S2 | Snapshot archive: a monthly point-in-time record for Oslo, and the Nordics from December 2026 | Done 2026-11-14 ([DESIGN.md](DESIGN.md)); December ran unattended (285 Oslo companies) |
| 8 | Evidence: point-in-time fundamentals backtest on US data | Done 2026-11-15: nothing confirmed, nothing contradicted |
| 9a | Say what the score is: descriptive bands, score-driven actions marked, broken theses in `review` | Done 2026-11-28 ([DESIGN.md](DESIGN.md)) |
| 14 | Portfolio fit in `vet`: a candidate's effect on risk, overlap and mix | Done 2026-11-28 ([DESIGN.md](DESIGN.md)) |
| 10 | Turnover: the band buffer, trading costs in `rebalance`, the symmetric no-trade band; cash per account and new names sharing the leftover cash | Done 2026-12-01 ([DESIGN.md](DESIGN.md)) |
| 16 | A core fund for leftover cash; a written reason before a new name | Built 2026-12-04 ([DESIGN.md](DESIGN.md)); live check pending |
| 11 | Measure yourself: portfolio return against an index fund | Built 2026-12-17 ([DESIGN.md](DESIGN.md), "Performance"); rule agreed and first reading 2026-12-31; standing line in `review` left |
| 15 | Tax in AF and ASK: loss harvesting, and which account a holding belongs in | Harvesting built 2026-12-17, placement 2026-12-31 ([DESIGN.md](DESIGN.md), "Tax"); the `changes` flag left |
| 17 | Exposure to oil, the krone and rates; stress tests | Outline |
| 9b | Apply the Phase 8 outcomes to the weights | Outline |
| 13 | Nordic backtest on the snapshot archive | Not before late 2027 (needs 12+ months of snapshots) |
| 18 | Retail pitfalls left open: dividend traps, idea sources, quieter `changes`, spreads | Planned 2026-12-31 |
| 12 | Insider cluster buys (SEC Form 4) | Parked until Phase 11 says stock picking earns its keep |

## What the tool is for

Rewritten 2026-11-15, when the Phase 8 results were in. This is the reasoning behind the order of the phases.

**What Phase 8 showed.** On the S&P 500 as it was, November 2012 to October 2026, no measure the scorer uses, no dimension score, no factor composite and no price signal predicted the next month's return within its sector: every rank IC is within about 0.01 of zero. Nothing was contradicted either. The sample can only see an IC of about 0.02 to 0.04, which is more than the published premia amount to in large caps, so it rules out a large edge and not a small one. Phase 5 said the same of the price-based score on five years.

**What follows.** A score-based pick in US large caps is not shown to be better than a random one, and a score of 62 against 58 is not a forecast. That was the expected result (most professional funds don't beat that index after costs), and it is now measured, not assumed. A small edge that can't be verified is nothing to trade on.

**What does not depend on predicting returns,** and is where the tool can earn its keep:

- **Risk and sizing.** Concentration, the correlation between holdings, currency and country exposure, and the equal-risk targets are arithmetic on what is owned. Volatility and correlation are far more stable than returns.
- **Costs and behaviour.** Private investors lose mainly by trading too often (commission, and about 0.25% per currency exchange at Nordnet; check the current price list), selling winners and keeping losers, and acting on a score that moved by noise. Rules decided beforehand work against that: the decision journal, a buffer before a band flips, costs counted in every proposed trade.
- **Knowing what you own.** `vet` puts dilution, debt, cash flow, dividend cover and peers in front of you before a purchase. That is due diligence, not a forecast. The red flags were not shown to predict worse returns in Phase 8, in a sample that is missing the companies that failed.
- **An honest comparison with an index fund.** Nothing computes it today, and it decides how much of the portfolio stock picking should have.
- **A default home for cash.** When no candidate has a reason beyond its score, a cheap global index fund is the better buy (Phase 16), and adding names past 20-30 adds little diversification: on 1 December, five new names at 2-4% each moved the effective number of positions from 27 to 29.
- **Fit and tax.** Whether a candidate adds risk the portfolio already has (Phase 14), realising losses in AF for the deduction, and holding each share in the account where it is taxed least (Phase 15). All arithmetic on what is owned.
- **The macro bet.** Oil, the krone and rates move much of a Norway-heavy portfolio together, under sector labels that hide it (Phase 17).

**What the picks are for** (decided by the user 2026-12-31): income. The core fund carries the market return; the stocks held beside it are chosen for dividends that last (cover, debt, cash flow) and for spread across sectors and macro bets (Phase 14 fit, Phase 17), not for a score. A dividend is not extra return (the price falls by it), so Phase 11 compares total return, and any shortfall against the fund is the price of the preference, measured and bounded by its rule.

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

- **The composite does not order returns.** Over 12 months against the benchmark: Buy (now Sound) -3.1% [-5.5%, -0.6%]*, Hold (now Mixed) -2.1% [-4.2%, +0.1%], Sell (now Weak) +0.4% [-4.6%, +5.4%]; all rows -1.5% [-3.8%, +0.8%]. Useful bands would rise from Weak to Sound. (The average row trails the benchmark, most likely because rows count equally while the index was carried by its largest members.)
- **The fundamental and valuation dimensions are not contradicted,** so the rule's last clause (the composite stops driving actions) does not apply by the letter. Phase 9a went further than the rule requires, on the grounds given in "What the tool is for".
- **Coverage:** 363 of 504 members had prices in 2012, 513 of 522 in 2026: the former members Yahoo has dropped are missing, mostly from the early years.
- **Rerun** in November 2027 with a year more of data; a row that changes state then is news.

**To close the phase:** the outcomes above recorded from the final run, and the table's consequences listed under Phase 9b.

## Phase 16: A core fund, and a written reason for every new name

Built 2026-12-04; what it does is in [DESIGN.md](DESIGN.md). Added after the first restructure with the tool (1 December), whose new names rested on the score alone; the user then bought a global index fund in ASK as the core.

- **Done when** a live `rebalance` on the real portfolio reads sensibly (item 1 under "Next"). The offline tests are in.
- **Left for Phase 11:** the core fund keeps whatever weight it has; a target size for it waits for the comparison with an index fund.

## Phase 11: Measure yourself

Whether the portfolio beats simply holding an index fund is the most direct evidence there is, and nothing computes it today (`journal lookback` judges single decisions). After Phase 8 it is also what decides how much stock picking the portfolio should hold.

Built 17 December: the engine, the parser for Nordnet's transaction export and `quant performance`, per account, in total and for the picks without the core fund ([DESIGN.md](DESIGN.md), "Performance"). Left:

- **First reading done 31 December 2026** (3.3 years, both accounts): picks ahead of the core fund, so no change under the rule. The figures are in the gitignored `portfolio/NOTES.md`. Next reading January 2028.
- **The last-3-years figure:** `performance` reports since the first transaction only; the rule's 3-year window needs a `--since` start (or a rolling 3-year row) before the history outgrows it.
- **A standing line in `review`:** the total against the fund since the first transaction and over the last 12 months, from a saved ledger, so `review` needs no export each time.

### Decision rule (agreed by the user 2026-12-31)

Fixed before the live result is read. Drafted without looking at the `performance.md` saved on 17 December.

- **Why it is a cost limit and not a test:** with a tracking error of about 8% a year, three years of returns give the gap a standard error of about 4.6 points a year, so no result in reach proves skill or its absence. Phase 8 and the fund studies say picks don't beat the fund, so the burden is on the picks: a shortfall is acted on before it is significant, and a lead is not rewarded.
- **What is compared:** the picks without the core fund (`without`), both accounts together, against the same deposits and withdrawals put into the core fund (ACWI in NOK where the fund's prices don't reach back). Money-weighted return, dividends included, over the last 3 years and since the first transaction.
- **When:** once a year, in January, from the year-end transaction exports. The first reading is January 2027, on the history from 2023.
- **Behind the fund by more than 3 points a year** over 3 years (or since the start, if that is 2 years or more): half the value in picks moves to the core fund over the following 12 months.
- **Behind by up to 3 points a year:** no change. The shortfall is the price of the income preference; it is written in the journal with the reading.
- **Ahead:** no change either. The picks' share does not grow on a lead, which over 3 years is as likely luck as skill.
- **How money moves:** new deposits and dividends go to the fund first, then sales that cost no tax: inside ASK, or at a loss in AF (`quant harvest`). An AF gain is not sold for this.
- **Not in the numbers:** Norwegian tax on AF dividends and gains is paid through the tax return, not in the account, so the AF picks read a little better than they are after tax.

## Phase 15: Tax in AF and ASK

Added 2026-11-28 as loss harvesting; extended 2026-12-01 with account placement (below).

### Loss harvesting in AF

Built 17 December 2026: `quant harvest`, a line in `review`, and Nordnet's NOK cost in the portfolio file; the rules, with their sources, and the design are in [DESIGN.md](DESIGN.md), "Tax". Left:

- **`changes`:** flag a Harvest row from 1 November, when there is still time to act before year-end.
- **A close substitute** (`--substitute TICKER=OTHER`), for buying something similar the same day instead of waiting out of the market.
- **The shielding lost** on the shares sold, if purchase dates ever come in (Phase 11's transaction export has them).

### Which account a holding belongs in

Built 31 December 2026 (offline): `find_placements`, a "Cheaper in ASK" line in `review`, and a `rebalance` note when an EEA buy lands in AF only because AF has the cash. The model and what it leaves out are in [DESIGN.md](DESIGN.md), "Tax". Left:

- **Live run 31 December:** `review` ran cleanly with no "Cheaper in ASK" line, which is right: AF holds only US and Canadian shares, which ASK can't take. The line is untested on real data until an EEA share sits in AF; the `rebalance` note is meant to keep that from happening.
- **Still to verify:** how the withholding credit works out at an ASK withdrawal, and the treaty rate for each country of the dividend payers held (15% is assumed for all of the EEA outside Norway); the 2026 shielding rate when it is set in January 2027.

## Phase 17: Exposure to oil, the krone and rates; stress tests

Added 2026-12-01. Yahoo's sectors hide the main macro bet of a Norway-heavy portfolio: shipping and offshore companies are "Industrials" but move with oil (on 1 December an offshore-vessel company came through a screen that excluded Energy), and the krone tends to strengthen with oil, which lowers foreign holdings in NOK. Volatility and the sector mix don't show how much of the portfolio is one bet.

- **Macro betas:** each holding's and the portfolio's beta to Brent (`BZ=F`), to USD/NOK and EUR/NOK, and to a rates proxy, from two years of weekly NOK returns like the rest of `exposure` (check what Yahoo serves for Norwegian and US 10-year yields).
- **In `review`:** a "Macro" line under the portfolio summary (beta to oil, to the krone, to rates) with the three largest contributors to each. **In `vet`'s portfolio fit:** the candidate's oil and krone beta, and what it does to the portfolio's.
- **Stress tests:** fixed scenarios (oil -30%, NOK +10% against USD and EUR, world equities -20%, and these together) applied through the betas, shown as a NOK loss and the five largest contributors. Arithmetic, not a forecast; correlations rise in a crash, so read the result as a floor on the loss, not an estimate.
- **Done when:** offline tests on synthetic series with known betas recover them, and a live `review` shows the macro line and the scenario table.

## Phase 9b: Apply the outcomes to the weights

What the rule commits to, from the outcomes table. It is cheap, and it changes inputs that showed no edge either way, so it comes after the phases above.

- **Weights:** apply the outcomes to the default preset in one commit, with before/after scores on the holdings (the scratchpad snapshot method in DESIGN.md). Measures at weight zero stay visible in `vet` as information.
- **Candidates** that were not contradicted are added: net share issuance, asset growth, gross profit over assets.
- **The technical dimension,** if its outcome is as in Phase 5: 12-1 momentum takes the place of the indicator thresholds, and the risk measures serve sizing.
- **Presets:** `value`, `growth` and `income` are then re-derived from the default or dropped.
- **Not planned:** ranking each measure within market and sector in place of absolute thresholds. The screen's factor composite does that, and it was not confirmed either; take it up again if Phase 13 finds something in Oslo.

## Phase 13: Nordic backtest on the snapshot archive (not before late 2027)

When the archive holds 12 or more months: the Phase 8 backtest reading statements and info from the snapshots in place of EDGAR, on `oslo` (or `nordic`), with each month's universe from its manifest, under the same rule. Twelve months gives 12 cross-sections, enough to see a direction and not to decide weights; 24-36 months is the realistic point for a first decision.

## Phase 18: Retail pitfalls left open

Added 2026-12-31, after checking the tool against the documented habits that cost private investors money (Barber and Odean's broker-account studies and those that followed). Trading too often, acting on noise, concentration, taxes and an honest benchmark are covered (Phases 9a, 10, 11, 14, 15, 16); these are not. Each is small; take them in this order.

- **Dividend traps in `vet`.** The picks are for income, and the classic income mistake is buying a high yield that is about to be cut. A flag when a high yield comes with any of: a payout above 100% of earnings or of free cash flow, earnings falling two years running, or net debt rising faster than earnings. `vet` already flags "Dividend not covered"; this joins the pieces into one named trap and shows the yield beside them. Description, not forecast: Phase 8's red-flag caveat applies.
- **Where an idea came from.** A `source` field on a journal buy (tip, screen, watchlist, own research, employer), and `journal lookback` grouped by it, so after a few years the record says whether tips earn their keep rather than memory (which keeps the hits). With it, a note on a candidate after an extreme run (a 12-month return far above its sector's and a volatility in the top fifth): such lottery-like stocks have done worse on average (Bali, Cakici and Whitelaw 2011). A note, not a block.
- **`changes` speaks only when a rule fires.** The daily task keeps the snapshot (Phase 13 needs every month) and the score history, but the report leads with, or only shows, what crosses a rule: a broken thesis, a new high red flag, a band change that survives the buffer, a harvest in season. Looking at small daily moves invites trading (myopic loss aversion, Benartzi and Thaler).
- **Spreads in the cost model.** Moved here from "Open follow-ups" (liquidity and spreads): on thin Oslo shares the spread can be larger than the commission, and the dividend picks lean to them.
- **Done when** each has offline tests on the fake market and shows on one real holding or candidate in a live run.

## Phase 12: Insider cluster buys (parked)

SEC Form 4 filings are free on EDGAR and arrive within two business days. Several insiders buying on the open market within a few weeks is a documented positive signal, strongest in small caps; sales say little. It would be one more signal for US listings, where Phase 8 found none that works, and for Oslo insider trades are announced on Newsweb, which has no free API. Take it up only if Phase 11 shows the picks earning their keep.

## Open follow-ups

Small items carried over from finished phases. None blocks a phase.

- **Live checks pending:** a plain `quant discover` after 16 November 2026 should pick up the Q3 13F filings through the accession check. `quant chat` has not yet had a live reply from Gemini (the free tier answered 503); chat is parked.
- **Pre-commit:** the slim local config is committed; the user runs `pre-commit` once themselves after updating the antivirus (it caused a crash once).
- **Peer table:** FCF yield shows N/A for a target whose statements are in another currency than its price (take it from the converted statements' `fcf_metrics`).
- **DCF:** the latest FCF is the base, so cyclicals at a capex peak look expensive (normalise over the cycle, or start from analyst growth); a proper FCFF from EBIT; the DDM is shown even for low-payout firms.
- **Concentration with a core fund:** "Effective positions" and "Top 5" count the core fund as one position, so a larger fund reads as less diversified (22 to 11 effective positions on 17 December, with the fund at a quarter of the portfolio). Show them for the stocks alone beside the total, or count the fund as many small positions.
- **`review`:** a `--no-peers` option if the first run of a day is too slow; a journal entry straight from a `rebalance` trade.
- **`screen`:** name the tickers the filters dropped, with the reason (now only in the saved JSON).
- **Liquidity and spreads** (now in Phase 18): the cost model leaves out spreads, which on small Oslo shares can be larger than the commission. Show average daily turnover in NOK and an estimated spread (Yahoo's bid and ask, or a high-low estimate), and note a trade above a set share of a day's turnover.
- **Dates before trading:** `rebalance` notes a trade in a company that reports or goes ex-dividend within the next week (`vet` already shows the next earnings date).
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
