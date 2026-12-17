"""A fake TT order service, a fake desk and a clock, for the tests.

FakeTT speaks the same reads as the real client (it IS a TTBook) and
matches LIMIT orders against a book the test sets: a buy fills when its
price reaches the ask, a sell when it reaches the bid, at the touch, at
most `fill_cap[key]` contracts per `match()`. It can refuse, hold,
go down, and fill a listed spread with its legs.
"""

import itertools

from nexusmirror.tt import DONE, TTBook, TTError


class Clock:
    def __init__(self, t=1_800_000_000.0):
        # 2027-01-15 08:00 UTC, a Friday: Globex is open.
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, sec):
        self.t += sec


class FakeTT(TTBook):
    def __init__(self, clock, environment='SIM'):
        super().__init__(clock=clock)
        self.environment = environment
        self.up, self.text = True, 'TT is up'
        self.fill_cap = {}          # key -> contracts per match()
        self.fill_max = {}          # key -> at most this many per order
        self.reject = {}            # key -> TT's words
        self.hold = set()           # keys that never fill
        self.spread_legs = {}       # spread key -> [(leg key, coef)]
        self.sent = []              # every op, in order
        self._ids = itertools.count(1)
        self.looked_up = []
        self.frozen = set()         # keys whose price stops updating

    # -- the test's hand ------------------------------------------------

    def add_instrument(self, key, name, tick=0.01, point_value=1000.0):
        self.on_message({'type': 'instrument', 'key': key, 'found': True,
                         'name': name, 'tick_size': tick,
                         'point_value': point_value, 'currency': 'USD'})

    def set_quote(self, key, bid, ask, state='OPEN', bid_qty=50,
                  ask_qty=50):
        self.on_message({'type': 'price', 'key': key, 'bid': bid,
                         'ask': ask, 'bid_qty': bid_qty, 'ask_qty': ask_qty,
                         'state': state})

    def stream(self):
        """TT streams: every quote not frozen is fresh again."""
        now = self.clock()
        for key, q in self.quotes.items():
            if key not in self.frozen:
                q['at'] = now

    def set_up(self, up):
        self.up = up
        self.text = 'TT is up' if up else 'TT is down'

    def hand_fill(self, key, account, side, qty, price, at):
        """A trade the trader placed by hand in TT (no tag)."""
        fid = f'H{next(self._ids)}'
        self.on_message({'type': 'fill', 'fill_id': fid, 'tag': None,
                         'key': key, 'account': account, 'side': side,
                         'qty': qty, 'price': price, 'at': at})
        self._move(account, key, side, qty)
        return fid

    # -- the client interface -------------------------------------------

    def lookup(self, key, request):
        self.looked_up.append((key, request))

    def watch_account(self, account):
        self.positions.setdefault(account, {})

    def place(self, tag, key, account, side, qty, price):
        if not self.up:
            raise TTError(self.text)
        if tag in self.orders:
            raise TTError(f'order {tag} was already sent')
        self.sent.append(('order', tag, key, side, qty, price))
        state, text = 'WORKING', None
        if key in self.reject:
            state, text = 'REJECTED', self.reject[key]
        self.on_message({'type': 'order', 'tag': tag,
                         'order_id': f'O{next(self._ids)}', 'key': key,
                         'account': account, 'side': side, 'qty': qty,
                         'price': price, 'filled': 0, 'state': state,
                         'text': text})
        self.match()

    def modify(self, tag, price):
        if not self.up:
            raise TTError(self.text)
        self.sent.append(('modify', tag, price))
        row = self.orders.get(tag)
        if row and row['state'] not in DONE:
            row['price'] = price
        self.match()

    def cancel(self, tag):
        if not self.up:
            raise TTError(self.text)
        self.sent.append(('cancel', tag))
        row = self.orders.get(tag)
        if row and row['state'] not in DONE:
            row['state'] = 'CANCELLED'

    # -- matching -------------------------------------------------------

    def match(self):
        for tag, row in list(self.orders.items()):
            if row['state'] != 'WORKING' or row['key'] in self.hold:
                continue
            q = self.quotes.get(row['key'])
            if not q or str(q.get('state', 'OPEN')) != 'OPEN':
                continue
            if row['side'] == 'BUY':
                touch = q.get('ask')
                crosses = touch is not None and row['price'] >= touch - 1e-9
            else:
                touch = q.get('bid')
                crosses = touch is not None and row['price'] <= touch + 1e-9
            if not crosses:
                continue
            left = row['qty'] - row.get('filled', 0)
            if row['key'] in self.fill_max:
                left = min(left, self.fill_max[row['key']] -
                           row.get('filled', 0))
            qty = min(left, self.fill_cap.get(row['key'], left))
            if qty <= 0:
                continue
            fill = {'type': 'fill', 'fill_id': f'F{next(self._ids)}',
                    'tag': tag, 'order_id': row['order_id'],
                    'key': row['key'], 'account': row['account'],
                    'side': row['side'], 'qty': qty, 'price': touch,
                    'at': self.clock()}
            if row['key'] in self.spread_legs:
                fill['legs'] = []
                for leg_key, coef in self.spread_legs[row['key']]:
                    lq = self.quotes.get(leg_key) or {}
                    mid = (lq.get('bid', 0) + lq.get('ask', 0)) / 2.0
                    buy = (row['side'] == 'BUY') == (coef > 0)
                    fill['legs'].append({'key': leg_key,
                                         'side': 'BUY' if buy else 'SELL',
                                         'qty': qty * abs(coef),
                                         'price': mid})
            self.on_message(fill)
            row['filled'] = row.get('filled', 0) + qty
            if row['filled'] >= row['qty']:
                row['state'] = 'FILLED'
            self._move(row['account'], row['key'], row['side'], qty)

    def _move(self, account, key, side, qty):
        acct = self.positions.setdefault(account, {})
        acct[key] = acct.get(key, 0.0) + (qty if side == 'BUY' else -qty)


