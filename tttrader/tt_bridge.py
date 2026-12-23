"""TT, through the Nexus TT bridge: prices, contracts AND orders.

The bridge (`ttbridge/`) is a small Windows program on the trading PC.
It logs in to TT with the trader's own TT .NET SDK app key (from `.env`,
never logged) and talks to this module over 127.0.0.1, one JSON object
a line, both ways. This module is the bridge's whole vocabulary on the
Python side, shaped like the simulator (`tt_sim.SimTT`), so the desk
runs on either without knowing which.

It answers questions and passes orders through; it decides nothing. The
ticket ledger, the IOC protection and every "did it fill" live in
`tt_broker.TTBroker`, which is the ONLY caller of the order verbs here
(`tests/test_one_order_path.py` holds that mechanically).

PROTOCOL, version 2:

    bridge -> Nexus, pushed
        {"type": "hello", "bridge": "nexus-ttbridge", "version": 2,
         "environment": "ProdLive" | "UatCert" | ..., "account": "<TT
         account name>"}
        {"type": "status", "state": "UP" | "DOWN", "text": "<TT's words>"}
        {"type": "price", "key": "<instrument id>", "bid": 85.76,
         "ask": 85.79, "bid_qty": 12, "ask_qty": 9}
        {"type": "price", "key": "<instrument id>", "error": "<TT's
         words>"}  - TT refused this instrument's prices (no market-data
         permission, say): the leg reads REFUSED, in those words
        {"type": "reply", "id": 7, "ok": true, "result": ...}
        {"type": "reply", "id": 7, "ok": false, "error": "<TT's words>"}

    Nexus -> bridge, each answered by one reply with the same id
        {"id": 7, "op": "<op>", "args": {...}}

    ops: subscribe {key}, unsubscribe {key},
         instrument {key}                  -> contract dict or null
         find {pattern, limit}             -> [{symbol, description}]
         months {market, product, symbol, exchange, trading_class,
                 expired, back_months}     -> [contract dict]
         history {key, timeframe_min, start, end}
                                           -> {bars: [...], what: "..."}
         rates {key, timeframe_min, count} -> the last `count` bars
         account                           -> {balance, equity, ...}
         positions                         -> {key: signed contracts}
         fills {since}                     -> [{fill_id, order_id, key,
                                               side, qty, price, time,
                                               tag, fee}]
         order.submit {key, side, qty, type, tif, price, tag}
         order.status {order_id}           -> an order row
         order.working                     -> [order row]
         order.cancel {order_id}           -> {ok, filled}
         order.modify {order_id, price}    -> {ok}

    An order row: {order_id, key, side, qty, price, tif, tag, filled,
    avg, state: working | partially_filled | filled | cancelled |
    rejected | expired, error: "<TT's words>" or null}.

    A contract dict has the simulator's keys: con_id (TT's instrument
    id, the saved key), symbol (TT's product), local_symbol (TT's
    alias), trading_class, exchange (TT's market), currency, multiplier
    (TT's point value), price_magnifier (1), min_tick (TT's tick size),
    contract_month, last_trade_date, hours, time_zone.

A question the bridge cannot answer (TT down, the bridge not running,
no reply in time) reads None - "unknown", never "flat" and never 0 -
with the reason kept in `last_error`, in TT's or the socket's own words.
"""

import itertools
import json
import logging
import socket
import threading
import time
from types import SimpleNamespace

from . import contracts, ttmatch

PROTOCOL_VERSION = 2

#: How long a question waits for its reply. An order's own wait for its
#: FINAL state is the broker's (tt_broker.ORDER_WAIT_SEC); this is one
#: round trip.
REPLY_TIMEOUT_SEC = 5.0

#: How long a fresh subscription is "asking" before an empty book reads
#: EMPTY.
FIRST_PRICE_GRACE_SEC = 2.0

#: The order verbs on the wire. Named once, here, so the one-order-path
#: test can see that nothing else spells them.
ORDER_OPS = ('order.submit', 'order.cancel', 'order.modify')


