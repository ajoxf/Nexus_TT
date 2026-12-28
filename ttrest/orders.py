"""The REST bridge's ORDER side - the ONE file with TT's order, fill and
position addresses (tests/test_one_order_path.py fails the build if they
appear anywhere else in ttrest/).

It decides NOTHING. tttrader/tt_broker.py decides every order, its
price, quantity and time in force, and keeps the ticket ledger; this
file passes exactly that to TT and TT's answer back, in TT's words. It
never retries, never re-prices, never sends an order Nexus did not ask
for.

SWITCHED OFF until ORDERS_CHECKED. TT's REST order pages have not been
read here (they sit behind TT's login), so every address and field below
is [confirm]. Until each has been checked against TT's pages and seen
working on ProdSim, every op here answers "not yet checked":

  * order.submit is REJECTED - nothing reaches TT;
  * positions, fills and working orders read as UNKNOWN (an error), never
    as flat or none - a guessed field read wrongly must not make a held
    position look closed.

Ops (protocol version 2, tttrader/tt_bridge.py):
  order.submit  {key, side, qty, type, tif, price, tag} -> order row
  order.status  {order_id}                              -> order row
  order.working                                         -> [order row]
  order.cancel  {order_id}                              -> {ok, filled}
  order.modify  {order_id, price}                       -> {ok}
  positions                                             -> {key: signed}
  fills         {since}                                 -> [fill]
  account                                               -> {account, ...}
"""

from .tt_rest import TTError

#: True ONLY once every address and field below has been checked against
#: TT's REST pages AND an order has been seen on ProdSim. A code change,
#: reviewed, with the tests - never a setting in .env.
ORDERS_CHECKED = False

NOT_CHECKED = ("the REST bridge's order addresses are not yet checked "
               "against TT's documentation - nothing was sent to TT")

#: [confirm] TT's REST order, fill, position and account addresses.
ORDER_PATHS = {
    'accounts': '/ttaccount/{env}/accounts',
    'submit': '/ttorder/{env}/order',
    'orders': '/ttorder/{env}/orders',
    'order': '/ttorder/{env}/order/{id}',
    'cancel': '/ttorder/{env}/order/{id}/cancel',
    'modify': '/ttorder/{env}/order/{id}/modify',
    'fills': '/ttledger/{env}/fills',
    'positions': '/ttledger/{env}/positions',
}

#: Order ops this file answers; the server passes every op it does not
#: know itself here.
OPS = ('order.submit', 'order.status', 'order.working', 'order.cancel',
       'order.modify', 'positions', 'fills', 'account')

FINAL = ('filled', 'cancelled', 'rejected', 'expired')


