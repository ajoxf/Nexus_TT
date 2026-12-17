"""Section 2: following the desk's positions - and closing ONLY on the
desk's own close record."""

from conftest import Rig


def orders(rig, tt=None):
    return [s for s in (tt or rig.tt).sent if s[0] == 'order']


def test_a_fresh_position_is_copied(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['state'] == 'ON'
    assert rig.pos('1001') == 1 and rig.pos('1002') == -1


def test_never_late(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1,
                    at=rig.clock() - 25)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED'
    assert 'late' in rig.copy()['why']
    assert orders(rig) == []


def test_late_window_is_a_setting(make_rig):
    rig = make_rig(settings={'open_window_sec': 60})
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1,
                    at=rig.clock() - 25)
    rig.run(2)
    assert rig.copy()['state'] == 'ON'


def test_closed_on_the_desk_closes_the_copy(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    rig.desk.close('REC-1', 'stop')
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSED'
    assert rig.pos('1001') == 0 and rig.pos('1002') == 0


def test_missing_from_the_book_never_closes(rig):
    """The fix over W3: absence is not a close."""
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(2)
    rig.desk.hidden.add('REC-1')          # gone from the book...
    rig.desk.records_down = True          # ...and no record either way
    rig.run(10)
    assert rig.copy()['state'] == 'ON'
    assert rig.pos('1001') == 2
    assert rig.mirror.suspect
    assert any('HELD' in a['text'] for a in rig.mirror.alerts)
    # Control: the desk's record now says closed - it closes.
    rig.desk.records_down = False
    rig.desk.close('REC-1')
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSED'
    assert rig.pos('1001') == 0


def test_an_empty_book_closes_nothing(rig):
    rig.on()
    for n in (1, 2):
        rig.desk.record(f'REC-{n}', 'CLcal', 'BUY', 1, 'SELL', 1)
        rig.run(2)
    # The desk answers, running, with an empty book (restart, a database
    # still loading): nothing is closed, and the book is suspect.
    rig.desk.hidden.update({'REC-1', 'REC-2'})
    rig.desk.records_down = True
    rig.run(5)
    assert all(rig.copy(f'REC-{n}')['state'] == 'ON' for n in (1, 2))
    assert 'missing' in rig.mirror.suspect
    # ...and no new copy while it is suspect.
    rig.desk.record('REC-3', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-3')['state'] == 'SKIPPED'
    assert 'suspect' in rig.copy('REC-3')['why']


def test_desk_unreachable_holds_copies_and_stops_new(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.desk.down = True
    rig.run(15)
    assert rig.copy()['state'] == 'ON'
    assert any('desk unreachable' in a['text'] for a in rig.mirror.alerts)
    # Back, with the close on record: closed.
    rig.desk.down = False
    rig.desk.close('REC-1')
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSED'


def test_engine_down_is_not_an_empty_book(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.desk.engine = 'down'
    rig.run(5)
    assert rig.copy()['state'] == 'ON'
    assert rig.mirror.missing == {}


def test_off_stops_new_copies_and_still_closes(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.mirror.set_mode('main', 'OFF')
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-2')['state'] == 'SKIPPED'
    rig.desk.close('REC-1')
    rig.run(3)
    assert rig.copy('REC-1')['state'] == 'CLOSED'


def test_a_pair_switched_off_still_closes(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.mirror.set_follow('CLcal', False)
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-2') is None          # not followed: not copied
    rig.desk.close('REC-1')
    rig.run(3)
    assert rig.copy('REC-1')['state'] == 'CLOSED'


def test_every_account_starts_off(rig):
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED'
    assert 'OFF' in rig.copy()['why']


def test_kill_stops_new_and_flatten_closes_all(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.mirror.kill()
    rig.desk.record('REC-2', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy('REC-2')['state'] == 'SKIPPED'
    assert rig.copy('REC-1')['state'] == 'ON'
    rig.mirror.flatten_all()
    rig.run(3)
    assert rig.copy('REC-1')['state'] == 'CLOSED'
    assert rig.pos('1001') == 0
    # The desk's later close of a flattened copy does nothing more.
    n = len(orders(rig))
    rig.desk.close('REC-1')
    rig.run(3)
    assert len(orders(rig)) == n


def test_part_close_on_the_desk_comes_down_in_whole_steps(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 4, 'SELL', 4)
    rig.run(2)
    rig.desk.part_close('REC-1', 2, 2)
    rig.run(3)
    c = rig.copy()
    assert c['state'] == 'ON'
    assert rig.pos('1001') == 2 and rig.pos('1002') == -2


def test_a_part_close_that_cannot_split_closes_the_whole_copy(rig):
    rig.on()
    rig.desk.record('REC-2', 'HOCL', 'SELL', 3, 'BUY', 2)
    rig.run(3)
    assert rig.copy('REC-2')['state'] == 'ON'
    # Half of one 3:2 step cannot be held in whole contracts.
    rig.desk.part_close('REC-2', 1.5, 1)
    rig.run(3)
    assert rig.copy('REC-2')['state'] == 'CLOSED'
    assert rig.pos('2001') == 0 and rig.pos('1001') == 0


def test_phase_1_sends_nothing(make_rig):
    rig = make_rig(phase=1)
    answer = rig.mirror.set_mode('main', 'SIM')
    assert not answer['ok']
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(3)
    assert orders(rig) == []


def test_live_needs_phase_4_and_the_typed_go_ahead(make_rig):
    rig = make_rig(phase=3, account={'environment': 'LIVE'})
    assert not rig.mirror.set_mode('main', 'LIVE', 'LIVE main')['ok']
    rig = make_rig(phase=4, account={'environment': 'LIVE'})
    assert not rig.mirror.set_mode('main', 'LIVE', 'live')['ok']
    assert not rig.mirror.set_mode('main', 'SIM')['ok']
    assert rig.mirror.set_mode('main', 'LIVE', 'LIVE main')['ok']
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['state'] == 'ON'
    assert orders(rig) == [] and len(orders(rig, rig.live)) == 2


def test_live_is_off_again_after_a_restart(make_rig):
    rig = make_rig(phase=4, account={'environment': 'LIVE'})
    rig.on('LIVE', typed='LIVE main')
    rig.restart()
    assert rig.mirror.modes['main'] == 'OFF'


def test_several_accounts_each_with_its_multiple(tmp_path):
    rig = Rig(tmp_path, start=False)
    rig.raw['accounts'].append({'name': 'client2', 'tt_account': 'ORI2',
                                'environment': 'SIM', 'multiple': 3,
                                'max_leg_qty': 10})
    rig.start()
    rig.on()
    rig.on(account='client2')
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.pos('1001', 'ORI1') == 1 and rig.pos('1001', 'ORI2') == 3
