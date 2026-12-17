# NEXUS TT order service (DRAFT)

**Status: written, not yet built or run.** Written against TT's
documented .NET SDK on a Linux machine with no TT access, on the pattern
of the desk's `ttbridge`. Expect a round of compile fixes on the trading
PC. Lines marked `[confirm]` in `Program.cs` need TT's documentation.

## What it is

A small Windows program that holds the TT connection for the Mirror:
instrument look-ups, prices, LIMIT day orders (send, re-price, cancel),
fills and positions. It holds **no rules**; every rule is in the Python
Mirror. One process per TT environment:

| Environment | Port |
|---|---|
| SIM (TT's simulation) | 127.0.0.1:8031 |
| LIVE | 127.0.0.1:8032 |

The protocol is written out in `nexusmirror/tt.py`; `tests/fakes.py`
plays it in the tests.

## Before you build: from Orient

- A TT user **with order routing**, separate from the desk bridge's
  market-data-only user, and the **"Can create TT .NET SDK Client Side
  key"** permission on it.
- Create the key in TT Setup, App Keys, and put it in the Mirror's
  `.env` (never in chat, never in config):

```
TT_ORDER_APP_KEY=key:secret
```

## Build and run (trading PC)

You need the .NET 8 SDK.

```bash
cd ttservice
```

```bash
dotnet build -c Release
```

```bash
dotnet run -c Release -- ..\.env SIM 8031
```

Expect `[ttservice] TT SIM, listening on 127.0.0.1:8031`. Then start the
Mirror (`START-MIRROR.bat` does both, SIM only).

LIVE is a second process on 8032, started by hand, only in phase 4 or
later.
