# Working on NEXUS TT — futures spreads, traded in TT

The NEXUS IB desk (`ajoxf/IBKR_StatArb`) ported onto Trading Technologies
the way Mirror-MT5 (`nishant-patel-git/Mirror-MT5-Trader`) is Stat_Arb_W3
ported onto MT5. ONE TT account (Orient Futures) gives the prices AND
takes the orders, through the Nexus TT bridge (`ttbridge/`, the TT .NET
SDK) on the same PC. CME / CBOT / NYMEX / COMEX futures. No follower accounts, no copying.

**Price history**: TT first. Where TT gives none (the .NET SDK has
none), the bars come from NEXUS IB's source, IBKR `reqHistoricalData`,
through NEXUS IB's own `ib_feed.py` (`ib_history.py` wraps the bridge
client). IBKR is HISTORY ONLY: read-only, contracts and bars, never a
live price, never an order. The IB library is imported in `ib_feed.py`
alone, and `tests/test_one_order_path.py` fails the build otherwise. A
TT contract is matched to ONE IBKR contract by product, last trade date,
multiplier and currency, never by symbol alone, never guessed.

W3's order path is the specification: MARKET both legs in, closes by
TICKET, the reconciler, the sweeps, the LIVE Algo. NEXUS IB is the
specification for everything futures (contracts, hours, margin entered
from Orient, rolls, the picker, history, the scanner). When in doubt, do
what those repos do; `SHARED.md` lists the files and how to carry a fix
across.

