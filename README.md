# NEXUS TT Mirror

The NEXUS desk's recorded trades, placed automatically in TT (Orient
Futures). The design, its rules and the reasons are in
[DESIGN.md](DESIGN.md); this page is how to run it.

The desk (`ajoxf/IBKR_StatArb`) never sends an order. This program is
the only one that can, and it can be switched off without touching the
desk.

```
 desk 127.0.0.1:8010 ──recorded book──► Mirror 127.0.0.1:8030 ──► TT order service
       ▲                                  (Python, rules)           SIM 8031 / LIVE 8032
       └──── each TT fill price ◄─────────┘                         (C#, TT .NET SDK)
```

## What is here

| Path | What |
|---|---|
| `nexusmirror/mirror.py` | Follows the desk's positions; closes only on the desk's close record; limits, modes, KILL, Flatten, reconciliation, fill write-back, phase 1 fill matching |
| `nexusmirror/executor.py` | The leg-risk machine: first leg, hedge in whole ratio steps, unwind, the reducer (exits, trims, part closes) |
| `nexusmirror/tt.py` | The TT protocol, the socket client, and the order gate (no order below phase 2, no LIVE below phase 4) |
| `nexusmirror/contracts.py` | Desk contract to TT instrument, confirmed once; sizing; ticks |
| `nexusmirror/desk.py` | The desk's three calls: status, one position's record, the TT-fill command |
| `nexusmirror/hours.py` | TT's market state, and the Globex schedule |
| `nexusmirror/webapp.py`, `templates/` | The screen |
| `nexusmirror/telegram.py` | Alerts out; `/mirror_off` in. Never opens a trade |
| `ttservice/` | The C# TT order service (**draft, not yet built**) |
| `tests/` | Fake TT, fake desk, every rule with a control |
| `tools/demo_screen.py` | The screen on fakes, for a look |
| `desk-patch/` | The one desk change, for phase 3 |

## Phases

Set `"phase"` in `config.json`. The order gate enforces it in code.

| Phase | Sends orders? |
|---|---|
| 1 Read only: TT fills matched to the desk's trades and written back; reconciliation | **No** (the gate refuses every order) |
| 2 SIM, one click: the desk's "Record it" places both legs in TT SIM | SIM only |
| 3 SIM, automatic: with the desk patch, Algo entries record themselves | SIM only |
| 4 LIVE, small | LIVE, after `LIVE <account>` is typed at every start |
| 5 Scale | as 4 |

## Run (trading PC)

```bash
pip install -r requirements.txt
```

```bash
copy config.example.json config.json
```

Edit `config.json`: your TT account id, the desk's pair keys to follow.
Put the order-routing TT key in `.env` as `TT_ORDER_APP_KEY=...`
(see `ttservice/README.md`), and `TELEGRAM_TOKEN=...` if you use
Telegram. Then:

```bash
START-MIRROR.bat
```

Open <http://127.0.0.1:8030>. Every account starts **OFF**. Confirm
each pair's TT match on the screen once before it can be followed.

## Tests

```bash
python -m pytest tests -q
```

Must pass before any commit. No test touches TT or the desk.

## Look at the screen without TT

```bash
python tools/demo_screen.py
```
