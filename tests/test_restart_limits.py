"""Rule 6 (never twice, across a restart), section 7 limits, and
reconciliation."""

import json


def orders(rig):
    return [s for s in rig.tt.sent if s[0] == 'order']


# -- restart ---------------------------------------------------------------

def test_a_restart_mid_hedge_resumes_and_never_doubles(rig):
    rig.on()
    rig.tt.hold.add('1001')
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(1.4)
    before = len(orders(rig))
    assert before == 2                          # first leg + hedge
    rig.restart()                               # same state file, same TT
    rig.on()
    rig.tt.hold.discard('1001')
    rig.run(3)
    assert rig.copy()['state'] == 'ON'
    assert len(orders(rig)) == before           # nothing sent twice
    assert rig.pos('1001') == 2 and rig.pos('1002') == -2


def test_a_restart_finds_every_attempt_at_tt(rig):
    """An order TT holds under the copy's tag that the state lost (a
    crash between TT's ack and the save) is found and counted - all
    attempts, not just one."""
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    c = rig.copy()
    prefix = c['prefix']
    # A second exit attempt TT holds that the state never saw.
    rig.tt.place(f'{prefix}aX7', '1001', 'ORI1', 'SELL', 1, 84.0)
    rig.restart()
    rig.run(0.4)
    c = rig.copy()
    assert any(o['tag'] == f'{prefix}aX7' and o.get('adopted')
               for o in c['orders'])
    assert c['seq'] >= 7                        # no tag is ever reused
    assert rig.mirror.executor.held(c, 'a') == 1


def test_state_is_written_before_the_order_goes_out(rig, monkeypatch):
    rig.on()
    seen = []
    real = rig.tt.place

    def place(tag, *a, **kw):
        state = json.load(open(rig.cfg['state_path']))
        seen.append(any(o['tag'] == tag for c in state['copies'].values()
                        for o in c['orders']))
        return real(tag, *a, **kw)
    monkeypatch.setattr(rig.tt, 'place', place)
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert seen and all(seen)


def test_tt_down_stops_new_copies_and_nothing_is_assumed(rig):
    rig.on()
    rig.tt.set_up(False)
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED' and 'TT' in rig.copy()['why']


# -- limits: new copies only -----------------------------------------------

def test_max_open(make_rig):
    rig = make_rig(account={'max_open': 1})
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-2')['state'] == 'SKIPPED'
    assert 'limit' in rig.copy('REC-2')['why']


def test_max_leg_qty(make_rig):
    rig = make_rig(account={'max_leg_qty': 1})
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED'
    assert orders(rig) == []


def test_max_copies_a_day(make_rig):
    rig = make_rig(account={'max_copies_day': 1})
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.desk.close('REC-1')
    rig.run(2)
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-2')['state'] == 'SKIPPED'


def test_the_daily_loss_counts_open_losses(make_rig):
    rig = make_rig(account={'daily_loss': 500})
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    # Nothing closed: the loss is all OPEN. A1 bought ~85.01; now 84.30.
    rig.tt.set_quote('1001', 84.30, 84.31)
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-2')['state'] == 'SKIPPED'
    assert 'loss limit' in rig.copy('REC-2')['why']


def test_control_a_small_open_loss_does_not_block(make_rig):
    rig = make_rig(account={'daily_loss': 5000})
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.tt.set_quote('1001', 84.30, 84.31)
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-2')['state'] == 'ON'


def test_a_margin_limit_tt_cannot_price_blocks(make_rig):
    rig = make_rig(account={'max_margin': 10000})
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED'
    assert 'cannot be judged' in rig.copy()['why']
    rig.tt.on_message({'type': 'account', 'account': 'ORI1',
                       'margin': 2000})
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-2')['state'] == 'ON'


def test_limits_never_stop_a_close(make_rig):
    rig = make_rig(account={'daily_loss': 100})
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.tt.set_quote('1001', 84.00, 84.01)      # far past the limit
    rig.desk.close('REC-1')
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSED'


# -- reconciliation -------------------------------------------------------

def test_a_tt_position_the_mirror_does_not_expect_stops_that_instrument(
        rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.tt.hand_fill('1002', 'ORI1', 'BUY', 1, 84.5, rig.clock())
    rig.run(31)
    assert rig.mirror.mismatch
    text = list(rig.mirror.mismatch.values())[0]
    assert 'TT holds 0' in text and 'expects -1' in text
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert 'mismatch' in rig.copy('REC-2')['why']
    # No automatic "fix": the hand trade is not touched.
    assert rig.pos('1002') == 0


def test_unknown_tt_positions_are_not_flat(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    del rig.tt.positions['ORI1']               # TT has not said
    rig.run(31)
    assert rig.mirror.mismatch == {}