**Two bridges, one protocol** (`TT_BRIDGE_KIND` in `.env`): `ttrest/`
(Python, TT's REST API - TT Standard, the account's plan since 28 Dec)
and `ttbridge/` (C#, the .NET SDK - TT Pro). Both speak protocol v2
(`tttrader/tt_bridge.py`) on 8040; the desk never knows which runs. The
REST bridge's TT addresses are `[confirm]` until checked against TT's
REST pages, and its orders stay OFF (`ORDERS_CHECKED`) until then.

## Hard rules

- **`pytest tests/ -q` must pass before any commit**, and the launcher
  refuses to start the desk without it. Check the exit code; never hide
  it behind `| tail`. Nothing goes LIVE without the trader's typed
  go-ahead.
- **One order path.** `tttrader/tt_broker.py` is the ONLY module that
  sends, changes or cancels an order (through the bridge's
  `order.submit` / `order.cancel` / `order.modify`), and
  `tttrader/tt_bridge.py` is the only one that speaks the wire. On the
  C# side the TT order classes live only in `ttbridge/Orders.cs`; in the
  REST bridge TT's order addresses live only in `ttrest/orders.py`.
  `tests/test_one_order_path.py` fails the build otherwise, with
  controls.
- **Credentials live only in `.env`** — the TT app key (`TT_APP_KEY`) is
  read by the bridge alone, never by this program, never typed on a
  page, never in code, config, chat or a log line. The screen says only
  WHETHER `.env` holds one. It is entered with `SET-TT-KEY.bat`
  (`tools/set_tt_key.py`, input hidden) on the PC. **Nobody edits `.env`
  by hand** (trader, 28 Dec): every other setting is on the Exchanges
  page. Personal details never go into code, config,
  logs or the screen.
- **The spread is `Leg B - beta x Leg A`**, built from the MID OF EACH
  LEG'S BOOK, never the last trade. Triggers read the EXECUTABLE side
  for their own direction; a position reads the OPPOSITE side to close.
- **`L_B = L_A x C_A / (beta x C_B)`**, and `k = L_B x C_B` is the one
  multiplier every spread-to-money conversion uses. C is the contract's
  multiplier from TT. Futures trade in whole contracts: leg B is
  rounded, the rounding is shown with the beta the rounded quantities
  actually give, never hidden.
- **Contracts are picked from TT, never typed.** The saved key is TT's
  instrument id, always shown with its name and multiplier. Never pick
  by symbol alone (GC / MGC differ by 10x).
- **A leg whose tick, multiplier or currency is unknown trades
  nothing**, and its pair enters nothing; the screen says which leg and
  why. Mixed-currency pairs cannot be priced; no silent FX.
- **Closes target position TICKETS.** TT nets per instrument; the desk
  keeps each trade as its own ticket (`TTBroker`'s ledger, tag `nx<n>`)
  and never closes more than TT holds.
- **Never attach broker-side stops to individual legs.** One leg
  stopping alone converts the hedge into a naked position.
- **Sweep our working orders at shutdown AND at startup**, tag-scoped.
- **The book is persisted and recovered.** An empty book at startup
  makes every live position look like an orphan; the reconciler
  auto-closes nothing until recovery says the book is complete, and
  never touches a position it cannot explain. Only one engine per book.
- **Automatic orders come ONLY from a ladder's Algo in LIVE.** LIVE is
  per ladder, confirmed every time it is switched on, and OFF after
  every restart; Signals signals and sends nothing - the trader trades.
  While a ladder is LIVE it takes NO new manual orders (closes still
  work). The Algo trades through the same executor a click uses.
  `algoexec.py` is the one Algo module that sends, and only via the
  coordinator — `tests/test_algo.py` fails the build otherwise.
- **Guards may withhold an ORDER; a guard must never prevent a close** —
  with two agreed exceptions: the Algo's TAKE-PROFIT is confirmed on
  prices read again before it is sent (`RECHECK_TAKE_PROFIT`), and a
  STOP (stop loss, z-stop) is not taken on a quote while either leg's
  market is shut; the breach is held, said on the panel, and fires at
  the reopen if still there (asked for by the trader, 7 Dec). Targets,
  mean reversion, time stops, the cutoff, kills and manual closes are
  never held.
- **Margin is never read as zero.** No margin entered = no TP/SL levels,
  and the window says so. Pair margin basis is Outright, Spread rate or
  Credit %, with its source and the date it was checked. Defaults are
  marked "check with Orient" until confirmed.
- **Never roll silently.** One pair's history never mixes two contract
  months; a roll is a new pair or an explicit Roll that restarts the
  band.
- **Telegram is a remote desk, not a trader.** `telegram.py` goes
  through the web app's own routes; only ids in
  `TELEGRAM_ALLOWED_USERS` get an answer; every action is confirmed
  (LIVE twice); it may send `set_algo`, `set_pair`, `flatten_pair` and
  `kill` and nothing else — it never opens a position.

## Conventions that are easy to lose in a refactor

- `positions()` and `pending_orders()` return **None for "unknown"**
  (TT could not be read), which is NOT "flat" / "no orders". Code that
  treats None as empty will sweep a live account clean in its own
  report while the money sits at the broker.
- **Unmeasured is not zero.** Return None and render "—".
- A refusal or a missing price is said in **TT's own words** (as the
  bridge passes them), never "check the log". Feed states: LIVE, EMPTY,
  REFUSED, NO_SUCH_CONTRACT, NO_SESSION, ASKING.
- The journal is what TT says happened (`TTBroker.order_log`), in W3's
  row shape, stamped on the broker's (exchange) clock;
  `tests/test_tt_journal.py` pins the shape to the conftest double.
- **The figures a decision was made on are recorded at the time** (z,
  prices, filters at the signal), not read off the window later.
- **The backtest is a SIGNAL replay and says so.** Costs are the
  configured budget (commission + exchange/clearing fees per contract,
  plus both legs' bid-ask).
- Every test that asserts a guard withholds something needs a
  **control** that turns the guard off and asserts the opposite.
- No native `alert()` / `confirm()` / `prompt()` in the desk.
- Hours are on the exchange's clock (US Central). A pair is quoted only
  while BOTH legs trade; candles do not bridge the daily break.
- Browser tests wait for `domcontentloaded`, never `networkidle` (the
  page polls). They need Python Playwright and a Chromium
  (`PLAYWRIGHT_BROWSERS_PATH`).
- Windows is where it runs: UTF-8 end to end, logging on stdout,
  `atomicfile` for reads and writes, web port 8030, bridge port 8040.
- The user runs TT and the bridge on Windows; this repository's
  sessions run on Linux against `tttrader/tt_sim.py` and
  `tests/fake_ttbridge.py`. The bridge's C# is a draft with `[confirm]`
  markers against the TT .NET SDK. Never claim something works against
  real TT until the user has seen it work.
