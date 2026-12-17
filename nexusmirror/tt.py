"""TT, through the Mirror's own TT order service (`ttservice/`, C#, TT
.NET SDK), over 127.0.0.1. One service per TT environment (SIM, LIVE).

The service holds the TT connection and no rules; every rule is here, in
Python. Protocol version 1, one JSON object a line, both ways:

  Mirror -> service
    {"op": "lookup", "key", "market", "product", "type": "FUT"|"SPREAD",
     "alias"}                                 find an instrument, then
                                              stream its prices
    {"op": "order", "tag", "key", "account", "side": "BUY"|"SELL",
     "qty", "price"}                          a LIMIT, day order, tagged
    {"op": "modify", "tag", "price"}          re-price a working order
    {"op": "cancel", "tag"}
    {"op": "sync", "account"}                 send every order, fill and
                                              position TT holds today
                                              (after a connect)

  service -> Mirror
    {"type": "hello", "service": "nexus-ttservice", "version": 1,
     "environment": "ProdSim"|"ProdLive", "orders": true}
    {"type": "status", "state": "UP"|"DOWN", "text"}
    {"type": "instrument", "key", "found", "name", "tick_size",
     "point_value", "currency"} | {..., "found": false, "error"}
    {"type": "price", "key", "bid", "ask", "bid_qty", "ask_qty",
     "state": TT's trading state}
    {"type": "order", "tag", "order_id", "key", "account", "side", "qty",
     "price", "filled", "state": "WORKING"|"FILLED"|"CANCELLED"|
     "REJECTED", "text": TT's own words}
    {"type": "fill", "fill_id", "tag" (null for an order not ours),
     "order_id", "key", "account", "side", "qty", "price", "at",
     "legs": [{"key", "side", "qty", "price"}] for a listed spread}
    {"type": "position", "account", "key", "net"}
    {"type": "account", "account", "margin", "currency"}

Every order the Mirror sends carries its tag (TT's order text field):
the tag is how a restart finds what is already at TT (rule 6).
"""

import json
import logging
import socket
import threading
import time

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
DONE = ('FILLED', 'CANCELLED', 'REJECTED')


class TTError(RuntimeError):
    """An order could not be handed to TT (down, refused by the guard)."""


