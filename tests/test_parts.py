"""Contracts (section 5), sizing (6), the TT socket client and the order
gate, the desk client, the screen, Telegram, and where orders may come
from."""

import json
import os
import re
import socket
import threading
import time

import pytest

from conftest import CL_F, Rig
from fakes import Clock

from nexusmirror import config as cfgmod
from nexusmirror import contracts
from nexusmirror.desk import DeskClient
from nexusmirror.tt import OrderGate, SocketTTClient, TTError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# -- contracts ---------------------------------------------------------------

def found(name='CL Feb27', pv=1000, tick=0.01):
    return {'found': True, 'name': name, 'point_value': pv,
            'tick_size': tick}


def test_a_matching_contract_has_no_problem():
    assert contracts.check_leg(CL_F, found()) == []


def test_a_different_month_is_refused():
    assert 'different month' in contracts.check_leg(
        CL_F, found('CL Mar27'))[0]


def test_a_different_contract_size_is_refused():
    """GC is not MGC: one contract a different size is refused."""
    assert 'different contract' in contracts.check_leg(
        CL_F, found(pv=100))[0]


def test_no_twin_is_said():
    assert contracts.check_leg(dict(CL_F, exchange='LMEOTC'), found())


def test_an_unconfirmed_match_is_not_followed(make_rig):
    rig = make_rig(confirm=False)
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED'
    assert 'not confirmed' in rig.copy()['why']


def test_a_refused_match_cannot_be_confirmed(tmp_path):
    rig = Rig(tmp_path, start=False)
    rig.tt.add_instrument('1001', 'CL Feb27', 0.01, 100)    # wrong size
    rig.start()
    assert not rig.mappings.confirm('1001', 0)['ok']
    assert not rig.mappings.usable('1001')[0]


def test_a_roll_is_a_new_mapping_confirmed_again(rig):
    assert rig.mappings.usable('1001')[0]
    rig.tt.add_instrument('1001', 'CL Feb27 (new)', 0.01, 1000)
    rig.mirror.refresh_mappings()
    assert not rig.mappings.leg('1001')['confirmed']


def test_an_environment_with_no_answer_keeps_the_confirmation(rig):
    del rig.live.instruments['1001']
    rig.mirror.refresh_mappings()
    assert rig.mappings.usable('1001')[0]


def test_sizes_round_down_and_never_change_the_ratio():
    assert contracts.sizes({'a': 3, 'b': 2}, 2) == ({'a': 6, 'b': 4}, None)
    size, why = contracts.sizes({'a': 3, 'b': 2}, 1.5)
    assert size is None and 'hedge ratio' in why
    assert contracts.sizes({'a': 1, 'b': 1}, 0.5)[0] is None
    assert contracts.sizes({'a': 1.5, 'b': 1}, 1)[0] is None


def test_the_ratio_broken_by_rounding_is_skipped(make_rig):
    rig = make_rig(account={'multiple': 1.5})
    rig.on()
    rig.desk.record('REC-1', 'HOCL', 'SELL', 3, 'BUY', 2)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED'
    assert 'hedge ratio' in rig.copy()['why']


def test_ticks():
    assert contracts.worse(85.0, 2, 0.01, 'BUY') == 85.02
    assert contracts.worse(85.0, 2, 0.01, 'SELL') == 84.98
    assert contracts.beyond(85.03, 85.02, 'BUY')
    assert not contracts.beyond(85.01, 85.02, 'BUY')


# -- config and the gate ---------------------------------------------------

def test_orders_allowed_by_phase():
    def allowed(phase, env):
        return cfgmod.orders_allowed(cfgmod.load(raw={'phase': phase}), env)
    assert not allowed(1, 'SIM') and not allowed(1, 'LIVE')
    assert allowed(2, 'SIM') and not allowed(3, 'LIVE')
    assert allowed(4, 'LIVE')


def test_an_unknown_setting_is_refused():
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load(raw={'pahse': 2})


def test_the_gate_closes_every_order_in_phase_1():
    clock = Clock()
    from fakes import FakeTT
    tt = FakeTT(clock)
    gate = OrderGate(tt, allowed=False)
    with pytest.raises(TTError):
        gate.place('T1', '1001', 'A', 'BUY', 1, 85.0)
    with pytest.raises(TTError):
        gate.modify('T1', 85.0)
    assert tt.sent == []
    assert gate.quote('x') is None                # reads pass through


