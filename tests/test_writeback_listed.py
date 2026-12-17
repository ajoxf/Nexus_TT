"""TT fills written back to the desk; phase 1's hand-trade matching;
listed spreads (direction, and used only where they trade)."""

from conftest import Rig

SPREAD = {'key': 'CL-F7G7', 'request': {'market': 'CME', 'product': 'CL',
                                        'type': 'SPREAD',
                                        'alias': 'CL Feb27-Mar27'},
          'coef': {'a': 1, 'b': -1}, 'buy_is': 'BUY'}


def test_entry_and_exit_fills_are_written_back_once(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    assert sorted(rig.desk.amended) == [('REC-1', 'a', 'entry', 85.01),
                                        ('REC-1', 'b', 'entry', 84.5)]
    rig.desk.close('REC-1')
    rig.run(3)
    rig.run(3)
    exits = [a for a in rig.desk.amended if a[2] == 'exit']
    assert sorted(exits) == [('REC-1', 'a', 'exit', 85.0),
                             ('REC-1', 'b', 'exit', 84.52)]
    assert len(rig.desk.amended) == 4


def test_phase_1_matches_hand_trades_to_the_desk(make_rig):
    rig = make_rig(phase=1)
    t0 = rig.clock()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(1.2)
    # The trader fills it by hand in TT, A in two pieces.
    rig.tt.hand_fill('1001', 'ORI1', 'BUY', 1, 85.00, t0 + 3)
    rig.tt.hand_fill('1001', 'ORI1', 'BUY', 1, 85.02, t0 + 4)
    rig.tt.hand_fill('1002', 'ORI1', 'SELL', 2, 84.50, t0 + 4)
    rig.run(6)
    assert sorted(rig.desk.amended) == [('REC-1', 'a', 'entry', 85.01),
                                        ('REC-1', 'b', 'entry', 84.5)]
    assert [s for s in rig.tt.sent if s[0] == 'order'] == []


def test_phase_1_leaves_a_fill_that_does_not_match_the_size(make_rig):
    rig = make_rig(phase=1)
    t0 = rig.clock()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(1.2)
    rig.tt.hand_fill('1001', 'ORI1', 'BUY', 1, 85.00, t0 + 3)
    rig.run(6)
    assert rig.desk.amended == []


def test_phase_1_exit_fills_after_the_desk_closes(make_rig):
    rig = make_rig(phase=1)
    t0 = rig.clock()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(1.2)
    rig.desk.close('REC-1')
    rig.run(1.2)                                # the desk's record read
    assert rig.mirror.seen['REC-1']['closed_at'] == rig.desk.closed[
        'REC-1']['closed_at']
    rig.tt.hand_fill('1001', 'ORI1', 'SELL', 1, 85.20, rig.clock() + 2)
    rig.tt.hand_fill('1002', 'ORI1', 'BUY', 1, 84.60, rig.clock() + 2)
    rig.run(6)
    exits = sorted(a for a in rig.desk.amended if a[2] == 'exit')
    assert exits == [('REC-1', 'a', 'exit', 85.2),
                     ('REC-1', 'b', 'exit', 84.6)]
    assert t0


def listed_rig(tmp_path, width=(84.49, 84.50), depth=50):
    rig = Rig(tmp_path, start=False, pairs={'CLcal': {
        'follow': True, 'listed_spread': SPREAD}})
    rig.tt.add_instrument('CL-F7G7', 'CL Feb27-Mar27', 0.01, 1000)
    rig.tt.set_quote('CL-F7G7', 0.49, 0.50, bid_qty=depth, ask_qty=depth)
    rig.tt.spread_legs['CL-F7G7'] = [('1001', 1), ('1002', -1)]
    rig.start()
    rig.mappings.confirm('CL-F7G7', rig.clock(), section='spreads')
    return rig


def test_a_listed_spread_that_trades_is_one_order(tmp_path):
    rig = listed_rig(tmp_path)
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    c = rig.copy()
    assert c['style'] == 'LISTED' and c['state'] == 'ON'
    sent = [s for s in rig.tt.sent if s[0] == 'order']
    assert len(sent) == 1 and sent[0][2:5] == ('CL-F7G7', 'BUY', 2)
    # Leg prices as TT gave them, written back.
    assert {a[1] for a in rig.desk.amended} == {'a', 'b'}


def test_listed_spread_direction(tmp_path):
    """The desk sells A / buys B: that is SELLING the TT calendar."""
    rig = listed_rig(tmp_path)
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'SELL', 1, 'BUY', 1)
    rig.run(2)
    sent = [s for s in rig.tt.sent if s[0] == 'order']
    assert sent[0][2:4] == ('CL-F7G7', 'SELL')


def test_a_thin_listed_spread_is_not_used(tmp_path):
    rig = listed_rig(tmp_path)
    rig.tt.set_quote('CL-F7G7', 0.40, 0.60)     # wider than the legs
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['style'] == 'LEGS'


def test_a_shallow_listed_spread_is_not_used(tmp_path):
    rig = listed_rig(tmp_path, depth=1)
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    assert rig.copy()['style'] == 'LEGS'


def test_an_unconfirmed_listed_spread_is_not_used(tmp_path):
    rig = Rig(tmp_path, pairs={'CLcal': {'follow': True,
                                         'listed_spread': SPREAD}})
    rig.tt.add_instrument('CL-F7G7', 'CL Feb27-Mar27', 0.01, 1000)
    rig.tt.set_quote('CL-F7G7', 0.49, 0.50)
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['style'] == 'LEGS'


def test_a_listed_spread_closes_as_one_order(tmp_path):
    rig = listed_rig(tmp_path)
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    rig.desk.close('REC-1')
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSED'
    assert rig.pos('CL-F7G7') == 0
