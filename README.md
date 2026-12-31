# quant-analysis

A command-line companion for stock picking with free Yahoo Finance data. It helps you:

- **find** candidates in an index or in what large funds are buying;
- **vet** one ticker in a single screen: verdict, red flags, peers, fair value;
- **review** the portfolio you hold, and turn the review into concrete **rebalance** trades;
- **track** a watchlist and see what changed since the last run.

Everything is rule-based and explained in the output. It's built for a Norwegian investor (NOK base currency, Oslo listings, Nordnet's ASK and AF accounts), but works for any market Yahoo covers.

> These are rule-based summaries from free data, not advice. **The score is not a forecast.** A 14-year test on the S&P 500, using SEC filings as they were known at the time, found that neither the score nor any measure in it predicted later returns, and a 5-year test found the same for the price-based part (see [`quant backtest`](#quant-backtest)). A score and its band (Strong, Sound, Mixed, Weak, Poor) summarize a company's quality, price and risk. What the tool is good for is knowing what you own, controlling risk and sizing, and trading by rules decided beforehand.

## Quick start

Requires Python 3.14+.

```powershell
py install 3.14                  # Python install manager (Windows)
py -V:3.14 -m venv venv
.\venv\Scripts\Activate.ps1      # macOS/Linux: source venv/bin/activate
python -m pip install -U pip
pip install -e ".[all]"
```

Extras: `llm` (anthropic, openai; needed for `quant chat`), `viz` (matplotlib, seaborn; the heatmap in `quant compare`), `all` (both), `dev` (pytest, ruff, mypy, type stubs).

```bash
quant screen sp100 --top 10          # the best-scoring names in an index
quant vet EQNR.OL                    # one-screen verdict on a ticker
quant watchlist add AAPL --thesis "Services growth"
quant changes                        # what moved on the watchlist and holdings since last time
quant review                         # your holdings: Review / Trim / Exit / Add / Hold
```

## Which command

| Goal | Command |
|------|---------|
| Find candidates in an index | `quant screen sp500` |
| See what large funds are buying (13F) | `quant discover` |
| Quick verdict on one stock | `quant vet TICKER` |
| Full write-up of one stock | `quant report TICKER` |
| Ask questions about a stock | `quant chat TICKER` |
| Score or compare a few tickers | `quant score T1 T2`, `quant compare T1 T2` |
| What to do with the stocks you own | `quant review` |
| Turn the review into trades | `quant rebalance --cash N --candidates watchlist` |
| Losses in AF worth realising for tax | `quant harvest` |
| Your return against an index fund | `quant performance EXPORT --label N=ASK` |
| Follow names, and see what moved | `quant watchlist add T`, `quant changes` |
| Record why you bought, and check it later | `quant journal add T --thesis "..."`, `quant journal ls` |
| How much to trust the signals | `quant backtest sp100` |
| Build the record that later tests need | `quant snapshot` (monthly; the daily task runs it) |
| What a US company's statements said on a past date | `quant statements TICKER --as-of DATE` |

**Finding and vetting new ideas:**

```bash
quant screen sp500 --top 25 --config growth      # rank the index, fully score the top 25
quant screen discover                            # or rank the funds' consensus picks
quant vet NVDA                                   # verdict, red flags, peers, fair value
quant report NVDA && quant chat NVDA             # deep dive, then ask about the bear case
quant watchlist add NVDA --thesis "AI capex cycle" --stop 150
```

**Your portfolio:**

```bash
quant import-portfolio "~/Downloads/Beholdningstabell eksport*.csv" --label 12345678=ASK --label 87654321=AF
quant review --save
quant rebalance --cash 20000 --candidates watchlist
```

**Following up:**

```bash
quant journal add NVDA --thesis "AI capex cycle" --exit-if "Hyperscaler capex cut" --stop 150 --min-score 50
quant changes                                    # daily; or let Task Scheduler run it (see Daily check)
quant journal lookback                           # once a year: how the decisions did
```

## Commands

Global options go **before** the command: `quant --period 2y report AAPL`.

| Global option | Default | What it does |
|---------------|---------|--------------|
| `--period` | `1y` | Price history for analysis: `1mo`, `3mo`, `6mo`, `1y`, `2y`, `5y` |
| `--format` | `all` | Report files: `json`, `markdown`, `toon`, `all` |
| `--no-cache` | off | Fetch fresh data, ignoring the cache |
| `--output-dir` | `data` | Folder for the cache, reports and history (created if missing) |
| `--watchlist` | `watchlist.toml` | Watchlist file, for every command that reads or adds to it |
| `-v` / `-q` | | Debug logging / errors only (the default shows warnings) |

The result goes to stdout and progress to stderr, so `quant compare AAPL MSFT --json > out.json` gives clean JSON (`vet`, `review`, `rebalance`, `harvest`, `performance`, `changes`, `journal ls/lookback` and `backtest` take `--json` too). A command that scores nothing (an unknown symbol, every ticker failing, no 13F filings fetched) exits with code 1, and a bad option with code 2.

Most commands take `--config default|value|growth|income` (the scoring preset) and `--workers N` (tickers fetched in parallel; keep it modest, since Yahoo rate-limits).

### Find

#### `quant screen`

Ranks every ticker in a universe on four factors, then runs the full analysis on the best `--top` (default 20).

```bash
quant screen sp500 --top 25 --config value
quant screen obx --exclude-sector Energy
quant screen nasdaq100 --sector Technology --min-mcap 50B
quant screen my_tickers.txt EQNR.OL DNB.OL     # a ticker file plus literal tickers
quant screen sp100 --add-to-watchlist 5        # put the 5 best on the watchlist
quant screen --list                            # the built-in universes
```

- **Universes:** `sp500`, `sp100`, `nasdaq100`, `obx` (from Nasdaq's and Wikipedia's lists, cached for 30 days); `oslo`, `stockholm`, `copenhagen`, `helsinki`, or `nordic` for all four (every company Yahoo lists on the exchange, small caps included, from Yahoo's screener; bonds and duplicate lines, which have no market cap, are left out); `discover` (the last `quant discover` picks); `watchlist`; a ticker file (one or more per line, `#` comments, or a CSV with a `ticker` column); or literal tickers. Mix them freely.
- **Stage 1, rank:** company info per ticker, then the filters, then a year of prices for the tickers that passed, so a narrow filter fetches little. Each is ranked against the others on value (earnings yield, book/price), quality (ROE, leverage), momentum (12-1 month return) and low volatility, as percentiles (100 = best).
- **Stage 2, score:** the full technical, fundamental, risk and valuation analysis for the top N.
- **The table:** one row per scored ticker, in factor-rank order. Score, Band and Conf are the composite, its band and its confidence (as in `report`). FRank is the stage 1 rank in the universe (1 = best), from the factor percentiles weighted value 25%, quality 25%, momentum 30% and low volatility 20%. Val, Qua, Mom and LVo are those percentiles. A `!` line under a ticker is a data warning, such as stale prices. A high FRank with a low Score means cheap or strong on the simple factors but weak in the full analysis; that's worth a `vet` before trusting either. Neither the score nor the factor rank predicted returns in the backtest, so the screen chooses what to vet, not what to buy.
- **Filters:**
  - `--sector` / `--exclude-sector` match a sector or industry substring, and can be repeated.
  - `--min-mcap` / `--max-mcap` (e.g. `500M`, `10B`) are in the universe's own currency: NOK for `obx`, and USD when it mixes currencies. `--currency` picks another.
  - `--min-volume` is in shares.
- **Saving:** results are saved to `data/_screens/` (`--no-save` to skip). The first `sp500` screen takes a few minutes; later runs use the cache.

#### `quant discover`

Finds patterns across the 13F filings of well-known funds (Berkshire Hathaway, ARK, Soros, Bridgewater, Renaissance, Pershing Square, Appaloosa, Icahn), from SEC EDGAR (free, no key). It compares each fund's two latest quarters to tell new, added, trimmed, held and exited positions apart. A quarter is the latest complete filing plus any "new holdings" amendment (a restatement replaces the original), with rows summed per security; options and bonds are left out. It then looks for four patterns: tickers held by several funds, sector clusters, several funds buying or selling the same name, and funds disagreeing. Positions a fund sold during the quarter count only as sells, never as holdings.

```bash
quant --no-cache discover             # refetch every filing (about 30 s)
quant discover --min-overlap 3        # held by 3+ funds: the strongest consensus
quant discover --sector Technology
quant screen discover                 # then rank and score the consensus picks
```

- **The output**, up to `--top` rows per section, strongest first (strength is 0-100):
  - **Ticker overlap:** names held by several funds. Overlap is funds holding it out of funds tracked, and strength is 80% the overlap share and 20% the average portfolio weight (5% or more counts in full). Under each: the funds, and what they did last quarter.
  - **Sector/industry clusters:** industries several funds are in. Strength is 60% how many funds are in it and 40% how many names each holds there (3 or more counts in full).
  - **Activity convergence:** several funds buying (or selling) the same name within 90 days, each fund counted once. Four or more funds is strength 100.
  - **Contrarian signals:** names some funds bought and others sold. A fund on both sides (adding one share class, trimming another) isn't counted. Net is the side with more funds; strength is higher the more evenly split and the more funds involved.
- **Options:** `--min-overlap` (default 2), `--top` (default 20), `--sector`, `--enrich` (sector data for every holding, not just the top ones; slow), and `--list-sources`.
- **Refreshing:** 13F filings arrive about 45 days after each quarter (mid-February, mid-May, mid-August, mid-November), so the data is 1-4 months old. A cached fund is checked against EDGAR's filing list once a day and refetched when a filing was added or amended; if EDGAR can't be reached, the cache is used with a warning.
- **Tickers:** 13F filings name securities by CUSIP. They are mapped to tickers with [OpenFIGI](https://www.openfigi.com/api) (free, no key needed; each share class keeps its own ticker), and sectors come from Yahoo. Mappings are cached in `data/_discovery/enrichment/`; a CUSIP OpenFIGI doesn't know is retried after 30 days, and a failed lookup is retried next run. An `openfigi_api_key` in `config.json` makes `--enrich` on the large funds about ten times faster.
- **User-Agent:** SEC asks for one with your name and contact details (`edgar_user_agent` in `config.json`); `discover` warns while it's the placeholder.

### Vet

#### `quant vet`

A one-screen verdict on one ticker. It writes nothing to disk unless you pass `--save`.

```bash
quant vet EQNR.OL
quant vet AAPL --peers "MSFT,GOOGL,META"
quant vet EQNR.OL --peers "AKRBP.OL,VAR.OL"  # home-market peers
quant vet NVDA --config growth --save        # also writes data/NVDA/reports/vet.json + vet.md
quant vet AAPL --brief                       # verdict, key facts and next steps only
quant vet NVDA --amount 20000                # the portfolio fit for a 20,000 NOK purchase
```

It opens with `VERDICT: Look deeper / Watch / Pass` and the reasons. The verdict is triage (what deserves your reading time), not a forecast:

- **Pass:** a high-severity red flag, or a Weak or Poor band.
- **Look deeper:** a Sound or Strong band with at least medium confidence.
- **Watch:** everything else.

The sections that follow:

- **Red flags:** Beneish M-Score, Altman Z distress, repeated negative free cash flow, ongoing share dilution (a one-off issuance, such as a merger, is medium), uncovered dividend, weak interest cover, stale statements, low data coverage, and stale prices.
- **Portfolio fit** (when `portfolio/portfolio.csv` exists): what buying it would do to what you own, for a purchase of `--amount` in `--base` (default: the median holding's value, as new money). Arithmetic, not a forecast:
  - volatility, beta against Oslo and the world, and the diversification ratio (the holdings' average volatility over the portfolio's: 1 means everything moves as one, higher is more spread), before and after;
  - its own share of the portfolio's risk afterwards;
  - the holding it moves with most (weekly correlation in NOK), with a warning at 0.80 or more, where buying it is close to buying more of that holding;
  - the share of value in its sector, country and currency, before and after;
  - the account it can go in (ASK only takes EEA companies).
  - A candidate with less than 18 months of prices, or a price that stopped, gets the mix and the account but no risk numbers. The holdings are valued from Yahoo's quotes and two years of closes, without vetting each one, so the fit adds only seconds. `--no-fit` leaves it out, `--portfolio` reads another file; `--brief` shows it as one line.
- **Peer valuation:** P/E, forward P/E, EV/EBITDA, P/S, P/B and FCF yield against the peer median, with percentiles.
  - **Choosing peers:** your `--peers`; otherwise Yahoo's industry list, topped up from its sector list. Only companies within 0.1x-10x of the ticker's market cap are kept, and other listings of the same company are dropped.
  - **Home-market peers:** Yahoo's lists are mostly US companies, so use `--peers` for those.
  - **P/E against peers:** with 4 or more peers that have a P/E, the P/E is judged against their median, so `vet`'s score can differ slightly from `report`'s.
- **Signals:** the last earnings surprise (SUE, the beat or miss against estimates, with the price move since the report), and relative strength against the home index. Both describe what happened; the drift that studies find after large surprises is not tested here.
- **Fund activity:** which tracked funds hold the ticker and what they did last quarter. This needs the cache from `quant discover`.
- **What would change the verdict:**
  - analyst targets and a fair value range (DCF, Monte Carlo, DDM);
  - the price at which valuation alone would move the score one band;
  - trade levels.
- **Strengths, concerns and next steps.**

#### `quant report`

The full write-up of one ticker: a scorecard printed, and JSON, Markdown and TOON files in `data/TICKER/reports/`.

```bash
quant report AAPL
quant --period 2y report EQNR.OL --config income
quant --format toon report MSFT --exclude-technical
```

`--exclude-technical`, `--exclude-fundamental`, `--exclude-risk` and `--exclude-valuation` leave sections out.

**The scorecard** (also what `quant score` summarizes):

- **Composite score, band and confidence** (see [Composite score](#composite-score)).
- **Dimension breakdown:** each dimension's score, with `[N% data]`, the share of its measures that had data.
- **Strengths and concerns:** notes each dimension adds when a measure crosses a rule-of-thumb line (ROE of 20% or more, beta above 1.8, RSI of 70 or more, and so on), in the order technical, fundamental, risk, valuation. The scorecard shows the first five of each; the JSON has them all.
- **Trade levels:** see below.

The JSON file holds everything behind the scorecard: every indicator, ratio and valuation model with its inputs, plus analyst ratings, holders and news. `report.md` is the readable version.

**Trade levels** (in `report` and `vet`) are two scenarios built from the chart, not predictions:

| Line | Bullish scenario | Bearish scenario |
|------|------------------|------------------|
| Entry | The nearest of support, the lower Bollinger band, or the 50- or 200-day average below the price. Two within 5% of each other make a zone | The nearest of resistance, upper Bollinger band, the 50-day average above the price, or the price itself |
| Target | The lowest of fair value, resistance or upper band that's at least 2% above the price | The highest of support, fair value or lower band that's at least 2% below |
| Stop | 1x ATR below support (2x ATR below the entry if there's no support) | 1x ATR above resistance (or 2x ATR above the entry) |
| R:R | (target − entry) / (entry − stop), from the middle of the entry zone | The same, mirrored |

ATR (14) is the average daily range over 14 days, so a stop one ATR away sits about a day's normal move beyond the level. An R:R under 1 means the stop is further away than the target. Support and resistance are clusters of recent swing highs and lows.

#### `quant score` and `quant compare`

```bash
quant score AAPL MSFT TSLA --config growth     # one summary row per ticker
quant compare AAPL MSFT GOOGL                  # side by side, with return correlation
quant compare AAPL MSFT --weights "0.6,0.4"    # plus a portfolio view
quant compare EQNR BP --save-chart data/corr.png
```

- **`score`** prints one row per ticker: composite, band, confidence, and the four dimension scores (Tech, Fund, Risk, Val; N/A without data).
- **`compare`** prints four tables: the scores, relative valuation (P/E, forward P/E, P/B, PEG, EV/EBITDA, FCF yield, DCF upside), key metrics (market cap, revenue growth, ROE, dividend yield, beta), and the correlation of daily returns.
- **Diversification:** a score from the average correlation, pairs that move together (correlation above 0.8), hedges (below -0.3), and suggested weights by inverse volatility next to equal weights and each ticker's annual volatility.
- **`--weights`** adds a portfolio view: the weighted score and beta, and a diversification ratio from the correlations alone (1 means no diversification; higher is better).

#### `quant chat`

A conversation about one ticker with an LLM that has the full report in context. If there's no report yet, one is generated first.

```bash
quant chat EQNR.OL
quant chat AAPL --model claude-opus-5-5
quant chat MSFT --no-intro            # skip the opening brief
quant --no-cache chat TSLA            # fresh data first
```

- **Context:** the model also sees the last 12 rows of the ticker's score history. It sees peer valuation if `quant vet TICKER --save` has been run.
- **In-session commands:** `/refresh` re-fetches the data and rebuilds the report, `/clear` resets the conversation, `/help`, and `/quit`.
- **Setup:** it needs a key in `config.json` or the environment: a free Google AI Studio key for the default Gemini model, or an Anthropic or OpenAI key (see [Your files](#your-files)). `--debug-context` prints what the model is sent.

### Your portfolio

#### `quant import-portfolio`

Combines Nordnet holdings exports, one file per account, into `portfolio/portfolio.csv`. Nordnet's API is closed to retail customers, so the export is the input. In Nordnet's web app, download the holdings list for each account, then run:

```bash
quant import-portfolio "~/Downloads/Beholdningstabell eksport*.csv" --label 12345678=ASK --label 87654321=AF
quant import-portfolio "~/Downloads/Beholdningstabell eksport*.csv" --verify   # check each ticker on Yahoo
```

- **Exports:** both formats are read, `Beholdningstabell eksport, kontono. N, date.csv` and the older `aksjelister_konto-N_date.csv`. Quote the pattern, since the names have spaces.
- **Tickers:** the exports have names but no tickers, so `portfolio/tickers.csv` (`name,ticker`) maps them to Yahoo tickers. Unmapped names are listed so you can add them and rerun.
- **Accounts:** label them ASK or AF with `--label`, so `review` and `rebalance` can handle tax. `review` and `rebalance` warn about an account left unlabeled.
- **Cost in NOK:** besides Nordnet's average price (GAV) in the listing currency, the import keeps the cost in NOK at the exchange rates of your purchases (`cost_nok`: the value less the return in NOK). That is what the tax on a sale is computed from, so `rebalance` and `harvest` use it; a portfolio file without it falls back to today's rate.
- **Updating:** rerun the import whenever your holdings change.

#### `quant review`

Vets every holding, values them in NOK (`--base` for another currency), and gives each an action.

```bash
quant review
quant review --config value --save     # also writes portfolio/review.json + review.md
```

| Action | Rule |
|--------|------|
| Review | A high-severity red flag, or an open journal thesis that broke (below its stop, under its minimum score, a new high red flag), when the band isn't Weak or Poor. Altman and Beneish have known false positives, so for a stock you own the flag means "look into it", not "sell" |
| Trim | The weight is at least 1.5x its target and 2+ points above it, or the holding moves with a larger one (weekly correlation of 0.80 or more) |
| Exit* | A Weak or Poor band |
| Add* | `vet` says Look deeper, the weight is at most its target / 1.5 and 2+ points below it, and it doesn't overlap a larger holding |
| Hold | Everything else. Funds are only ever Trim or Hold, or Review when a thesis on them broke. The core fund (`[core]` in `targets.toml`) is never trimmed for its weight or for moving with another holding |
| Check | No price data, usually a wrong ticker in `portfolio/tickers.csv` |

- **The no-trade band** is the same on both sides: Trim at 1.5x the target and 2+ points over, Add at the target / 1.5 and 2+ points under. A weight inside it is left alone, so being a little off target doesn't cost a trade.
- **What rests on the score:** Exit and Add come from the score alone, so they are marked `*` in the table (and in `rebalance`'s trades). The score summarizes quality, price and risk and was not found to predict returns, so weigh a starred action below a red flag, a weight off target, or your own thesis. Those come first in the table.
- **The journal:** `review` reads `portfolio/journal.toml` (`--journal` for another file) and checks each open thesis the way `quant journal ls` does.

- **The table:** each holding's weight, its share of the portfolio's risk, its target, gain, score, verdict and main reason.
- **The portfolio view:**
  - volatility, and beta against Oslo (OSEBX) and the world (ACWI);
  - the effective number of positions, by value and by risk, and the top-5 and top-10 weights;
  - the sector, country and currency mix, as share of value and share of risk;
  - factor tilts, and the pairs of holdings that move together;
  - holdings under `min_position` (1% by default), listed as "Small: top up or consolidate". They add work to follow and almost nothing to risk or return.
- **Targets** are equal risk contribution, within your limits (see [How the numbers work](#portfolio-risk-and-targets)).

#### `quant rebalance`

Runs `review`, then turns its actions into trades, in this order:

1. Sell Exits in full.
2. Leave Review and Check holdings alone.
3. Trim down to the target, and cut any position above the position limit (a ticker's own `max` in `targets.toml`, or its fixed `target` when that is higher).
4. If a sector is above its limit, sell its lowest-scoring stocks.
5. Buy Add holdings up to their target, with `--cash` plus what the sales raised.
6. Buy candidates (`--candidates watchlist`, or tickers) that `vet` calls Look deeper, that don't move with a holding, and that have a thesis you wrote: on the watchlist (`quant watchlist add T --thesis "..."`) or in an open journal entry. The text `screen --add-to-watchlist` fills in says where a name came from, not why to buy it, so it doesn't count. Best score first; the `max_new` slots are shared over the accounts with cash, so names for one account can't take them all. The cash left in an account is split evenly over the new names that can go there; when an even split would make each trade too small or too costly, fewer and larger names are bought.
7. Buy the core fund, if `targets.toml` names one (`[core]`), with the cash left in ASK and any new cash. It isn't bought in AF, where its gains would be taxed; AF cash left over gets a note that moving it to ASK is a withdrawal and a deposit, with no tax on cash.
8. Round to whole shares (mutual funds are bought for an amount, in units to four decimals) and drop trades under `min_trade`, or whose estimated cost is above `max_share` of the trade (1% by default). Exits are always kept.

```bash
quant rebalance                                       # trades from the review alone
quant rebalance --cash 50000 --candidates watchlist   # new money and new names
quant rebalance --candidates "AAPL,MSFT" --save       # writes portfolio/rebalance.json + .md
```

- **The output:**
  - a summary line: sales, buys, cash left (per account), and the net estimated AF tax;
  - the trades table, with an account for each trade (`*` marks a trade that rests on the score alone: an Exit, an Add or a new name);
  - before and after: volatility, betas, effective positions, and the sector, country and currency mix (after the trades, as shares of the holdings plus the cash left, which gets its own line);
  - the trades that weren't made, and why.
- **Accounts:**
  - Sales come from ASK first, where gains are tax-free.
  - A sale in AF shows the estimated tax at 37.84% of the gain. A loss shows as negative, because it's deductible from ordinary income at the same rate.
  - Cash stays in its account: what a sale raises in ASK can only buy in ASK, and ASK only takes shares in EEA companies, so a US name is bought with AF cash. An EEA buy goes to ASK when it has the cash, otherwise AF. `--cash 50000` is new money and can top up either account; `--cash ASK=8000` is cash already in an account (repeatable).
- **Costs:** each trade shows its estimated commission and currency exchange, the summary line their total, and they come out of the cash. The defaults are Nordnet's Mini price class as published in 2026: 29 kr or 0.15% of the trade on Nordic markets (Oslo, Stockholm, Copenhagen, Helsinki), 49 kr or 0.2% elsewhere, and about 0.25% to exchange currency when a listing isn't in NOK. Set your own class in `[costs]` in `targets.toml` (below). Mutual funds (not ETFs) trade without commission at Nordnet (`fund_min`, `fund_rate`). A sale split over ASK and AF is two trades and pays two commissions.
- **Not included:** spreads.

#### `quant harvest`

Lists the positions in AF with a loss worth realising for tax this year: selling one deducts 37.84% of the loss from your ordinary income (salary included). Each row shows the loss, its tax value, the cost of selling and of buying back after a few trading days (from `[costs]`), and the net. It only prices the AF holdings, without vetting, so it is quick.

```bash
quant harvest                        # losses of at least min_harvest (500 NOK)
quant harvest --min-loss 1000 --save # writes portfolio/harvest.json + .md
```

- **Verdicts:** Harvest when the net keeps at least half the tax value; Marginal when it is above zero but less (the spread and the price risk while out may take the rest); Not worth it when the costs take it all.
- **The rules** (Skatteetaten, checked December 2026; sources in [docs/DESIGN.md](docs/DESIGN.md), "Tax"): the loss counts in the year of the trade date; buy back after a few trading days, not the same day, so the sale carries a real price risk; bought back by 31 December, the new shares still get the year's shielding deduction. ASK is never listed: a loss there isn't deductible until the account is closed.
- **Mostly a deferral:** the buy-back has a lower cost price, so a later sale is taxed on a larger gain.
- `review` shows the same candidates in one line, all year.

#### `quant performance`

What your accounts returned, against the same money put into an index fund. In Nordnet's web app, open Transaksjoner og notaer, choose every account and the whole period, and export; then:

```bash
quant performance ~/Downloads/transactions-and-notes-export.csv --label 12345678=ASK --label 87654321=AF --save
```

- **Rows:** each account, the total, and the picks without the core fund (buying the fund counts as money leaving the picks).
- **Return** is time-weighted: what the investments did, whatever the timing of your deposits. **MWR** is money-weighted: what your kroner earned, timing included. Per year only from a year.
- **The same money in a benchmark:** each deposit buys the core fund (`[core]` in targets.toml), world equities (ACWI in NOK) or Oslo (OSEBX) on its day, each withdrawal sells it; the value it would have today stands beside yours.
- **ISINs:** instruments are matched by ISIN in `portfolio/isins.csv` (`isin,ticker`), sold ones included. Unmatched ones are listed; until then they are valued at zero and the report says INCOMPLETE. Yahoo's search finds most by ISIN (`https://query2.finance.yahoo.com/v1/finance/search?q=<ISIN>`).
- **No usable Yahoo history** (delisted, or prices more than 25% off your own trades): the holding is priced from your trades instead, and the notes say which.
- **Reading it:** a year or two of returns can't tell skill from luck either way.

### Track

#### `quant watchlist`

```bash
quant watchlist add EQNR.OL --thesis "Cheap vs peers if oil holds" --target 450 --stop 380
quant watchlist add AAPL MSFT
quant watchlist add EQNR.OL --stop 390       # update one field; the rest is kept
quant watchlist rm MSFT
quant watchlist ls                           # with each ticker's last recorded score
```

The list lives in `watchlist.toml` (`quant --watchlist FILE ...` for another file, which `screen`, `rebalance`, `journal` and `backtest` then use too). Target and stop are prices in the listing currency.

#### `quant changes`

Rescores the watchlist, your holdings (`portfolio/portfolio.csv`, marked "held") and the tickers with an open journal thesis, or only the tickers given. Each one is compared with its last run from an earlier day, on the same preset. Tickers with something worth a look come first:

- a band change, or a score move of 3+ points (with the dimensions that moved 5+). A band changes only when the score passes its edge by 3 points (see [Composite score](#composite-score)), so a score wavering around 65 doesn't flip it daily;
- red flags that appeared or cleared;
- a price within 5% of, or past, the target or stop;
- earnings in the next 14 days.

Open journal theses that broke or need a recheck are listed under THESES TO RECHECK (see `quant journal`).

```bash
quant changes
quant changes EQNR.OL AAPL --config value
quant -q changes --save --notify        # what the daily task runs
```

- **Score history:** every scoring command (`report`, `score`, `vet`, `screen`, `changes`, `review`, `rebalance` and `journal add`) adds a row per ticker to `data/_history/scores.csv`. A later run the same day replaces the earlier one.
- **Comparable scores:** `vet` stores its score before the peer adjustment, so rows from every command compare like with like.
- **`--save`** writes `data/_changes/changes_DATE.md` and `.json`. **`--notify`** shows a Windows notification when something is worth a look, a thesis newly broke or needs a recheck, or nothing could be scored. A thesis that was already broken on the previous run is listed in the digest (without "(new)") but doesn't notify again. Clicking it opens the saved digest.

#### Daily check

The history is only as good as the days it covers, so let Windows run `changes` every weekday morning. By then the previous day's closes are final in both Oslo and New York. `scripts/daily.ps1` runs `quant -q changes --save --notify` and then `quant -q snapshot` (which only fetches on the first run of a month; see `quant snapshot`), and appends the output to `data/_changes/changes.log` (trimmed to its last 5,000 lines once it passes 1 MB). Register it once, from the repo folder, in PowerShell:

```powershell
$action = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $PWD `
  -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PWD\scripts\daily.ps1`""
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 07:30
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName "quant changes" -Action $action -Trigger $trigger -Settings $settings
```

- **Missed runs:** `-StartWhenAvailable` runs a missed morning at the next login.
- **The one-hour limit** matters only on the first run of a month, when the snapshot fetches a whole exchange. If Windows stops it, the next morning's run continues where it left off.
- **Logged on only:** the task runs only while you're logged on, because notifications need your session. A PowerShell window may flash briefly as it starts.
- **Try it now:** `Start-ScheduledTask "quant changes"`, then look at the end of `data\_changes\changes.log`.
- **Remove it:** `Unregister-ScheduledTask "quant changes"`.

#### `quant journal`

A record of why you bought or sold, and what would prove you wrong, so that later checks can test the thesis instead of your memory.

```bash
quant journal add EQNR.OL --thesis "Cheap vs peers if oil holds" --exit-if "Capex guidance up again" \
  --stop 380 --min-score 50 --review-by 2027-05-01 --price 431.5
quant journal add EQNR.OL --action trim --thesis "Over the position limit"
quant journal add EQNR.OL --action sell --thesis "Oil below 60"    # closes the open buys
quant journal ls                       # open theses: entry vs now, score then vs now, status
quant journal lookback --since 2026-01-01
```

- **Actions:** `buy` and `add` need a thesis. If the ticker is on the watchlist, its thesis, target and stop are used when none are given. `trim` and `sell` take the reason as `--thesis`, and a sell closes the ticker's open buys and adds.
- **Snapshot:** `add` scores the ticker on the default preset (the one the daily run keeps fresh) and saves the score, band, red flags and last close, or your `--price`, with the decision. With `--date` for an earlier decision, the snapshot comes from the score history, if there's a row within a week.
- **Checks** (in `journal ls` and every `changes` run), against the latest history row:
  - **Broken:** below the stop, under `--min-score`, or a Weak or Poor band or high red flag that wasn't there at the decision. `review` makes such a holding a Review. `add` warns when a thesis is broken from the start, for example a minimum above today's score.
  - **Check:** the target or `--review-by` date reached, the score down 10+ points since the decision, or no score in a week.
  - `--exit-if` isn't checked automatically. It's shown next to the flagged theses, so you can judge it yourself.
- **Look-back:** each decision from the close on its date to the close when it was sold, or today, against its home benchmark. A buy or add was a good call if it beat the benchmark, and a trim or sell if the stock lagged it afterwards. The results are grouped by the score band at the time, which shows over the years whether following the score helped. Dividends, costs and currency moves aren't included.

#### `quant watch`

Rescores tickers on a timer during market hours, and writes nothing to disk. For a daily check, use `quant changes`.

```bash
quant watch AAPL MSFT --interval 60
quant watch EQNR.OL --interval 300 --count 5
```

### Trust

#### `quant backtest`

How well did the signals predict the next months? Two tests: the price-based signals on any universe, and with `--fundamentals` the fundamental and valuation measures on US companies.

```bash
quant backtest sp100                         # 5 years; horizons 1, 3 and 6 months
quant backtest obx --years 3 --horizons 1,3
quant backtest watchlist --no-save
quant backtest sp500 --fundamentals --years 14                  # from SEC filings as they were
quant backtest sp500 --fundamentals --years 14 --price-scores   # plus the technical and risk scores
```

**Method:**
- At every month-end, each ticker is scored on the prices up to that day only: the technical and risk scores, their composite (with the real score bands), 12-1 momentum and low volatility.
- The returns over the next months are then compared with the home index.
- Results are written to `data/_backtests/`: JSON, Markdown, and a CSV of every ticker-month.

**What the output reports:**

| Table | What it says |
|-------|--------------|
| Rank IC | Correlation between the signal and the next return, averaged over months. Above about 0.03 is typical for a useful signal |
| Quintile spread | Return of the top fifth minus the bottom fifth |
| Hit rate | Share of months the top fifth beat the bottom fifth |
| Score bands | Return against the index for each band. Bands that forecast returns would rise from Poor to Strong |

Each cell shows the estimate and its 95% interval; `*` marks an interval that excludes zero, which is the only kind of result worth reading as more than noise. In the band table, each cell is the mean monthly return against the index, then (in parentheses) the share of stock-months that beat it.

**Beta-adjusted section:** the same tables, with each return net of what the stock's beta would explain: (return − risk-free) − beta × (index − risk-free). A signal that favours high-beta stocks looks good in a rising market just because those stocks move more. If a result shrinks here, it came from picking stocks that move more (or less) than the market, not stocks that did better for their risk.

**Statistics:** Newey-West errors, because the 3- and 6-month windows overlap.

**Findings (October 2021 to September 2026, sp100 and OBX):**
- **No edge in the composite.** The price-only composite has rank ICs between -0.04 and +0.02, and every interval includes zero. The bands don't rise from Weak to Sound; on sp100, Sound (then called Buy) did worst. That is why the bands were renamed to describe the score rather than an action.
- **Low volatility lost** by about 5% over 3 months, beta-adjusted. That goes against the long-run evidence, so the risk score is unchanged for now.
- **Momentum** leaned positive, but within noise.
- **Rerun on OBX (November 2021 to October 2026):** the same picture. The technical score's top fifth trailed its bottom fifth by 3.5% over 3 months, at the edge of significance, and not significantly after the beta adjustment. Low volatility trailed by 6.4% over 3 months raw and 4.9% beta-adjusted, so part of its loss was low-beta stocks lagging a rising Oslo market.

**Limits:**
- Fundamentals and valuation can't be tested this way: Yahoo serves restated statements with no publication dates. That is what `--fundamentals` is for.
- The universe is today's constituents (survivorship bias).
- Trades are at the close, with no costs.

**With `--fundamentals`** the test runs on what each company had filed with the SEC by each month-end (see [`quant statements`](#quant-statements)), so it covers US filers only.

- **Universe:** for `sp500`, the index as it was. Today's list is walked back through Wikipedia's table of changes, so a company counts only in the months it was a member, and companies that have left since are included as long as Yahoo still has their prices. Any other universe is today's list in every month, which is fine for checking that the pipeline works and nothing more.
- **What is tested:** the raw measures behind the fundamental and valuation scores (Piotroski F, Altman Z, margins, ROE, growth rates, accruals, earnings yield, FCF yield, book-to-market), each sub-score and the two dimension scores from the real scorer, the screen's factor composite, 12-1 momentum and low volatility, three candidates the scorer doesn't use yet (gross profit over assets, net share issuance, asset growth), and the red flags that need only statements and a price. `--price-scores` adds the technical and risk scores and the composite of all four dimensions, at about 50 ms more per ticker-month.
- **Market cap:** the close as quoted that day times the share count on file then, with splits accounted for. Each ticker's latest figure is checked against Yahoo's; one more than 15% off (usually a company with several share classes) is listed and left out of the value measures.
- **Statistic:** the rank IC *within sector* against the 1-month forward return. Ranking inside each sector removes "software beat retail" from a measure such as gross margin. The whole-market and beta-adjusted ICs and the 3-, 6- and 12-month horizons are shown next to it as description.
- **Decision rule,** fixed in [docs/ROADMAP.md](docs/ROADMAP.md) before any results: a measure is *confirmed* (interval above zero, positive in both halves of the window), *contradicted* (interval below zero) or *not confirmed*. A measure that is not confirmed keeps its weight only if it has published support elsewhere; a candidate is added unless contradicted; a red flag keeps its role unless flagged stocks did significantly better.
- **Output:** a verdict, the decision table, a curve check (each sub-score next to its raw measure, with the share of observations on a flat part of the curve), the red flags, coverage per year (members, with prices, with filings, missing), and the market cap check.
- **Limits:** US large caps over about 14 years; annual figures only, so a signal can be 15 months old; today's sectors; former members without prices at Yahoo are missing; PEG, the earnings-beat rate, the DCF, dividend sustainability and Beneish have no free point-in-time input and are not tested.
- The first run downloads each ticker's whole price history (about 1 MB each) and its SEC facts.

**Findings (S&P 500 as it was, November 2012 to October 2026, 598 companies):**
- **Nothing predicted returns.** All 35 tested rows came out "not confirmed": every rank IC within sector against the next month's return is within 0.01 of zero. That covers each fundamental and valuation measure, both dimension scores, the screen's factor composite, momentum, low volatility, the technical and risk scores, and the composite of all four.
- **Nothing was contradicted either.** The test can see an IC of about 0.02 to 0.04, which is more than these measures are known to deliver in large caps, so it rules out a large edge and not a small one.
- **The bands don't order returns:** over 12 months the Sound band (then called Buy) trailed the benchmark by 3.1% and the Weak band (then Sell) beat it by 0.4%.
- **Red flags** were not followed by measurably worse returns, in a sample that is missing the companies that failed.
- **Under the rule:** revenue and earnings growth and the technical score lose their weight; the measures with published support keep theirs, labelled "not confirmed in our sample"; the three candidates are added. The full table is in [docs/DESIGN.md](docs/DESIGN.md).
- **What it doesn't cover:** Oslo and other small-cap markets, where there is no free point-in-time data yet (the snapshot archive is collecting it).

#### `quant statements`

A US company's annual statements as its SEC filings showed them on a date. Yahoo serves only the latest restated figures; SEC EDGAR keeps every figure with the date it was filed.

```bash
quant statements AAPL                         # as known today
quant statements AAPL --as-of 2019-12-31      # as an investor could read them then
quant statements KO --as-of 2015-03-01 --json
```

- **The rule:** a figure for a fiscal year is the value from the latest annual report (10-K, or its amendment) filed on or before `--as-of`. A restatement filed later doesn't show; one filed earlier replaces the original.
- **The output:** the newest five fiscal years known then, with the date each year's figures were last filed, and the latest share count. Amounts are in USD millions. The layout is Yahoo's, so the same analysis runs on it.
- **Splits:** share counts and per-share figures filed before a stock split are put on the share basis of the date, using Yahoo's split history (`--no-splits` leaves them as filed).
- **Check it** against the company's 10-K from that time; the numbers should match the report's own tables. A few rows are built from parts when a company doesn't report the total (gross profit, EBIT, total liabilities, total debt, free cash flow).
- **Limits:** US filers only, from about 2009 (when XBRL filing began). A company that has since been delisted is no longer in the SEC's ticker list. For a company with several share classes (GOOGL, BRK-B, META) the share count can be for one class only.
- **Setup:** free, no key. Set `edgar_user_agent` in `config.json` to your name and email, as the SEC asks. Files are cached in `data/_edgar/` for a week.

This is the groundwork for testing the fundamental and valuation scores on past dates (see the roadmap, Phase 8).

#### `quant snapshot`

Saves what Yahoo shows today, so that it can be tested later. Yahoo serves only the latest restated statements and today's ratios and analyst estimates; what it showed last year can't be fetched. No free source has that history for Oslo or the other Nordic exchanges, so this builds it, one month at a time.

```bash
quant snapshot                 # the universes in config.json (default: oslo)
quant snapshot nordic          # Oslo, Stockholm, Copenhagen and Helsinki
quant snapshot --status        # the months archived so far
```

- **What is saved**, per ticker and month: Yahoo's whole info (price, market cap, shares, ratios, analyst targets), the annual and quarterly statements in their reporting currency, the earnings history and dates, and the analyst estimates and revisions. Prices and dividends are left out, since Yahoo keeps their history.
- **Where:** `data/_snapshots/YYYY-MM/TICKER.json.gz`, plus a `_manifest.json` listing every company in the universe that month. The manifest also records which companies were listed then, which today's lists can't tell you. A company's capture is about 10 KB, so Oslo is 2-3 MB a month.
- **Once a month, safe to run daily:** a ticker that is complete for the month is skipped. Only the first run of a month fetches the whole universe; after that a run returns at once, or picks up what an interrupted run left. Yahoo throttles a long run (after about 200 tickers when this was first run), so a month can take two runs.
- **Companies only:** a company is a share with a market cap. Yahoo also lists bonds and second order-book lines as equities, without one; those, and funds, are not saved. The manifest notes them as `other_lines`, so each is asked for once a month, with one request.
- **Statuses:** *complete* (info and statements), *without statements* (info saved; retried on up to 3 runs), *failed* (nothing from Yahoo; retried likewise), *not reached*.
- **Throttling:** when Yahoo starts refusing requests, or answers ten companies in a row with empty statements, the run stops and exits with code 1. Those tries don't count; the next run continues.
- **Back it up.** The archive is the one thing in `data/` that can't be fetched again. Set `snapshot_dir` in `config.json` to a folder that is synced or backed up (it holds public market data only, unless you snapshot your watchlist).
- **Using it:** nothing reads the archive yet. It needs 12-24 months before a test on it means anything; see the roadmap.

## How the numbers work

### Composite score

Each ticker gets a score from 0 to 100, built from four dimensions, weighted by preset (`default`, `value`, `growth`, `income`):

- **Technical:** trend (SMA, EMA, MACD), momentum (RSI, Stochastic, Williams %R), volatility (Bollinger, ATR, ADX), and volume (OBV, VWAP, MFI).
- **Fundamental:** Piotroski F-Score, Altman Z, Beneish M, accruals, growth (revenue, earnings and FCF CAGR), margins, and ROE.
  - Altman's original Z is used for manufacturers (industrials, materials, energy), and Z'' for everyone else.
  - Banks and insurers get Piotroski only (no Altman or Beneish), and skip the cash-flow measures. Utilities skip Altman, since regulated utilities run on heavy debt without being distressed.
  - A Beneish M-Score from fewer than 5 of its 8 inputs isn't scored, and is only a medium red flag.
- **Risk:** volatility, downside deviation, Sharpe, Sortino and Calmar ratios, drawdowns, VaR at 95% and 99%, and beta and alpha against the home index (OSEBX for `.OL`, FTSE 100 for `.L`, DAX for `.DE`, the S&P 500 for US listings).
- **Valuation:** DCF against the price, P/E, PEG, FCF yield, dividend sustainability, and earnings quality. Banks and insurers skip DCF and FCF yield. A dividend not paid within 1.5 of its usual intervals counts as suspended: no yield, no DDM.

**Combining:** the composite is the preset-weighted average of the dimensions that have data. A dimension with under 50% of its measures available counts for less, in proportion (at 25% it keeps half its weight), so a thin dimension can't swing the score. The band comes from the score as shown, rounded to whole points.

**Confidence:** High (75%+), Medium (50%+) or Low. It's 40% from how many of the four dimensions have data, and 60% from their average data coverage (the `[N% data]` next to each dimension). `vet` says Look deeper only with at least Medium confidence.

**Bands:** Strong is 80+, Sound 65-80, Mixed 50-65, Weak 35-50, and Poor below 35. A band describes the score, not what the stock will do.

**The buffer:** once a ticker has a band in the score history, it keeps it until the score passes the band's edge by 3 points: a Sound stock turns Mixed below 62, not below 65, and a Mixed one turns Sound at 68. The band is the one recorded on the latest earlier day, so several runs in one day agree. When a band is kept for a score outside its range, `vet` and `report` say so ("Sound kept: it turns Mixed below 62"). Because Exit and Add come from the band, they don't flip back and forth either. On the score history to 23 November 2026 a 3-point buffer removed 27 of 36 day-to-day band changes. `backtest` scores without the buffer. Until November 2026 they were called Strong Buy, Buy, Hold, Sell and Strong Sell; older rows in the score history and the journal are read under the new names.

**Kelly fraction** (in `report`): the share of capital the Kelly formula gives from the past year's daily win rate and payoff. It assumes those continue, so it describes the past and is not a position size; `review` sizes by risk.

### Valuation

- **DCF:** two stages.
  - FCF growth starts at the 3-year history, clamped to -10% to +20%, and fades to 2.5% over 10 years. A terminal value follows.
  - The discount rate is a WACC: CAPM cost of equity (the risk-free rate from `config.json`, a 5% equity premium, and a Blume-adjusted beta), plus after-tax debt.
  - Net debt comes from the balance sheet.
- **Reverse DCF:** the starting growth the price implies.
- **Monte Carlo:** the same model with varied inputs. **DDM:** Gordon growth, with growth capped at 4%.
- **Known limit:** the latest FCF is the base, so cyclicals at a capex peak look expensive.

### Currencies

Many companies report in one currency and trade in another; most Oslo energy names report in USD.

- **Statements** are converted into the listing currency at the latest Yahoo FX rate before any analysis.
- **Yahoo's own ratios** are corrected the same way, both for the ticker and for its peers.
- **London listings** trade in pence and are handled.
- **Portfolio values** are in the base currency (NOK by default).

### Portfolio risk and targets

- **Returns:** risk, beta and correlations use two years of weekly returns in the base currency.
  - Prices are converted with the daily FX rate, because a NOK investor carries the currency risk.
  - Returns are weekly because markets in different time zones close at different times, which makes daily correlations look too low.
  - The covariance is shrunk towards constant correlation (Ledoit-Wolf).
  - A holding with less than 18 months of history is left out of the risk numbers and named.
- **Risk share:** a holding's share of the portfolio's variance. The shares sum to 100%.
- **Factor tilts:** weighted medians over the stocks held: earnings yield (value), ROE (quality), 12-1 month return (momentum) and volatility. They describe the portfolio; they aren't regression loadings.
- **Targets:** equal risk contribution, meaning every holding contributes the same share of risk. Unlike inverse volatility, this accounts for correlation.
  - Set first: Exits get 0, Review holdings, short histories and the core fund keep their weight, and your own targets take their share. The rest is shared out by equal risk.
  - Caps: positions up to 10% and sectors up to 35% by default (funds are exempt from the sector cap). A fixed target above 10% raises that holding's cap to its target, and the core fund has no cap unless you give it a `max`. What a cap removes goes to the other holdings.
  - A broad index fund moves with everything, so equal risk keeps it small. Name it the core fund (`[core]` in `targets.toml`) to keep it at its weight and give it the cash left in ASK, or give it a fixed target.

### Data and caching

- **Source:** everything in the analysis comes from Yahoo Finance through yfinance: prices, statements, earnings, dividends, holders, analyst ratings and news. SEC EDGAR supplies the 13F filings for `discover` and the dated figures for `statements`.
- **Cache expiry:** prices 12 hours, company info 24 hours, statements 7 days, and so on. Override this in `config.json`.
- **When Yahoo fails:** the expired cache is used, and the output says so.
- **Stale data**, such as a last price bar more than 5 days old, is flagged in reports and red flags.

## Your files

| File | What | In git? |
|------|------|---------|
| `config.json` | Settings and API keys (below) | No |
| `watchlist.toml` | The watchlist (`quant watchlist`) | No |
| `portfolio/portfolio.csv`, `tickers.csv` | Your holdings and the name-to-ticker map (`quant import-portfolio`) | No |
| `portfolio/isins.csv` | ISIN-to-ticker map for the transaction export (`quant performance`) | No |
| `portfolio/targets.toml` | Limits and per-ticker targets for `review` and `rebalance` (optional) | No |
| `portfolio/journal.toml` | Your decisions and theses (`quant journal`) | No |
| `portfolio/review.*`, `rebalance.*`, `harvest.*`, `performance.*` | Saved with `--save` | No |
| `data/` | The cache, reports, score history, screens and backtests | No |
| `data/_snapshots/` (or `snapshot_dir`) | The monthly snapshot archive (`quant snapshot`). Can't be refetched: back it up | No |

**`config.json`** (all keys optional). It's read from the current folder, or else from the checkout's root, so running `quant` from a subfolder keeps your settings. `QUANT_CONFIG=path/to/file.json` points elsewhere. (`data/` and `portfolio/` are still relative to the current folder: run from the repo root.)

```json
{
    "risk_free_rate": 0.04,
    "benchmark_ticker": "^GSPC",
    "benchmark_by_suffix": {".OL": "OBX.OL"},
    "cache_ttl_hours": {"fundamentals": 336, "prices": 6},
    "snapshot_universes": ["oslo"],
    "snapshot_dir": "C:/Users/you/OneDrive/quant-snapshots",
    "edgar_user_agent": "PersonalResearch you@email.com",
    "openfigi_api_key": "...",
    "llm_model": "gemini-3.8-flash",
    "llm_google_api_key": "..."
}
```

- **Risk and benchmarks:**
  - `risk_free_rate` is a decimal (0.04 = 4%). It's used for Sharpe, Sortino, alpha and the DCF.
  - `benchmark_ticker` is the index for US and unmapped listings.
  - `benchmark_by_suffix` overrides the built-in exchange-to-index map.
- **Cache:** `cache_ttl_hours` sets the maximum age per resource (`prices`, `info`, `earnings`, `estimates`, `analyst_ratings`, `dividends`, `fundamentals`, `holders`, `universe`, `industry`, `edgar_facts`). `0` means never expire.
- **Snapshots:** `snapshot_universes` is what `quant snapshot` captures when no universe is given (default `["oslo"]`), and `snapshot_dir` is where the archive lives (default `data/_snapshots`).
- **Chat:**
  - `llm_model` picks the model, and the name picks the provider: `gemini-*` and `gemma-*` use Google, `claude-*` uses Anthropic, and any other name (`gpt-4.1`, `o4-mini`, ...) uses OpenAI. The key comes from `llm_google_api_key`, `llm_anthropic_api_key` or `llm_openai_api_key`.
  - The default is `gemini-3.8-flash`, free with a [Google AI Studio key](https://aistudio.google.com/apikey). The free tier is counted per Google Cloud project and is small, about 20 requests a day on Flash. The opening brief takes one request and each question one more. Flash-Lite models allow more (`--model`). Google may use free-tier prompts to improve its products; chat sends one ticker's report and score history, not your holdings.
  - Paid options: `claude-haiku-5-5` is cheap (well under a cent per brief), `claude-opus-5-5` the most thorough. The Anthropic API is billed separately from a Claude subscription.
  - GitHub Models, the old free default (`llm_github_token`), was [retired by GitHub](https://github.blog/changelog/2026-07-30-github-models-is-now-retired/) on 30 July 2026. A config.json that still has the key gets an "unknown config key" warning; delete the line.
  - A failed turn (rate limit, overload, network) prints the error and the chat goes on with its history; a reply that was cut off or declined says so.
- **Keys from the environment:** a key left out of `config.json` is taken from the provider's usual variable: `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENFIGI_API_KEY`. `config.json` wins when both are set. Keys never show when the config is printed or logged.

**`portfolio/targets.toml`:**

```toml
[limits]
max_position = 0.10    # of the portfolio
max_sector = 0.35
cash_reserve = 0       # base currency, kept out of buys
min_trade = 2000       # base currency; smaller trades are dropped
max_new = 3            # new names per rebalance, shared over the accounts with cash
min_position = 0.01    # review lists smaller holdings
min_harvest = 500      # AF losses this large are listed by harvest (base currency)

[core]                 # a broad, cheap index fund that takes the cash left in ASK
fund = "XYZ.DE"        # keeps its weight, with no position cap unless [ticker] gives it a max

[ticker."XYZ.DE"]      # e.g. a broad ETF
target = 0.10          # a fixed target, held even above max_position; or max = 0.05 for a cap of its own

[costs]                # rebalance's estimates; the defaults are Nordnet Mini
home_min = 29          # commission per trade, NOK, Nordic markets
home_rate = 0.0015     # ... or this share of the trade, if more
foreign_min = 49       # the same for other markets
foreign_rate = 0.002
fx_rate = 0.0025       # currency exchange, when the listing isn't in NOK
max_share = 0.01       # a trade costing more than this share of it is dropped
fund_min = 0           # mutual funds: no commission at Nordnet
fund_rate = 0
```

**`watchlist.toml`:**

```toml
["EQNR.OL"]
thesis = "Cheap vs peers if oil holds"
added = 2026-10-22
target = 450.0
stop = 380.0
```

**`portfolio/journal.toml`** (written by `quant journal add`; fix mistakes by hand):

```toml
[[decision]]
date = 2026-11-04
ticker = "EQNR.OL"
action = "buy"
thesis = "Cheap vs peers if oil holds"
exit_if = "Capex guidance up again"
price = 431.5
stop = 380.0
min_score = 50.0
review_by = 2027-05-01
preset = "default"      # the snapshot from here on
score = 62.0
signal = "Mixed"      # the score's band
currency = "NOK"
flags = []           # every red flag title at the decision
```

**`data/` layout:** `data/TICKER/cache/` (API responses) and `data/TICKER/reports/` (from `report` and `vet --save`). Shared folders: `_history/scores.csv`, `_changes/` (daily digests and the task log), `_screens/`, `_backtests/`, `_discovery/` (13F filings and results), `_edgar/` (SEC company facts), `_universes/`, and `_peer_groups/`. Delete any of them to start fresh. The exception is `_snapshots/`: it is a record, not a cache, and deleting it loses the months it covers.

Report files come as JSON, Markdown and [TOON](https://github.com/toon-format/spec). TOON is a compact format for LLM input, and leaves out the news section.

## Development

```bash
pip install -e ".[all,dev]" -c constraints.txt
ruff check src tests && ruff format --check src tests && mypy src --ignore-missing-imports && pytest -q
```

These are the same checks CI runs, on Ubuntu and Windows, with the versions pinned in `constraints.txt`. The tests run offline against a fake Yahoo market. See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for the code layout and the Python API, [docs/DESIGN.md](docs/DESIGN.md) for what is built and why, and [docs/ROADMAP.md](docs/ROADMAP.md) for the plan ahead.