# -- the TT socket client against a fake service ---------------------------

class FakeService:
    """A TCP server speaking the protocol, like ttservice/Program.cs."""

    def __init__(self):
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.got = []
        self.conn = None
        threading.Thread(target=self.serve, daemon=True).start()

    def send(self, msg):
        self.conn.sendall((json.dumps(msg) + '\n').encode())

    def serve(self):
        self.conn, _ = self.server.accept()
        self.send({'type': 'hello', 'service': 'nexus-ttservice',
                   'version': 1, 'environment': 'ProdSim', 'orders': True})
        self.send({'type': 'status', 'state': 'UP', 'text': 'TT is up'})
        for line in self.conn.makefile('rb'):
            msg = json.loads(line)
            self.got.append(msg)
            if msg['op'] == 'order':
                self.send({'type': 'order', 'tag': msg['tag'],
                           'order_id': 'X1', 'key': msg['key'],
                           'account': msg['account'], 'side': msg['side'],
                           'qty': msg['qty'], 'price': msg['price'],
                           'filled': 0, 'state': 'WORKING'})
                self.send({'type': 'fill', 'fill_id': 'f1',
                           'tag': msg['tag'], 'key': msg['key'],
                           'account': msg['account'], 'side': msg['side'],
                           'qty': 1, 'price': 85.01, 'at': 1.0})
                self.send({'type': 'fill', 'fill_id': 'f1',   # repeated
                           'tag': msg['tag'], 'key': msg['key'],
                           'account': msg['account'], 'side': msg['side'],
                           'qty': 1, 'price': 85.01, 'at': 1.0})


def wait(cond, sec=3.0):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_the_socket_client_speaks_the_protocol():
    svc = FakeService()
    client = SocketTTClient('SIM', '127.0.0.1', svc.port)
    try:
        assert wait(lambda: client.is_up()[0])
        assert client.hello['version'] == 1
        client.lookup('1001', {'market': 'CME', 'product': 'CL',
                               'type': 'FUT', 'alias': 'CL Feb27'})
        client.place('NXabc-aE1', '1001', 'ORI1', 'BUY', 2, 85.02)
        assert wait(lambda: (client.order('NXabc-aE1') or {}).get(
            'filled') == 1)
        row = client.order('NXabc-aE1')
        assert row['state'] == 'WORKING' and row['avg_price'] == 85.01
        assert [m['op'] for m in svc.got][:2] == ['lookup', 'order']
        assert client.orders_like('NXabc-')[0]['tag'] == 'NXabc-aE1'
        with pytest.raises(TTError):
            client.place('NXabc-aE1', '1001', 'ORI1', 'BUY', 2, 85.02)
    finally:
        client.stop()


def test_the_socket_client_with_no_service_refuses_orders():
    client = SocketTTClient('SIM', '127.0.0.1', 1, start=False)
    assert not client.is_up()[0]
    with pytest.raises(TTError):
        client.place('T', '1001', 'A', 'BUY', 1, 85.0)


# -- the desk client --------------------------------------------------------

class Response:
    def __init__(self, code, body):
        self.status_code, self.body = code, body

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class Session:
    def __init__(self, routes):
        self.routes, self.posted = routes, []

    def get(self, url, timeout):
        for path, answer in self.routes.items():
            if url.endswith(path):
                return answer
        return Response(404, {'ok': False})

    def post(self, url, json, timeout):
        self.posted.append((url, json))
        return Response(200, {'ok': True, 'id': 'c1'})


def test_the_desk_client_reads_closed_only_from_a_close_record():
    session = Session({
        '/api/position/R1': Response(200, {'ok': True, 'position': {
            'position_id': 'R1', 'closed_at': 5.0}}),
        '/api/position/R2': Response(200, {'ok': True, 'position': {
            'position_id': 'R2', 'closed_at': None}}),
        '/api/position/R3': Response(503, {'ok': False}),
        '/api/position/R4': Response(200, ValueError('garbled'))})
    desk = DeskClient('http://127.0.0.1:8010', session=session)
    assert desk.position('R1')[0] == 'closed'
    assert desk.position('R2')[0] == 'open'
    assert desk.position('R3')[0] == 'unknown'
    assert desk.position('R4')[0] == 'unknown'
    assert desk.position('R5')[0] == 'unknown'


