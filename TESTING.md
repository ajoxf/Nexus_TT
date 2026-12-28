# Testing NEXUS TT

How to start NEXUS TT on the trading PC (Windows) and test it, in three
stages. Each stage adds one real piece, so when something breaks you know
which piece it was:

| Stage | What is real | Money at risk |
|---|---|---|
| 1. Simulator | nothing: made-up prices and fills | none |
| 2. TT ProdSim | the Nexus TT bridge and TT's prices; TT's simulator fills | none |
| 3. IBKR history (optional) | IB Gateway, for price history only | none |

**ProdLive (real orders) is not a test stage.** Switch to it only after
everything below has been seen working on ProdSim, and only with the
trader's typed go-ahead. The desk never moves to ProdLive by itself.

> The C# bridge (`ttbridge/`) has not yet been built or run against real
> TT. Expect a round of compile fixes at Stage 2, and report what you
> see.

---

## 0. Get the code

A trader setting up for the first time should follow
`SETUP-FOR-TRADERS.md` instead; it covers the same stages in plain
words and has `START-TRADING.bat` build and start the bridge in its own window.


You need **Python 3.11, 64-bit**, from python.org, with **"Add python.exe
to PATH"** ticked.

Clone the branch into a folder of its own, e.g.
`C:\Users\Administrator\Nexus-TT`:

```bash
git clone -b claude/keen-archimedes-e8h8di https://github.com/ajoxf/Nexus_TT.git Nexus-TT
```

To update later: `git pull` in that folder, then start it again.

---

## Stage 1: the simulator (no TT, no IB)

This checks the desk itself.

1. Double-click **`START-TRADING.bat`**. It:
   - installs or updates what it needs;
   - runs the safety tests, and **refuses to start if any test fails**;
   - on a fresh folder, creates `config.json` and `.env` from the
     examples;
   - starts the engine and opens **http://127.0.0.1:8030**.
2. Open **Exchanges**. On the **TT** row, set **Source** to
   **Simulator (demo)**, press **Save**, then close the window and
   double-click `START-TRADING.bat` again.

### What to check

- [ ] **+ → New pair**: pick two months of one product (e.g. CL Feb / CL
      Mar). The contracts come from the list, never typed, and each shows
      its name and multiplier.
- [ ] **BUY 1 / SELL 1** on a ladder: both legs fill. Check **Positions**
      and **Fills** in the Trading Monitor.
- [ ] **Close** a position: it closes that position's ticket only.
- [ ] Set the ladder's **ALGO** button to **Signals**. The Algo window
      opens. Under **Data**, the **History from** line reads
      `A simulator  B simulator`. Signals sends nothing.
- [ ] Set the Algo to **LIVE**. It asks you to confirm. While it is LIVE,
      the ladder refuses new manual orders, but closes still work.
- [ ] Restart the desk. No ladder is **LIVE**: each comes back in
      **Signals**, as in NEXUS IB (`ALGO_ON_AT_START`), and LIVE has to be
      switched on and confirmed again.
- [ ] **Reconciler** tab: nothing unexplained.
- [ ] **KILL ALL** (bottom right) cancels every working order and, once
      you confirm, closes every position.

---

## Stage 2: TT on ProdSim (TT's simulator, no real money)

This is the first time the bridge meets real TT.

### 2a. From Orient

- A **TT REST API** app key (TT Standard) or a **TT .NET SDK Client
  Side** key (TT Pro), with **trading allowed** on the account NEXUS TT
  trades.
- Your **TT account name**, as TT shows it.
- Confirmation of any **non-display** CME market-data fees.

### 2b. The app key, with SET-TT-KEY.bat

Create the key in **TT Setup → App Keys**. Double-click
**`SET-TT-KEY.bat`** and paste the key, then its secret (nothing is
shown as you paste). Nobody opens `.env` by hand.

**The key is entered there and nowhere else:** never on a page, in
`config.json`, a chat, an email or a screenshot. The Exchanges page only
shows *whether* a key is set.

### 2c. The bridge

`START-TRADING.bat` opens the bridge in its own window once a key is
set. Which bridge follows the **TT plan** on the Exchanges page: TT
Standard runs the REST bridge (`ttrest\`), TT Pro the .NET SDK bridge
(`ttbridge\`, built every start - needs the .NET 8 SDK). It should
print:

```
[ttrest] TT environment ProdSim, REST API, listening on 127.0.0.1:8040
```

then **TT is up**, or TT's own reason. Leave that window open. If the
SDK bridge fails to build, copy the error text into the report (it never
contains the key).

### 2d. Connect the desk

1. Start the desk (`START-TRADING.bat`) and open **Exchanges**.
2. On the **TT** row, set **Source** to **TT**, **Environment** to
   **ProdSim**, your **TT account** and **TT plan**, then press
   **Save**. Restart the bridge window if you changed the plan,
   environment or account.
3. Press **Test**. It says whether the bridge answered, on which
   environment and account, and whether a key is set. Each failure
   comes with what to do.
4. Restart the desk. The badge at the top right should read
   **TT CONNECTED · ProdSim**.

### What to check

- [ ] Prices on both legs of each ladder move with TT's.
- [ ] Everything in the Stage 1 list, now with real prices and ProdSim
      fills.
- [ ] In **TT's own order book**, the desk's orders appear, tagged
      `nx…`, matching the desk's Fills.
- [ ] Stop the bridge while the desk runs. The badge says
      **TT DISCONNECTED** and nothing new is placed. Start the bridge
      again and the desk recovers.
- [ ] Close the desk with a position open, then start it again. The
      position is recovered and the Reconciler shows nothing unexplained.

---

## Stage 3 (optional): price history from IBKR

TT's .NET SDK gives no price history. Where TT gives none, the desk reads
history from IBKR, as NEXUS IB does. IBKR is used **for history only**:
read-only, never a live price, never an order. Without it, the band
warm-up from history, the backtest, the edge report, History & season, the
scanner and the Pair check's beta each say there is no history.

1. Add to `.env`:

   ```
   IB_HISTORY=on
   IB_HOST=127.0.0.1
   IB_PORT=4001
   IB_CLIENT_ID=27
   ```

   `4001` is IB Gateway live (`4002` paper; TWS `7496` / `7497`). Client
   id 27 lets this desk share one Gateway with NEXUS IB, which uses 17.
2. Log into IB Gateway yourself, as for NEXUS IB. No IBKR password is
   kept by this program. The IBKR CME market-data subscriptions are
   needed, as for NEXUS IB.
3. Restart the desk.

### What to check

- [ ] The Algo window's **History from** line reads **IBKR MIDPOINT** (or
      **IBKR BID_ASK**) for each leg, and **Data** fills up straight away.
- [ ] If a leg reads **none**, the red line under it says why. Report
      that line. The most likely cause is that TT's expiry date is not the
      same day as IBKR's last trade date for that product. The desk then
      refuses to guess which IBKR contract is meant.

---

## Reporting a problem

Send:

- the stage and the step;
- what the screen said, in its own words (a screenshot is fine, as long
  as it shows no key);
- for a bridge problem, the text in the bridge window;
- for a desk problem, the newest file in `logs\`.

Never send `.env` or anything copied from it.
