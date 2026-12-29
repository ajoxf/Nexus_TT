"""The Nexus TT REST bridge (ttrest/), for TT Standard: the desk's own
bridge client talks to it over a real socket, and it talks to a fake TT
REST API over real HTTP.

What is proved here is the bridge's own behaviour - the same protocol as
the SDK bridge, the login and TT's words, the pacing, the order switch,
the key never shown. TT's real addresses and field names are [confirm]
until checked against TT's REST pages (ttrest/tt_rest.py).
"""

import json
import time
from urllib.parse import parse_qs

import pytest

from fake_ttrest import APP_KEY, GC, KEY, SECRET, FakeTTRest
from ttrest import orders as orders_module
from ttrest.orders import NOT_CHECKED, Orders
from ttrest.server import BridgeServer
from ttrest.tt_rest import TTError, TTRest
from tttrader.tt_bridge import BridgeClient


def _wait(check, seconds=4.0):
    end = time.time() + seconds
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    return check()


def _bridge(fake, checked=None, said=None, app_key=APP_KEY):
    rest = TTRest(app_key, 'ProdSim', base=fake.base, per_second=0)
    server = BridgeServer(rest, Orders(rest, 'TTSIM1', checked=checked),
                          port=0, account='TTSIM1', retry_sec=0.2,
                          say=(said.append if said is not None
                               else lambda _: None))
    return server.start()


@pytest.fixture
def fake():
    tt = FakeTTRest()
    yield tt
    tt.stop()


@pytest.fixture
def desk(fake):
    server = _bridge(fake)
    assert _wait(lambda: server.up), server.last_status
    client = BridgeClient(port=server.port, reply_timeout=3.0)
    assert client.initialize(), client.last_error
    yield fake, server, client
    client.shutdown()
    server.stop()


# -- the same protocol as the SDK bridge ----------------------------------

def test_the_desk_reads_prices_and_contracts_through_the_rest_bridge(desk):
    fake, server, client = desk
    assert client.hello['bridge'] == 'nexus-ttrest'
    assert client.hello['version'] == 2
    assert client.connection_info()['environment'] == 'ProdSim'
    tick = _wait(lambda: client.symbol_tick(GC['id']))
    assert (tick.bid, tick.ask) == (2650.1, 2650.3)
    assert (tick.bid_size, tick.ask_size) == (4, 6)
    contract = client.contract(GC['id'])
    assert contract['multiplier'] == 100 and contract['min_tick'] == 0.1
    assert contract['currency'] == 'USD'
    assert contract['last_trade_date'] == '20270224'
    assert contract['contract_month'] == '202702'


def test_gc_and_mgc_are_told_apart_by_their_multiplier(desk):
    fake, server, client = desk
    assert client.contract('7001')['multiplier'] == 100
    assert client.contract('7002')['multiplier'] == 10


def test_a_contract_tt_does_not_have_is_said_in_tts_words(desk):
    fake, server, client = desk
    assert client.contract('999') is None
    assert 'no instrument 999' in client.last_error


def test_history_is_not_claimed_from_rest_so_ibkr_supplies_it(desk):
    fake, server, client = desk
    assert client.call('history', key=GC['id'], timeframe_min=5,
                       start=0, end=1) is None
    assert 'no price history' in client.last_error


# -- the login, in TT's words, the key never shown ------------------------

def test_a_refused_login_reaches_a_desk_that_connects_later(fake):
    fake.refuse_login = f'AppKey {KEY} is not valid; secret {SECRET}'
    said = []
    server = _bridge(fake, said=said)
    assert _wait(lambda: any('login failed' in s for s in said))
    client = BridgeClient(port=server.port, reply_timeout=1.0)
    try:
        client.initialize()
        assert _wait(lambda: 'not valid' in (client.last_error or ''))
        everything = ' '.join(said) + ' ' + client.last_error
        assert KEY not in everything and SECRET not in everything
        assert '[key]' in everything
    finally:
        client.shutdown()
        server.stop()


