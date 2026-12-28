"""Price history: TT first, then IBKR (NEXUS IB's source) where TT has
none - matched to ONE IBKR contract by product, last trade date,
multiplier and currency, never by the symbol alone. History only: the
IBKR side is asked for contracts and bars, never a price or an order.
"""

from types import SimpleNamespace

import pytest

from fake_ib import FakeGateway, gateway_feed
from tttrader import ib_history
from tttrader.ib_history import TTHistory, match, settings

ON = SimpleNamespace(enabled=True, name='ibkr-history', app='GATEWAY',
                     host='127.0.0.1', port=4001, client_id=27, paper=False)
OFF = SimpleNamespace(**dict(vars(ON), enabled=False))

#: TT's records, as the bridge gives them: contract_month is the EXPIRY
#: month (CL Feb27 expires in January).
TT_CL = {'con_id': '500', 'symbol': 'CL', 'local_symbol': 'CL Feb27',
         'exchange': 'CME', 'currency': 'USD', 'multiplier': 1000.0,
         'contract_month': '202701', 'last_trade_date': '20270120'}
TT_GC = {'con_id': '600', 'symbol': 'GC', 'local_symbol': 'GC Feb27',
         'exchange': 'CME', 'currency': 'USD', 'multiplier': 100.0,
         'contract_month': '202702', 'last_trade_date': '20270224'}

IB_CL, IB_GC, IB_GC_SMALL = 71, 81, 82


def _bars(n, start=1_800_000_000, step=900, base=70.0):
    return [{'date': start + i * step, 'open': base + i, 'high': base + i,
             'low': base + i, 'close': base + i, 'volume': 1}
            for i in range(n)]


class FakeTT:
    """The bridge client: prices yes, history no (as the .NET SDK)."""

    def __init__(self, contracts, bars=None):
        self.contracts = {c['con_id']: c for c in contracts}
        self.bars = bars or {}
        self.submitted = []
        self.account = SimpleNamespace(name='tt', is_sim=False)

    def contract(self, key):
        return self.contracts.get(str(key))

    def rates(self, key, timeframe_min, count):
        return self.bars.get(str(key))

    def history_between(self, key, timeframe_min, start, end):
        bars = self.bars.get(str(key))
        return (bars, 'TT') if bars else (None, 'TT: no price history')

    def submit(self, *args, **kwargs):
        self.submitted.append(args)
        return {'order_id': '1'}

    def shutdown(self):
        pass


@pytest.fixture
def gateway():
    gw = FakeGateway()
    gw.add_future(IB_CL, 'CL', 'CLG7', 'NYMEX', 1000, 0.01, '20270120',
                  contract_month='202702')
    gw.add_future(IB_GC, 'GC', 'GCG7', 'COMEX', 100, 0.10, '20270224')
    gw.bars[IB_CL] = _bars(10)
    gw.bars[IB_GC] = _bars(10, base=2600.0)
    return gw


@pytest.fixture
def made():
    return []


@pytest.fixture
def history(gateway, made):
    def factory(s):
        feed = gateway_feed(gateway)
        made.append(feed)
        return feed
    h = TTHistory(FakeTT([TT_CL, TT_GC]), ib_settings=ON, ib_factory=factory)
    yield h
    for feed in made:
        feed.shutdown()


def test_TT_history_is_used_when_TT_has_it_and_IBKR_is_never_asked(made,
                                                                   gateway):
    tt = FakeTT([TT_CL], bars={'500': _bars(3, base=1.0)})
    h = TTHistory(tt, ib_settings=ON,
                  ib_factory=lambda s: made.append(1) or gateway_feed(gateway))
    assert h.rates('500', 15, 3)[0]['close'] == 1.0
    assert h.history_source['500'] == 'TT'
    assert made == []


def test_where_TT_has_none_the_bars_come_from_IBKR_and_say_so(history):
    bars = history.rates('500', 15, 5)
    assert [b['close'] for b in bars] == [75.0, 76.0, 77.0, 78.0, 79.0]
    assert history.history_source['500'] == 'IBKR MIDPOINT'


def test_CL_is_matched_on_its_last_trade_date_not_TTs_expiry_month(
        history):
    """TT says 202701 (the expiry month); IBKR says 202702 (delivery).
    The last trade date is the same day, and it decides."""
    assert history.ib_contract('500') == str(IB_CL)


def test_the_multiplier_decides_between_two_contracts_on_one_day(gateway,
                                                                 history):
    gateway.add_future(IB_GC_SMALL, 'GC', 'GCG7-10', 'COMEX', 10, 0.10,
                       '20270224', trading_class='MGC')
    assert history.ib_contract('600') == str(IB_GC)


def test_CONTROL_a_TT_contract_of_the_other_size_gets_the_other(gateway,
                                                                made):
    gateway.add_future(IB_GC_SMALL, 'GC', 'GCG7-10', 'COMEX', 10, 0.10,
                       '20270224', trading_class='MGC')
    small = dict(TT_GC, multiplier=10.0)
    h = TTHistory(FakeTT([small]), ib_settings=ON,
                  ib_factory=lambda s: made.append(gateway_feed(gateway))
                  or made[-1])
    assert h.ib_contract('600') == str(IB_GC_SMALL)


