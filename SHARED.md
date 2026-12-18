# What NEXUS TT shares with Stat_Arb_W3, Mirror-MT5 and NEXUS IB

NEXUS TT carries the whole history of NEXUS IB (`ajoxf/IBKR_StatArb`),
which itself started from `ajoxf/Stat_Arb_W3`, branch
`claude/crypto-arbitrage-system-RN3Jr-c2Lx8`. So a fix in any of them can
usually be carried across with `git cherry-pick`. The package here is
`tttrader/` (W3's was named after its exchange, NEXUS IB's is `ibtrader/`,
Mirror-MT5's is `mt5trader/`).

**Never push to any of those repositories** from here.

Three lineages meet in this desk:

- **W3 / Mirror-MT5 — the order path.** The executor, reconciler,
  sweeps, shutdown, the LIVE Algo and its sender, the quoter (TRIGGER
  entries held here, QUOTE mode on one leg), working orders. Mirror-MT5
  is W3 minus the maker; its `quoter.py`, `reconcile.py`, `algoexec.py`
  and `shutdown.py` were taken as they are.
- **NEXUS IB — the futures desk.** Contracts picked from the broker,
  CME hours on the exchange's clock, margin entered from Orient, rolls,
  the picker and finder, history and season, the scanner, the risk page.
- **NEXUS TT's own — TT.** The broker, the bridge and its wire.

## Still identical to W3 (after the rename)

| Area | Files |
|---|---|
| The order path | `executor.py`, `reconcile.py`, `algoexec.py`, `shutdown.py`, `quoter.py` (Mirror-MT5's) |
| The Algo's arithmetic | `algofilters.py`, `bands.py`, `combined.py`, `signals.py`, `zones.py`, `shadow.py` |
| Backtest and Analysis | `backtest.py`, `analysis.py`, `chart.py` |
| Exits and costs | `takeprofit.py`, `costs.py`, `carry.py`, `fairvalue.py` |
| Spread and sizing | `spread.py`, `sizing.py`, `hedgeratio.py`, `depth.py`, `book.py` |
| Price history from IBKR (history only) | `ib_feed.py`, `tests/fake_ib.py`, `tests/test_ib_feed.py` (the feed's own tests; NEXUS IB's leg and ladder tests dropped) |
| Plumbing | `atomicfile.py`, `logsetup.py`, `screenlock.py`, `econcal.py` |
| The desk's look | `static/ladder.css`, `static/calendar.js`, `static/favicon.svg` |

## Shared but CHANGED here — carry a fix by hand

| File | What differs |
|---|---|
| `coordinator.py` | W3's order path with NEXUS IB's futures features: entered margin, expiry warnings, pair hours, the held stop on a shut market, history, scanner; no maker, mirror or exchange fee tiers |
| `algo.py`, `algodesk.py` | OFF / Signals / LIVE (W3); NEXUS IB's margin rule, correlation filter, quiet start-up |
| `legs.py` | W3's leg with NEXUS IB's quote scale (`conId*k`) |
| `models.py`, `database.py` | W3's; `database.py` still carries NEXUS IB's recorded-leg columns (unused) |
| `session.py` | CME Globex hours and each pair's hours on the exchange's clock |
| `slippage.py` | W3's; IBKR words gone |
| `config.py` | `AccountConfig` is the one TT account (bridge host/port, environment, TT account in `.env`); entered margin, roll warning |
| `commands.py`, `telegram.py` | W3's commands and Telegram (LIVE, Close all, KILL ALL); TT words, CT clock, scanner and calendar from NEXUS IB |
| `diagnostics.py` | `check_tt` in place of W3's exchange check |
| `webapp.py`, `report.py`, `appwindow.py` | TT account routes, picker and finder routes; web port 8030 |
| `static/app.js`, `static/settings.js`, `templates/index.html` | W3's LIVE switch, Reconciler tab and P&L row; NEXUS IB's picker, margin table, Globex strip; the TT account row |

## NEXUS IB's own (kept)

`simfeed.py`, `catalogue.py`, `contracts.py`, `hours.py`, `margin.py`,
`pairstats.py`, `pairbuild.py`, `pairfinder.py`, `pairhistory.py`,
`chain.py`, `scanner.py`, `risk.py`, `edge.py`, `longtest.py`,
`static/picker.js`, `static/scanner.js`, `static/sessions.js`.

## NEXUS TT's own

| File | What it is |
|---|---|
| `tt_broker.py` | `TTBroker`: the ONE module that sends, changes or cancels an order. Ticket ledger, IOC limits at the touch ± protection, closes capped to TT's net, the journal's rows |
| `tt_bridge.py` | `BridgeClient`: the bridge's wire (protocol v2, JSON lines). The only module that speaks it |
| `tt_sim.py` | `SimTT`: a simulated TT for the demo and the tests |
| `ttmatch.py`, `ttnames.py` | TT's markets and product names for CME contracts |
| `ib_history.py` | TT's history first, then IBKR's (NEXUS IB's source): matches a TT contract to one IBKR contract, history only |
| `ttbridge/` | The Nexus TT bridge (C#, TT .NET SDK). `Orders.cs` alone holds TT's order classes |
| `tests/fake_ttbridge.py`, `tests/fake_tt.py` | The bridge and TT, stood in for |

## Removed

NEXUS IB's `recorder.py`, `ttprices.py` and
`tools/bag_check.py` (nothing recorded by hand); W3's exchange
modules, `maker.py`, `mirror.py` (no follower accounts), `dominance.py`,
the client portal, `static/managed.js`.

## Carrying a fix across

```bash
git remote add w3 https://github.com/ajoxf/Stat_Arb_W3          # once
git remote add nexusib https://github.com/ajoxf/IBKR_StatArb     # once
git fetch w3 claude/crypto-arbitrage-system-RN3Jr-c2Lx8
git cherry-pick <commit>
```

Git follows the rename for files it recognises. Where it cannot (a file
listed as CHANGED above), apply it by hand. Any order a fix sends must go
through `TTBroker`. Then `pytest tests/ -q` — and
`tests/test_one_order_path.py` must stay green.
