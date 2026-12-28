# The Nexus TT REST bridge (TT Standard)

TT Standard gives TT's REST API only; the .NET SDK bridge (`ttbridge/`)
needs TT Pro. This bridge speaks the same protocol to the desk (version
2, `tttrader/tt_bridge.py`) on the same port, so the desk does not know
which one runs. `.env` chooses: `TT_BRIDGE_KIND=rest` or `sdk`, and
`START-BRIDGE.bat` starts that one.

**Status: written and tested against a fake TT; NOT yet run against TT.**
TT's REST pages sit behind TT's login and have not been read. Every TT
address and field is marked `[confirm]`, in one table each:

| What | Where |
|---|---|
| login, contracts, prices | `tt_rest.py`: `PATHS`, `_parse_token`, `describe`, `_parse_price` |
| orders, fills, positions, account | `orders.py`: `ORDER_PATHS`, `_update`, `_fills`, `_positions` |
| the request limit | `TT_REST_PER_SECOND` in `.env` (default 4) |

**Orders are OFF** (`orders.ORDERS_CHECKED = False`): an order is
rejected before it reaches TT, and positions / fills read UNKNOWN, never
flat. It is switched on in code, with the tests, once every order
address has been checked against TT's pages and seen on ProdSim - never
from `.env`.

Prices: REST answers questions, it does not stream, so the bridge asks
for each subscribed contract in turn, paced. With N contracts on screen
and R requests a second, each price is fresh every N / R seconds.

History: none from REST here; the bars come from IBKR (`ib_history.py`),
as before.

    python -m ttrest <path to .env> [port, default 8040]