def test_no_matching_IBKR_contract_means_no_history_said_in_words(history):
    history.tt.contracts['500'] = dict(TT_CL, last_trade_date='20270320')
    assert history.rates('500', 15, 5) is None
    assert 'IBKR lists no CL future last trading 20270320' in \
        history.history_note['500']


def test_two_IBKR_contracts_that_fit_are_refused_not_guessed():
    rows = [{'con_id': 1, 'symbol': 'CL', 'local_symbol': 'A',
             'last_trade_date': '20270120', 'multiplier': '1000',
             'currency': 'USD'},
            {'con_id': 2, 'symbol': 'CL', 'local_symbol': 'B',
             'last_trade_date': '20270120', 'multiplier': '1000',
             'currency': 'USD'}]
    row, why = match(TT_CL, rows)
    assert row is None and 'not choosing' in why
    # CONTROL: one of them is the match.
    row, why = match(TT_CL, rows[:1])
    assert row['con_id'] == 1 and why is None


def test_a_TT_record_missing_the_multiplier_matches_nothing():
    row, why = match(dict(TT_CL, multiplier=None), [
        {'con_id': 1, 'symbol': 'CL', 'last_trade_date': '20270120',
         'multiplier': '1000', 'currency': 'USD'}])
    assert row is None and 'multiplier' in why


def test_IBKR_history_off_asks_nothing_and_says_how_to_turn_it_on(made,
                                                                  gateway):
    h = TTHistory(FakeTT([TT_CL]), ib_settings=OFF,
                  ib_factory=lambda s: made.append(1) or gateway_feed(gateway))
    assert h.rates('500', 15, 5) is None
    assert 'Exchanges page' in h.history_note['500']
    assert made == []


def test_IBKR_not_answering_is_said(gateway, history):
    gateway.up = False
    gateway.drop()
    assert history.rates('500', 15, 5) is None
    assert 'IBKR' in history.history_note['500']


def test_dated_history_for_the_long_backtest_falls_back_too(history):
    bars, source = history.history_between('500', 15, 1_800_000_000,
                                           1_800_000_000 + 900 * 4)
    assert source.startswith('IBKR') and len(bars) == 4


def test_everything_else_is_TTs_own_answer_orders_included(history):
    """The wrapper changes history only: the broker's orders still reach
    the bridge client it wraps, through the one broker."""
    assert history.contract('500')['local_symbol'] == 'CL Feb27'
    history.submit('500', 'BUY', 1)
    assert history.tt.submitted == [('500', 'BUY', 1)]


def test_IBKR_is_asked_only_for_contracts_and_bars(gateway, history):
    history.rates('500', 15, 5)
    asked = {call[0] for call in gateway.calls}
    assert 'reqMktData' not in asked
    assert 'reqHistoricalData' in asked or gateway.history_calls


def test_settings_are_NEXUS_IBs_keys_with_their_own_client_id():
    s = settings({})
    assert (s.enabled, s.host, s.port, s.client_id) == (
        False, '127.0.0.1', 4001, ib_history.DEFAULT_CLIENT_ID)
    s = settings({'IB_HISTORY': 'on', 'IB_PAPER': 'true'})
    assert s.enabled and s.port == 4002
    s = settings({'IB_APP': 'TWS', 'IB_PORT': '7500', 'IB_CLIENT_ID': '5'})
    assert (s.app, s.port, s.client_id) == ('TWS', 7500, 5)
    assert ib_history.DEFAULT_CLIENT_ID != 17     # NEXUS IB's own


# -- the screen's words ---------------------------------------------------

def test_a_leg_says_where_its_history_came_from(history):
    from tttrader.legs import LocalLeg
    leg = LocalLeg(history)
    assert leg.history_from('500') == (None, None)        # not asked yet
    leg.rates('500', 15, 5)
    assert leg.history_from('500') == ('IBKR MIDPOINT', None)


def test_CONTROL_a_leg_with_no_history_says_why(made, gateway):
    from tttrader.legs import LocalLeg
    leg = LocalLeg(TTHistory(FakeTT([TT_CL]), ib_settings=OFF))
    assert leg.rates('500', 15, 5) is None
    source, note = leg.history_from('500')
    assert source is None and 'Exchanges page' in note


def test_a_price_source_with_no_fallback_names_itself():
    from tttrader.legs import LocalLeg
    sim = SimpleNamespace(account=SimpleNamespace(name='tt', is_sim=True))
    assert LocalLeg(sim).history_from('1') == ('simulator', None)
    tt = SimpleNamespace(account=SimpleNamespace(name='tt', is_sim=False))
    assert LocalLeg(tt).history_from('1') == ('TT', None)


def test_the_algo_records_both_legs_sources_and_says_them(history):
    from tttrader.algodesk import _sources_text
    assert _sources_text({'a': {'source': 'IBKR MIDPOINT'},
                          'b': {'source': 'IBKR MIDPOINT'}}) == 'IBKR MIDPOINT'
    assert _sources_text({'a': {'source': 'TT'},
                          'b': {'source': 'IBKR BID_ASK'}}) == \
        'A: TT, B: IBKR BID_ASK'
