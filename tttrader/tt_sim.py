"""A SIMULATED TT: the desk's simulated futures (`simfeed.SimFeed`) with
an order book behind them, for the demo and the tests.

It answers every call the real bridge client (`tt_bridge.BridgeClient`)
answers - prices, contracts, and the order calls `tt_broker.TTBroker`
makes - so the whole desk, ledger and reconciler included, runs on it
with no TT. It is labelled SIM everywhere it shows. Like TT it NETS:
one position per instrument.

Fills are at the touch: an IOC buy at or above the ask fills at the
ask, all of it; one below the ask fills nothing. A GTC limit rests and
fills when the touch reaches it. The tests steer it with `reject_next`
(TT's words for the next order), `partial_next` (the share of the next
order that fills) and `positions_down` (TT's positions unreadable).
"""

import itertools
import threading
from types import SimpleNamespace

from .simfeed import SimFeed


class SimTT(SimFeed):
    """Simulated TT: prices, contracts and an order book."""

    def __init__(self, account=None, balance=100000.0, **kwargs):
        super().__init__(account, **kwargs)
        self._orders = {}                 # order id -> row
        self._net = {}                    # key -> signed contracts
        self._avg = {}                    # key -> average price
        self._fills = []
        self._ids = itertools.count(5001)
        self._fill_ids = itertools.count(1)
        self._lock = threading.RLock()
        self.balance = float(balance)
        self.realized = 0.0
        #: Test hooks.
        self.reject_next = []
        self.partial_next = []
        self.positions_down = False
        #: Every order call, for the tests.
        self.sent = []

    def connection_info(self):
        return {'app': 'SIM', 'environment': 'SIM', 'paper': True,
                'account_type': 'SIMULATED', 'connected': self.connected,
                'server_version': None}

    def is_paper(self):
        return True

    def terminal_report(self):
        return {'library': True, 'terminal': True,
                'logged_in': self.connected, 'app': 'SIM',
                'environment': 'SIM', 'trade_allowed': self.connected}

    # -- orders --------------------------------------------------------

    def submit(self, key, side, qty, order_type='LIMIT', tif='IOC',
               price=None, tag=''):
        with self._lock:
            order_id = str(next(self._ids))
            self.sent.append({'op': 'submit', 'key': str(key), 'side': side,
                              'qty': qty, 'tif': tif, 'price': price,
                              'tag': tag})
            row = {'order_id': order_id, 'key': str(key), 'side': side,
                   'qty': float(qty), 'price': price, 'tif': tif,
                   'tag': tag, 'filled': 0.0, 'avg': None,
                   'state': 'working', 'error': None,
                   'at': self.clock()}
            self._orders[order_id] = row
            if not self.connected:
                row.update(state='rejected', error='not logged in to TT')
                return dict(row)
            if self._contract(key) is None:
                row.update(state='rejected',
                           error=f'instrument {key} not found')
                return dict(row)
            if self.reject_next:
                row.update(state='rejected', error=self.reject_next.pop(0))
                return dict(row)
            self._match(row, first=True)
            return dict(row)

    def _match(self, row, first=False):
        if row['state'] not in ('working', 'partially_filled'):
            return
        tick = self.symbol_tick(row['key'])
        if tick is None:
            if row['tif'] == 'IOC':
                row['state'] = 'cancelled'
            return
        touch = tick.ask if row['side'] == 'BUY' else tick.bid
        crosses = (row['price'] is None
                   or (row['side'] == 'BUY' and row['price'] >= touch - 1e-12)
                   or (row['side'] == 'SELL'
                       and row['price'] <= touch + 1e-12))
        if crosses:
            left = row['qty'] - row['filled']
            share = self.partial_next.pop(0) if (first and
                                                 self.partial_next) else 1.0
            qty = float(int(left * share))
            if qty > 0:
                self._fill(row, qty, touch)
        if row['tif'] == 'IOC' and row['state'] in ('working',
                                                    'partially_filled'):
            row['state'] = 'cancelled' if row['filled'] < row['qty'] \
                else 'filled'

    def _fill(self, row, qty, price):
        key = row['key']
        signed = qty if row['side'] == 'BUY' else -qty
        before = self._net.get(key, 0.0)
        after = before + signed
        # Realized on the part that reduces, at the old average.
        if before and (before > 0) != (signed > 0):
            closed = min(abs(signed), abs(before))
            direction = 1.0 if before > 0 else -1.0
            point = (self._contract(key) or {}).get('multiplier') or 1.0
            self.realized += (price - self._avg[key]) * closed * direction \
                * point
        if after == 0:
            self._avg.pop(key, None)
        elif before == 0 or (before > 0) != (after > 0):
            self._avg[key] = price
        elif (before > 0) == (signed > 0):
            self._avg[key] = (self._avg[key] * abs(before)
                              + price * abs(signed)) / abs(after)
        self._net[key] = after
        total = row['filled'] + qty
        row['avg'] = ((row['avg'] or 0.0) * row['filled'] + price * qty) \
            / total
        row['filled'] = total
        row['state'] = 'filled' if total >= row['qty'] - 1e-12 \
            else 'partially_filled'
        self._fills.append({'fill_id': str(next(self._fill_ids)),
                            'order_id': row['order_id'], 'key': key,
                            'side': row['side'], 'qty': qty, 'price': price,
                            'time': self.clock(), 'tag': row['tag'],
                            'fee': None})

    def _work(self):
        for row in list(self._orders.values()):
            if row['tif'] != 'IOC':
                self._match(row)

    def order_status(self, order_id):
        with self._lock:
            self._work()
            row = self._orders.get(str(order_id))
            return dict(row) if row else None

    def working_orders(self):
        with self._lock:
            if not self.connected:
                return None
            self._work()
            return [dict(r) for r in self._orders.values()
                    if r['state'] in ('working', 'partially_filled')]

    def cancel(self, order_id):
        with self._lock:
            self.sent.append({'op': 'cancel', 'order_id': str(order_id)})
            row = self._orders.get(str(order_id))
            if row is None:
                return {'ok': False, 'error': f'no order {order_id}'}
            self._match(row)
            if row['state'] in ('working', 'partially_filled'):
                row['state'] = 'cancelled'
            return {'ok': True, 'filled': row['filled']}

    def modify(self, order_id, price):
        with self._lock:
            self.sent.append({'op': 'modify', 'order_id': str(order_id),
                              'price': price})
            row = self._orders.get(str(order_id))
            if row is None or row['state'] not in ('working',
                                                   'partially_filled'):
                return {'ok': False, 'error': f'order {order_id} is not '
                                              f'working'}
            row['price'] = price
            self._match(row)
            return {'ok': True}

    def net_positions(self):
        with self._lock:
            if self.positions_down or not self.connected:
                return None
            self._work()
            return {k: v for k, v in self._net.items() if abs(v) > 1e-12}

    def fills(self, since=None):
        with self._lock:
            if not self.connected:
                return None
            return [dict(f) for f in self._fills
                    if since is None or f['time'] >= since]

    def account_info(self):
        if not self.connected:
            return None
        return SimpleNamespace(
            login='SIM', server='SIM', company='TT SIM',
            name='SIM', currency='USD', leverage=None,
            balance=self.balance + self.realized, credit=None,
            equity=None, margin=None, margin_free=None, margin_level=None,
            margin_so_call=None, margin_so_so=None, profit=None)

    # -- an outside trade, for the tests ---------------------------------

    def trade_outside(self, key, side, qty):
        """A trade typed straight into TT (or Orient's risk desk closing
        one): it moves TT's net position and nothing in the desk."""
        with self._lock:
            row = {'order_id': str(next(self._ids)), 'key': str(key),
                   'side': side, 'qty': float(qty), 'price': None,
                   'tif': 'IOC', 'tag': 'manual', 'filled': 0.0,
                   'avg': None, 'state': 'working', 'error': None,
                   'at': self.clock()}
            self._orders[row['order_id']] = row
            self._match(row)
            return dict(row)
