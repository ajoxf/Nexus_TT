# Nexus TT bridge — TT's prices and orders for NEXUS TT (DRAFT)

**Status: builds; logs in to TT, not yet past the login.** It compiles
cleanly against **TT.NET.SDK 3.5.3.3** from nuget.org (the version is
pinned in `NexusTTBridge.csproj`), for **.NET Framework 4.7.2**: TT's
server mode refuses .NET 5 and later. The .NET 8 SDK builds it. It has not yet logged in to TT: lines marked
`[confirm]` are behaviour to check on the trading PC (account names,
which order text field TT keeps, the session hours). Run it on
**ProdSim** (TT's simulator) before **ProdLive**.

## What it is

A small Windows program that logs in to TT with your TT .NET SDK app key
and serves NEXUS TT over `127.0.0.1:8040`: prices, contracts, and the
one TT account's orders, positions and fills.

- **Orders go through `Orders.cs` alone** — the only file here that uses
  TT's order classes (`TradeSubscription`, `OrderProfile`, ...).
  `tests/test_one_order_path.py` fails the NEXUS TT build if one appears
  anywhere else. On the Python side, `tttrader/tt_broker.py` is the only
  module that sends an order, and it does so only through this bridge.
- Local machine only. More than one client may connect (the engine, and
  the web page's own short questions for the picker and Test); orders
  come from the engine.
- **Your app key stays in NEXUS TT's `.env`** (`TT_APP_KEY`), read here
  and nowhere else. It is never printed, logged or sent to the desk.
  Never paste it into a chat.

## Before you build: from Orient

- The **"Can create TT .NET SDK Client Side key"** permission on your TT
  user, and **trading allowed** for that key on the account NEXUS TT
  trades.
- Your TT **account** name, as TT shows it.
- Confirmation of any **non-display** market-data fees for CME.

Create the key in **TT Setup → App Keys**. Put it in NEXUS TT's `.env`:

```
TT_APP_KEY=key:secret
TT_ENVIRONMENT=ProdSim
TT_ACCOUNT=<your TT account>
```

`TT_ENVIRONMENT` is `ProdSim`, `UatCert` or `ProdLive` (real orders). The
Exchanges page writes `TT_ENVIRONMENT`, `TT_ACCOUNT`, `TT_BRIDGE_HOST`
and `TT_BRIDGE_PORT`; the key you add by hand.

## Build and run (trading PC)

You need the .NET 8 SDK. `NexusTTBridge.csproj` pulls `TT.NET.SDK` from
NuGet.

```bash
cd ttbridge
```

```bash
dotnet build -c Release
```

```bash
dotnet run -c Release -- ..\.env 8040
```

Expect to see `[ttbridge] TT environment ProdSim, listening on
127.0.0.1:8040`. Then start NEXUS TT and press **Test** on the Exchanges
page's TT row.

## Protocol (version 2)

One JSON object per line, both ways.

- A request: `{"id": n, "op": "...", "args": {...}}`, answered by
  `{"type": "reply", "id": n, "ok": true, "result": ...}` or
  `{"type": "reply", "id": n, "ok": false, "error": "<TT's words>"}`.
- Pushed without asking: `hello` (protocol version, environment,
  account), `status` (UP / DOWN, with TT's words), `price` (bid / ask /
  sizes for a subscribed instrument, or an `error` for one TT refuses).
- Prices and contracts: `subscribe`, `unsubscribe`, `instrument`,
  `find`, `months`, `history`, `rates`.
- The account: `account`, `positions`, `fills`.
- Orders: `order.submit`, `order.status`, `order.working`,
  `order.cancel`, `order.modify`.

Anything the bridge cannot read is answered `ok: false` with the reason —
never as an empty or flat answer. `history` and `rates` answer "TT: no
price history through the .NET SDK" for now.

`tttrader/tt_bridge.py` is the client; `tests/fake_ttbridge.py` speaks
the same protocol over a real socket for the Linux tests, answering from
`tttrader/tt_sim.py`.
