"""A stand-in for TT's REST API, for the REST bridge's tests on Linux.

It answers the addresses ttrest/ uses, in the shapes ttrest/ reads -
which are themselves [confirm] until checked against TT's pages. So these
tests prove the bridge's plumbing (login, pacing, the protocol, the order
switch, the key never shown), not TT's real field names.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

KEY = 'k3yPUBLIC1'
SECRET = 's3cretPART9'
APP_KEY = f'{KEY}:{SECRET}'

GC = {'id': '7001', 'productSymbol': 'GC', 'alias': 'GC Feb27',
      'name': 'GC Feb27', 'marketName': 'CME', 'currency': 'USD',
      'pointValue': 100, 'tickSize': 0.1, 'productTypeId': 34,
      'expirationDate': '2027-02-24', 'lastTradingDate': '2027-02-24'}
MGC = dict(GC, id='7002', productSymbol='MGC', alias='MGC Feb27',
           name='MGC Feb27', pointValue=10)


class FakeTTRest:
    def __init__(self):
        self.calls = []                # (method, path, query, body)
        self.refuse_login = None       # TT's words, quoting the key
        self.forbid_login = False      # TT's gateway says 403
        self.instruments = {GC['id']: GC, MGC['id']: MGC}
        self.prices = {GC['id']: (2650.1, 2650.3), MGC['id']: (2650.0,
                                                               2650.4)}
        self.tokens = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, code, body):
                data = json.dumps(body).encode('utf-8')
                self.send_response(code)
                if code == 403:
                    self.send_header('x-amzn-ErrorType',
                                     'ForbiddenException:')
                    self.send_header('x-amzn-RequestId', 'req-42')
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _route(self, method):
                url = urlparse(self.path)
                length = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(length).decode('utf-8') if length \
                    else ''
                query = parse_qs(url.query)
                fake.calls.append((method, url.path, query, body))
                code, answer = fake.answer(method, url.path, query, body,
                                           self.headers)
                self._reply(code, answer)

            def do_GET(self):
                self._route('GET')

            def do_POST(self):
                self._route('POST')

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base = f'http://127.0.0.1:{self._server.server_address[1]}'
        threading.Thread(target=self._server.serve_forever,
                         daemon=True).start()

    def answer(self, method, path, query, body, headers):
        parts = path.strip('/').split('/')
        if parts[0] == 'ttid':
            if self.refuse_login:
                return 401, {'status': 'Failed',
                             'message': self.refuse_login}
            if self.forbid_login:
                return 403, {'message': 'Forbidden'}
            if parse_qs(body).get('app_key') != [APP_KEY] or \
                    headers.get('x-api-key') != KEY:
                return 401, {'status': 'Failed', 'message': 'bad key'}
            self.tokens += 1
            return 200, {'status': 'Ok', 'access_token': f'tok{self.tokens}',
                         'seconds_until_expiry': 3600}
        if headers.get('Authorization') != f'Bearer tok{self.tokens}':
            return 401, {'status': 'Failed', 'message': 'login expired'}
        if parts[0] == 'ttpds' and parts[2] == 'instrument':
            row = self.instruments.get(parts[3])
            if row is None:
                return 404, {'status': 'Failed',
                             'message': f'no instrument {parts[3]}'}
            return 200, {'status': 'Ok', 'instrument': [row]}
        if parts[0] == 'ttpds' and parts[2] == 'products':
            return 200, {'status': 'Ok', 'products': [
                {'id': 'p-gc', 'symbol': 'GC'}, {'id': 'p-mgc',
                                                 'symbol': 'MGC'}]}
        if parts[0] == 'ttpds' and parts[2] == 'instruments':
            symbol = {'p-gc': 'GC', 'p-mgc': 'MGC'}[query['productId'][0]]
            return 200, {'status': 'Ok', 'instruments': [
                r for r in self.instruments.values()
                if r['productSymbol'] == symbol]}
        if parts[0] == 'ttmd':
            bid, ask = self.prices[parts[3]]
            return 200, {'status': 'Ok', 'marketData': [
                {'bestBidPrice': bid, 'bestAskPrice': ask,
                 'bestBidQuantity': 4, 'bestAskQuantity': 6}]}
        if parts[0] == 'ttaccount':
            return 200, {'status': 'Ok', 'accounts': [
                {'id': 'a1', 'name': 'TTSIM1'}]}
        if parts[0] == 'ttorder' and method == 'POST' and \
                parts[2] == 'order' and len(parts) == 3:
            order = json.loads(body)
            return 200, {'status': 'Ok', 'order': [
                {'orderId': 'o1', 'ordStatus': 'Filled',
                 'cumQty': order['orderQty'], 'avgPx': order['price']}]}
        return 404, {'status': 'Failed', 'message': f'no route {path}'}

    def paths(self, prefix):
        return [c for c in self.calls if c[1].startswith(prefix)]

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
