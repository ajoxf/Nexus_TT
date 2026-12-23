"""TT's own fills, through the REAL producer, into the journal.

`Store.record_fills` reads W3's row shape (`inst_type`, `deal_id`,
`fill_qty`, `fill_price`, `filled_at` ...). TTBroker once emitted a shape
of its own (`deal`, `volume`, `price`, `time`) and every TT fill was
skipped without a word: the Fills tab, the slippage journal check and
the fee totals would all have read an account that never traded.

So these drive the real `TTBroker.order_log` over the simulator, write
what it gives through the real `Store`, and pin its key set to the
conftest double's - the double may never be richer than the real thing
(Mirror-MT5's test_journal_row_shape).
"""

import pytest

from tttrader.database import Store
from tttrader.models import OrderSide
from tttrader.tt_broker import TTBroker
from tttrader.tt_sim import SimTT


@pytest.fixture
def broker(tmp_path):
    sim = SimTT()
    broker = TTBroker(None, sim, ledger_path=str(tmp_path))
    assert broker.initialize()
    gc = next(c for c in sim.contracts.values() if c['code'] == 'GC')
    key = str(gc['con_id'])
    assert broker.ensure_symbol(key)
    return sim, broker, key


def test_our_fills_reach_the_journal_as_deals_with_their_ticket(
        broker, tmp_path):
    sim, broker, key = broker
    result = broker.send_market_order(key, OrderSide.BUY, 2)
    assert result.success, result.error
    rows = broker.order_log(24)
    assert len(rows) == 1
    row = rows[0]
    assert row['inst_type'] == 'DEAL'
    assert row['deal_id'] and row['fill_qty'] == 2.0
    assert row['fill_price'] == pytest.approx(result.executed_price)
    assert row['is_bot'] is True and row['pos_side'] == 'open'
    assert row['position_id'] == result.ticket
    # Not measured is not zero: TT gave no commission.
    assert row['commission'] is None

    store = Store(str(tmp_path / 'desk.db'))
    assert store.record_fills('tt', rows) == 1
    counted = store.fills_between(ours_only=True)
    assert counted['fills'] == 1


def test_CONTROL_a_trade_typed_into_TT_is_journalled_but_not_ours(broker):
    sim, broker, key = broker
    sim.trade_outside(key, 'BUY', 1)
    [row] = broker.order_log(24)
    assert row['inst_type'] == 'DEAL'
    assert row['is_bot'] is False and row['position_id'] is None


def test_a_fill_is_stamped_on_the_brokers_clock_with_the_offset(broker):
    """The journal window is cut on the broker's clock (W3), so its
    stamps must be too - and the offset travels with the row."""
    sim, broker, key = broker
    broker.send_market_order(key, OrderSide.SELL, 1)
    [row] = broker.order_log(24)
    offset = broker.server_time_offset_sec()
    fill_time = sim.fills()[0]['time']
    assert row['server_offset_sec'] == offset
    assert row['filled_at'] == int((fill_time + offset) * 1000)


def test_an_unreadable_TT_is_UNKNOWN_not_an_empty_journal(broker):
    sim, broker, key = broker
    sim.connected = False
    assert broker.order_log(24) is None


def test_the_double_emits_exactly_what_TT_does(broker, legs, pair):
    """conftest's FakeBroker stands in for TTBroker across the suite: it
    may not carry a key the real producer does not."""
    sim, real, key = broker
    real.send_market_order(key, OrderSide.BUY, 1)
    [real_row] = real.order_log(24)
    fake = legs['acct_a'].broker
    fake.send_market_order(pair.symbol_a, OrderSide.BUY, 1.0)
    fake_rows = fake.order_log(24)
    assert fake_rows
    fake_keys = set(fake_rows[-1]) - {'account'}
    assert fake_keys == set(real_row), (
        sorted(fake_keys ^ set(real_row)))
