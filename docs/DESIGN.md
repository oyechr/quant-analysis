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
| 5 | Price-only backtest; the score bands documented as rules of thumb | 2026-10-23 |
| 6, 6b | Cleanup; a correctness review of the decision code (10 fixes) | 2026-10-24 |
| 7 | Exposure, equal-risk targets, `quant rebalance` | 2026-10-25 |
| S1 | Daily `changes` task with a notification; the decision journal | 2026-11-05 |
| R | Best-practice review, batches A-I (about 100 findings) | 2026-11-14 |
| S2 | Snapshot archive, exchange-wide universes | 2026-11-14 |
| 8a | SEC company facts, statements as of a date (`quant statements`) | 2026-11-14 |
| 8b, 8c | Fundamentals backtest on the S&P 500 as it was (`quant backtest --fundamentals`), run under the decision rule | 2026-11-15 |
| 9a | No forecast claims: descriptive bands, score-driven actions marked, broken theses in `review` | 2026-11-28 |
| 14 | Portfolio fit in `vet` | 2026-11-28 |
| 10 | Turnover: the band buffer, trading costs in `rebalance`, the symmetric no-trade band | 2026-11-28 |
| 16 | The core fund, a written thesis before a new name, new-name slots per account, small positions | 2026-12-04 |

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

- **Composite:** four dimensions (default weights: technical 25%, fundamental 30%, risk 20%, valuation 25%), each a weighted set of sub-scores on 0-100. A dimension with no data is left out; one with under half its inputs counts proportionally less (`coverage_weight`). The band comes from the score rounded to whole points.
- **Bands describe the score, not an action** (`scoring/bands.py`): Strong from 80, Sound from 65, Mixed from 50, Weak from 35, Poor below. Neither backtest found that the score or its bands predict returns (Phase 5 on prices, Phase 8 on filings as they were), so no output may claim that a higher score means a higher expected return. `BAND_NOTE` says so wherever a band is shown; `vet` puts `VERDICT_NOTE` under its verdict, and the chat prompt carries the same statement.
- **Old band names:** until 2026-11 the bands were Strong Buy, Buy, Hold, Sell and Strong Sell. The score history and the journal are not rewritten: `band_name` reads the old names as the new ones when they are loaded, so a `changes` comparison across the rename shows no band change. Internal keys (`signal` in the JSON and the history CSV, `get_signal`, `signal_flips`) keep their names for compatibility; what is shown is "band".
- **The band buffer** (`ScoringConfig.get_signal(score, previous)`, `SignalThresholds.buffer` = 3): a band recorded on an earlier day holds until the score passes its edge by 3 points. The memory is the score history: `tracking.history.previous_band` (the latest row before today, per ticker and preset, parsed once per file version), looked up by `pipeline.analyze_ticker` and `vet`'s peer rescore when `AnalysisOptions.band_memory` is on (the default); the band flip prices use the shown band as theirs, so a flip price includes the buffer. `ScoringResult.band_note` says when a band was kept. The history stores the kept band, which is what makes it hysteresis rather than a moved threshold. Backtests score without it. Why 3: about the 90th percentile of daily score moves (2.9), and on the history to 2026-11-23 it removed 27 of 36 day-to-day band changes (2: 23, 4: 29, 5: 31). On 28 November it left 2 of 5 band changes standing in `changes`.
- **Kelly fraction:** the report shows it as a description of the past year's daily returns, with `KELLY_NOTE`; it is not a position size.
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
- **Verdict:** Pass (a high red flag, or a Weak or Poor band), Look deeper (a Sound or Strong band with at least Medium confidence), otherwise Watch. It is triage, what deserves reading time, not a forecast. Reasons are short phrases, most decisive first.
- **Band flip prices** come from bisection over a repriced report (`verdict.reprice_report`).
- **Portfolio fit** (`portfolio/fit.py`, shown by `vet` when a portfolio file exists): the holdings are valued from Yahoo info and two years of closes, without vetting each one, so it costs seconds; then `measure_exposure` runs before and after adding `--amount` (default: the median holding's value) as new money. It reports volatility and betas, the diversification ratio, the candidate's risk share, the holding it correlates with most (`exposure.closest_holding`, shared with `rebalance`), its sector, country and currency before and after, and the account (`rebalance.buy_account`).
  - **Why the diversification ratio** (Σ w_i σ_i / σ_p, from the sample covariance) and not the effective number of risk positions: the latter rose from 1.6 to 2.1 in a test when an exact copy of a holding was added, because it counts one bet split over two tickers as two. The ratio is the same for a copy as for buying more of the original (a test checks this). The sample covariance is used because the shrunk one makes a copy look slightly diversifying.
  - **A candidate that can't be measured** (under 78 weeks of prices, or a price that stopped before the holdings') gets no before/after risk numbers: its weight would only be dropped from them, and they would read "unchanged". The mix and account lines still show.
- **13F ownership** reads the `discover` cache; no network.

## Portfolio

