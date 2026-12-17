"""The Mirror's screen on fake TT and a fake desk, for a look at it.

    python tools/demo_screen.py [port]

Nothing real is touched: the desk, TT and the clock are the test fakes.
"""

import os
import sys
import tempfile
import threading
import pathlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'tests'))

from conftest import Rig  # noqa: E402

from nexusmirror.webapp import create_app  # noqa: E402


def scene():
    rig = Rig(pathlib.Path(tempfile.mkdtemp()), phase=3,
              account={'daily_loss': 5000, 'max_margin': None})
    rig.on()
    # REC-1: a calendar, on.
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    # REC-2: HO/CL 3:2, the HO leg part-fills 4 of 6: on at 1 step, the
    # extra HO contract trimmed off.
    rig.tt.fill_max['2001'] = 4
    rig.desk.record('REC-2', 'HOCL', 'SELL', 6, 'BUY', 4)
    rig.run(8)
    rig.tt.fill_max.pop('2001', None)
    rig.run(3)
    # REC-3: closed on the desk, closed in TT.
    rig.desk.record('REC-3', 'CLcal', 'SELL', 1, 'BUY', 1)
    rig.run(2)
    rig.tt.set_quote('1001', 85.10, 85.11)
    rig.desk.close('REC-3', 'target')
    rig.run(2)
    # REC-4: first seen too late.
    rig.desk.record('REC-4', 'CLcal', 'BUY', 1, 'SELL', 1,
                    at=rig.clock() - 45)
    rig.run(2)
    # REC-5: missing from the book with no close record: held.
    rig.desk.record('REC-5', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.desk.hidden.add('REC-5')
    rig.desk.records_down = True
    rig.run(2)
    return rig


def setup_scene():
    """What the trader sees first: TT's matches to confirm, one refused
    (a contract of a different size), a LIVE account waiting for its
    typed go-ahead."""
    rig = Rig(pathlib.Path(tempfile.mkdtemp()), phase=4, confirm=False,
              start=False, account={'name': 'orient-live',
                                    'tt_account': 'ORI-L1',
                                    'environment': 'LIVE'})
    rig.raw['accounts'].insert(0, {'name': 'orient-sim',
                                   'tt_account': 'ORI-S1',
                                   'environment': 'SIM'})
    for tt in (rig.tt, rig.live):
        tt.add_instrument('2001', 'HO Feb27', 0.0001, 4200)   # wrong size
    rig.start()
    rig.mappings.confirm('1001', rig.clock())
    rig.on('SIM', account='orient-sim')
    rig.run(2)
    return rig


if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8030
    rig = setup_scene() if 'setup' in sys.argv[2:] else scene()
    app = create_app(rig.mirror)
    app.run(host='127.0.0.1', port=port)
