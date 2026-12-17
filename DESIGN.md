# NEXUS TT Mirror: design

The NEXUS desk's trades, placed automatically in TT (Orient Futures).

Status: DESIGN, for review. Nothing is built. Details marked
**[confirm]** depend on TT's documentation (behind TT's login) or on
Orient, and must be checked before the phase that needs them.

Revision 3 (as built). Revision 2 (after reading the desk repo, `ajoxf/IBKR_StatArb`, and
W3's `mirror.py` at `7f5668c^`). Changed from revision 1:
- a close needs the desk to SAY it closed; a missing position is an
  alert, never a close (section 2);
- port 8030, not 8020 (the desk's `ttbridge` already uses 8020);
- builds on the desk's existing `ttbridge` (TT .NET SDK, prices only):
  its contract matching, its TT prices, and the .NET SDK as the first
  choice for the order side (sections 1, 3, 5, 8);
- every price is TT's own: caps, pay-ups and exits come from TT's book
  (IBKR plays no part in the Mirror);
- a separate TT user and key for orders (sections 7, 12);
- part fills on ratio pairs handled as W3's mirror and Mirror-MT5
  (section 3), restart look-up across attempts, listed-spread
  direction, open P&L in the loss limit, part closes, exchange breaks,
  the late window's clock.

---

## 1. The decision: this repository, beside the desk, not inside it

**This repository (`Nexus_TT`), run as its own program on the same
Windows PC.** The desk is unchanged in phases 1 and 2 and keeps
its hard rule: no order path anywhere, enforced by
`test_no_order_path.py`. That test also scans the desk's `ttbridge/`
folder, so the Mirror's order code cannot live there.

Why separate:

- **The desk keeps working exactly as it does now.** It is not rebuilt.
  If the Mirror is off, crashed or not installed, the desk is the desk.
- **One kind of risk per program.** The desk reads prices and signals.
  The Mirror is the only thing that can send an order, and it is small
  enough to read in full and test in full.
- **It is W3's own pattern.** W3's `mirror.py` (desk repo history,
  commit `7f5668c^`) copied the Algo's trades into follower accounts by
  following POSITIONS. The same design, pointed at TT instead of OKX,
  is exactly "place orders like Mirror".

**What already exists in the desk.** `ttbridge/` is a small C# program
on the TT .NET SDK that passes **TT prices only** to the desk on
`127.0.0.1:8020`, with a Stage 1 COMPARE that matches every desk
contract to a TT instrument and checks the prices agree. The Mirror
reuses that work: its contract matches (section 5), and the same SDK
and build setup for its own order service (section 8). The bridge
itself stays prices-only and is not changed.

```
 IB Gateway ──prices──► NEXUS desk (unchanged)            TT / Orient
                         signals, records trades             ▲   │
                         127.0.0.1:8010                      │   │
                           │  recorded book                  │   │
 ttbridge (prices only) ───┤  (read every second)    orders  │   │ fills,
   127.0.0.1:8020          ▼                                 │   │ positions,
                        NEXUS TT Mirror (Python) ──► TT order service (C#,
                         127.0.0.1:8030              .NET SDK, local only)
                           │                          SIM 8031, LIVE 8032
                           └──► writes each TT fill price back to the
                                desk (the desk's own "TT fill" command)
```

## 2. How it follows: positions, not orders (W3's Mirror rules)

The Mirror reads the desk's recorded book (`/api/status`) every second.

| The desk shows | The Mirror does |
|---|---|
| A **new** recorded position (REC-n) on a followed pair | Opens the same spread in TT: both legs, same sides, the desk's whole-contract lots x the account's multiple |
| A position **marked closed** (target, stop, mean exit, time stop, Close, CLOSE ALL, anything), with its exit reason | Closes the TT copy |
| A position **made smaller** (a part close, if the desk does them **[confirm]**) | Closes the same part of the TT copy, same ratio |
| A position the Mirror holds that is **simply missing** from the book | **Nothing is closed.** Alert, new copies stopped, until the desk shows it again or shows it closed |
| Nothing new | Nothing |

**A close needs the desk to say so.** W3's mirror ran inside the Algo
and took "not in the list" as "closed" (`observe()`, line ~401). Read
over HTTP from another program, a desk restart, a database still
loading or a half-built answer can return a valid but empty book, and
"missing means closed" would flatten every TT copy. So the Mirror asks the
desk's own record, `GET /api/position/<REC-n>` (the desk already serves
it), and closes only when that record carries a close time. "No such
position", an error or no answer is UNKNOWN, never closed. A book that is empty, or
lost several positions at once, while the desk says it is running, is
treated as **suspect**: alert, no closes, no new copies.

Following positions still covers every way in and out with one rule,
and a restart picks up from what is recorded. W3's rules, kept:

1. **Never late.** A position first seen more than `open_window_sec`
   (default 20 s; W3 used 60 s) after it opened is not copied: the
   price has moved. "Opened" is the time the desk **recorded** it (for
   "Record it", the click, not the alert). Same PC, same clock. Said on
   the screen and in the log, not silent.
2. **Never one leg.** If the second leg does not fill, the first is
   closed again at once (section 4).
3. **A switch never strands a position.** OFF, a disabled account or a
   removed pair stops NEW copies only; a copy already on always closes
   when the desk's position closes. OFF never drops the TT connection
   that existing copies live on (LIVE or SIM).
4. **Never holds the desk up.** Orders go out on the Mirror's own
   thread; a failure is recorded and the desk carries on.
5. **Its own state, its own file.** `mirror_state.json` (atomic writes)
   maps each REC-n to its TT orders and fills. It never writes the
   desk's database; it only calls the desk's existing "TT fill" command.
6. **Never twice.** Every TT order carries a tag built from REC-n, leg
   and attempt. On restart, before sending anything, the Mirror asks TT
   for **every** order under that REC-n and leg (all attempts, not only
   the last one it wrote down) and adds up what filled.

### Entries: one click first, then automatic

Today an Algo entry is an **alert**. The trader clicks **"Record it"**,
and the desk records it. Exits record themselves.

- **Phase 2 (semi-automatic):** "Record it" in the desk becomes the
  confirmation. One click and the Mirror places both legs in TT within
  about a second. No desk change is needed.
- **Phase 3 (automatic, as W3 ran):** a small desk setting, **"Record
  Algo entries automatically"**, per ladder, OFF by default. The desk
  still sends nothing itself; it records, and the Mirror follows. This
  matches CLAUDE.md's own rule ("an Algo entry RECORDS") and is the
  only desk change in the plan.

## 3. Execution in TT: no maker or taker

CME, NYMEX, COMEX and CBOT do not run maker-taker fee tiers the way
crypto exchanges do (**[confirm]** with Orient for ICE and INE), so W3's
maker logic is not needed. Mirror's **TAKER** style is the base, with
two better options where they exist.

**Prices: TT's only.** Every order price, cap and pay-up comes from
TT's own book, through the Mirror's TT service, in TT's own units. The
desk's prices are not used, so there is nothing to convert. If TT's
prices are stale (`price_stale_sec`), entries stop; exits use the last
TT price plus the exit pay-up and alert.

**Style 1: exchange-listed spread (where it exists AND trades).**
Calendars (CL, HO, RB, NG, ZC, ZW, KE, ZS, KC...) and some
inter-commodity spreads are listed by the exchange as one instrument.
One order, filled as a unit by the exchange: **no leg risk at all**,
and usually a spread margin. Used only where the listed spread's own
book is at least as good as the legs (checked at the time, from TT's
prices); otherwise Style 2. **Direction is mapped once and tested:**
on CME a bought calendar is bought front, sold back, which may be the
opposite of the desk's pair order. Ratio spreads (cracks) are listed in
the exchange's ratio, which must equal the desk's. **[confirm]** that
orders on listed spreads go through the SDK (and REST, if used).

**Style 2: two legs, crossing (Mirror's default, for everything else).**
Used for pairs with no listed spread (GC/SI, CL/BZ, HO/CL if not
listed as a spread in the ratio used).

1. The **less liquid leg first** (set per pair; default: the leg with
   the wider bid-ask in the desk's own records).
2. Sent as a **LIMIT at the touch plus pay-up ticks** (default 1),
   never a pure market order. Its price is capped: no worse than TT's
   touch when the copy started plus `max_slip_ticks` (default 2).
3. As soon as it fills (in part or in full), the **hedge leg** is sent
   for what the first leg actually FILLED, the same way, with its own
   cap. **Part fills, as W3's mirror and Mirror-MT5:** the hedge
   follows the first leg's fills in whole steps of the pair's ratio (a
   3:2 pair hedges 2 for each 3 filled). When both legs are done, the
   copy is ON at the whole steps filled on BOTH legs (W3 sized the
   hedge to what filled the same way); contracts left over on either
   leg (a first-leg fill of 4 on a 3:2 step) are closed again at once.
   Below `min_matched_fraction` of the wanted size (Mirror-MT5's
   MIN_MATCHED_FRACTION; default 0, as W3: any whole step is kept) the
   whole copy is unwound instead.
4. **Timeouts:** first leg unfilled after `leg_timeout_sec` (default
   5 s) is cancelled; anything filled is hedged or closed as in 3, and
   the copy is skipped if nothing filled. A hedge leg unfilled after its
   timeout is re-priced one tick at a time up to `hedge_max_ticks`
   (default 4) beyond the cap. Still unfilled, what is on is **closed
   at once** (rule 2) and the trader alerted. A hedge TT REFUSES is not
   re-priced: it unwinds at once (Mirror-MT5: only a refusal unwinds;
   slow is re-priced).
5. **Exits** send both legs at once (section 4) and **must** get out:
   no cap, no skip, re-priced from TT's prices every `exit_reprice_sec`
   until filled, alert after `exit_alert_sec`. One rule (the
   "reducer") takes every leg down to its target: exits, unwinds,
   left-over contracts, part closes and Flatten all.
6. **Exchange hours.** Orders are sent only while the product trades
   (the desk's CME hours rules). An exit that falls in a daily break or
   a halt is **queued** and sent at the reopen, with an alert. An entry
   in a break is not copied.

**Style 3: TT Autospreader (later, only if available by API).** Lets
TT work the quoting and hedging itself, inside TT's risk checks.
**[confirm]** whether Autospreader orders can be placed through the
.NET SDK (likely) or REST. Not needed for phases 1 to 3.

## 4. Never one leg: the leg-risk machine

```
OPENING:  first leg working ─fill─► hedge working ─fill─► ON
              │ timeout                │ timeout + max re-price
              ▼                        ▼
       SKIPPED (or close         UNWINDING (close first leg) ─► FLAT + alert
       an uneven part fill)
CLOSING:  both legs working ─► re-price until filled ─► CLOSED
              (alert if not done in exit_alert_sec; never gives up;
               queued through an exchange break)
```

Every state is written to `mirror_state.json` before the order goes
out, so a crash mid-step resumes in the right state (and rule 6 finds
what TT already holds).

## 5. Contracts: picked once, never guessed

- Each desk pair's legs are the desk's contract ids. The Mirror maps each to a
  **TT instrument**, starting from the matches the desk's `ttbridge`
  Stage 1 COMPARE already made, and **shown to the trader to confirm
  once** (TT name, expiry, multiplier beside the desk's).
- Prices are never converted (section 3: TT's only), so there is no
  price unit to check. What is checked is that it is the SAME contract:
  the month, and the contract size (the desk's multiplier against TT's
  point value), in every TT environment the Mirror uses.
- A leg with **no confirmed mapping, a different month or a different
  contract size is refused**, and the pair is not followed, with the
  reason on the screen. The desk's GC / MGC rule applies here too.
- **A roll is a new mapping**, confirmed again, as the desk treats a
  roll as a new pair.
- Listed spreads (Style 1) are mapped the same way, with their
  direction (section 3).

## 6. Sizing

- Contracts per copy = desk's whole-contract lots for each leg x the
  account's **multiple**, rounded **down** to whole contracts.
- If rounding changes the ratio between the legs, the copy is
  **skipped** and the reason said. The hedge ratio is never silently
  changed.
- A part close on the desk closes the same fraction of the copy, in
  whole steps of the ratio; a part that cannot be split evenly closes
  the whole copy rather than break the ratio, and says so.
- One account to start. The design allows several (one per client
  account at Orient, each with its own multiple, as W3's followers had),
  which ties into the client dashboard later. With several, the order
  in which accounts are filled rotates, so no client always goes last.

## 7. Safety

**Modes, per account and per pair: OFF / SIM / LIVE.**
- OFF by default at every start, like the desk's Algo. OFF stops NEW
  copies only (rule 3).
- **SIM** sends to TT's test environment (UAT) **[confirm]** that Orient
  gives you one.
- **LIVE** needs the account switched on in the Mirror's window and a
  typed confirmation, every start.

**Limits (each stops NEW copies only; closes always go):**
- max contracts per leg per order;
- max open spreads;
- max margin in use (TT's own figure **[confirm]** the SDK serves it);
- daily loss limit: **closed P&L plus open P&L** marked at TT's prices,
  broker's day;
- max copies a day.

**Kill switch:** stops all new copies at once. A separate, explicit
"Flatten all in TT" closes every Mirror copy.

**When something is wrong:**
| Situation | New copies | Copies already on |
|---|---|---|
| Desk unreachable > 10 s | Stopped | Held; alert. Closed when the desk shows the close again |
| Desk answers, but the book is empty or lost several positions at once | Stopped | **Held, never closed on this alone**; alert until the desk shows them open or closed |
| The desk's own price feed down | The desk itself records no entries | Desk exits still flow; priced from TT, so closes still go |
| TT prices stale (bridge or Mirror service) | Stopped | Closes use last good price plus pay-up; alert |
| TT disconnected or login expired | Stopped | Re-connect; alert; nothing assumed |
| TT position differs from what the Mirror expects | Stopped for that pair | Alert with both figures; no automatic "fix" beyond the unwind rule |
| Exchange closed (break, halt) | Not copied | Exits queued for the reopen; alert |

**Reconciliation:** every 30 s (and after any error) the Mirror reads
TT's positions and fills and compares them with its state. A mismatch
is shown in TT's own figures and plain words.

**Telegram:** the same rule as the desk. It may switch the Mirror OFF
(and say what it did), never open a trade.

**Outer net:** Orient's own risk limits on the account, set before LIVE.

**Credentials:**
- The Mirror uses its **own TT user and app key, with order routing**,
  kept only in the Mirror's `.env`. Never in code, config, chat or a
  log line.
- The desk's `ttbridge` keeps its separate **market-data-only** user and
  key in the desk's `.env`, as its README asks. The two keys are never
  shared: the desk's machine-wide "no order path" stays true even for
  its credentials.

## 8. TT API: what it needs

**.NET SDK (first choice).** The desk's `ttbridge` already uses it on
this PC, so the build, NuGet setup and login are known. A small C#
**order service** (its own folder in this repo, its own key, local
only on `127.0.0.1:8031`) holds the TT connection; the Python Mirror
holds all the rules and talks to it with one JSON object per line, the
same style as the bridge's protocol. Why first:
- fills and prices **arrive as they happen** (no polling), so the hedge
  leg goes out within milliseconds of the first fill, not up to a
  second later;
- no 15,000-a-day request budget to plan around;
- listed spreads and Autospreader are reached through the SDK
  **[confirm]**.

The service is thin: log in, look up instruments, send / change /
cancel orders with the tag, report fills, positions, prices. It holds
no rules, so it can be read in full. **[confirm]** with Orient the
"Can create TT .NET SDK Client Side key" permission for the
order-routing user (the bridge needed the same for its own user).

**REST API (fallback):** if the SDK cannot be licensed for order
routing on this account. Then:
- token from the application key and secret; refreshed before expiry;
- instruments, orders (new, modify, cancel, with the tag), fills and
  positions **[confirm all]**;
- **rate limits drive the design.** The low tier was listed at 5
  requests a second and 15,000 a day (about one every 6 seconds on
  average), so the Mirror reads positions every 30 s when idle (about
  2,900 a day), reads fills every 0.5 to 1 s **only while an order is
  working**, and spends the rest on orders. That fits a few trades a
  day; more needs the next tier. The Mirror counts its own requests and
  shows the day's use against the limit.
- the hedge then waits up to a polling interval after the first fill;
  `leg_timeout_sec` and pay-up are set with that in mind.

## 9. Screen (127.0.0.1:8030, the desk's look)

- Accounts: mode (OFF / SIM / LIVE), multiple, limits, today's copies,
  P&L (closed and open), margin.
- Followed pairs: TT mapping, price-unit check, style (listed spread or
  two legs), on or off.
- Copies: REC-n, TT orders and fills per leg, state (section 4),
  slippage against the desk's recorded price.
- Mismatches and alerts, in TT's own words. A "desk book suspect" alert
  is shown at the top until it clears.
- KILL and "Flatten all in TT", with an in-page confirmation (no
  browser pop-ups).

Each TT fill price is written back to the desk (for a leg filled in
parts, the average), so the desk's slippage column stops being "—" and
its P&L matches TT. For a listed spread, the leg prices TT reports are
written back as TT gives them.

## 10. Tests (before any commit, as on the desk)

- A **fake TT order service** (like the desk's `fake_ib.py` and
  `fake_ttbridge.py`): accepts orders, fills them in parts, refuses,
  times out, disconnects, sends stale prices; for the REST fallback,
  rate-limits.
- A **fake desk** serving the recorded book, closed positions, part
  closes, and the bad answers (empty book, partial book, unreachable).
- Every rule in sections 2 to 7 has a test **and a control** (the guard
  off, the opposite happens), including:
  - **an empty or partial book closes nothing** (and a position marked
    closed is closed);
  - never late (and a fresh position is copied), timed from the record;
  - never one leg (hedge fails: first leg closed);
  - ratio pairs: a part fill that is not a whole step is closed, never
    left uneven;
  - a restart mid-hedge resumes, never doubles, with several attempts
    already at TT under the same REC-n;
  - OFF stops new copies, and still closes;
  - limits stop new, never closes; open P&L counts toward the loss
    limit;
  - unmapped or mismatched (month, contract size) contract refused;
  - part fills on a ratio pair: whole steps kept, the rest trimmed;
    under `min_matched_fraction` all unwound;
  - listed-spread direction: a desk "buy" maps to the right TT side;
  - ratio broken by rounding: skipped;
  - exit in an exchange break: queued, sent at the reopen;
  - exits priced from a stale TT price still go (and say so);
  - (REST) rate limiter never exceeds the budget.
- Then **SIM in TT's test environment** for at least two weeks of real
  signals before LIVE.

## 11. Phases

| Phase | What | Sends orders? |
|---|---|---|
| **0. Answers** | Orient's answers (section 12); TT docs read; desk's `ttbridge` Stage 1 COMPARE run and every followed contract matched | No |
| **1. Read only** | Mirror reads TT fills and positions, writes fill prices back to the desk, reconciles. Useful at once, and feeds the client dashboard | **No** |
| **2. SIM, one click** | "Record it" places both legs in TT's **test** environment | Test only |
| **3. SIM, automatic** | Desk setting "Record Algo entries automatically"; full W3-style running, still in test | Test only |
| **4. LIVE, small** | One pair, one contract, your eyes on it | Yes, after your go |
| **5. Scale** | More pairs, more accounts, multiples | Yes |

## 12. Questions for Orient (needed before phase 1)

1. Will you enable **order routing by API** on my account: a **TT .NET
   SDK client-side key** (first choice) or a **TT REST** key? Which
   tier, what cost, any charge of your own?
2. Is there a **TT test environment (UAT / simulation)** for my account?
3. Can API orders be placed on **exchange-listed spreads** (calendars,
   cracks)? And **Autospreader** orders?
4. What **risk limits** will you set on API orders (size, position,
   loss, a kill switch on your side)?
5. **Maker and taker fees:** are CME, ICE and INE fees the same
   whichever side of the book I trade?
6. My **account ID(s)** as TT shows them, for the Mirror's accounts.
7. Can I have **two TT users**: one **market data only** for the desk's
   price bridge, and one **with order routing** for the Mirror, each
   with its own key?
8. Does the SDK (or REST) give the account's **margin in use**, for the
   Mirror's margin limit?

## 13. What stays true, whatever is built

- The desk never sends an order and holds no order-routing key; the
  Mirror is the only program that can, and it can be switched off
  without touching the desk.
- A TT copy is closed only when the desk says its position closed;
  never because the desk's answer was missing it.
- Exits are never held by a Mirror guard; entries are.
- Unmeasured is "—", never 0.
- No credentials or personal details outside `.env`.
- Nothing goes LIVE without your typed go-ahead.
