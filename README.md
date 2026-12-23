# NEXUS TT — futures spreads, traded in TT

The Stat_Arb_W3 spread desk — the same ladders, the same Algo with its
arming, re-entry, filters, levels and backtest, the same Trading Monitor,
Reconciler and Analysis — trading **CME, CBOT, NYMEX and COMEX futures**
on **one TT account** (Orient Futures), the way Mirror-MT5 trades W3 on
MT5. TT gives the prices and takes the orders, through the **Nexus TT
bridge** (`ttbridge/`, built on the TT .NET SDK) running on the same PC.

It is NEXUS IB's futures desk — contracts picked from the broker, CME
hours on the exchange's clock, margin entered from Orient, rolls, the
picker, history, the scanner and the Risk page — with W3's order path in
place of NEXUS IB's recording:

- a ladder click sends **MARKET both legs**; a close targets the
  position's **ticket**;
- each ladder's **Algo** is **Off / Signals / LIVE**. Signals signals and
  sends nothing; **LIVE trades**, is confirmed every time it is switched
  on, is **off after every restart**, and while it is on the ladder takes
  no manual orders (closes still work);
- the **Reconciler** compares the book with what TT holds, closes nothing
  it cannot explain, and offers to adopt or close an unclaimed position
  by hand; working orders are swept at start-up and at shutdown.

## Running it (Windows)

Not technical? Follow **`SETUP-FOR-TRADERS.md`**: every step, in plain
words. To check it works, see **`TESTING.md`**.


