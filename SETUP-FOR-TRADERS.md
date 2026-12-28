# Setting up NEXUS TT: a step-by-step guide for traders

This guide takes you from nothing to a working NEXUS TT desk on your
trading PC. No programming is needed: you will install two free programs,
download a folder, double-click two files and fill in a few boxes.

Work through the parts in order. **Parts 1 to 3 use a simulator: made-up
prices and fills, no TT and no money.** Practise there first.

| Part | What you do | Time |
|---|---|---|
| 1 | Install Python | 5 min |
| 2 | Download NEXUS TT (with Git, or as a ZIP) | 5–10 min |
| 3 | First start, on the simulator | 15 min |
| 4 | Get your TT app key | 10 min, plus Orient's reply |
| 5 | Install .NET and start the bridge | 10 min |
| 6 | Connect the desk to TT (ProdSim, no real money) | 10 min |
| 7 | Price history from IBKR (optional) | 10 min |
| 8 | Telegram on your phone (optional) | 10 min |
| 9 | Your daily routine | |
| 10 | Going live with real orders | |

> **Before you start.** The bridge (Part 5) is new and has not yet run
> against real TT. If anything in Part 5 or 6 fails, stop there and send
> the message on screen to whoever looks after NEXUS TT. Nothing in this
> guide can place a real order until Part 10.

---

## What you need

- The **Windows PC** you trade on, with **TT** installed and your login
  working.
- A **GitHub login** that can see the NEXUS TT repository (ask whoever
  looks after NEXUS TT).
- From **Orient Futures** (ask early; see Part 4):
  - a **TT REST API** app key with **trading allowed** (TT Standard
    gives the REST API; TT Pro also gives the .NET SDK - see Part 4);
  - your **TT account name**, exactly as TT shows it.
- Optional: an **IBKR** account with IB Gateway, for price history
  (Part 7).

## Three rules to keep from day one

1. **Your TT app key is entered only with `SET-TT-KEY.bat`, on your
   PC.** Never paste it into a chat, an email or a web page, and never
   show it in a screenshot. Nobody who supports NEXUS TT will ever ask
   you for it. You never need to open the `.env` file: every setting is
   on the desk's **Exchanges** page.
