"""The REST bridge's side facing the desk: protocol version 2
(tttrader/tt_bridge.py), on 127.0.0.1, exactly as ttbridge/ speaks it -
the desk cannot tell which bridge is running.

Prices: TT's REST API answers questions, it does not stream, so the
bridge ASKS for each subscribed contract's bid and ask in turn, as fast
as the pacing in tt_rest.py allows, and pushes each answer to the desk.
With N contracts subscribed and R requests a second, each contract is
fresh every N / R seconds; the window says so at the start.
"""

import json
import socket
import threading

from .orders import OPS as ORDER_OPS
from .tt_rest import TTError

PROTOCOL_VERSION = 2


class _Client:
    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        self.subscribed = set()


class BridgeServer:
    def __init__(self, rest, orders, port=8040, host='127.0.0.1',
                 account='', retry_sec=30.0, say=print):
        self.rest, self.orders = rest, orders
        self.host, self.port = host, port
        self.account = account
        self.retry_sec = retry_sec
        self._say = say
        self.up = False
        self.last_status = 'waiting for TT'
        self._clients = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._server = None

    # -- running -----------------------------------------------------------

    def start(self):
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind((self.host, self.port))
        self._server.listen(8)
        self.port = self._server.getsockname()[1]
        for target, name in ((self._accept, 'accept'),
                             (self._login, 'login'),
                             (self._prices, 'prices')):
            threading.Thread(target=target, name='ttrest-' + name,
                             daemon=True).start()
        return self

    def stop(self):
        self._stop.set()
        try:
            self._server.close()
        except OSError:
            pass
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.sock.close()
            except OSError:
                pass

    def wait(self):
        self._stop.wait()

    # -- TT ----------------------------------------------------------------

    def status(self, up, text):
        """TT's word, in this window and to every desk - the key blanked."""
        shown = self.rest.blank(text)
        self.up = up
        self.last_status = shown
        self._say('[ttrest] ' + shown)
        self._broadcast({'type': 'status', 'state': 'UP' if up else 'DOWN',
                         'text': shown})

    def _login(self):
        while not self._stop.is_set():
            if not self.up:
                try:
                    self.rest.login()
                    why = self.orders.start()
                    if why:
                        self.status(False, why)
                    else:
                        self.status(True, 'TT is up (REST API)')
                        if not self.orders.checked:
                            self._say('[ttrest] orders are switched OFF '
                                      'until the REST order addresses are '
                                      'checked - prices and contracts only')
                except TTError as exc:
                    self.status(False, f'TT login failed: {exc}')
            self._stop.wait(self.retry_sec)

    def _prices(self):
        while not self._stop.is_set():
            with self._lock:
                keys = sorted(set().union(
                    *(c.subscribed for c in self._clients)))
            if not self.up or not keys:
                self._stop.wait(0.2)
                continue
            for key in keys:
                if self._stop.is_set():
                    return
                try:
                    message = {'type': 'price', 'key': key,
                               **self.rest.price(key)}
                except TTError as exc:
                    message = {'type': 'price', 'key': key,
                               'error': str(exc)}
                self._push(key, message)

    # -- the desk ----------------------------------------------------------

    def _accept(self):
        while not self._stop.is_set():
            try:
                sock, _ = self._server.accept()
            except OSError:
                return
            client = _Client(sock)
            threading.Thread(target=self._serve, args=(client,),
                             name='ttrest-client', daemon=True).start()

    def _serve(self, client):
        self._say('[ttrest] Nexus connected')
        with self._lock:
            self._clients.append(client)
        self._send(client, {'type': 'hello', 'bridge': 'nexus-ttrest',
                            'version': PROTOCOL_VERSION,
                            'environment': self.rest.environment,
                            'account': self.account})
        # TT's LAST word, not "waiting": the desk usually connects after
        # TT has answered the login (28 Dec).
        self._send(client, {'type': 'status',
                            'state': 'UP' if self.up else 'DOWN',
                            'text': 'TT is up (REST API)' if self.up
                            else self.last_status})
        buffer = b''
        try:
            while not self._stop.is_set():
                chunk = client.sock.recv(65536)
                if not chunk:
                    break
                buffer += chunk
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    self._handle(client, line)
        except OSError:
            pass
        finally:
            with self._lock:
                if client in self._clients:
                    self._clients.remove(client)
            try:
                client.sock.close()
            except OSError:
                pass
            self._say('[ttrest] Nexus disconnected')

    def _handle(self, client, line):
        try:
            message = json.loads(line)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        op = message.get('op') or ''
        args = message.get('args') or {}
        key = str(args.get('key') or '')
        if op == 'subscribe':
            with self._lock:
                client.subscribed.add(key)
            return
        if op == 'unsubscribe':
            with self._lock:
                client.subscribed.discard(key)
            return
        ok, result = self._answer(op, args, key)
        reply = {'type': 'reply', 'id': message.get('id'), 'ok': ok}
        reply['result' if ok else 'error'] = result
        self._send(client, reply)

    def _answer(self, op, args, key):
        if op in ('history', 'rates'):
            # Bars come from IBKR (ib_history.py), as NEXUS IB reads them.
            return False, 'TT: no price history through the REST bridge'
        if op == 'find':
            return True, []
        if not self.up:
            return False, self.last_status
        try:
            if op == 'instrument':
                return True, self.rest.instrument(key)
            if op == 'months':
                return True, self.rest.months(args.get('market'),
                                              args.get('product'))
        except TTError as exc:
            return False, str(exc)
        if op in ORDER_OPS:
            return self.orders.handle(op, args)
        return False, f'unknown op {op}'

    # -- the wire ----------------------------------------------------------

    def _send(self, client, message):
        data = (json.dumps(message) + '\n').encode('utf-8')
        try:
            with client.lock:
                client.sock.sendall(data)
        except OSError:
            pass

    def _broadcast(self, message):
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            self._send(client, message)

    def _push(self, key, message):
        with self._lock:
            clients = [c for c in self._clients if key in c.subscribed]
        for client in clients:
            self._send(client, message)


def free_port_in_use(host, port):
    """True if something already listens on host:port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0
