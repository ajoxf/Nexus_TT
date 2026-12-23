"""NEXUS IB's IBKR module (`ib_feed.py`, the same file) against
`fake_ib.py`. NEXUS TT uses it for HISTORY ONLY, where TT has none (see
`ib_history.py`), but the file is NEXUS IB's and so are these tests:
read-only connection, IBKR's words for each code, reconnect, contract
months and paced history - each with a control."""

import datetime
import time

import pytest

from fake_ib import FakeGateway, FakeIB, gateway_feed
from tttrader import ib_feed

GC, SI, CL, HO, OLD = 1001, 1002, 2001, 2002, 9999


def wait_for(predicate, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


@pytest.fixture
def gateway():
    gw = FakeGateway()
    gw.add_future(GC, 'GC', 'GCG7', 'COMEX', 100, 0.10, '20270224')
    gw.add_future(SI, 'SI', 'SIH7', 'COMEX', 5000, 0.005, '20270326')
    gw.add_future(CL, 'CL', 'CLF7', 'NYMEX', 1000, 0.01, '20261218')
    gw.add_future(HO, 'HO', 'HOF7', 'NYMEX', 42000, 0.0001, '20261231')
    gw.add_future(OLD, 'GC', 'GCZ5', 'COMEX', 100, 0.10, '20251229')
    gw.quote(GC, 2650.0, 2650.1)
    gw.quote(SI, 31.200, 31.205)
    return gw


@pytest.fixture
def feed(gateway):
    f = gateway_feed(gateway)
    yield f
    f.shutdown()


# -- connection -------------------------------------------------------------

def test_it_connects_READ_ONLY_and_asks_for_real_time_data(gateway, feed):
    assert feed.is_alive()
    args = gateway.clients[0].connect_args
    assert args['readonly'] is True
    # Nothing about orders or positions is fetched at start.
    assert args['fetchFields'].value == 0
    assert ('reqMarketDataType', 1) in gateway.calls


def test_what_answered_is_said(feed):
    info = feed.connection_info()
    assert info['app'] == 'GATEWAY' and info['port'] == 4001
    assert info['server_version'] == 176
    assert info['paper'] is False and info['read_only'] is True


def test_a_paper_account_is_said_to_be_paper():
    gw = FakeGateway(port=4002, accounts=('DU1234567',))
    f = gateway_feed(gw)
    try:
        assert f.connection_info()['paper'] is True
        assert f.connection_info()['app'] == 'GATEWAY'
    finally:
        f.shutdown()


def test_nothing_on_the_port_is_a_refusal_in_words_not_a_crash():
    gw = FakeGateway(port=4001)
    f = gateway_feed(gw, port=7496)
    try:
        assert not f.is_alive()
        assert '7496' in f.last_error
    finally:
        f.shutdown()


# -- live prices ------------------------------------------------------------

def test_both_sides_and_the_sizes_are_read(feed):
    tick = feed.symbol_tick(str(GC))
    assert (tick.bid, tick.ask) == (2650.0, 2650.1)
    assert tick.bid_size == 5.0 and tick.ask_size == 7.0
    assert feed.feed_state(str(GC))['state'] == 'LIVE'


def test_an_unchanged_price_on_a_live_line_is_LIVE_not_stale(gateway):
    now = [1000.0]
    f = gateway_feed(gateway, clock=lambda: now[0])
    try:
        assert f.symbol_tick(str(GC))
        now[0] += 42
        assert f.symbol_tick(str(GC))
        state = f.feed_state(str(GC))
        assert state['state'] == 'LIVE'
        assert state['text'] == 'LIVE · unchanged 42s'
        # CONTROL: a moving price is plain LIVE.
        gateway.quote(GC, 2650.1, 2650.2)
        assert wait_for(lambda: f.symbol_tick(str(GC)).bid == 2650.1)
        assert f.feed_state(str(GC))['text'] == 'LIVE'
    finally:
        f.shutdown()


# -- IBKR's codes, each with a control -----------------------------------------

@pytest.mark.parametrize('code', [354, 10090])
def test_a_missing_subscription_is_REFUSED_in_ibkrs_words(gateway, code):
    gateway.refuse('NYMEX', code)
    gateway.quote(CL, 71.40, 71.41)
    f = gateway_feed(gateway)
    try:
        assert f.symbol_tick(str(CL)) is None
        assert wait_for(lambda: f.feed_state(str(CL))['state'] == 'REFUSED')
        state = f.feed_state(str(CL))
        assert state['code'] == code
        assert 'subscription missing for NYMEX' in state['text']
        assert 'Client Portal' in state['text']
        # CONTROL: a subscribed exchange on the same connection is LIVE.
        assert f.symbol_tick(str(GC)) is not None
        assert f.feed_state(str(GC))['state'] == 'LIVE'
    finally:
        f.shutdown()


def test_a_contract_ibkr_does_not_know_is_NO_SUCH_CONTRACT(feed):
    assert feed.symbol_tick('424242') is None
    state = feed.feed_state('424242')
    assert state['state'] == 'NO_SUCH_CONTRACT'
    assert feed.symbol_report('424242')['found'] is False
    # CONTROL
    assert feed.symbol_report(str(GC))['found'] is True


def test_delayed_data_offered_is_REFUSED_and_never_used(gateway):
    gateway.delayed(GC)
    f = gateway_feed(gateway)
    try:
        f.symbol_tick(str(GC))
        assert wait_for(lambda: f.feed_state(str(GC))['state'] == 'REFUSED')
        assert f.feed_state(str(GC))['code'] == 10167
        assert 'DELAYED' in f.feed_state(str(GC))['text'].upper()
        # The price IBKR did send is NOT used.
        assert f.symbol_tick(str(GC)) is None
        # CONTROL: a real-time leg is used.
        assert f.symbol_tick(str(SI)) is not None
    finally:
        f.shutdown()


def test_no_bid_and_no_ask_is_EMPTY_after_a_while(gateway):
    now = [1000.0]
    f = gateway_feed(gateway, clock=lambda: now[0])
    try:
        assert f.symbol_tick(str(HO)) is None          # nobody quoting
        # CONTROL: just subscribed, it is still WAITING, not EMPTY.
        assert f.feed_state(str(HO))['state'] == 'WAITING'
        now[0] += ib_feed.EMPTY_AFTER_SEC + 1
        state = f.feed_state(str(HO))
        assert state['state'] == 'EMPTY'
        assert 'nobody is quoting it' in state['text']
    finally:
        f.shutdown()


@pytest.mark.parametrize('code', [1100, 2110])
def test_a_lost_connection_is_NO_SESSION(gateway, feed, code):
    assert feed.feed_state(str(GC))['state'] in ('LIVE', 'WAITING')
    feed.symbol_tick(str(GC))
    assert feed.feed_state(str(GC))['state'] == 'LIVE'      # CONTROL
    gateway.drop(code)
    assert wait_for(lambda: feed.feed_state(str(GC))['state'] ==
                    'NO_SESSION')
    assert feed.symbol_tick(str(GC)) is None
    assert 'not connected' in feed.feed_state(str(GC))['text'] or \
        'disconnected' in feed.feed_state(str(GC))['text']


# -- connection life ----------------------------------------------------------

def test_it_rides_through_a_restart_and_subscribes_again(gateway, feed):
    assert feed.symbol_tick(str(GC))
    before = sum(1 for c in gateway.calls if c[0] == 'reqMktData')
    gateway.drop()
    assert wait_for(lambda: not feed.is_alive())
    gateway.restore()
    assert wait_for(feed.is_alive, timeout=5)
    # Every wanted line was requested again, with no restart of ours.
    assert wait_for(lambda: sum(1 for c in gateway.calls
                                if c[0] == 'reqMktData') > before)
    gateway.quote(GC, 2651.0, 2651.1)
    assert wait_for(lambda: (feed.symbol_tick(str(GC)) or
                             type('x', (), {'bid': None})).bid == 2651.0)
    assert feed.feed_state(str(GC))['state'] == 'LIVE'


def test_the_lines_in_use_are_counted(feed):
    for con_id in (GC, SI, HO):
        feed.symbol_tick(str(con_id))
    used, limit = feed.line_count()
    assert used == 3 and limit == 100


# -- contracts ------------------------------------------------------------------

def test_every_listed_month_sorted_by_expiry_and_no_expired_one(feed):
    rows, why = feed.contract_months('GC', 'COMEX')
    assert why is None
    assert [r['local_symbol'] for r in rows] == ['GCG7']       # GCZ5 gone
    row = rows[0]
    assert row['trading_class'] == 'GC' and row['multiplier'] == '100'
    assert row['days_left'] is not None


def test_the_report_is_in_whole_contracts_with_the_tick_value(feed):
    report = feed.symbol_report(str(CL))
    assert report['contract_size'] == 1000.0
    assert report['tick_value'] == pytest.approx(10.0)
    assert (report['volume_min'], report['volume_step']) == (1.0, 1.0)
    assert report['local_symbol'] == 'CLF7'
    assert report['exchange'] == 'NYMEX'


# -- history --------------------------------------------------------------------

def _bars(n, start=1_800_000_000, step=900, base=10.0):
    return [{'date': start + i * step, 'open': base + i, 'high': base + i,
             'low': base + i, 'close': base + i, 'volume': 1}
            for i in range(n)]


def test_history_is_the_MIDPOINT_and_says_so(gateway, feed):
    gateway.bars[GC] = _bars(5)
    bars = feed.rates(str(GC), 15, 5)
    assert [b['close'] for b in bars] == [10, 11, 12, 13, 14]
    assert feed.history_source[str(GC)] == 'MIDPOINT'


def test_history_falls_back_to_BID_ASK_and_says_so(gateway, feed):
    gateway.no_midpoint.add(GC)
    gateway.bars[GC] = [{'date': 1_800_000_000, 'open': 10.0, 'high': 12.0,
                         'low': 9.0, 'close': 11.0, 'volume': 0}]
    bars = feed.rates(str(GC), 15, 1)
    # BID_ASK: open is the bid, close the ask - the mid is their average.
    assert bars[0]['close'] == pytest.approx(10.5)
    assert feed.history_source[str(GC)] == 'BID_ASK'
    # CONTROL: whatToShow asked was MIDPOINT first.
    whats = [c[3] for c in gateway.history_calls]
    assert whats[:2] == ['MIDPOINT', 'BID_ASK']


def test_a_pacing_violation_waits_and_says_so_never_fails():
    pacer = ib_feed.Pacer(burst=2, burst_sec=2.0, window=100,
                          clock=lambda: 50.0)
    pacer.mark()
    assert pacer.wait() == 0                          # CONTROL: room left
    pacer.mark()
    assert pacer.wait() > 0                           # the burst is spent
    pacer.violated(15.0)
    assert pacer.wait() >= 15.0


def test_a_pacing_message_from_ibkr_waits_and_asks_again(gateway, feed):
    feed.pacer.violation_sec = 0.3
    notes = []
    real = feed.pacer.wait

    def watched():
        pause = real()
        notes.append(feed.pacing_note)
        return pause
    feed.pacer.wait = watched
    gateway.pacing_next = 1
    gateway.bars[GC] = _bars(3)
    bars = feed.rates(str(GC), 15, 3)
    # It never failed: it waited, said so, and asked the SAME again.
    assert [b['close'] for b in bars] == [10, 11, 12]
    assert feed.pacer.violations == 1
    assert 'IBKR pacing — waiting' in notes
    assert [c[3] for c in gateway.history_calls] == ['MIDPOINT', 'MIDPOINT']
    assert feed.pacing_note is None
    assert feed.history_source[str(GC)] == 'MIDPOINT'


# -- the desk on it ----------------------------------------------------------------

def test_the_fake_has_no_order_methods_to_reach_for():
    """If the feed ever reached for an order call it would fail here as
    well as in test_no_order_path."""
    for name in ('placeOrder', 'cancelOrder', 'reqGlobalCancel',
                 'reqOpenOrders', 'reqPositions'):
        assert not hasattr(FakeIB, name)


def _coordinator_with_lines(tmp_path, used, limit=100):
    from types import SimpleNamespace
    from tttrader.config import TraderConfig
    from tttrader.coordinator import Coordinator
    leg = SimpleNamespace(ping=lambda: True, line_count=lambda: (used, limit))
    config = TraderConfig()
    config.accounts = {'ibkr': object()}
    return Coordinator(config, {'ibkr': leg},
                       status_path=str(tmp_path / 's.json'),
                       sleep=lambda s: None)


def test_a_calendar_combo_is_quoted_beside_the_outrights_implied_spread(
        gateway):
    """tools/bag_check.py's reading: IBKR's BAG quote, and what the two
    outrights imply - for the trader to compare with TT Pro's listed
    spread before a calendar is ever one instrument."""
    gateway.add_future(2011, 'CL', 'CLG7', 'NYMEX', 1000, 0.01, '20270120')
    gateway.add_future(2012, 'CL', 'CLH7', 'NYMEX', 1000, 0.01, '20270220')
    gateway.quote(2011, 71.50, 71.51)
    gateway.quote(2012, 71.60, 71.62)
    gateway.combo_prices[(2011, 2012)] = (-0.11, -0.10)
    f = gateway_feed(gateway)
    try:
        q = f.combo_tick(2011, 2012, wait=0.1)
        assert q['ok']
        assert (q['combo_bid'], q['combo_ask']) == (-0.11, -0.10)
        # Implied from the outrights: front bid - back ask, front ask -
        # back bid - wider than the listed book.
        assert q['implied_bid'] == pytest.approx(71.50 - 71.62)
        assert q['implied_ask'] == pytest.approx(71.51 - 71.60)
        bag = [c for c in gateway.calls if c[:2] == ('reqMktData', 'BAG')]
        assert bag and bag[0][2] == (2011, 2012)
    finally:
        f.shutdown()


# -- what a live Gateway taught us -------------------------------------------------

def test_a_long_history_is_asked_for_in_week_pieces_and_joined(gateway,
                                                              feed):
    """A 44-day request of 15-minute bars timed out again and again on
    the trading PC's Gateway. It is asked for a week at a time, each
    piece ending where the next one began, and joined without a bar
    twice."""
    gateway.honour_duration = True
    start = 1_800_000_000
    gateway.bars[CL] = [{'date': start + i * 900, 'open': 70.0 + i,
                         'high': 70.0 + i, 'low': 70.0 + i,
                         'close': 70.0 + i, 'volume': 1}
                        for i in range(30 * 96)]          # 30 days
    bars = feed.rates(str(CL), 15, 30 * 92)
    durations = [c[1] for c in gateway.history_calls if c[0] == CL]
    assert durations and all(d == '7 D' for d in durations), durations
    assert len(durations) >= 4
    times = [b['time'] for b in bars]
    assert times == sorted(times) and len(times) == len(set(times))
    assert times[-1] == gateway.bars[CL][-1]['date']
    assert len(bars) > 7 * 96                 # more than one piece's worth


def test_CONTROL_a_short_history_is_one_request(gateway, feed):
    gateway.bars[CL] = _bars(20)
    feed.rates(str(CL), 15, 20)
    assert len([c for c in gateway.history_calls if c[0] == CL]) == 1


def test_listing_months_asks_liquidity_of_the_near_ones_only(gateway, feed):
    """Asking all 120-odd CL months at once got "Error 101 Max number of
    tickers has been reached" for most of them on a live Gateway, in a
    line limit the engine's prices share. The near months are asked;
    the rest are unmeasured (None, shown "—"), never 0."""
    from tttrader import ib_feed
    ids = [CL, HO, GC, SI] * 5                       # 20 asks
    before = len([c for c in gateway.calls if c[0] == 'reqMktData'])
    out = feed.liquidity(ids, wait=0.0)
    asked = [c for c in gateway.calls if c[0] == 'reqMktData'][before:]
    assert len(asked) <= ib_feed.LIQUIDITY_MONTHS
    assert set(out) == set(ids)


def test_CONTROL_a_far_month_is_unmeasured_not_zero(gateway, feed):
    from tttrader import ib_feed
    many = list(range(900000, 900000 + ib_feed.LIQUIDITY_MONTHS + 3))
    out = feed.liquidity(many, wait=0.0)
    far = out[many[-1]]
    assert far == {'volume': None, 'open_interest': None}


def test_closing_it_ourselves_is_not_a_disconnect_warning(gateway, caplog):
    """The Exchanges page's Test opens a short connection and closes it.
    That said "IBKR disconnected - reconnecting with backoff" on the
    trading PC - a fault that was not one. The control is the test above:
    a drop by IB Gateway still reconnects."""
    import logging
    short = gateway_feed(gateway, client_id=18)
    assert short.is_alive()
    with caplog.at_level(logging.INFO):
        short.shutdown()
        time.sleep(0.3)
    assert not [r for r in caplog.records
                if 'reconnecting' in r.getMessage()]


def test_history_is_not_held_by_the_small_bar_ten_minute_rule(gateway,
                                                             feed):
    """IBKR's 60-in-10-minutes rule covers bars of 30 seconds or less;
    this desk asks for 1 minute and up. Held to it, five Pair checks
    (about 15 requests each) waited minutes. The control: the burst rule
    still spaces requests out."""
    assert feed.pacer.window > 1000
    for _ in range(80):
        feed.pacer.mark()
    feed.pacer.sent = [t - 3.0 for t in feed.pacer.sent]   # past the burst
    assert feed.pacer.wait() == 0
    for _ in range(feed.pacer.burst):
        feed.pacer.mark()
    assert feed.pacer.wait() > 0                            # CONTROL


# -- expired months, for the long backtest ----------------------------------

def test_all_months_lists_expired_contracts_and_a_control_does_not(gateway,
                                                                   feed):
    gateway.add_future(3001, 'CL', 'CLF5', 'NYMEX', 1000, 0.01, '20241219',
                       expired=True)
    rows, why = feed.all_months('CL', 'NYMEX')
    assert why is None
    assert [r['local_symbol'] for r in rows] == ['CLF5', 'CLF7']
    # CONTROL: the picker's own list never offers an expired month.
    # "Today" is pinned: CLF7 itself last trades on 18 Dec 2026, and an
    # unpinned date made this test fail from that day on.
    live, _ = feed.contract_months('CL', 'NYMEX',
                                   today=datetime.date(2026, 12, 1))
    assert [r['local_symbol'] for r in live] == ['CLF7']


def test_an_expired_months_history_is_read_between_two_dates(gateway, feed):
    gateway.add_future(3001, 'CL', 'CLF5', 'NYMEX', 1000, 0.01, '20241219',
                       expired=True)
    start = 1_730_000_000
    gateway.bars[3001] = _bars(2000, start=start)       # ~21 days of 15m
    feed.all_months('CL', 'NYMEX')
    bars, source = feed.history_between('3001', 15, start + 900 * 100,
                                        start + 900 * 1500)
    assert source == 'MIDPOINT'
    assert bars[0]['time'] == start + 900 * 100
    assert bars[-1]['time'] == start + 900 * 1499
    assert len(bars) == 1400                            # none twice
    # Read backwards in the week pieces IBKR answers, each with an end.
    assert all(c[1] == '7 D' for c in gateway.history_calls)


def test_CONTROL_an_expired_month_not_listed_first_has_no_history(gateway,
                                                                  feed):
    gateway.add_future(3001, 'CL', 'CLF5', 'NYMEX', 1000, 0.01, '20241219',
                       expired=True)
    gateway.bars[3001] = _bars(50, start=1_730_000_000)
    bars, why = feed.history_between('3001', 15, 1_730_000_000,
                                     1_730_000_000 + 900 * 50)
    assert bars is None and 'no history' in why


def test_a_month_ibkr_keeps_only_trades_for_is_read_from_them_and_said(
        gateway, feed):
    gateway.add_future(3001, 'CL', 'CLF5', 'NYMEX', 1000, 0.01, '20241219',
                       expired=True)
    gateway.trades_only.add(3001)
    gateway.bars[3001] = _bars(20, start=1_730_000_000)
    feed.all_months('CL', 'NYMEX')
    bars, source = feed.history_between('3001', 15, 1_730_000_000,
                                        1_730_000_000 + 900 * 20)
    assert source == 'TRADES' and len(bars) == 20
    # CONTROL: with quotes kept, the mid is read.
    gateway.trades_only.clear()
    _, source = feed.history_between('3001', 15, 1_730_000_000,
                                     1_730_000_000 + 900 * 20)
    assert source == 'MIDPOINT'