2. **Stay on ProdSim (TT's simulator) until you have seen everything
   work.** Real orders only start in Part 10, and only when you choose.
3. **If the black start-up window says a safety test failed, do not
   trade.** The desk refuses to start; send the message to whoever looks
   after NEXUS TT.

---

## Part 1: Install Python

NEXUS TT is written in Python, a free program from python.org.

1. Go to **python.org → Downloads → Windows** and download **Python
   3.11, "Windows installer (64-bit)"**.
2. Run the installer. On the first screen, **tick "Add python.exe to
   PATH"** at the bottom. This matters: without it, NEXUS TT cannot find
   Python.
3. Click **Install Now** and wait for "Setup was successful". Close it.

## Part 2: Download NEXUS TT

There are two ways. **Option A (Git) is recommended**: updating later is
one command. Option B (a ZIP download) needs nothing installed, but each
update is a new download.

Either way you need a **GitHub login that can see the repository**
(`ajoxf/Nexus_TT`).

**Which branch:** NEXUS TT's work is on the branch
**`claude/keen-archimedes-e8h8di`** until it is merged into **main**.
The steps below use that branch; whoever looks after NEXUS TT will tell
you when to switch to main (see "Switching to main" below).

### Option A: with Git (recommended)

1. **Install Git for Windows:** go to **git-scm.com → Download for
   Windows**, run the installer and click **Next** through every screen
   (the defaults are right).
2. **Open Command Prompt:** press the **Windows key**, type **cmd** and
   press Enter. A black window opens.
3. **Download NEXUS TT** into `C:\NEXUS-TT`. Type (or paste) these
   commands one at a time, pressing Enter after each:

   ```bat
   cd /d C:\
   ```

   ```bat
   git clone -b claude/keen-archimedes-e8h8di https://github.com/ajoxf/Nexus_TT.git NEXUS-TT
   ```

   The first time, a window asks you to **sign in to GitHub**: choose
   **Sign in with your browser** and approve it. Git remembers the
   login after that. When the clone finishes, it ends with "done".
4. **Check:** open **`C:\NEXUS-TT`** in File Explorer. You should see
   **`START-TRADING.bat`**, **`START-BRIDGE.bat`** and `README.md` among
   the files. Close the Command Prompt window.

**To update later** (with the desk and the bridge stopped): open Command
Prompt and run these, one at a time:

```bat
cd /d C:\NEXUS-TT
```

```bat
git pull
```

Your `.env`, `config.json` and your pairs are not part of the download,
so an update never touches them.

**Switching to main** (only when told the work has been merged): open
Command Prompt and run these, one at a time:

```bat
cd /d C:\NEXUS-TT
```

```bat
git checkout main
```

```bat
git pull
```

If Git ever says **"Your local changes would be overwritten"**, stop
and send that message to whoever looks after NEXUS TT; do not delete
anything.

### Option B: download a ZIP (no Git)

1. Sign in to **github.com** and open the NEXUS TT repository
   (`ajoxf/Nexus_TT`).
2. Click the branch button above the file list (it says **main**) and
   choose **`claude/keen-archimedes-e8h8di`**.
3. Click the green **Code** button, then **Download ZIP**.
4. In your Downloads folder, right-click the ZIP and choose **Extract
   All…**. Extract it to a folder of its own, for example
   **`C:\NEXUS-TT`**.
5. Open that folder. You should see **`START-TRADING.bat`**,
   **`START-BRIDGE.bat`** and a `README.md` among the files. If you see
   one more folder inside instead, open it: that is the NEXUS TT
   folder.

**To update later:** download the ZIP again and extract it over the
same folder, choosing **Replace the files**. Your `.env`, `config.json`
and your pairs are not in the ZIP, so they are kept.

## Part 3: First start, on the simulator

1. In the NEXUS TT folder, **double-click `START-TRADING.bat`**.
   - If Windows shows **"Windows protected your PC"**, click **More
     info → Run anyway**. This can appear because the file was
     downloaded.
2. A black window opens. The first time, it installs what it needs and
   runs its safety tests, which takes a few minutes. **Leave it open**:
   it is the desk's engine.
3. Your browser opens the desk at **http://127.0.0.1:8030**. If it does
   not, type that address into the browser yourself.
4. The first start also creates two files in the folder: **`.env`**
   (your settings) and **`config.json`** (your pairs). You never edit
   either by hand: the desk's pages write them.
5. Switch the desk to the simulator:
   - click **Exchanges** in the bar at the bottom;
   - on the **TT** row, set **Source** to **Simulator (demo)**;
   - click **Save**. The desk restarts its engine by itself. If the
     prices have not appeared within a minute, close the black window
     and double-click `START-TRADING.bat` again.

### Practise on the simulator

- **Make a pair:** click **+ → New pair**, search for a product (e.g.
  "crude" or "CL") and pick two months from the list. Contracts are
  always picked from the list, never typed.
- **Trade:** click **BUY 1** or **SELL 1** on a ladder. Both legs fill.
  See them under **Positions** and **Fills** in the Trading Monitor
  (Fills updates every 10 seconds).
- **Close:** click **Flatten** on the position, or **CLOSE ALL** on the
  ladder.
- **The Algo:** click the orange **ALGO** button on a ladder's title bar:
  - **Signals**: the Algo shows its signals; you trade.
  - **LIVE**: the Algo trades by itself. It asks you to confirm every
    time. While it is LIVE, that ladder's BUY/SELL buttons are greyed out
    (CLOSE ALL still works).
  - **Off**: no Algo.
- **KILL ALL** (bottom right, red): cancels every working order and, if
  you confirm, closes every position.
- **Stop the desk:** click the black window and press **Ctrl+C**. It
  tidies up before it stops (it asks about open positions and cancels
  the desk's working orders). Closing the window with the X skips that
  tidying, so prefer Ctrl+C. If it then asks **"Terminate batch job
  (Y/N)?"**, type **Y** and press Enter.

When you restart, no ladder is ever LIVE: each comes back in Signals.

## Part 4: Get your TT app key

The app key lets the bridge (Part 5) log in to TT for you. It is like a
password.

NEXUS TT has two bridges and the desk works the same with either. Which
one depends on your TT plan:

| Your TT plan | App key type | **TT plan** on the Exchanges page |
|---|---|---|
| **TT Standard** | **TT REST API** | **TT Standard (REST)** (the default) |
| **TT Pro** | **TT .NET SDK Client Side** | **TT Pro (.NET SDK)** |

Moving to TT Pro later means a new key (with `SET-TT-KEY.bat`) and
choosing **TT Pro** on the Exchanges page - nothing else. ("TT Core SDK
/ TT.NET SDK Server Side" keys work only on a machine inside TT's own
network, not on your PC.)

1. Ask **Orient** for **trading allowed** on the key, on the account you
   will trade, and for your **TT account name**, exactly as TT shows it.
2. Log in to **TT Setup** (in your browser) and go to **App Keys**.
   Create a new key of the type in the table above and allow trading.
3. TT shows the key **once**, as two parts: the key and its secret. Copy
   both before you close the page.
4. In the NEXUS TT folder, double-click **`SET-TT-KEY.bat`**. A black
   window asks for the **app key**, then its **secret**: paste each one
   (right-click pastes) and press Enter. **Nothing appears as you paste -
   that is on purpose.** It says **Saved** when done.
   - You can also paste both at once as `key:secret`.
   - The first time, `START-TRADING.bat` offers the same: "There is no
     TT app key on this PC yet. Enter it now [Y,N]?" - press **Y**.
   - To replace the key later, run `SET-TT-KEY.bat` again, then close
     the bridge window and start `START-BRIDGE.bat` so it logs in with
     the new key.

Your TT plan, account and environment are set on the Exchanges page in
Part 6.

## Part 5: Start the bridge

The **bridge** is a small program that connects NEXUS TT to TT on this
PC. It carries TT's prices to the desk and the desk's orders to TT.

1. **TT Pro (`TT_BRIDGE_KIND=sdk`) only:** install the **.NET 8 SDK**
   from Microsoft (TT Standard needs nothing more). Go to
   **dotnet.microsoft.com/download/dotnet/8.0**, and under **SDK 8.0**
   download **Windows x64 Installer**. Run it and click through.
2. Make sure **TT is running and you are logged in**.
3. Double-click **`START-TRADING.bat`** as usual. Once your app key is
   in `.env`, it **opens the bridge by itself** in a second black window
   titled **"NEXUS TT - bridge to TT"**. You never start the bridge
   yourself.
   - **TT Pro only:** the **first time**, the bridge builds, which takes
     about a minute.
     If its window ends with **"The bridge did not build"**, copy all
     the text in that window and send it to whoever looks after NEXUS
     TT. It never contains your key.
   - When it is running, it says **listening on 127.0.0.1:8040** and
     then **TT is up**, or TT's own reason if TT refuses the login.
4. **Leave the bridge window open** while you trade. Closing it cuts the
   desk off from TT. (`START-BRIDGE.bat` still exists to restart only
   the bridge, if its window was closed by mistake.)

## Part 6: Connect the desk to TT (ProdSim, no real money)

1. Start the desk: double-click **`START-TRADING.bat`** (if it is
   already running, leave it).
2. Click **Exchanges**. On the **TT** row:
   - **Source**: **TT**;
   - **Bridge host** `127.0.0.1` and **Bridge port** `8040` (already
     filled in);
   - **Environment**: **ProdSim**;
   - **TT account**: your TT account name;
   - **TT plan**: **TT Standard (REST)** or **TT Pro (.NET SDK)**, as in
     Part 4;
   - **Requests/s**: leave it blank (4) unless the bridge says TT
     refused with "429";
   - **App key** should say **"set"**. If it says "not set", run
     `SET-TT-KEY.bat` (Part 4).
   - If you changed the TT plan, environment or account, close the
     bridge window and double-click `START-BRIDGE.bat`: the bridge reads
     them when it starts.
3. Click **Save**, then **Test**. Test answers in plain words: whether
   the bridge answered, on which environment and account, and what to do
   about anything that failed.
4. Within a minute, the badge at the top right reads **TT CONNECTED ·
   ProdSim**, and the ladders show TT's prices.

Now repeat the practice from Part 3. The fills are TT's simulator fills,
so no real money moves. In **TT's own order book** you will see the
desk's orders, each tagged **`nx…`**.

The full checklist for this stage is in **`TESTING.md`**, Stage 2.

## Part 7: Price history from IBKR (optional)

TT does not give price history. Without it, the Algo's band builds up
from live prices over its warm-up time, and the backtest, the scanner
and the History panel have nothing to show. NEXUS TT can read history
from **IBKR**, as NEXUS IB does. IBKR is used **only for history**: it
never gives a live price and never takes an order.

1. You need **IB Gateway** (or TWS), logged in, and IBKR's **CME
   market-data subscriptions**, the same as for NEXUS IB.
2. On the desk's **Exchanges** page, under **IBKR price history**:
   - tick **Use it**;
   - **IBKR app**: IB Gateway or TWS, whichever you log into;
   - leave **Port** blank (the app's own) and **Client id** at **27**
     (NEXUS IB uses 17, so both can share one IB Gateway);
   - tick **Paper account** for a paper account;
   - click **Save**.
3. The engine restarts by itself to pick it up.
4. Open a ladder's **Algo** window. Under **Data**, the **History from**
   line should read **IBKR MIDPOINT** for each leg. If a leg says
   **none**, the red line under it says why. Send that line to whoever
   looks after NEXUS TT.

## Part 8: Telegram on your phone (optional)

On the **Exchanges** page, the **Telegram** section has its own
step-by-step instructions: you make a bot with **@BotFather**, find your
user id with **@userinfobot**, paste both there and press **Send test**.
From your phone you can then see alerts, switch an Algo (LIVE asks
twice), flatten a pair or KILL ALL. Telegram **never opens a position**.

## Part 9: Your daily routine

**Start of day**

1. Start **TT** and log in.
2. (Optional) Start **IB Gateway** and log in, for history.
3. Double-click **`START-TRADING.bat`**. It opens the bridge window as
   well; leave both open. Check that the badge reads **TT CONNECTED**.

Every ladder starts in **Signals**; none is LIVE until you switch it on
and confirm.

**End of day**

- Close your positions (or decide to hold them overnight).
- Click the desk's black window and press **Ctrl+C**. Then do the same
  in the bridge window.

**Starting by itself after Windows restarts (optional):** double-click
**`AUTO-RESTART-ON.bat`** once. From then on, the desk starts whenever
you sign in to Windows (`AUTO-RESTART-OFF.bat` undoes it). The bridge
does not start by itself: start it yourself, after TT.

**If something looks wrong**

| What you see | What to do |
|---|---|
| **TT DISCONNECTED** | Check that TT is logged in and the bridge window is open. If the bridge window was closed, double-click `START-BRIDGE.bat` to start it again. The desk places nothing while TT is disconnected and reconnects by itself. |
| The black window says a **safety test failed** | Do not trade. The desk will not start. Send the window's text to whoever looks after NEXUS TT. |
| A ladder is dark, or says a leg has no price | The ladder says why in TT's own words (e.g. no market-data permission, market shut). |
| **History from: none** | Part 7: IB Gateway not running, or the red reason under it. |
| "Windows protected your PC" | **More info → Run anyway** (Part 3). |
| The desk page does not open | Type **http://127.0.0.1:8030** into the browser. |

## Part 10: Going live with real orders

Only when you have seen all of this working on **ProdSim**: clicks, both
legs filling, closes, the Reconciler with nothing unexplained, a restart
with a position open, and an Algo in LIVE. Then, and only by your own
choice:

1. Stop the desk and the bridge (Ctrl+C in each window).
2. Start the bridge and the desk again. On **Exchanges**, set the TT
   row's **Environment** to **ProdLive**, click **Save**, then stop and
   start **the bridge** once more so it logs in to ProdLive.
3. The badge now reads **TT CONNECTED · ProdLive**. Every click is now a
   real order.
4. Start small: one contract, one pair, watching TT's own order book
   alongside the desk.

To go back to the simulator at any time, set **Environment** to
**ProdSim** the same way.
