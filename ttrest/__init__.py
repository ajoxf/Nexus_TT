"""The Nexus TT REST bridge - TT for Nexus through TT's REST API.

TT Standard gives the REST API only; the .NET SDK (ttbridge/) needs TT
Pro (Orient, 28 Dec). Both bridges speak the SAME protocol (version 2,
written out in tttrader/tt_bridge.py) on the same port, so the desk does
not know which one runs: TT_BRIDGE_KIND in .env chooses (rest | sdk),
and START-BRIDGE.bat starts that one.

    tt_rest.py   TT's REST API: the login token, request pacing, the
                 addresses of prices and contracts
    orders.py    the ONLY file with TT's order addresses
                 (tests/test_one_order_path.py fails the build otherwise)
    server.py    the protocol, for the desk, on 127.0.0.1
    __main__.py  python -m ttrest <path to .env> [port]

It decides nothing: tttrader/tt_broker.py decides every order.
"""