class FakeDesk:
    """The desk's three calls, in memory."""

    def __init__(self, clock):
        self.clock = clock
        self.engine = 'up'
        self.down = False
        self.pairs = {}             # key -> {'meta_a', 'meta_b'}
        self.open = {}              # pid -> position dict (desk shape)
        self.closed = {}            # pid -> position dict, closed
        self.hidden = set()         # pids missing from status, not closed
        self.records_down = False   # /api/position answers nothing
        self.amended = []

    def add_pair(self, key, meta_a, meta_b):
        self.pairs[key] = {'meta_a': meta_a, 'meta_b': meta_b}

    def record(self, pid, key, side_a, vol_a, side_b, vol_b, at=None):
        pair = self.pairs[key]
        self.open[pid] = {
            'position_id': pid, 'pair_key': key, 'side': 'BUY',
            'quantity': 1, 'opened_at': self.clock() if at is None else at,
            'source': 'algo', 'closed_at': None,
            'leg_a': {'symbol': pair['meta_a']['con_id'], 'side': side_a,
                      'volume': vol_a, 'tt': False, 'exit_tt': False},
            'leg_b': {'symbol': pair['meta_b']['con_id'], 'side': side_b,
                      'volume': vol_b, 'tt': False, 'exit_tt': False}}

    def close(self, pid, reason='target'):
        row = self.open.pop(pid)
        row.update(closed_at=self.clock(), close_reason=reason)
        self.closed[pid] = row

    def part_close(self, pid, vol_a, vol_b):
        self.open[pid]['leg_a']['volume'] = vol_a
        self.open[pid]['leg_b']['volume'] = vol_b

    # -- DeskClient's interface -----------------------------------------

    def status(self):
        from nexusmirror.desk import DeskError
        if self.down:
            raise DeskError('the desk did not answer: refused')
        if self.engine != 'up':
            return {'engine': 'down', 'engine_note': 'engine stopped'}
        pairs = {}
        for key, pair in self.pairs.items():
            pairs[key] = dict(pair, positions=[
                dict(p) for pid, p in self.open.items()
                if p['pair_key'] == key and pid not in self.hidden])
        return {'engine': 'up', 'pairs': pairs}

    def position(self, pid):
        if self.records_down or self.down:
            return 'unknown', None
        if pid in self.closed:
            return 'closed', self.closed[pid]
        if pid in self.open:
            return 'open', self.open[pid]
        return 'unknown', None

    def amend_fill(self, pid, leg, which, price):
        self.amended.append((pid, leg, which, round(price, 6)))
        return {'ok': True, 'id': len(self.amended)}