def test_the_desk_client_writes_a_tt_fill_as_the_desk_command():
    session = Session({})
    desk = DeskClient('http://127.0.0.1:8010', session=session)
    assert desk.amend_fill('R1', 'a', 'entry', 85.01)['ok']
    url, body = session.posted[0]
    assert url.endswith('/api/command')
    assert body == {'kind': 'amend_fill', 'payload': {
        'position_id': 'R1', 'leg': 'a', 'which': 'entry',
        'price': 85.01}}


def test_the_desk_book_from_a_status():
    from nexusmirror.desk import book
    status = {'engine': 'up', 'pairs': {'P': {
        'meta_a': {'con_id': 11}, 'meta_b': {'con_id': 22},
        'positions': [{'position_id': 'R1', 'opened_at': 1.0,
                       'leg_a': {'symbol': '11', 'side': 'BUY',
                                 'volume': 2},
                       'leg_b': {'symbol': '22*42', 'side': 'SELL',
                                 'volume': 1}}]}}}
    b = book(status)
    assert b['R1']['legs']['a']['con_id'] == '11'
    assert b['R1']['legs']['b']['scale'] == 42.0
    assert book({'engine': 'down'}) is None
    assert book({'engine': 'up'}) is None


# -- the screen ---------------------------------------------------------------

def test_the_screen(rig):
    from nexusmirror.webapp import create_app
    app = create_app(rig.mirror).test_client()
    assert b'NEXUS TT MIRROR' in app.get('/').data
    state = app.get('/api/state').get_json()
    assert state['phase'] == 2 and state['accounts'][0]['mode'] == 'OFF'
    assert app.post('/api/mode', json={'account': 'main',
                                       'mode': 'SIM'}).get_json()['ok']
    r = app.post('/api/flatten', json={'confirm': 'yes'})
    assert r.status_code == 400 and not rig.mirror.killed
    assert app.post('/api/flatten', json={'confirm': 'FLATTEN'}
                    ).get_json()['ok']
    assert rig.mirror.killed


def test_no_route_opens_a_trade():
    src = open(os.path.join(ROOT, 'nexusmirror', 'webapp.py')).read()
    routes = re.findall(r"@app\.(?:get|post)\('([^']+)'", src)
    assert set(routes) == {'/', '/api/state', '/api/mode', '/api/follow',
                           '/api/confirm', '/api/kill', '/api/unkill',
                           '/api/flatten'}


# -- Telegram -----------------------------------------------------------------

class TGSession:
    def __init__(self):
        self.calls = []

    def post(self, url, json, timeout):
        self.calls.append((url.rsplit('/', 1)[1], json))
        return Response(200, {'ok': True, 'result': []})


def test_telegram_switches_off_and_never_opens(rig):
    from nexusmirror.telegram import Telegram
    rig.on()
    tg = Telegram('TOKEN', 42, [], rig.mirror, session=TGSession())
    assert tg.handle({'message': {'chat': {'id': 7},
                                  'text': '/mirror_off'}}) is None
    assert rig.mirror.modes['main'] == 'SIM'    # a stranger: nothing
    reply = tg.handle({'message': {'chat': {'id': 42},
                                   'text': '/mirror_off'}})
    assert 'OFF' in reply
    assert rig.mirror.modes['main'] == 'OFF' and rig.mirror.killed
    reply = tg.handle({'message': {'chat': {'id': 42}, 'text': '/buy CL'}})
    assert 'Nothing here opens a trade' in reply


# -- where orders may come from ---------------------------------------------

def test_only_the_executor_sends_orders():
    """place / modify / cancel are called in executor.py and nowhere else
    in the Mirror (tt.py defines them)."""
    folder = os.path.join(ROOT, 'nexusmirror')
    for name in os.listdir(folder):
        if not name.endswith('.py') or name in ('executor.py', 'tt.py'):
            continue
        src = open(os.path.join(folder, name)).read()
        assert not re.search(r'\.(place|modify|cancel)\(', src), name


def test_no_secret_in_the_repository():
    for path in ('config.example.json', 'ttservice/README.md',
                 'ttservice/Program.cs'):
        src = open(os.path.join(ROOT, path)).read()
        assert not re.search(r'TT_ORDER_APP_KEY\s*=\s*[0-9a-f]{8}', src)