def test_the_key_goes_to_tt_and_nowhere_else(desk):
    fake, server, client = desk
    _wait(lambda: client.symbol_tick(GC['id']))
    login = fake.paths('/ttid/')[0]
    assert parse_qs(login[3])['app_key'] == [APP_KEY]
    # Every other request carries the token, never the secret.
    for method, path, query, body in fake.calls[1:]:
        assert SECRET not in body and SECRET not in json.dumps(query)


def test_an_expired_login_is_renewed_once(fake):
    rest = TTRest(APP_KEY, 'ProdSim', base=fake.base, per_second=0)
    rest.login()
    fake.tokens += 1               # TT ends the login early
    assert rest.instrument(GC['id'])['con_id'] == GC['id']
    assert len(fake.paths('/ttid/')) == 2


def test_no_key_is_said_plainly():
    with pytest.raises(TTError, match='no TT_APP_KEY'):
        TTRest('', 'ProdSim', base='http://127.0.0.1:1').login()
    with pytest.raises(TTError, match='key:secret'):
        TTRest('justakey', 'ProdSim', base='http://127.0.0.1:1').login()


# -- pacing ---------------------------------------------------------------

def test_requests_are_paced_to_the_limit():
    now = [0.0]
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds
    rest = TTRest(APP_KEY, per_second=4, clock=lambda: now[0], sleep=sleep)
    for _ in range(5):
        rest._pace()
    assert now[0] == pytest.approx(1.0)        # 5 requests, 4 a second


def test_CONTROL_without_a_limit_nothing_waits():
    slept = []
    rest = TTRest(APP_KEY, per_second=0, clock=lambda: 0.0,
                  sleep=slept.append)
    for _ in range(5):
        rest._pace()
    assert slept == []


# -- orders: OFF until the REST order addresses are checked ----------------

def test_orders_are_switched_off_in_the_code_not_in_env():
    assert orders_module.ORDERS_CHECKED is False


def test_an_order_is_rejected_and_nothing_reaches_tt(desk):
    fake, server, client = desk
    row = client.call('order.submit', key=GC['id'], side='BUY', qty=1,
                      type='LIMIT', tif='IOC', price=2650.3, tag='nx1')
    assert row['state'] == 'rejected' and row['error'] == NOT_CHECKED
    assert fake.paths('/ttorder/') == []


def test_positions_and_fills_read_unknown_not_flat(desk):
    fake, server, client = desk
    assert client.call('positions') is None
    assert client.call('fills', since=0) is None
    assert client.call('order.working') is None
    assert 'not yet checked' in client.last_error
    assert fake.paths('/ttledger/') == []


def test_CONTROL_once_checked_an_order_reaches_tt(fake):
    server = _bridge(fake, checked=True)
    assert _wait(lambda: server.up), server.last_status
    client = BridgeClient(port=server.port, reply_timeout=3.0)
    try:
        assert client.initialize(), client.last_error
        row = client.call('order.submit', key=GC['id'], side='BUY', qty=1,
                          type='LIMIT', tif='IOC', price=2650.3, tag='nx1')
        assert row['state'] == 'filled' and row['filled'] == 1
        sent = json.loads(fake.paths('/ttorder/')[0][3])
        assert sent['textA'] == 'nx1' and sent['accountId'] == 'a1'
    finally:
        client.shutdown()
        server.stop()


def test_a_forbidden_login_says_the_gateways_reason_and_the_address(fake):
    # 29 Dec, on the trading PC: "TT: Forbidden (HTTP 403)" alone could not
    # tell a refused key from a wrong address.
    fake.forbid_login = True
    rest = TTRest(APP_KEY, 'ProdSim', base=fake.base, per_second=0)
    with pytest.raises(TTError) as refused:
        rest.login()
    words = str(refused.value)
    assert 'ForbiddenException' in words and 'req-42' in words
    assert 'POST /ttid/ext_prod_sim/token' in words
    assert KEY not in words and SECRET not in words
