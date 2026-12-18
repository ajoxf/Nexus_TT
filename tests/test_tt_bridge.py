"""The TT bridge client over a real socket (protocol version 2), and the
whole order path on top of it: TTBroker -> BridgeClient -> the wire ->
a simulated TT. Unknown reads None, never flat; TT's refusals arrive in
TT's own words."""

import time

import pytest

from fake_ttbridge import FakeTTBridge
from tttrader.models import OrderSide
from tttrader.tt_bridge import BridgeClient
from tttrader.tt_broker import TTBroker
from tttrader.tt_sim import SimTT


def _wait(check, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    return check()


@pytest.fixture
def wire(tmp_path):
    sim = SimTT()
    bridge = FakeTTBridge(sim=sim)
    client = BridgeClient(port=bridge.port, reply_timeout=2.0)
    assert client.initialize()
    broker = TTBroker(None, client, ledger_path=str(tmp_path))
    assert broker.initialize()
    gc = next(c for c in sim.contracts.values() if c['code'] == 'GC')
    key = str(gc['con_id'])
    assert broker.ensure_symbol(key)
    assert _wait(lambda: client.symbol_tick(key))
    yield sim, bridge, client, broker, key
    client.shutdown()
    bridge.stop()


def test_prices_contracts_and_the_environment_come_over_the_wire(wire):
    sim, bridge, client, broker, key = wire
    tick = client.symbol_tick(key)
    assert tick.ask > tick.bid
    assert client.feed_state(key)['state'] == 'LIVE'
    report = client.symbol_report(key)
    assert report['found'] and report['contract_size'] == 100
    assert client.connection_info()['environment'] == 'UatCert'
    assert client.is_paper() is True


def test_an_order_goes_out_fills_and_is_held_by_ticket(wire):
    sim, bridge, client, broker, key = wire
    result = broker.send_market_order(key, OrderSide.BUY, 2)
    assert result.success, result.error
    assert result.volume == 2
    assert sim.net_positions() == {key: 2.0}
    assert [r['op'] for r in bridge.received
            if r['op'].startswith('order.')][:1] == ['order.submit']
    rows = broker.positions_by_magic(key)
    assert [r['volume'] for r in rows] == [2.0]
    closed = broker.close_position_ticket(key, rows[0]['ticket'], 2,
                                          OrderSide.BUY)
    assert closed.success, closed.error
    assert sim.net_positions() == {}


def test_a_refusal_comes_back_in_tts_words(wire):
    sim, bridge, client, broker, key = wire
    sim.reject_next.append('TT: risk limit exceeded')
    result = broker.send_market_order(key, OrderSide.BUY, 1)
    assert not result.success
    assert 'risk limit exceeded' in result.error
    assert sim.net_positions() == {}


def test_a_bridge_that_does_not_answer_reads_UNKNOWN_not_flat(wire):
    sim, bridge, client, broker, key = wire
    bridge.silent.add('positions')
    client.reply_timeout = 0.2
    assert client.net_positions() is None
    assert 'did not answer positions' in client.last_error
    # CONTROL: answered, an empty book is flat.
    bridge.silent.discard('positions')
    assert client.net_positions() == {}


def test_tt_down_says_so_in_its_words_and_refuses_every_question(tmp_path):
    bridge = FakeTTBridge(up=False)
    client = BridgeClient(port=bridge.port, reply_timeout=1.0)
    try:
        assert client.initialize() is False
        assert _wait(lambda: client.last_error == 'TT: not logged in')
        assert client.feed_state('900001')['state'] == 'NO_SESSION'
        assert client.net_positions() is None
    finally:
        client.shutdown()
        bridge.stop()


def test_a_bridge_on_another_protocol_version_is_refused():
    bridge = FakeTTBridge(version=1)
    client = BridgeClient(port=bridge.port, reply_timeout=1.0)
    try:
        assert client.initialize() is False
        assert 'version 1' in client.last_error
    finally:
        client.shutdown()
        bridge.stop()


def test_no_bridge_running_is_said_with_where_it_was_looked_for():
    client = BridgeClient(port=1, reply_timeout=0.2)
    try:
        assert client.initialize() is False
        assert '127.0.0.1:1' in client.last_error
        assert client.symbol_tick('900001') is None
    finally:
        client.shutdown()