- **Input:** `portfolio/portfolio.csv`, one row per account and instrument, built from Nordnet's holdings exports with `quant import-portfolio` and a name-to-ticker map. Gitignored, like everything under `portfolio/`.
- **Actions** (`review.decide_action`, a pure function): Check (no data) > Exit (a Weak or Poor band) > Review (a high red flag, or an open journal thesis that broke: look into it before selling, because Altman and Beneish have known false positives and a thesis is your own rule) > Trim (overweight, or moving with a larger holding at 0.80 correlation or more) > Add (Look deeper and under target) > Hold. A fund is never Exit or Add, and Review only through a broken thesis. The core fund is never trimmed for moving with another holding (the others are trimmed for moving with it).
- **Small positions:** holdings under `min_position` (1%, targets.toml) that aren't being sold are listed in the summary (`small_positions`) as "top up or consolidate". A list, not an action: a sale needs a reason of its own.
- **The no-trade band** (`TARGET_BAND_RATIO` 1.5, `TARGET_BAND_GAP` 2 points, the same on both sides): Trim at 1.5x the target and 2+ points over (`is_overweight`), Add at the target / 1.5 and 2+ points under (`is_underweight`). Inside it a Look deeper holding is a Hold, with the reason. On 28 November it took the Adds from 4 to 1.
- **Score-driven actions:** Exit and Add rest on the score alone (`SCORE_ACTIONS`, `HoldingReview.from_score`), so the table marks them `*` and lists them after Review and Trim (`ACTION_ORDER`); `rebalance` marks the trades they lead to (`Trade.from_score`). The rules themselves are unchanged; Phase 10's buffer is meant for exactly these.
- **Journal in `review`:** `review_portfolio(journal=...)` runs `check_journal` on the history plus the run's own rows, so a thesis is judged on today's score; only *broken* reasons count, not *check* warnings.
- **Exposure** (`exposure.py`): two years of weekly returns in NOK (daily closes in Oslo and New York aren't simultaneous, which understates their correlation), Ledoit-Wolf shrinkage towards constant correlation, risk contributions, beta against OSEBX and ACWI in NOK, and holdings-based factor tilts as weighted medians. A listing with under 78 weeks of history is left out and named.
- **Targets** (`targets.py`): equal risk contribution over the free holdings, then position and sector caps from `portfolio/targets.toml` (10% and 35% by default), with per-ticker fixed targets and caps. Exits get 0; Review and Check holdings and the core fund keep their weight. One cap rule for `review` and `rebalance` (`TargetSettings.position_cap`): a ticker's own `max`, else none for the core fund, else `max_position` raised to a fixed target above it. A ticker with `keep = true` (held by choice: employee shares, say) is never an Exit from its band alone and drops the journal breaks that come only from the score or band (`journal.SCORE_BREAKS`); its high red flags (Review), the journal's other rules and the caps (Trim) still apply.
- **The core fund** (`[core] fund` in targets.toml, `TargetSettings.core`): a broad, cheap index fund held in ASK as the default home for cash. Equal risk would keep a fund that moves with everything small, so it keeps its current weight instead; how large it should be is Phase 11's question.
- **Rebalance** (`rebalance.propose_trades`, pure, in explicit steps): sell Exits, trim, fit the sector cap, buy Adds, then buy candidates that are Look deeper and don't move with a holding. Cash is kept per account (`pools` in `propose_trades`): sale proceeds stay in the account sold from, a buy is paid from the account it goes into (tax-free first, then untyped, then AF; ASK and IPS only for EEA companies, `_can_hold`), and `--cash` (`NEW_CASH`) tops up whichever account a buy uses; a file without accounts has one pool. A candidate needs a thesis the user wrote (`HoldingReview.thesis`, from `tracking.written_theses`: an open journal buy or add, else the watchlist's, not the text `screen --add-to-watchlist` fills in, recognised by `is_written`). The `max_new` slots are shared over the accounts with cash at step 6 (`_share_slots`, most cash first), since on 1 December the higher-scoring Oslo names took every slot and left the AF cash idle. New names split the cash left in their account evenly over the eligible names that can go there, dropping to fewer, larger buys while a split is under `min_trade` or over `max_share` in cost. Then the core fund takes the cash left in the first tax-free account plus any new cash (vetted like a candidate when not yet held); AF cash left over is noted, since only the user can move it. Whole shares, except mutual funds, bought for an amount in units to four decimals (`FUND_UNITS`); trades under `min_trade` are dropped; each trade not made is noted with its reason.
- **Costs** (`targets.Costs`, `[costs]` in targets.toml): commission per trade, `max(minimum, rate x amount)` at the home rate for Nordic listings (`targets.is_home_market`: .OL, .ST, .CO, .HE) or the foreign one, plus `fx_rate` when the listing currency isn't the base. Defaults: Nordnet Mini as published in 2026 (29 kr / 0.15%, 49 kr / 0.2%, 0.25%), from comparison sites, not Nordnet's own page; the Nordic minimum in SEK, DKK or EUR is treated as NOK. Mutual funds (Yahoo quote type `MUTUALFUND`, `HoldingReview.mutual_fund`) pay `fund_min`/`fund_rate`, 0 by default, since Nordnet charges no commission on funds; ETFs trade like shares. Costs come out of the cash (`Proposal.costs`, `cash_left`), a buy is cut by whole shares until it and its cost fit, and a sale is priced on a copy of the accounts first, since a split over ASK and AF pays two commissions. A trade costing more than `max_share` (1%) of itself is dropped and noted; an Exit never is. On 28 November: about 406 NOK over 9 trades, and the VGWD.DE trim (62 NOK on 5,315, Xetra plus exchange) dropped.
- **Accounts:** sales come from the ASK first; a buy of a non-EEA company is AF-only; a sale in the AF shows the estimated tax at 37.84% (signed: a loss deducts; the shielding deduction is ignored), on the gain from `tax.af_gain` (below). An account with no known type gets a warning, not a silent default.
- **Not modelled:** spreads, and fund fees (they are in the fund's price).

## Tax

`portfolio/tax.py` (Phase 15). The rules for a personal investor, checked on 17 December 2026:

- **Rate:** a gain on shares is multiplied by 1.72 and taxed at 22% (37.84%); a loss is multiplied by 1.72 and deducted from ordinary income (alminnelig inntekt), so it reduces tax on salary too, but not trygdeavgift or trinnskatt. [Skatteetaten, rates 2026](https://www.skatteetaten.no/satser/faktor-for-oppjustering-av-gevinsttap-eller-utbytte-pa-aksjer/?year=2026); [Nordnet](https://www.nordnet.no/no/kunnskap/academy/skatt-og-investeringer/mer-om-skatt/slik-far-du-fradrag-for-aksjetapene).
- **Timing:** a gain or loss is timed when the seller gets an unconditional right to the price, normally when ownership passes, which as a rule is the trade (agreement) date. Skatte-ABC A-5-8 "Tidfesting av gevinst/tap".
- **Buying back:** no fixed waiting period in Norway, but the sale must be real: a real price risk between the sale and the buy-back, or the pair can be set aside (gjennomskjæring). Nordnet's rule of thumb is a few trading days, or a different share. [Nordnet FAQ](https://www.nordnet.no/faq/skatt-og-skattemelding/andre-skattesporsmal/er-det-lov-a-selge-en-aksje-eller-fond-for-sa-a-kjope-den-tilbake-igjen-for-a-fa).
- **Shielding deduction:** the year's deduction goes to the owner on 31 December, so a seller gets none for the year of the sale (A-6-5.9). Unused shielding can reduce a gain but can't create or increase a deductible loss, and lapses if not used by the sale (A-6-5.10).
- **ASK:** gains are tax-free and losses not deductible while in the account (A-10-5.3); dividends are tax-free until withdrawn, and the credit for foreign withholding tax can apply at a taxable withdrawal (A-10-5.4.1). Shielding is per account, on the lowest deposit balance of the year (A-10-5.6).
- Skatte-ABC sections are at skatteetaten.no/rettskilder (handbook 2024 and current); their page text loads under a long menu, so fetch a section page itself.

**The gain** (`af_gain`): today's price in NOK less Nordnet's NOK cost per share at the purchase-date rates (`cost_nok`, imported as value less the NOK return), the figure the tax uses. Without it, or with another base currency, the cost in the listing currency at today's rate; on 16 December that overstated a real USD loss by about a third, because the krone had weakened since the purchase. `rebalance` uses the same function for the AF tax on a sale.

**Harvesting** (`find_harvests`, `quant harvest`): every AF position with a loss of at least `min_harvest` (targets.toml, 500 NOK), with the tax value, the cost of selling and of buying back (`trade_cost`, the same as `rebalance`), and the net. Harvest when the net keeps half the tax value or more (`GOOD_NET_SHARE`), Marginal above zero, Not worth it below. `review` lists Harvest and Marginal rows in one line (`summary["harvest"]`). `quant harvest` prices only the AF holdings from Yahoo info (`review.price_holdings`), without vetting. Not counted: spreads, and the unused shielding lost on the shares sold (the file has no purchase dates).

**Placement** (`find_placements`, built 2026-12-31): every AF position in an EEA company (by Yahoo's country, the same list `rebalance` uses for ASK) with a dividend that ASK would tax less, when the base is NOK and the portfolio has an ASK. Funds are left out (eligibility depends on the equity share).

- **Yearly saving** (`yearly_af_saving`): AF taxes the dividend above the shielding deduction at 37.84%; the shielding is the NOK cost (value less `af_gain`) times `SHIELDING_RATE` (3.6%, the 2025 rate; [Skatteetaten](https://www.skatteetaten.no/satser/skjermingsrente-for-aksjer-og-enkeltpersonforetak/?year=2025)). Foreign EEA dividends lose `FOREIGN_WITHHOLDING` (15%, the usual treaty rate) in either account; AF's tax is never below it (the credit is capped at the Norwegian tax), so the saving is AF's tax less the withholding. The dividend is Yahoo's yield (percent in info, a fraction in `HoldingReview.dividend_yield`) times today's value.
- **Moving:** a sale in AF (`af_gain` × 37.84%, negative for a loss) plus `trade_cost` twice. Break-even is that over the yearly saving: Move within 3 years (or when a loss covers it), Marginal within 10, Not worth it beyond. `review` lists Move and Marginal in one line (`summary["placement"]`).
- **What it overstates and leaves out:** ASK defers the tax (taxed when more than was deposited is withdrawn), so counting a year's AF tax as saved fits a long holding best; the gain tax on a move is brought forward rather than new; unused shielding on the shares sold, and shielding carried forward, are not counted.
- **In `rebalance`:** buys already go to ASK first when the company is in the EEA. When one lands in AF because only AF has the cash, a note says to move the cash to ASK and buy there.

## Performance

`portfolio/performance.py` and `quant performance` (Phase 11). The input is a ledger of `Transaction`s in NOK: day, account, kind (deposit, withdrawal, buy, sell, dividend, fee, tax, interest), the change in cash and the change in shares. Business days from the first transaction; a weekend transaction counts on the next weekday.

- **Value:** each day's shares at the last known close in NOK, plus cash. A ticker held without a price is valued at zero and named (`missing_prices`).
- **TWR:** daily returns `V_t / (V_t-1 + F_t) - 1`, with deposits and withdrawals (`F_t`) at the start of the day, chained. Yearly only from a year (`annualised`).
- **MWR:** XIRR by bisection on the flows and the end value (no SciPy).
- **Shadow fund:** each deposit buys the benchmark at that day's close and each withdrawal sells it, so the end values compare directly; its TWR is the benchmark's return over the same days. A benchmark without a price at the first flow is refused.
- **Accounts and total:** `measure_accounts` measures each account, then all together; a transfer between your own accounts nets out in the total when both legs share a day.
- **Picks without the core fund** (`without`): buying the fund becomes a withdrawal from the picks and selling it a deposit, so the picks are measured with the same flows the fund would see. Cash a fund sale leaves with the picks counts in their return.
- **Prices** (`load_prices`): Yahoo closes in NOK, `5y` or `max` back to the first transaction. Holdings use prices adjusted for splits only (`auto_adjust=False`), because their dividends are already cash in the ledger; benchmarks use total-return prices. A benchmark without a price at the first flow is left out with a note.
- **Prices from your own trades** (`trade_prices`): cash over shares on each buy or sale, carried forward. Used for a holding with no Yahoo history (delisted after a takeover, a fund Yahoo doesn't carry), and for one whose Yahoo prices are more than 25% off the trades by the median ratio (`price_mismatches`): a wrong ticker, or history adjusted for an event the ledger doesn't hold (seen: a small cap whose Yahoo history sat 2.5x above every trade). Its gain then shows on the trade days.
- **Listing gaps:** shares received a day or two before a listing's first close (a takeover paid in new shares) take that close, up to `BACKFILL_DAYS` (5) back.

**Nordnet's transaction export** (`nordnet.read_nordnet_transactions`): UTF-16, tab-separated, "Valuta" five times (the amount's currency is the column after Beløp), one file for the accounts chosen. The trade date (Handelsdag) is the day. Types map to kinds in `_CASH_KINDS`, `_TRADES`, `_SECURITIES` and `_TRANSFERS`; an unknown type is refused, so each new one is added on purpose. Learned from the real exports of both accounts (AF from 2024, ASK from 2023): the parser reproduces every position to the share and each account's cash to the øre, and the value it computes is within 1% of Nordnet's:

- Deposits: INNSKUDD (also internal transfers from another account), Overføring via Trustly; withdrawals: UTTAK INTERNT.
- Withholding tax KUPONGSKATT is its own line under each foreign dividend (Germany adds TYSK SOLI SKATT UTBY); TILBAKEBETALING (paid-in capital back) is cash like a dividend; DEBETRENTE and OVERBELÅNINGSRENTE are interest; PLATTFORMAVGIFT, its correction (PLATTFORMAVG KORR) and a fund's fee rebate are fees.
- A reverse split is two lines on new and old ISINs (SPLITT UTTAK/INNLEGG VP); with both ISINs mapped to one ticker it is folded into the earlier share counts, since Yahoo's prices are split adjusted. The fractional share left is removed (SLETTING DESIM. UTTA, no cash) and paid out (SLETTING DESIM. LIKV).
- An ISIN change is BYTTE UTTAK/INNLEGG VP, 1:1, netting out under one ticker; a fund merger is the same pair on two share classes.
- A takeover paid in shares and cash: the old shares go (INNLØSN. UTTAK VP; its Beløp is not cash), the buyer's shares come in (UTSKILLING FISJON IN, no cash) and the cash comes in on its own line (INNL. VP LIKVID). A spin-off is UTSKILLING FISJON IN alone.
- Shares moved between accounts carry no cash: coming in (INNLEGG OVERFØRING, also from another bank) they become a deposit at Antall x Kurs and a buy; going out (UTTAK VP) a sale and a withdrawal at the same value, so between your own accounts the two legs cancel in the total.

## Tracking

- **Watchlist:** `watchlist.toml`, one table per ticker (thesis, added, target, stop). Gitignored.
- **Score history:** `data/_history/scores.csv`, one row per date, ticker and preset; written by every command that scores. No row without both a score and a price.
- **`quant changes`:** rescoring against the latest row from an earlier day: band changes, a score move of 3 or more, a dimension move of 5 or more, new or cleared red flags, price against target and stop, earnings within 14 days. Without tickers it covers the watchlist, the holdings and the open journal theses.
- **Daily task:** `scripts/daily.ps1` on weekdays at 07:30 (`changes --save --notify`, then `snapshot`), with a Windows toast only when something is new. It runs `venv\Scripts\python.exe -m src.cli`, not the venv's `quant.exe`: Windows application control blocked that unsigned launcher on 2026-11-27, while `python.exe` is signed.
- **Journal:** `portfolio/journal.toml`, one `[[decision]]` per buy, add, trim or sell, with the score, band and red flags at the time. A thesis is *broken* below its stop, under its minimum score, or on a Weak or Poor band or high flag that wasn't there at the decision; *check* at its target or review date, or after a 10-point score drop. `journal lookback` compares each decision with its home benchmark.

## Backtest (price-only)

- **Method:** at each month-end, each ticker is scored on the 252 bars up to that day with the real `TechnicalAnalyzer`, `RiskMetrics` and `StockScorer`; forward returns run month-end to month-end, raw, against the home benchmark, and beta-adjusted. A test checks that later prices can't change earlier signals.
- **Statistics:** per-month cross-sections first, then the mean over months with Newey-West errors: rank IC, top-minus-bottom quintile spread, hit rate, and returns per signal band.
- **Result (sp100 and OBX, October 2021 to October 2026):** no edge in the composite, the technical or the risk score; momentum leaned positive within noise; low volatility lost, partly through low beta in a rising market. The weights were left unchanged then; Phase 8 reruns these signals under its decision rule.
- **Limits:** today's index members (survivorship), no costs, and no fundamentals or valuation.

## Backtest (fundamentals)

`quant backtest UNIVERSE --fundamentals`. The decision rule it serves is in [ROADMAP.md](ROADMAP.md), Phase 8.

- **The index as it was** (`screening.load_index_history`, `IndexHistory`): today's S&P 500 list from its Wikipedia page and the change table from "Historical components of the S&P 500" (`IndexSource.changes_url`; Wikipedia moved the table there), fetched together and cached in `data/_universes/sp500_history.json`. Membership on a date follows by undoing the changes after it; a change counts from its effective date. The table names tickers as they were, so a company renamed since (FB to META) is not found when its addition is undone and counts as a member from the start; the report lists those steps for the test window. Months before the table's first change are left out.
- **Renamed members** (`screening.RENAMED_SINCE`): seven tickers in the log are read as today's (FB as META, FLT as CPAY, RE as EG, DLPH as APTV, KORS as CPRI, PCLN as BKNG, SATS as ECHO), so each company leaves the list when its addition is undone. A ticker that has a new owner today can't be handled this way (Q was Quintiles, now IQV, and is Qnity's today), since the map knows no dates.
- **The table as of 15 November 2026:** 415 changes back to 1976, complete enough from 2011 (16-30 a year; 8-13 a year for 2007-2010, a handful before). Undone from today's 503 tickers it gives 501-505 members a month over 14 years, and 781 tickers in all. Three steps in that window don't fit, each a ticker used by two companies (FOX, AGN, UA.C), and IQV counts from before it joined. Of the 781, 168 have no SEC number under their ticker today (acquired or delisted, and mostly without prices at Yahoo too): the former members the backtest can't see.
- **Prices:** `fetch_ticker(auto_adjust=False)` gives the quoted close and an `Adj Close` column, cached in its own file (`prices_max_1d_raw.csv`). The quoted close is for the market cap; `adjusted_bars` turns the same frame into the dividend-adjusted one for returns, and its `Stock Splits` column is the split history. The whole history is fetched, so every split is in it. The benchmark is `^SP500TR`, because returns include dividends (falling back to `^GSPC` with a note).
- **What was known** (`backtest.point_in_time.FiledHistory`): a filing counts from the day after its date, since most annual reports come after the close. Statements more than 550 days past their fiscal year-end are not used (the company stopped filing), and the same for the share count. Statements are rebuilt only when a new annual report or a split has come.
- **Share count:** `edgar.shares_as_of` (see "SEC filings" for how wrong figures in filings are passed over) when filed within 550 days; with none, the latest annual report's diluted average.
- **Market cap:** Yahoo's unadjusted close is still split-adjusted, so a past close is in the shares of the newest bar. The share count known on the date is put on that basis, and a later split changes neither the cap nor a ratio built on it (tested). The latest cap is checked against Yahoo's; outside 15%, every measure built on the cap is left out for that ticker.
- **The real code runs:** `FundamentalAnalyzer` on the filed statements with a rebuilt info dict (Yahoo's units), `StockScorer` on its output, and five red-flag rules. Valuation is the P/E and the FCF yield only; the scorer rescales over what it has. The bank, insurer and utility rules apply through today's sector.
- **Tested** (`point_in_time.MEASURES`): the raw measures behind the two dimensions (Piotroski F, Altman Z, gross and operating margin, ROE, revenue and earnings growth over 1 and 3 years, accruals, earnings yield, FCF yield, book-to-market), three candidates the scorer doesn't use (gross profit over assets, net share issuance, asset growth), each sub-score, the two dimension scores, the screen's factor composite with its value and quality parts, 12-1 momentum and low volatility, and with `--price-scores` the technical and risk scores and the composite of all four. **Not tested,** for lack of a free point-in-time input: PEG, the earnings-beat rate, dividend sustainability, the DCF and Beneish. Annual figures only; trailing twelve months from the quarterly reports would be fresher.
- **Factor composite:** the screen's stage-1 ranking uses Yahoo's info only, so `FactorRanker` gets the rebuilt info fields plus momentum and volatility from the price window, ranked within each month's members.
- **Statistics** (`stats.rank_ic`): ranks within sector and month, centred, pooled into one correlation per month; a sector needs 10 tickers that month. Mean over months with Newey-West errors (h-1 lags). `backtest.decision` applies the rule: outcome from the 1-month IC and its mean in each half of the window, the action from `Measure.supported`, the red flags from the 12-month return of flagged stocks minus the others (5 or more of each in a month).
- **Curve check:** a sub-score's rank IC equals its raw measure's unless the curve is flat or runs the other way. The flat share is the share of observations whose score is shared by one with a different input.
- **Candidates:** added unless contradicted, the standard the supported measures are held to (the user's decision, before any results).
- **Speed:** about 10 ms per ticker-month (half of it `FundamentalAnalyzer`), so about 15 minutes for 500 members over 14 years after the downloads; `--price-scores` adds about 50 ms per ticker-month.
- **Tests:** later filings, later prices, later splits and later index changes leave earlier signals unchanged.
- **Live check (2026-11-15, `sp100`, 3 years):** all 101 tickers ran. Apple's market cap at the end of June 2024 came out at 3.23 trillion with a 44.1% gross margin from the 2023 report, as filed. No decision comes from that run (today's list, 36 months); it did show what survivorship does: the dilution flag looked like a buy signal, because today's list holds the heavy issuers that went on to rise (PLTR, AMD, AVGO, TSLA).
- **Known gaps, seen in that run:**
  - (Closed the same day: ExxonMobil had no annual report at all and BlackRock none before 2025, because their filings before a reorganisation are under an earlier SEC number. See "Earlier SEC numbers" under SEC filings. The report now names members with prices and no filings.)
  - Gross profit exists for about 60 of 100 companies. The rest report no cost of revenue (banks, and companies such as Disney, McDonald's, Oracle, RTX and the telecoms, which tag only total costs and expenses), so gross margin and gross profit over assets are tested on the companies that report one. Yahoo shows a gross profit for these of its own making.
  - The accruals sub-score is a step function with four values, so all of its observations are on a flat part; the raw accrual ratio is what the rule judges.

### The result (15 November 2026)

`quant backtest sp500 --fundamentals --years 14 --price-scores`: 2012-11 to 2026-10, 598 tickers with data out of 781 members over the period, 73,929 ticker-months, benchmark ^SP500TR. Rank IC within sector, mean over months, with the 95% interval; `*` would mark an interval that excludes zero. Every row is "not confirmed".

| Measure | IC, 1 month | 1st half | 2nd half | IC, 12 months | Tickers | Under the rule |
|---------|-------------|----------|----------|---------------|---------|----------------|
| **Quality (raw measures)** | | | | | | |
| Piotroski F-Score | +0.005 [-0.006, +0.016] | +0.002 | +0.009 | +0.006 [-0.015, +0.027] | 437 | keeps its weight (not confirmed in our sample) |
| Altman Z (Z'' outside manufacturing) | -0.005 [-0.022, +0.011] | -0.011 | +0.000 | -0.009 [-0.047, +0.030] | 308 | keeps its weight (not confirmed in our sample) |
| Gross margin | -0.003 [-0.019, +0.013] | -0.008 | +0.001 | -0.010 [-0.047, +0.027] | 261 | keeps its weight (not confirmed in our sample) |
| Operating margin | -0.008 [-0.023, +0.006] | -0.018 | +0.002 | -0.017 [-0.051, +0.018] | 323 | keeps its weight (not confirmed in our sample) |
| Return on equity | +0.004 [-0.010, +0.018] | +0.007 | +0.001 | +0.020 [-0.018, +0.058] | 396 | keeps its weight (not confirmed in our sample) |
| Revenue growth, 1 year | +0.004 [-0.011, +0.019] | -0.001 | +0.009 | +0.022 [-0.020, +0.063] | 417 | weight zero (no published support) |
| Revenue growth, 3-year CAGR | -0.000 [-0.016, +0.015] | -0.002 | +0.001 | +0.003 [-0.040, +0.046] | 410 | weight zero (no published support) |
| Earnings growth, 1 year | -0.000 [-0.013, +0.012] | -0.009 | +0.009 | -0.005 [-0.028, +0.019] | 437 | weight zero (no published support) |
| Earnings growth, 3-year CAGR | +0.000 [-0.012, +0.013] | +0.009 | -0.009 | +0.008 [-0.023, +0.039] | 381 | weight zero (no published support) |
| Accruals (low) | +0.005 [-0.006, +0.015] | +0.008 | +0.001 | +0.007 [-0.016, +0.030] | 374 | keeps its weight (not confirmed in our sample) |
| **Value (raw measures)** | | | | | | |
| Earnings yield (E/P) | +0.005 [-0.013, +0.023] | +0.001 | +0.009 | +0.007 [-0.043, +0.056] | 426 | keeps its weight (not confirmed in our sample) |
| FCF yield | +0.005 [-0.014, +0.024] | +0.009 | -0.000 | +0.004 [-0.034, +0.042] | 332 | keeps its weight (not confirmed in our sample) |
| Book-to-market | -0.004 [-0.027, +0.019] | -0.009 | +0.001 | -0.033 [-0.098, +0.033] | 405 | keeps its weight (not confirmed in our sample) |
| **Candidates (not scored today)** | | | | | | |
| Gross profit / assets | +0.007 [-0.009, +0.023] | +0.007 | +0.007 | +0.028 [-0.028, +0.084] | 264 | added in Phase 9 (not confirmed in our sample) |
| Net share issuance, 1 year (low) | +0.009 [-0.002, +0.021] | +0.008 | +0.010 | +0.024 [-0.003, +0.052] | 432 | added in Phase 9 (not confirmed in our sample) |
| Asset growth, 1 year (low) | -0.000 [-0.014, +0.013] | -0.006 | +0.006 | +0.002 [-0.032, +0.037] | 437 | added in Phase 9 (not confirmed in our sample) |
| **Scorer sub-scores (the measure through its curve)** | | | | | | |
| Piotroski score | +0.005 [-0.006, +0.016] | +0.002 | +0.009 | +0.006 [-0.015, +0.027] | 437 |  |
| Altman score | -0.005 [-0.022, +0.011] | -0.011 | +0.000 | -0.009 [-0.047, +0.030] | 308 |  |
| Revenue growth score | +0.004 [-0.011, +0.019] | -0.001 | +0.009 | +0.022 [-0.019, +0.064] | 417 |  |
| Earnings growth score | -0.001 [-0.013, +0.012] | -0.010 | +0.009 | -0.006 [-0.029, +0.018] | 437 |  |
| Profitability (margins) score | -0.007 [-0.023, +0.008] | -0.018 | +0.004 | -0.014 [-0.050, +0.022] | 361 |  |
| ROE score | +0.004 [-0.010, +0.018] | +0.007 | +0.001 | +0.023 [-0.016, +0.061] | 415 |  |
| Accruals score | -0.002 [-0.012, +0.007] | +0.003 | -0.007 | -0.006 [-0.027, +0.015] | 374 |  |
| P/E score | +0.006 [-0.016, +0.029] | +0.002 | +0.010 | +0.001 [-0.062, +0.064] | 400 |  |
| FCF yield score | +0.005 [-0.014, +0.024] | +0.009 | +0.001 | +0.004 [-0.034, +0.043] | 332 |  |
| **Dimension scores** | | | | | | |
| Fundamental dimension | -0.001 [-0.016, +0.014] | -0.009 | +0.007 | +0.001 [-0.036, +0.037] | 437 |  |
| Valuation dimension (P/E, FCF yield) | +0.005 [-0.016, +0.027] | +0.007 | +0.004 | +0.004 [-0.047, +0.056] | 423 |  |
| **Screen factor composite** | | | | | | |
| Factor composite | -0.000 [-0.024, +0.023] | -0.007 | +0.006 | +0.009 [-0.033, +0.051] | 440 |  |
| Value factor | -0.000 [-0.023, +0.022] | -0.006 | +0.006 | -0.017 [-0.082, +0.049] | 426 |  |
| Quality factor | -0.006 [-0.018, +0.007] | -0.007 | -0.004 | -0.009 [-0.042, +0.024] | 414 |  |
| **Price signals** | | | | | | |
| Momentum 12-1 | +0.003 [-0.024, +0.031] | +0.000 | +0.007 | +0.018 [-0.031, +0.067] | 440 | keeps its weight (not confirmed in our sample) |
| Low volatility | -0.008 [-0.039, +0.023] | -0.008 | -0.007 | +0.009 [-0.071, +0.089] | 440 | keeps its weight (not confirmed in our sample) |
| Technical score | -0.001 [-0.021, +0.018] | -0.006 | +0.004 | +0.006 [-0.024, +0.036] | 440 | weight zero (no published support) |
| Risk score | +0.005 [-0.027, +0.036] | -0.000 | +0.010 | +0.029 [-0.034, +0.092] | 440 | keeps its weight (not confirmed in our sample) |
| Composite (all four dimensions) | +0.004 [-0.015, +0.022] | -0.006 | +0.013 | +0.015 [-0.019, +0.049] | 437 |  |

| Red flag | Flagged | 12-month return, flagged minus the others |
|----------|---------|-------------------------------------------|
| Altman Z in the distress zone | 11.4% | +1.7% [-0.9%, +4.4%] |
| Negative free cash flow | 6.9% | +1.3% [-3.5%, +6.2%] |
| Share count dilution | 13.5% | -1.5% [-4.6%, +1.5%] |
| Dividend not covered | 16.8% | -2.9% [-6.3%, +0.4%] |
| Weak interest coverage | 7.0% | +1.7% [-2.5%, +5.9%] |
| Any high-severity flag | 17.9% | +1.9% [-0.6%, +4.3%] |
| Any flag | 34.9% | -0.6% [-3.2%, +2.0%] |

| Band | Score | Share of rows | 1 month vs benchmark | 12 months vs benchmark |
|------|-------|---------------|----------------------|------------------------|
| Sound (then Buy) | 65-80 | 21% | -0.14% [-0.45%, +0.17%] | -3.1% [-5.5%, -0.6%]* |
| Mixed (then Hold) | 50-65 | 67% | -0.13% [-0.36%, +0.11%] | -2.1% [-4.2%, +0.1%] |
| Weak (then Sell) | 35-50 | 12% | -0.09% [-0.59%, +0.41%] | +0.4% [-4.6%, +5.4%] |
| Poor (then Strong Sell) | < 35 | 0% | +0.67% [-1.47%, +2.80%] | +1.7% [-16.8%, +20.1%] |
| All |  | 100% | -0.08% [-0.32%, +0.16%] | -1.5% [-3.8%, +0.8%] |

- **What it can see:** the monthly ICs have a standard deviation of 0.07 (Piotroski, net issuance) to 0.18 (momentum), so over 167 months an IC of about 0.016 to 0.04 is the smallest that would be found four times in five. Smaller premia would look like this table.
- **Checks on the run:** the monthly IC of beta against the next month's return has a correlation of 0.6 with the market's return that month, as it should when signals and returns are aligned. The market caps add up to 11 trillion dollars in November 2012 and 70 trillion in October 2026. Every ticker is a common stock; Alphabet, Fox and News Corp are in twice through two share classes.
- **Curves:** share of observations on a flat part: altman score 11%; earnings growth score 23%; profitability (margins) score 37%; accruals score 100%. No sub-score's IC differs from its raw measure's by more than 0.007.
- **Coverage:** 363 of 504 members with prices in 2012, 459 of 526 in 2019, 513 of 522 in 2026. Of the 781 tickers, 150 have no prices at Yahoo and 18 no SEC filings under the ticker. Market cap check: 594 within 15%, 13 outside, 6 without a share count.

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
- **Share count** (`shares_as_of`): the cover-page count from any filing (quarterly ones included), the balance sheet's, or the weighted averages; the figure filed last is used, and that order decides within one filing. A source the company stopped reporting gives way (Alphabet's and Visa's last cover-page count in company facts is from 2010).
  - **Filings get share figures wrong,** as the first S&P 500 run showed in about 140 places: a cover page a thousand or a million times off (Oracle's September 2012 quarterly report says 4.8 quadrillion shares; Gallagher, Packaging Corp and Chipotle likewise), statements with every share figure in thousands (ConocoPhillips, Garmin, Coca-Cola, Loews), a new holding company's own 100 or 1,000 shares before a spin-off or reorganisation, and a figure from before a split in a later filing.
  - **The guard:** a figure under 100,000 shares is not a count. The others must be within a factor of 3 of an anchor, and one that isn't is passed over for the next. The anchor is net income over diluted EPS from the annual reports (the median of the newest three years): both are in dollars, so a wrong share unit doesn't touch it, and it covers every share class. Without one, the anchor is the median of the figures filed in the last 400 days. With no figure left, the anchor itself is the count.
  - **Splits:** a cover-page count is in the shares of its own date, but some filers date it at the period's end while counting after a split (Nike, TJX, Sherwin-Williams); with a split between the two dates, the reading closer to the anchor is taken.
  - Company facts leave out per-class figures, so a count can still be one class only (the fundamentals backtest checks the market cap against Yahoo's). BRK-B's anchor is in class A shares and fails that check; Visa has no figure at all.
- **Earlier SEC numbers** (`edgar.PREDECESSOR_CIKS`, `merge_facts`): a company that reorganises under a new holding company, or moves its seat, gets a new SEC number, and its earlier filings stay under the old one. Fifteen current numbers map to their earlier ones (Alphabet, APA, BlackRock, Broadcom, Cigna, Disney, DXC, ExxonMobil, Linde, Medtronic, Navient, Paramount Skydance, Perrigo, Viatris, Xerox), and `FactsStore.company_facts` reads those filings as the company's own; each number keeps its own cache file. Which figure counts on a date is still decided by filing date.
  - **How the pairs were found (2026-11-15):** the SEC's frames API gives total assets for every company on a balance sheet date. A member of the 14-year universe whose number first appears a year or more after it joined was matched to the number reporting the same total assets on the same date (the successor's first report repeats the predecessor's last balance sheet). Avago's was restated by 0.7% in Broadcom's first report and is taken on the name and date.
  - **Left out on purpose:** mergers of equals (Dow and DuPont), a return from bankruptcy with new shares (Noble), and spin-offs (Navient's figures before 2014 are SLM's).
  - **Checked on real filings:** ExxonMobil, BlackRock, Alphabet and Disney give five continuous fiscal years on either side of the change, with revenue as reported at the time.
- **Cache** (`edgar.FactsStore`): a company's facts file is several megabytes, mostly quarterly filings and label text. The cache keeps the facts from annual reports plus every share count, gzipped under `data/_edgar/facts/`, for a week (`edgar_facts` TTL). A cache version forces a refetch when more is kept.
- **Live check (2026-11-14):** AAPL as of December 2019 and June 2021, and KO as of March 2015, matched the 10-Ks on revenue, net income, total assets, liabilities, debt, cash flow and shares, with Apple's pre-split years correctly put on the post-split basis. It also showed three gaps, now filled from parts: shares outstanding as shares issued less treasury shares (Coca-Cola), depreciation as depreciation plus amortization of intangibles (Alphabet), and the diluted share average as net income over diluted EPS when it is reported per class (Alphabet before 2022). The cache is about 60 KB per company.
- **Not built:** quarterly and trailing-twelve-month figures, non-USD filers, companies no longer in the SEC's ticker list (their filings exist, but Yahoo has no prices for them).

## Snapshot archive

- **Why:** Yahoo serves only the latest restated statements and today's ratios and estimates. No free source has point-in-time fundamentals for Oslo or the Nordics, so the archive records them from now on, for the backtest in Phase 13.
- **What a capture holds** (`snapshots.Capture`): Yahoo's whole `info` dict (not the subset `get_ticker_info` keeps; officers' names are dropped), the six statements in their reporting currency, the earnings history and dates, and the analyst estimates (`fetch_estimates`: EPS and revenue estimates, the EPS trend, revisions, growth). `fetched_at` gives each resource's real fetch time, which is its point-in-time date. Prices and dividends are left out: Yahoo keeps their history.
- **Layout:** `<archive>/YYYY-MM/TICKER.json.gz` and `<archive>/YYYY-MM/_manifest.json`. The manifest lists every company of the month's universe with a status, so it also records who was listed. The statements are stored in the cache's shape and read back into the same frames the analyzers get.
- **Companies and other lines:** a company is a share with a market cap (`is_company`). On the first Oslo run, all 191 lines with statements had one and 180 of the 183 without statements had none (bonds, second order-book lines). The archive holds companies only: for anything else one info request tells, nothing is stored, and the ticker goes to the manifest's `other_lines`, so later runs that month skip it. Funds are left out the same way.
- **One capture per ticker per month, resumable:** *complete* tickers are skipped. A company without statements is *partial* (its info is stored) and is retried on up to `MAX_ATTEMPTS` (3) runs; a retry replaces the file only if statements turned up. A resource the fetcher could only serve from an expired cache (older than 7 days) is stored as missing, since it isn't this month's.
- **Throttling stops the run** and doesn't use up tries: a rate-limit error that outlasts the backoff, or `THROTTLE_STREAK` (10) companies in a row without statements on their first try. The work is shuffled, so the listings that truly have no statements don't line up.
- **Listing:** the run asks for a universe listing fetched this month (`resolve_universe(max_age_hours=...)`), so new listings aren't a month late.
- **Location:** `data/_snapshots`, or `snapshot_dir` in config.json (set, to a OneDrive folder). Unlike the rest of `data/`, it can't be regenerated.
- **Universes:** `snapshot_universes` in config.json. Oslo from November 2026; all four Nordic exchanges (`nordic`) from December 2026, set on 4 December, so the first Nordic month fills in over the following weekday runs. Oslo took about 3.4 MB a month.
- **First month (November 2026, Oslo):** Yahoo listed 543 lines; 283 are companies (280 captured with statements, 3 without) and 260 are other lines. 2.9 MB, about 10 KB per company. Yahoo throttled the first runs after about 200 tickers each, when every bond still cost a dozen requests; the run after the fix finished without a stop.
- **Not built on purpose:** anything that reads the archive beyond `read_snapshot` (Phase 13), and delisting detection (a company that leaves Yahoo's listing simply stops appearing in the manifests).

## Tooling

- **Checks:** ruff (E, F, W, I, B, C4, NPY, RUF, SIM, UP), mypy with `check_untyped_defs`, pytest with `strict` and `filterwarnings = ["error"]`. CI runs them on Ubuntu and Windows with `constraints.txt`.
- **Tests are offline by construction:** an autouse fixture gives every test its own working directory and blocks Yahoo and sockets; `fake_market` supplies a synthetic Yahoo.
- **Measuring what a scoring change does:** score the holdings from the cache (TTLs set to 0, no network, no history writes) with a scratchpad script, once in the working tree and once in a `git worktree` of the previous commit with `PYTHONPATH` set to it, and diff the two. Every scoring change since Batch C records its effect this way.
- **Pre-commit** is a local-only config (ruff from the venv, a grep for Google API keys). It clones and builds nothing, because the first, standard setup set off the antivirus.