class TTBook:
    """What TT has told us: the same for the real client and the fake."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.RLock()
        self.instruments = {}       # key -> instrument answer
        self.quotes = {}            # key -> {'bid','ask','state','at'}
        self.orders = {}            # tag -> order
        self.fills = {}             # fill_id -> fill
        self.positions = {}         # account -> {key: net}
        self.accounts = {}          # account -> {'margin', ...}
        self.up = False
        self.text = 'not connected'

    def on_message(self, msg):
        kind = msg.get('type')
        now = self.clock()
        with self.lock:
            if kind == 'status':
                self.up = msg.get('state') == 'UP'
                self.text = msg.get('text') or msg.get('state') or ''
            elif kind == 'instrument':
                self.instruments[str(msg.get('key'))] = msg
            elif kind == 'price':
                self.quotes[str(msg.get('key'))] = dict(msg, at=now)
            elif kind == 'order':
                tag = msg.get('tag')
                if tag:
                    row = self.orders.setdefault(tag, {'tag': tag})
                    row.update({k: v for k, v in msg.items()
                                if k != 'type'})
                    row['updated_at'] = now
            elif kind == 'fill':
                fid = str(msg.get('fill_id') or '')
                if fid and fid not in self.fills:
                    self.fills[fid] = dict(msg, seen_at=now)
            elif kind == 'position':
                self.positions.setdefault(msg.get('account'), {})[
                    str(msg.get('key'))] = float(msg.get('net') or 0)
            elif kind == 'account':
                self.accounts[msg.get('account')] = msg

    # -- reads, the same for every client ----------------------------------

    def is_up(self):
        with self.lock:
            return self.up, self.text

    def instrument(self, key):
        with self.lock:
            return self.instruments.get(str(key))

    def quote(self, key):
        with self.lock:
            q = self.quotes.get(str(key))
            return dict(q) if q else None

    def order(self, tag):
        """The order as TT last reported it, with its fills added up:
        'filled' and 'avg_price' from the FILLS (never from a status line
        alone), 'fills' the list."""
        with self.lock:
            row = self.orders.get(tag)
            if row is None:
                return None
            out = dict(row)
            fills = [f for f in self.fills.values() if f.get('tag') == tag]
            qty = sum(float(f.get('qty') or 0) for f in fills)
            out['fills'] = fills
            out['filled'] = max(qty, float(row.get('filled') or 0)) \
                if not fills else qty
            out['avg_price'] = (sum(float(f['qty']) * float(f['price'])
                                    for f in fills) / qty) if qty else None
            return out

    def orders_like(self, prefix):
        """Every order whose tag starts with `prefix` (all attempts)."""
        with self.lock:
            tags = [t for t in self.orders if t.startswith(prefix)]
        return [self.order(t) for t in sorted(tags)]

    def all_fills(self, since=0.0):
        with self.lock:
            return [dict(f) for f in self.fills.values()
                    if float(f.get('at') or f.get('seen_at') or 0) >= since]

    def position(self, account, key):
        with self.lock:
            acct = self.positions.get(account)
            if acct is None:
                return None
            return acct.get(str(key), 0.0)

    def positions_of(self, account):
        with self.lock:
            acct = self.positions.get(account)
            return None if acct is None else dict(acct)

    def account(self, account):
        with self.lock:
            row = self.accounts.get(account)
            return dict(row) if row else None


class SocketTTClient(TTBook):
    """One TT order service, reconnecting with backoff."""

    def __init__(self, environment, host='127.0.0.1', port=8031,
                 clock=time.time, start=True):
        super().__init__(clock=clock)
        self.environment = environment
        self.host, self.port = host, int(port)
        self.hello = None
        self.text = f'the TT {environment} service is not running on ' \
                    f'{host}:{port}'
        self._sock = None
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        self._wanted = {}           # key -> lookup request
        self._accounts = set()
        if start:
            threading.Thread(target=self._run, daemon=True,
                             name=f'tt-{environment}').start()

    # -- writes ----------------------------------------------------------

    def lookup(self, key, request):
        self._wanted[str(key)] = dict(request)
        self._send(dict(request, op='lookup', key=str(key)), quiet=True)

    def watch_account(self, account):
        self._accounts.add(account)
        self._send({'op': 'sync', 'account': account}, quiet=True)

    def place(self, tag, key, account, side, qty, price):
        with self.lock:
            if tag in self.orders:
                raise TTError(f'order {tag} was already sent')
            self.orders[tag] = {'tag': tag, 'key': str(key),
                                'account': account, 'side': side,
                                'qty': qty, 'price': price, 'filled': 0,
                                'state': 'PENDING',
                                'sent_at': self.clock()}
        self._send({'op': 'order', 'tag': tag, 'key': str(key),
                    'account': account, 'side': side, 'qty': qty,
                    'price': price})

    def modify(self, tag, price):
        self._send({'op': 'modify', 'tag': tag, 'price': price})
        with self.lock:
            if tag in self.orders:
                self.orders[tag]['price'] = price

    def cancel(self, tag):
        self._send({'op': 'cancel', 'tag': tag})

    def stop(self):
        self._stop.set()
        self._close()

    # -- the connection -------------------------------------------------

    def _send(self, msg, quiet=False):
        line = (json.dumps(msg) + '\n').encode()
        with self._send_lock:
            sock = self._sock
            if sock is None:
                if quiet:
                    return
                raise TTError(self.text)
            try:
                sock.sendall(line)
            except OSError as e:
                self._close()
                if not quiet:
                    raise TTError(f'TT {self.environment} service: {e}')

    def _close(self):
        with self._send_lock:
            sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        with self.lock:
            self.up = False

    def _run(self):
        wait = 1.0
        while not self._stop.is_set():
            try:
                sock = socket.create_connection((self.host, self.port),
                                                timeout=5)
                sock.settimeout(None)
            except OSError:
                with self.lock:
                    self.up = False
                    self.text = (f'the TT {self.environment} service is not '
                                 f'running on {self.host}:{self.port}')
                self._stop.wait(wait)
                wait = min(wait * 2, 30.0)
                continue
            wait = 1.0
            with self._send_lock:
                self._sock = sock
            for key, request in list(self._wanted.items()):
                self._send(dict(request, op='lookup', key=key), quiet=True)
            for account in list(self._accounts):
                self._send({'op': 'sync', 'account': account}, quiet=True)
            try:
                for raw in sock.makefile('rb'):
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        log.warning('TT service sent a line that is not '
                                    'JSON')
                        continue
                    if msg.get('type') == 'hello':
                        self.hello = msg
                        if msg.get('version') != PROTOCOL_VERSION:
                            log.error('TT service speaks version %s, not %s',
                                      msg.get('version'), PROTOCOL_VERSION)
                        continue
                    self.on_message(msg)
            except OSError:
                pass
            self._close()
            with self.lock:
                self.text = f'the TT {self.environment} service went away'


class OrderGate:
    """The one door every order goes through.

    Below phase 2 nothing is sent at all; LIVE is closed below phase 4
    (`config.orders_allowed`). Reads pass straight through."""

    def __init__(self, client, allowed):
        self.client = client
        self.allowed = bool(allowed)
        self.environment = getattr(client, 'environment', None)

    def __getattr__(self, name):
        return getattr(self.client, name)

    def _check(self):
        if not self.allowed:
            raise TTError(f'orders to TT {self.environment} are not allowed '
                          f'in this phase')
        up, text = self.client.is_up()
        if not up:
            raise TTError(text)

    def place(self, *args, **kw):
        self._check()
        return self.client.place(*args, **kw)

    def modify(self, *args, **kw):
        self._check()
        return self.client.modify(*args, **kw)

    def cancel(self, tag):
        # A cancel only ever takes risk OFF: allowed whenever TT is up.
        up, text = self.client.is_up()
        if not up:
            raise TTError(text)
        return self.client.cancel(tag)