class BridgeClient:
    """One connection to the bridge, reconnecting with backoff."""

    #: History bars are stamped in UTC epoch seconds.
    bars_utc = True

    def __init__(self, account=None, host='127.0.0.1', port=8040,
                 clock=time.time, reconnect_max_sec=30.0,
                 reply_timeout=REPLY_TIMEOUT_SEC):
        self.account = account or SimpleNamespace(name='tt')
        self.host, self.port = host, int(port)
        self.clock = clock
        self.reconnect_max_sec = reconnect_max_sec
        self.reply_timeout = float(reply_timeout)
        self.connected = False
        self.last_error = f'the TT bridge is not running on {host}:{port}'
        self.last_visible = {}
        self.hello = None
        self._up = False
        #: Set once the bridge has given an answer either way: TT up, TT
        #: down, another protocol, or nothing listening.
        self._settled = threading.Event()
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._waiting = {}            # id -> [Event, reply]
        self._quotes = {}             # key -> {'bid', 'ask', ..., 'at'}
        self._refused = {}            # key -> TT's words
        self._subscribed = set()
        self._asked_at = {}           # key -> when it was subscribed
        self._contracts = {}          # key -> contract dict (cached)
        self._sock = None
        self._stop = threading.Event()
        self._thread = None

    # -- the session --------------------------------------------------------

    def initialize(self):
        """Start the connection and wait briefly for TT to say it is up."""
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run,
                                            name='tt-bridge', daemon=True)
            self._thread.start()
        self._settled.wait(5.0)
        self.connected = self._up
        return self.connected

    def shutdown(self):
        self._stop.set()
        self.connected = False
        self._close()

    def is_alive(self):
        return bool(self._sock is not None and self._up)

    def is_paper(self):
        env = str((self.hello or {}).get('environment') or '')
        return not env.lower().startswith('prodlive')

    def connection_info(self):
        hello = self.hello or {}
        return {'app': 'TT', 'environment': hello.get('environment'),
                'paper': self.is_paper(), 'account_type': None,
                'connected': self.is_alive(),
                'server_version': hello.get('version'),
                'text': None if self.is_alive() else self.last_error}

    def server_time_offset_sec(self):
        """Seconds the EXCHANGE clock (US Central) runs from UTC."""
        from .session import exchange_offset_sec
        return exchange_offset_sec(self.clock())

    def terminal_report(self):
        return {'library': True, 'terminal': self._sock is not None,
                'logged_in': self.is_alive(), 'app': 'TT',
                'environment': (self.hello or {}).get('environment'),
                'text': None if self.is_alive() else self.last_error}

    def line_count(self):
        return (len(self._subscribed), None)

    # -- prices -------------------------------------------------------------

    def _subscribe(self, key):
        key = str(key)
        if key not in self._subscribed:
            self._subscribed.add(key)
            self._asked_at[key] = time.time()
            self._post('subscribe', {'key': key})

    def symbol_tick(self, symbol):
        key = str(symbol)
        self._subscribe(key)
        with self._lock:
            quote = self._quotes.get(key)
        if not self.is_alive() or not quote or quote.get('bid') is None \
                or quote.get('ask') is None:
            return None
        self.last_visible[key] = True
        return SimpleNamespace(bid=quote['bid'], ask=quote['ask'],
                               last=None, time=int(quote['at']),
                               bid_size=quote.get('bid_qty'),
                               ask_size=quote.get('ask_qty'))

    def feed_state(self, symbol):
        key = str(symbol)
        if not self.is_alive():
            return {'state': 'NO_SESSION', 'code': None,
                    'text': self.last_error}
        with self._lock:
            quote = self._quotes.get(key)
            missing = self._contracts.get(key, True) is None
            refused = self._refused.get(key)
        if refused:
            return {'state': 'REFUSED', 'code': None, 'text': refused}
        if missing:
            return {'state': 'NO_SUCH_CONTRACT', 'code': None,
                    'text': f'TT has no instrument {key}'}
        if not quote:
            asked = self._asked_at.get(key)
            if asked is not None and time.time() - asked < \
                    FIRST_PRICE_GRACE_SEC:
                # TT has not answered the subscription yet: not EMPTY
                # (a book with nothing in it) until it has had the time.
                return {'state': 'ASKING', 'code': None,
                        'text': 'asking TT for its price'}
            return {'state': 'EMPTY', 'code': None,
                    'text': 'subscribed - no TT price yet'}
        return {'state': 'LIVE', 'code': None, 'text': 'LIVE'}

    def resubscribe(self, symbol):
        key = str(symbol)
        self._subscribed.discard(key)
        self._post('unsubscribe', {'key': key})
        self._subscribe(key)
        return self.symbol_tick(key)

    def session_stats(self, symbol):
        return None

    def liquidity(self, con_ids, wait=0.0):
        return {c: {'volume': None, 'open_interest': None} for c in con_ids}

    def depth(self, symbol):
        return None

    def rates(self, symbol, timeframe_min, count):
        """The last `count` bars, oldest first, or None."""
        result = self.call('rates', key=str(symbol),
                           timeframe_min=int(timeframe_min), count=int(count))
        return result or None

    def history_between(self, symbol, timeframe_min, start, end):
        result = self.call('history', key=str(symbol),
                           timeframe_min=int(timeframe_min),
                           start=int(start), end=int(end))
        if not isinstance(result, dict):
            return None, self.last_error
        return (result.get('bars') or None), result.get('what') or \
            ('TT' if result.get('bars') else 'no bars')

    # -- contracts ----------------------------------------------------------

    def contract(self, con_id):
        key = str(con_id)
        with self._lock:
            if key in self._contracts and self._contracts[key] is not None:
                return dict(self._contracts[key])
        found = self.call('instrument', key=key)
        if found is None and self.is_alive():
            with self._lock:
                self._contracts[key] = None
            return None
        if isinstance(found, dict):
            with self._lock:
                self._contracts[key] = found
            return dict(found)
        return None

    def ensure_symbol(self, symbol):
        contract = self.contract(symbol)
        if contract is None:
            return None
        self._subscribe(symbol)
        tick = contract.get('min_tick')
        return SimpleNamespace(volume_min=1.0, volume_max=10000.0,
                               volume_step=1.0, point=tick,
                               trade_tick_size=tick)

    def symbol_report(self, symbol):
        contract = self.contract(symbol)
        if contract is None:
            return {'symbol': str(symbol), 'found': False,
                    'error': self.last_error if not self.is_alive()
                    else f'TT has no instrument {symbol}'}
        tick = self.symbol_tick(symbol)
        return contracts.report(contract, getattr(tick, 'bid', None),
                                getattr(tick, 'ask', None))

    def find_symbols(self, pattern, limit=40):
        return self.call('find', pattern=str(pattern or ''),
                         limit=int(limit)) or []

    def _months(self, symbol, exchange, trading_class, expired,
                back_months=30):
        market, product = ttmatch.tt_product(exchange,
                                             trading_class or symbol)
        if market is None:
            self.last_error = product            # the why, in words
            return None
        return self.call('months', symbol=str(symbol), exchange=exchange,
                         trading_class=trading_class, market=market,
                         product=product, expired=expired,
                         back_months=int(back_months))

    def contract_months(self, ib_symbol, exchange=None, trading_class=None):
        found = self._months(ib_symbol, exchange, trading_class, False)
        if found is None:
            return [], self.last_error
        for row in found:
            row['days_left'] = contracts.days_left(row.get('last_trade_date'))
        # An expired month is never offered for a new pair.
        found = [r for r in found
                 if r['days_left'] is None or r['days_left'] >= 0]
        if not found:
            return [], f'TT lists no {ib_symbol} on {exchange}'
        return found, None

    def all_months(self, ib_symbol, exchange=None, trading_class=None,
                   back_months=30):
        found = self._months(ib_symbol, exchange, trading_class, True,
                             back_months)
        if found is None:
            return [], self.last_error
        return found, None

    # -- the account ----------------------------------------------------------

    def account_info(self):
        info = self.call('account')
        if not isinstance(info, dict):
            return None
        hello = self.hello or {}
        return SimpleNamespace(
            login=info.get('account') or hello.get('account'),
            server=f"TT {hello.get('environment') or ''}".strip(),
            company=info.get('company') or 'TT',
            name=info.get('account') or '', currency=info.get('currency')
            or 'USD', leverage=None, balance=info.get('balance'),
            credit=None, equity=info.get('equity'),
            margin=info.get('margin'), margin_free=info.get('margin_free'),
            margin_level=None, margin_so_call=None, margin_so_so=None,
            profit=info.get('open_pnl'))

    # -- orders (called by tt_broker.TTBroker ONLY) ---------------------------

    def submit(self, key, side, qty, order_type='LIMIT', tif='IOC',
               price=None, tag=''):
        row = self.call(ORDER_OPS[0], key=str(key), side=str(side),
                        qty=int(qty), type=order_type, tif=tif, price=price,
                        tag=tag)
        if not isinstance(row, dict):
            # Not "rejected": unknown. The broker reads it as nothing
            # filled and the reconciler reads TT's book next.
            return {'order_id': None, 'state': 'unknown', 'filled': 0.0,
                    'avg': None, 'error': self.last_error}
        return row

    def order_status(self, order_id):
        row = self.call('order.status', order_id=str(order_id))
        return row if isinstance(row, dict) else None

    def working_orders(self):
        rows = self.call('order.working')
        return rows if isinstance(rows, list) else None

    def cancel(self, order_id):
        answer = self.call(ORDER_OPS[1], order_id=str(order_id))
        return answer if isinstance(answer, dict) else \
            {'ok': False, 'error': self.last_error}

    def modify(self, order_id, price):
        answer = self.call(ORDER_OPS[2], order_id=str(order_id), price=price)
        return answer if isinstance(answer, dict) else \
            {'ok': False, 'error': self.last_error}

    def net_positions(self):
        rows = self.call('positions')
        if not isinstance(rows, dict):
            return None
        return {str(k): float(v or 0.0) for k, v in rows.items()}

    def fills(self, since=None):
        rows = self.call('fills', since=since)
        return rows if isinstance(rows, list) else None

    # -- the wire -------------------------------------------------------------

    def call(self, op, **args):
        """One question, one reply: the result, or None with the reason
        in `last_error`."""
        if self._sock is None:
            return None
        request_id = next(self._ids)
        slot = [threading.Event(), None]
        with self._lock:
            self._waiting[request_id] = slot
        try:
            if not self._write({'id': request_id, 'op': op, 'args': args}):
                return None
            if not slot[0].wait(self.reply_timeout):
                self.last_error = (f'the TT bridge did not answer {op} '
                                   f'within {self.reply_timeout:g}s')
                return None
        finally:
            with self._lock:
                self._waiting.pop(request_id, None)
        reply = slot[1] or {}
        if not reply.get('ok'):
            self.last_error = reply.get('error') or f'TT refused {op}'
            return None
        return reply.get('result')

    def _post(self, op, args):
        """A message whose reply nobody waits for (subscriptions)."""
        self._write({'id': next(self._ids), 'op': op, 'args': args})

    def _write(self, message):
        sock = self._sock
        if sock is None:
            return False
        try:
            with self._send_lock:
                sock.sendall((json.dumps(message) + '\n').encode('utf-8'))
            return True
        except OSError as exc:
            self.last_error = f'the TT bridge connection broke ({exc})'
            self._close()
            return False

    def _close(self):
        sock, self._sock = self._sock, None
        self._up = False
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _run(self):
        delay = 1.0
        while not self._stop.is_set():
            try:
                sock = socket.create_connection((self.host, self.port),
                                                timeout=3.0)
            except OSError as exc:
                self.last_error = (f'the TT bridge is not running on '
                                   f'{self.host}:{self.port} ({exc})')
                self._settled.set()
                self._stop.wait(delay)
                delay = min(delay * 2.0, self.reconnect_max_sec)
                continue
            delay = 1.0
            sock.settimeout(None)
            self._sock = sock
            self.last_error = 'connected to the TT bridge - waiting for TT'
            for key in list(self._subscribed):
                self._post('subscribe', {'key': key})
            self._read(sock)
            self._close()
            with self._lock:
                self._quotes.clear()
                for slot in self._waiting.values():
                    slot[0].set()             # their reply is None
            if not self._stop.is_set():
                self.last_error = ('the TT bridge closed the connection - '
                                   'reconnecting')

    def _read(self, sock):
        buffer = b''
        while not self._stop.is_set():
            try:
                chunk = sock.recv(65536)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while b'\n' in buffer:
                line, buffer = buffer.split(b'\n', 1)
                if line.strip():
                    self.handle(line.decode('utf-8', 'replace'))

    def handle(self, line):
        """One line from the bridge. Anything unreadable is logged and
        skipped - never a guess."""
        try:
            message = json.loads(line)
        except ValueError:
            logging.info('TT bridge: unreadable line skipped')
            return
        kind = message.get('type')
        if kind == 'reply':
            with self._lock:
                slot = self._waiting.get(message.get('id'))
            if slot is not None:
                slot[1] = message
                slot[0].set()
        elif kind == 'price' and message.get('error'):
            with self._lock:
                self._refused[str(message.get('key'))] = str(
                    message['error'])
                self._quotes.pop(str(message.get('key')), None)
        elif kind == 'price':
            key = str(message.get('key'))
            with self._lock:
                self._refused.pop(key, None)
                self._quotes[key] = {
                    'bid': _number(message.get('bid')),
                    'ask': _number(message.get('ask')),
                    'bid_qty': _number(message.get('bid_qty')),
                    'ask_qty': _number(message.get('ask_qty')),
                    'at': self.clock()}
        elif kind == 'hello':
            self.hello = message
            if message.get('version') != PROTOCOL_VERSION:
                self._up = False
                self.last_error = (
                    f"the TT bridge speaks version {message.get('version')}, "
                    f"Nexus {PROTOCOL_VERSION} - update both together")
                self._settled.set()
        elif kind == 'status':
            if self.hello and self.hello.get('version') != PROTOCOL_VERSION:
                return
            self._up = message.get('state') == 'UP'
            self.connected = self._up
            if not self._up:
                self.last_error = message.get('text') or 'TT is down'
                logging.error('TT bridge: %s', self.last_error)
            else:
                self.last_error = ''
            self._settled.set()


def _number(value):
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None