class Orders:
    def __init__(self, rest, account_name, checked=None):
        self._rest = rest
        self._account_name = account_name or ''
        self._account_id = None
        self.checked = ORDERS_CHECKED if checked is None else checked
        # Nexus's own view of every order it sent, by TT's order id.
        self._rows = {}

    def _path(self, name, **values):
        return ORDER_PATHS[name].format(env=self._rest.env, **values)

    def start(self):
        """Find the ONE account. Returns why it cannot, or None."""
        if not self.checked:
            return None          # nothing is read or sent until checked
        answer = self._rest.get(self._path('accounts'))
        for row in _many(answer, 'accounts'):
            name = str(row.get('name') or row.get('accountName') or '')
            if not self._account_name or name == self._account_name:
                self._account_id = row.get('id')
                self._account_name = name
                return None
        return (f'TT: no account {self._account_name} for this user'
                if self._account_name else
                'TT: this user has no account - set TT_ACCOUNT in .env')

    def handle(self, op, args):
        """(ok, result) for one op; TT's refusal is the error, in words."""
        if op not in OPS:
            return False, f'unknown op {op}'
        if not self.checked:
            if op == 'order.submit':
                return True, _row(None, args, 'rejected', NOT_CHECKED)
            if op == 'order.cancel':
                return True, {'ok': False, 'filled': 0.0,
                              'error': NOT_CHECKED}
            if op == 'order.modify':
                return True, {'ok': False, 'error': NOT_CHECKED}
            if op == 'account':
                return True, {'account': self._account_name or None,
                              'currency': 'USD', 'balance': None,
                              'equity': None, 'margin': None}
            # positions / fills / working / status: UNKNOWN, not empty.
            return False, NOT_CHECKED
        try:
            return True, getattr(self, '_' + op.replace('.', '_'))(args)
        except TTError as exc:
            if op == 'order.submit':
                return True, _row(None, args, 'rejected', str(exc))
            return False, str(exc)

    # -- the verbs, [confirm] every field ---------------------------------

    def _order_submit(self, args):
        body = {
            'accountId': self._account_id,
            'instrumentId': str(args.get('key')),
            'side': 'Buy' if args.get('side') == 'BUY' else 'Sell',
            'orderQty': float(args.get('qty')),
            'orderType': 'Limit',
            'timeInForce': 'IOC' if args.get('tif') == 'IOC' else 'GTC',
            'price': float(args.get('price')),
            # Nexus's ticket ('nx<ticket>'), so a restart can tell its
            # own orders from the trader's.
            'textA': str(args.get('tag') or ''),
        }
        answer = self._rest.post(self._path('submit'), body)
        order = _first(answer)
        order_id = str(order.get('orderId') or order.get('id') or '')
        row = _row(order_id or None, args, 'working', None)
        _update(row, order)
        if order_id:
            self._rows[order_id] = row
        return row

    def _order_status(self, args):
        order_id = str(args.get('order_id'))
        answer = self._rest.get(self._path('order', id=order_id))
        row = self._rows.get(order_id) or _row(order_id, {}, 'working', None)
        _update(row, _first(answer))
        return row

    def _order_working(self, args):
        answer = self._rest.get(self._path('orders'))
        working = []
        for order in _many(answer, 'orders'):
            order_id = str(order.get('orderId') or order.get('id') or '')
            row = self._rows.get(order_id) or _row(
                order_id, {'key': order.get('instrumentId'),
                           'tag': order.get('textA')}, 'working', None)
            _update(row, order)
            if row['state'] in ('working', 'partially_filled'):
                working.append(row)
        return working

    def _order_cancel(self, args):
        order_id = str(args.get('order_id'))
        answer = self._rest.post(self._path('cancel', id=order_id), {})
        row = self._rows.get(order_id)
        if row is not None:
            _update(row, _first(answer, required=False))
        return {'ok': True, 'filled': row['filled'] if row else None}

    def _order_modify(self, args):
        order_id = str(args.get('order_id'))
        self._rest.post(self._path('modify', id=order_id),
                        {'price': float(args.get('price'))})
        return {'ok': True}

    def _positions(self, args):
        answer = self._rest.get(self._path('positions'),
                                params={'accountId': self._account_id})
        net = {}
        for row in _many(answer, 'positions'):
            key = str(row.get('instrumentId') or '')
            qty = row.get('netPosition', row.get('netQty'))
            if not key or qty is None:
                raise TTError('TT gave a position without its instrument '
                              'or quantity')
            net[key] = net.get(key, 0.0) + float(qty)
        return {k: v for k, v in net.items() if v}

    def _fills(self, args):
        params = {'accountId': self._account_id}
        answer = self._rest.get(self._path('fills'), params=params)
        since = float(args.get('since') or 0)
        fills = []
        for row in _many(answer, 'fills'):
            when = _seconds(row.get('transactTime') or row.get('time'))
            if when is not None and when < since:
                continue
            fills.append({
                'fill_id': str(row.get('fillId') or row.get('id') or ''),
                'order_id': str(row.get('orderId') or ''),
                'key': str(row.get('instrumentId') or ''),
                'side': 'BUY' if str(row.get('side')).lower() in
                ('buy', '1') else 'SELL',
                'qty': float(row.get('lastQty') or row.get('qty') or 0),
                'price': float(row.get('lastPx') or row.get('price') or 0),
                'time': when, 'tag': row.get('textA'), 'fee': None,
            })
        return fills

    def _account(self, args):
        # A figure TT does not give is None ("-"), never 0.
        return {'account': self._account_name, 'currency': 'USD',
                'balance': None, 'equity': None, 'margin': None}


def _many(answer, name):
    if isinstance(answer, dict):
        rows = answer.get(name)
        if isinstance(rows, dict):
            rows = [rows]
        return [r for r in (rows or []) if isinstance(r, dict)]
    return [r for r in answer if isinstance(r, dict)] \
        if isinstance(answer, list) else []


def _first(answer, required=True):
    for name in ('order', 'orders'):
        rows = _many(answer, name)
        if rows:
            return rows[0]
    if isinstance(answer, dict) and ('orderId' in answer or 'id' in answer):
        return answer
    if required:
        raise TTError('TT gave no order in its answer')
    return {}


def _seconds(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value / 1e9 if value > 1e12 else value


def _row(order_id, args, state, error):
    qty = args.get('qty')
    return {'order_id': order_id, 'key': str(args.get('key') or ''),
            'side': args.get('side'),
            'qty': float(qty) if qty not in (None, '') else 0.0,
            'price': args.get('price'), 'tif': args.get('tif'),
            'tag': args.get('tag'), 'filled': 0.0, 'avg': None,
            'state': state, 'error': error}


def _update(row, order):
    """[confirm] TT's order status and fill fields."""
    if not order:
        return
    filled = order.get('cumQty', order.get('filledQty'))
    if filled is not None:
        row['filled'] = float(filled)
    if order.get('avgPx') is not None:
        row['avg'] = float(order['avgPx'])
    status = str(order.get('ordStatus') or order.get('status') or '').lower()
    if 'reject' in status:
        row['state'] = 'rejected'
        row['error'] = 'TT: ' + str(order.get('text') or status)
    elif 'cancel' in status or 'expire' in status or 'done' in status:
        row['state'] = 'filled' if row['filled'] >= row['qty'] > 0 \
            else ('expired' if 'expire' in status else 'cancelled')
    elif row['qty'] and row['filled'] >= row['qty']:
        row['state'] = 'filled'
    elif row['filled'] > 0:
        row['state'] = 'partially_filled'

