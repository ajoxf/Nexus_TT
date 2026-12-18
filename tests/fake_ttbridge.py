"""A stand-in for the Nexus TT bridge (ttbridge/), for tests on Linux.

It speaks the bridge's JSON-lines protocol (version 2) on 127.0.0.1 and
answers every question from a simulated TT (`tttrader.tt_sim.SimTT`):
prices pushed for what is subscribed, contracts, history, the account,
the net positions, the fills and the order verbs. Nothing in it is
real TT; it is the wire, so the client is tested over a real socket.
"""

import json
import socket
import threading
import time

from tttrader.tt_sim import SimTT


class FakeTTBridge:
    def __init__(self, sim=None, version=2, up=True, push_every=0.02):
        self.sim = sim or SimTT()
        self.sim.initialize()
        self.version, self.up = version, up
        self.push_every = push_every
        self.received = []
        #: Ops answered with nothing at all (a bridge that hangs).
        self.silent = set()
        self.subscribed = set()
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(('127.0.0.1', 0))
        self._server.listen(1)
        self.port = self._server.getsockname()[1]
        self._client = None
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()
        threading.Thread(target=self._push, daemon=True).start()

    # -- the wire -----------------------------------------------------------

    def _send(self, message):
        client = self._client
        if client is not None:
            try:
                with self._send_lock:
                    client.sendall((json.dumps(message) + '\n')
                                   .encode('utf-8'))
            except OSError:
                pass

    def _serve(self):
        while not self._stop.is_set():
            try:
                client, _ = self._server.accept()
            except OSError:
                return
            self._client = client
            self._send({'type': 'hello', 'bridge': 'nexus-ttbridge',
                        'version': self.version, 'environment': 'UatCert',
                        'account': 'SIM-1'})
            self._send({'type': 'status', 'state': 'UP' if self.up
                        else 'DOWN', 'text': 'TT is up' if self.up
                        else 'TT: not logged in'})
            buffer = b''
            while not self._stop.is_set():
                try:
                    chunk = client.recv(65536)
                except OSError:
                    break
                if not chunk:
                    break
                buffer += chunk
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    self._handle(json.loads(line))
            self._client = None

    def _push(self):
        while not self._stop.is_set():
            if self.up:
                for key in list(self.subscribed):
                    refusal = getattr(self.sim, 'refusal', None)
                    words = refusal(key) if refusal else None
                    if words:
                        self._send({'type': 'price', 'key': key,
                                    'error': words})
                        continue
                    tick = self.sim.symbol_tick(key)
                    if tick is not None:
                        self._send({'type': 'price', 'key': key,
                                    'bid': tick.bid, 'ask': tick.ask,
                                    'bid_qty': tick.bid_size,
                                    'ask_qty': tick.ask_size})
            time.sleep(self.push_every)

    # -- the questions -----------------------------------------------------

    def _handle(self, message):
        self.received.append(message)
        op, args = message.get('op'), message.get('args') or {}
        if op in self.silent:
            return
        if op == 'subscribe':
            self.subscribed.add(str(args['key']))
            return
        if op == 'unsubscribe':
            self.subscribed.discard(str(args['key']))
            return
        try:
            ok, result = True, self._answer(op, args)
        except LookupError as exc:
            ok, result = False, str(exc)
        reply = {'type': 'reply', 'id': message.get('id'), 'ok': ok}
        reply['result' if ok else 'error'] = result
        self._send(reply)

    def _answer(self, op, args):
        sim = self.sim
        if not self.up:
            raise LookupError('TT: not logged in')
        if op == 'instrument':
            return sim.contract(args['key'])
        if op == 'find':
            return sim.find_symbols(args.get('pattern'), args.get('limit'))
        if op == 'months':
            if args.get('expired'):
                rows, why = sim.all_months(args['symbol'],
                                           args.get('exchange'),
                                           args.get('trading_class'))
            else:
                rows, why = sim.contract_months(args['symbol'],
                                                args.get('exchange'),
                                                args.get('trading_class'))
            if why and not rows:
                return []
            return [{k: v for k, v in r.items() if not k.startswith('_')}
                    for r in rows]
        if op == 'history':
            bars, what = sim.history_between(args['key'],
                                             args['timeframe_min'],
                                             args['start'], args['end'])
            return {'bars': bars, 'what': what}
        if op == 'rates':
            return sim.rates(args['key'], args['timeframe_min'],
                             args['count'])
        if op == 'account':
            info = sim.account_info()
            return {'account': 'SIM-1', 'balance': info.balance,
                    'equity': None, 'margin': None, 'currency': 'USD'}
        if op == 'positions':
            return sim.net_positions()
        if op == 'fills':
            return sim.fills(args.get('since'))
        if op == 'order.submit':
            return sim.submit(args['key'], args['side'], args['qty'],
                              args.get('type', 'LIMIT'),
                              args.get('tif', 'IOC'), price=args.get('price'),
                              tag=args.get('tag', ''))
        if op == 'order.status':
            return sim.order_status(args['order_id'])
        if op == 'order.working':
            return sim.working_orders()
        if op == 'order.cancel':
            return sim.cancel(args['order_id'])
        if op == 'order.modify':
            return sim.modify(args['order_id'], args['price'])
        raise LookupError(f'unknown op {op}')

    def stop(self):
        self._stop.set()
        client = self._client
        if client is not None:
            try:
                client.close()
            except OSError:
                pass
        self._server.close()
