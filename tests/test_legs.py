"""Sections 3 and 4: never one leg; part fills as W3 / Mirror-MT5; exits
that never give up; exchange breaks."""


def orders(rig, key=None):
    return [s for s in rig.tt.sent
            if s[0] == 'order' and (key is None or s[2] == key)]


def test_the_less_liquid_leg_goes_first(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    # CLcal is set to first_leg 'b'.
    assert orders(rig)[0][2] == '1002'


def test_first_leg_by_width_when_not_set(make_rig):
    rig = make_rig(pairs={'CLcal': {'follow': True}})
    rig.tt.set_quote('1001', 85.00, 85.05)      # A is the wider
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert orders(rig)[0][2] == '1001'


def test_entry_is_a_limit_at_touch_plus_pay_up_capped(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    first = orders(rig)[0]
    # B sells: bid 84.50 less 1 tick.
    assert first[3] == 'SELL' and first[5] == 84.49


def test_a_first_leg_that_does_not_fill_is_skipped_and_nothing_hedged(rig):
    rig.on()
    rig.tt.hold.add('1002')
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(8)
    c = rig.copy()
    assert c['state'] == 'SKIPPED' and 'never chases' in c['why']
    assert orders(rig, '1001') == []
    assert ('cancel', c['orders'][0]['tag']) in rig.tt.sent


def test_never_one_leg_a_refused_hedge_unwinds(rig):
    rig.on()
    rig.tt.reject['1001'] = 'Price out of range'
    rig.desk.record('REC-1', 'CLcal', 'BUY', 2, 'SELL', 2)
    rig.run(4)
    c = rig.copy()
    assert c['state'] == 'FLAT', c
    assert 'refused the hedge' in c['why']
    assert rig.pos('1002') == 0 and rig.pos('1001') == 0
    assert any('UNWINDING' in a['text'] for a in rig.mirror.alerts)


def test_a_slow_hedge_is_repriced_then_unwound(rig):
    rig.on()
    rig.tt.hold.add('1001')
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(15)
    c = rig.copy()
    assert c['state'] == 'FLAT', c
    assert rig.pos('1002') == 0
    prices = [s[2] for s in rig.tt.sent if s[0] == 'modify']
    # Re-priced, never beyond cap + hedge_max_ticks: ask 85.01 + 2 + 4.
    assert prices and max(prices) <= 85.07 + 1e-9


def test_a_slow_hedge_that_fills_on_a_reprice_is_on(rig):
    rig.on()
    rig.tt.set_quote('1001', 85.00, 85.05)      # hedge buy cap 85.07
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.tt.hold.add('1001')
    rig.run(4)
    rig.tt.hold.discard('1001')
    rig.run(2)
    assert rig.copy()['state'] == 'ON'


def test_part_fill_on_a_ratio_pair_keeps_whole_steps_and_trims_the_rest(
        rig):
    """HO/CL 3:2, six HO wanted, four fill: one whole step (3 HO : 2 CL)
    goes on; the fourth HO is closed again at once."""
    rig.on()
    rig.tt.fill_max['2001'] = 4
    rig.desk.record('REC-1', 'HOCL', 'SELL', 6, 'BUY', 4)
    rig.run(10)
    c = rig.copy()
    assert c['state'] == 'ON', c
    assert c['steps'] == 1
    assert rig.pos('2001') == -3 and rig.pos('1001') == 2
    assert 'trimmed' in c['why']


def test_the_hedge_follows_each_part_fill_in_whole_steps(rig):
    rig.on()
    rig.tt.fill_cap['2001'] = 1                 # 1 HO at a time
    rig.desk.record('REC-1', 'HOCL', 'SELL', 6, 'BUY', 4)
    rig.run(4)
    hedges = [s[4] for s in orders(rig, '1001')]
    # Never a hedge before a whole step (3 HO) has filled, and only in
    # whole steps (2 CL).
    assert len(hedges) >= 1 and all(h % 2 == 0 for h in hedges)
    assert sum(hedges) == 4
    assert rig.copy()['state'] == 'ON' and rig.pos('1001') == 4


def test_under_the_min_matched_fraction_the_whole_copy_unwinds(make_rig):
    rig = make_rig(settings={'min_matched_fraction': 0.6})
    rig.on()
    rig.tt.fill_max['2001'] = 4                 # 1 of 2 steps = 50%
    rig.desk.record('REC-1', 'HOCL', 'SELL', 6, 'BUY', 4)
    rig.run(10)
    assert rig.copy()['state'] == 'FLAT'
    assert rig.pos('2001') == 0 and rig.pos('1001') == 0


def test_at_the_min_matched_fraction_it_stays_on(make_rig):
    rig = make_rig(settings={'min_matched_fraction': 0.5})
    rig.on()
    rig.tt.fill_max['2001'] = 4
    rig.desk.record('REC-1', 'HOCL', 'SELL', 6, 'BUY', 4)
    rig.run(10)
    assert rig.copy()['state'] == 'ON'


def test_an_exit_never_gives_up_and_says_so(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.tt.hold.add('1001')
    rig.desk.close('REC-1')
    rig.run(40)
    c = rig.copy()
    assert c['state'] == 'CLOSING'
    assert any('still working' in a['text'] for a in rig.mirror.alerts)
    assert any(s[0] == 'modify' for s in rig.tt.sent)
    rig.tt.hold.discard('1001')
    rig.run(2)
    assert rig.copy()['state'] == 'CLOSED' and rig.pos('1001') == 0


def test_an_exit_in_an_exchange_break_is_queued_and_sent_at_the_reopen(
        rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    for key in ('1001', '1002'):
        rig.tt.set_quote(key, *(85.0, 85.01) if key == '1001' else
                         (84.5, 84.52), state='CLOSED')
    n = len(orders(rig))
    rig.desk.close('REC-1')
    rig.run(5)
    assert len(orders(rig)) == n                # nothing sent while shut
    assert rig.copy()['queued']
    assert any('QUEUED' in a['text'] for a in rig.mirror.alerts)
    rig.tt.set_quote('1001', 85.0, 85.01)
    rig.tt.set_quote('1002', 84.5, 84.52)
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSED'


def test_a_refused_exit_is_said_and_tried_again(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.tt.reject['1001'] = 'Exchange: market closed'
    rig.desk.close('REC-1')
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSING'
    assert any('refused by TT: Exchange: market closed' in a['text']
               for a in rig.mirror.alerts)
    del rig.tt.reject['1001']
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSED'


def test_no_entry_while_the_market_is_shut(rig):
    rig.on()
    rig.tt.set_quote('1001', 85.0, 85.01, state='HALTED')
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED'
    assert 'halted' in rig.copy()['why']


def test_globex_daily_break_by_the_clock(rig):
    from nexusmirror.hours import market_open
    # 2027-01-14 16:30 Chicago (Thursday) = 22:30 UTC.
    assert market_open('CME', 1_799_965_800)[0] is False
    assert market_open('CME', 1_799_965_800 - 3600)[0] is True
    assert market_open('CME', 1_799_965_800, 'OPEN')[0] is True


def test_an_exit_with_a_stale_price_still_goes(rig):
    rig.on()
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    rig.tt.frozen.update({'1001', '1002'})
    rig.run(15)                                  # prices now stale
    rig.desk.close('REC-1')
    rig.run(3)
    assert rig.copy()['state'] == 'CLOSED'
    assert any('stale' in a['text'] for a in rig.mirror.alerts)


def test_no_entry_on_a_stale_price(rig):
    rig.on()
    rig.tt.frozen.update({'1001', '1002'})
    rig.run(15)
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(2)
    assert rig.copy()['state'] == 'SKIPPED'


def test_closed_on_the_desk_while_opening(rig):
    rig.on()
    rig.tt.hold.add('1001')
    rig.desk.record('REC-1', 'CLcal', 'BUY', 1, 'SELL', 1)
    rig.run(1.4)                                 # first leg on, hedge held
    rig.desk.close('REC-1')
    rig.run(1)
    rig.tt.hold.discard('1001')
    rig.run(4)
    assert rig.copy()['state'] in ('CLOSED', 'SKIPPED')
    assert rig.pos('1001') == 0 and rig.pos('1002') == 0
