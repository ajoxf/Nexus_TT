import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import Clock, FakeDesk, FakeTT  # noqa: E402

from nexusmirror import config as cfgmod  # noqa: E402
from nexusmirror.contracts import Mappings  # noqa: E402
from nexusmirror.mirror import Mirror  # noqa: E402
from nexusmirror.tt import OrderGate  # noqa: E402

CL_F = {'con_id': '1001', 'exchange': 'NYMEX', 'trading_class': 'CL',
        'contract_month': '202702', 'multiplier': '1000',
        'local_symbol': 'CLG7'}
CL_G = {'con_id': '1002', 'exchange': 'NYMEX', 'trading_class': 'CL',
        'contract_month': '202703', 'multiplier': '1000',
        'local_symbol': 'CLH7'}
HO = {'con_id': '2001', 'exchange': 'NYMEX', 'trading_class': 'HO',
      'contract_month': '202702', 'multiplier': '42000',
      'local_symbol': 'HOG7'}


class Rig:
    """The Mirror wired to a fake desk and fake TT, on a test clock."""

    def __init__(self, tmp_path, phase=2, account=None, pairs=None,
                 settings=None, confirm=True, start=True):
        self.tmp = tmp_path
        self.clock = Clock()
        self.desk = FakeDesk(self.clock)
        self.tt = FakeTT(self.clock, 'SIM')
        self.live = FakeTT(self.clock, 'LIVE')
        self.desk.add_pair('CLcal', CL_F, CL_G)
        self.desk.add_pair('HOCL', HO, CL_F)
        for tt in (self.tt, self.live):
            tt.add_instrument('1001', 'CL Feb27', 0.01, 1000)
            tt.add_instrument('1002', 'CL Mar27', 0.01, 1000)
            tt.add_instrument('2001', 'HO Feb27', 0.0001, 42000)
            tt.set_quote('1001', 85.00, 85.01)
            tt.set_quote('1002', 84.50, 84.52)
            tt.set_quote('2001', 2.5000, 2.5002)
        raw = {'phase': phase,
               'state_path': str(tmp_path / 'mirror_state.json'),
               'mappings_path': str(tmp_path / 'mappings.json'),
               'accounts': [dict({'name': 'main', 'tt_account': 'ORI1',
                                  'environment': 'SIM', 'multiple': 1,
                                  'max_leg_qty': 10, 'max_open': 5},
                                 **(account or {}))],
               'pairs': pairs or {'CLcal': {'follow': True,
                                            'first_leg': 'b'},
                                  'HOCL': {'follow': True,
                                           'first_leg': 'a'}}}
        raw.update(settings or {})
        self.raw = raw
        self.confirm = confirm
        if start:
            self.start()

    def start(self):
        self.cfg = cfgmod.load(raw=self.raw)
        self.mappings = Mappings(self.cfg['mappings_path'])
        self.gates = {
            'SIM': OrderGate(self.tt, cfgmod.orders_allowed(self.cfg, 'SIM')),
            'LIVE': OrderGate(self.live,
                              cfgmod.orders_allowed(self.cfg, 'LIVE'))}
        self.notes = []
        self.mirror = Mirror(self.cfg, self.desk, self.gates, self.mappings,
                             clock=self.clock, notify=self.notes.append)
        # The first read finds the contracts; the trader confirms them.
        self.mirror.step()
        self.mirror.refresh_mappings()
        if self.confirm:
            for con_id in ('1001', '1002', '2001'):
                self.mappings.confirm(con_id, self.clock())
        return self.mirror

    def restart(self):
        """A new Mirror process on the same state file and TT."""
        return self.start()

    def on(self, mode='SIM', account='main', typed=None):
        answer = self.mirror.set_mode(account, mode, typed)
        assert answer['ok'], answer
        return answer

    def run(self, sec, step=0.2):
        end = self.clock() + sec
        while self.clock() < end - 1e-9:
            self.clock.advance(step)
            self.tt.stream()
            self.live.stream()
            self.tt.match()
            self.live.match()
            self.mirror.step()
            self.tt.match()
            self.live.match()

    def copy(self, pid='REC-1', account='main'):
        return self.mirror.copies.get(f'{pid}/{account}')

    def held(self, pid='REC-1', leg='a', account='main'):
        c = self.copy(pid, account)
        return self.mirror.executor.held(c, leg)

    def pos(self, key, account='ORI1', tt=None):
        return (tt or self.tt).positions.get(account, {}).get(key, 0.0)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


@pytest.fixture
def make_rig(tmp_path):
    def make(**kw):
        return Rig(tmp_path, **kw)
    return make