1. Install **Python 3.11, 64-bit** from python.org ("Add python.exe to
   PATH" ticked).
2. Put this folder somewhere of its own, e.g. `C:\Users\Administrator\Nexus-TT`.
3. Put your TT app key in **`.env`** beside `config.json` — see below —
   and start the **Nexus TT bridge** (`ttbridge\`, see its README).
4. Double-click **`START-TRADING.bat`** (or run
   `powershell -ExecutionPolicy Bypass -File START-TRADING.ps1`).

The launcher installs the dependencies, **runs the safety tests and
refuses to start if one fails**, then starts the engine and opens the desk
at **http://127.0.0.1:8030** (W3 uses 8000, NEXUS IB 8010, so the desks
never clash). The bridge listens on **127.0.0.1:8040**. Everything is
UTF-8 and logs go to the console and `logs/`.

To try it with no TT at all, choose **Simulator (demo)** as the source on
the Exchanges page: made-up prices and fills on the real contract specs.

To update: `git pull`, then start it again.

## Setting up TT for this program

- In **TT Setup**, create an **application key for the TT .NET SDK
  (client side)** with trading allowed on your account.
- Put it in **`.env`** on this PC as `TT_APP_KEY=...`. It is read by the
  bridge alone: **never typed on a page, never in `config.json`, never in
  a chat or a log line.** The Exchanges page shows only whether `.env`
  holds one.
- On the desk's **Exchanges** page, the **TT** row: the bridge's host and
  port (blank = 127.0.0.1:8040), the **environment** — **ProdSim** (TT's
  simulator) or **UatCert** until you have seen it trade, **ProdLive** for
  real orders — and the **TT account** the orders go to. These are written
  to `.env` (`TT_BRIDGE_HOST`, `TT_BRIDGE_PORT`, `TT_ENVIRONMENT`,
  `TT_ACCOUNT`). **Test** says whether the bridge answered, on which
  environment and account, and whether the key is there — each failure
  with what to do.
- While the bridge or TT is down, every pair is **dark**: nothing is
  placed, anything resting is pulled, and the badge says **TT
  DISCONNECTED**. Exits are never withheld by a guard.

**The bridge's C# is a draft** against the TT .NET SDK, with `[confirm]`
markers where the SDK's exact names must be checked on your PC. Nothing
here has run against real TT yet: run it on ProdSim first.

### Price history

TT is asked first. The TT .NET SDK streams prices but gives no history,
so the bridge's `history` answers "TT: no price history through the .NET
SDK". Where TT gives none, the bars come from **where NEXUS IB reads
them: IBKR's `reqHistoricalData` on IB Gateway** (MIDPOINT, then
BID_ASK's mid), through NEXUS IB's own `ib_feed.py`.

IBKR here is **history only**. It connects read-only, is asked for
contracts and bars and nothing else, never gives a live price (the
desk's prices are TT's) and never takes an order. To turn it on, add to
**`.env`**:

```
IB_HISTORY=on
IB_HOST=127.0.0.1
IB_PORT=4001          # IB Gateway live; 4002 paper; TWS 7496 / 7497
IB_CLIENT_ID=27       # NEXUS IB uses 17, so both can share one Gateway
```

and log into IB Gateway yourself (no IBKR password is kept here). It
needs IBKR's CME market-data subscriptions, as NEXUS IB does.

**Which IBKR contract.** Each TT contract is matched to ONE IBKR future
by product, **last trade date**, multiplier and currency, never by the
symbol alone. TT's contract month is the expiry month (CL Feb27 expires
in January), so it is not compared. No match, or two, means that leg has
no history, said in words. `[confirm]` on your PC: that TT's expiry date
is IBKR's last trade date for the products you trade.

With IBKR history off, the features that read history (the Algo's band
warm-up from history, the backtest, the edge report, History & season,
the scanner and the Pair check's beta) say so instead of a result. The
live band still builds from live prices.

## Pairs: picked from TT, never typed

**+ → New pair** opens the picker: search a product ("gold", "GC",
"COMEX"), pick a month for each leg from TT's own list (expiry, days
left, the liquid month marked), then **Check pair**. The Pair check shows
each leg's TT instrument, exchange, multiplier, tick and tick value,
currency and hours, the market-data state, the hours both legs trade,
the expiries, **β from history** with correlation, half-life and an
Engle-Granger p-value, **whole-contract ratios** (β becomes the ratio's
own effective β — never a fraction you cannot trade), and whether one
sigma of the spread clears the round trip. Saving is refused, with the
reason, while anything that prices the pair fails.

**Analysis → Find pairs** compares every two of a basket of contracts on
history and ranks them. A statistical screen on past prices, not a
promise; nothing is added without your click.

Calendars are two legs, front minus back.

## Is there an edge? (EDGE-REPORT.bat)

Double-click `EDGE-REPORT.bat` (or `py -3.11 tools\edge_report.py
--pair "HO CL"`) with the bridge running. For every enabled pair it
replays the saved Algo over the last 30 days of TT candles and asks,
in this order: enough trades (20)? profitable after the bid-ask and
commission? better than the same trades entered at RANDOM candles?
profitable in both halves of the window? It also says how fast the
spread reverts against the band's memory, and whether beta and the
pair's tie hold on a year of daily bars. The verdict is the first test
a pair fails. Every pass is in sample - evidence, not proof.

**Over two years: `LONG-BACKTEST.bat`** (or `tools\edge_report.py
--months 24`). The same tests on the contract months each pair would
have held: each leg keeps its place in its chain (front, 2nd...) and
rolls `ROLL_WARN_DAYS` before its last trade; each pair of months is
replayed on its own, its band warmed on its own bars; a trade still on
at a roll is closed there (ROLL) and charged. The report says where its list of months starts. Expired months are kept in `reports\history_cache` after that.
Today's bid-ask is used for every month.

## Book risk (the Risk page)

Click **Risk** in the title bar (or open `http://127.0.0.1:8030/risk`). Set
the **capital managed** there first: until it is set, no limit applies and
VOL sizing is off. Every limit is a % of that capital, and 0 turns one off.

- **Volatility sizing.** In the Algo window, *Size Algo by* -> **VOL**. The
  Algo then trades the number of whole spreads that risks *Risk per trade %*
  of the capital on one day's move of the spread: 1 sigma of its daily
  change x k, where sigma is the larger of the recent EWMA (0.94) and the
  60-day figure. A wilder spread trades smaller.
- **Limits.** The 1-day risk of each pair, each sector and the whole book
  is checked against its own limit. Sector and book risk take the
  correlations between spreads into account, and a correlation with too
  few common days is taken as 1. The margin tied up (Orient's figures) has
  a limit too.
- **What a limit stops.** A limit withholds Algo **entries** only, and
  says why on the panel and on the Risk page. It never stops an exit, and
  never stops an entry that *reduces* the risk it limits.
- **Unmeasured stops entries.** A pair with a position but no measured
  daily move, or a margin that is not entered, withholds entries rather
  than counting as zero.
- **Drawdown.** Equity is the realized P&L since the track record's start
  plus open P&L. Measured from its peak, new entries go on at half size at
  *DD half %* and stop at *DD stop %*. Exits carry on.
- **Correlation break.** A spread is only a hedge while its two legs move
  together. The desk measures how their daily moves correlate over the last
  15 days and compares that with the pair's normal (the whole 60 days).
  New entries on that pair pause, on both sides, if the recent figure drops
  under **0.4**, or more than **0.3** below normal. It is on by default:
  the Algo window's *Corr.* fields change it per pair, and the *Corr* badge
  shows the reading. Exits always carry on. Entries resume once the legs
  move together again. A pause and a resume are both written to the log;
  the Risk page lists any pair that is paused.
- **Volatility stops.** In the Algo window, *Stop sized by* and *Target
  sized by* -> **VOL**. The stop is then break-even less *Stop x daily
  sigma* (default 2.5) of the spread's daily move, and the target is
  break-even plus *Target x daily sigma* (default 1.0). That sigma is the
  same figure the Risk page shows. It is frozen when the trade opens, so a
  stop never moves under a trade. Until the daily sigma is measured, the
  Algo makes no entries. The default is still *% of margin*: choose VOL
  per pair (or per side).
- **Stops wait for the market.** A stop loss or z-stop is not taken on a
  quote while either leg is outside its trading hours (weekend, daily
  break). The panel shows *Stop held* with the price and the reason, and
  the stop fires when both legs trade again if the breach is still there.
  Targets, mean-reversion exits and time stops are never held.
- **Depth-confirmed stops** (on by default). A stop breached while both
  legs trade fires at once if the book can take it: on both legs, at
  least 2x our own contracts showing at the prices we would close at.
  On a thinner book the breach must hold for 5 seconds, then fires
  whatever the book; if it comes back inside that, it is forgotten. If
  the feed publishes no sizes, only the time is checked, and the panel
  says so. Both numbers are in the Algo window (*Stop confirm*, *Stop
  depth*). Backtests take a stop at the candle that breaches it.
- **Also shown:** VaR 95/99 (normal), and today's positions run through
  the last 60 real days (historical VaR and the worst day).

Nothing here sends an order. Like everything else, it has only run against
the simulator and `tests/fake_ib.py` so far.

## What a spread has been (History)

The bottom of each Algo window shows what this spread has been. Every
number is a daily close of a contract that actually traded, read from
TT. No continuous or roll-adjusted series is used: an adjusted series
shifts old prices by the roll gaps, so a spread built from it is not a
price anyone could have traded.

- **Which contracts.** Each leg keeps its place in its product's chain,
  as the long backtest does. If today's pair is the front CL month
  against the front RB month, every past day is the front CL month
  against the front RB month of that day. A calendar spread stays a
  calendar spread.
- **When it rolls.** A leg moves to the next month `ROLL_WARN_DAYS`
  before its last trade date. One day is always one pair of contracts.
- **Which days count.** Only days on which both legs have a daily bar.
  Today is left out because its session isn't over; the live mid stands
  for today.
- **How far back.** As far as TT keeps expired futures, about 2 years
  (`HISTORY_MONTHS`, 24 by default). The panel always gives the span.
- **The spread.** B − β × A, with today's β on every day, in the quoted
  units (a leg read × 42 is × 42 here too).

It shows:

1. Now (the live mid), and the share of past days it is above, twice:
   over all days and over the last 12 months. Ties count half. The bar
   marks now and the median.
2. The median, the 10–90% range (linear interpolation, the same as
   Excel's `PERCENTILE.INC`), and the low and high with their dates.
3. A month × year table. Each cell is the median of that month's daily
   closes; hover over it for the number of days, the low and the high.
   A month with no days shows "—".

The footnote gives the contracts at each end, and which TT price each
contract's bars came from (MIDPOINT, BID_ASK or TRADES).

**How it is read.** The read runs in the background, one pair at a time.
It pauses `HISTORY_REQUEST_GAP_SEC` (15 s) after each request, so the
Algo's own candles always come first. The first read of a pair can take
several minutes. Expired months are kept on disk
(`reports/history_cache`, shared with the long backtest), so later reads
only ask for the live months. Load reads again.

**Kept between runs.** Each pair's finished History is also kept on
disk, in `reports/history_cache/pair_<pair>.json`. After a restart the
panel shows it at once, with "history read <date>", and asks TT for
nothing. Once it is more than 6 hours old it is read again in the
background (only the live months go to TT) while the kept copy stays
on screen. If that read fails, the kept copy stays and the panel says
so. A kept file for other contracts, or another `HISTORY_MONTHS`, is
ignored.

It is a reading; no signal is taken on it.

## The spread scanner

**+ → Spread scanner.** Every spread in the catalogue (`catalogue.SPREADS`:
calendars, cracks, the crush legs, WTI / Brent, gold / silver, ICE softs,
ICE gasoil, SGX iron ore and more), read from TT's daily closes and
ranked. A screen on past prices, not a signal: nothing is built or
recorded from it. **Build pair** opens the picker with both legs.

- **When.** In the background every `SCAN_EVERY_HOURS` (4), the first
  `SCAN_START_DELAY_SEC` (5 min) after the start; **Scan now** at any
  time. Each request takes the History lock for itself only and is
  spaced `HISTORY_REQUEST_GAP_SEC` (15 s) apart, so the Algo's candles
  and the History panel come first. A full scan is about 50 contracts,
  so about 15 minutes. The result is kept in `reports/scan/latest.json`;
  a restart shows it without asking TT. While TT is not connected
  it waits, and says so.
- **Which markets.** `SCAN_GROUPS`: Energy, Metals, Grains, Softs,
  Livestock. A product TT does not give you (no subscription, or a
  symbol TT does not know) is listed as NOT SCORED with TT's own
  words. TT's symbols for ICE gasoil (`GOIL`) and SGX iron ore
  (`FEF`) are not confirmed: the first scan will say.
- **Which contracts.** Liquid months only, none within `ROLL_WARN_DAYS`
  of its last trade: an inter-commodity spread is each product's front
  month, a calendar the front against the next.
- **The scores**, at the last daily close (today is not finished):
  - **z**: the spread against its mean and deviation of the last 60 days;
    beta by least squares over 120 days, turned into whole contracts.
  - **Past year**: the share of the year's days it was below now.
  - **Coint p, half-life**: whether, and how fast, it has come back.
  - **1 day σ** in money against the **round trip**: fees both ways plus
    ONE TICK of bid-ask on each leg - assumed, since nobody is watching
    those books. Check the book in TT.
  - **Replay**: a walk-forward SIGNAL replay on the same daily closes.
    Each day uses only the days before it; in at |z| ≥ 2, out back at the
    mean, at |z| ≥ 4 or after 20 days; each trade pays the round trip.
- **STRETCHED** (green): |z| ≥ 2 now, the replay made money over at least
  3 trades, and a day's move is worth at least 2 round trips. **WATCH**:
  passes, not stretched now. Telegram says each NEW stretched spread
  once.
- Two currencies are never priced (no FX is assumed); a leg with no
  multiplier or tick from TT is said, never taken as zero.

## Orders, margin and costs

- A click sends **both legs at MARKET** (an IOC limit at the touch plus
  `TT_IOC_PROTECTION_TICKS`, so a thin book cannot fill far away), in
  whole contracts, under a ticket of the desk's own (tag `nx<n>` in TT).
  If one leg fills and the other does not, the desk escalates and, failing
  that, unwinds the filled leg by its ticket — a naked leg is never left
  standing silently.
- Closes (Close, CLOSE ALL, Flatten, the Algo's TP / SL / z / mean / time
  exits, a level reached, the overnight rule) close by **ticket**, never
  more than TT holds.
- **The journal** is what TT says it filled, ours and anything typed into
  TT directly alike; the Slippage tab measures each fill against the price
  that was clicked.
- **Costs**: commission plus exchange and clearing fees **per contract per
  side**, from Orient — the desk default on the Exchanges page (a
  placeholder until you enter Orient's), or the pair's own.
- **Margin** is entered from Orient's figures per leg, with the pair's
  **basis**: Outright, Spread rate (calendars) or Credit % (CME's
  inter-commodity credit), where the figure came from and the date it was
  checked. Take-profit and stop are a % of it; **no margin entered = no
  levels**, said on the screen.
- **Expiry and roll**: each leg's days to its last trade date, a warning
  before it, and **Roll…** in the pair's settings — a new pair on the new
  months with this one's settings; the band starts afresh. Never silent.

## For developers

- `pytest tests/ -q` must pass before every commit (the launcher refuses to
  start the desk otherwise). Browser tests need Python Playwright and a
  Chromium.
- `CLAUDE.md` holds this desk's rules; `SHARED.md` lists what is shared
  with W3, Mirror-MT5 and NEXUS IB, and how to carry a fix across.
- `tests/test_one_order_path.py` fails the build if any module but
  `tttrader/tt_broker.py` sends, changes or cancels an order, or anything
  but `tttrader/tt_bridge.py` speaks the bridge's wire.
- `tttrader/tt_sim.py` and `tests/fake_ttbridge.py` stand in for TT and the
  bridge.
