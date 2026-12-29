"""TT's REST API for the Nexus TT REST bridge: the login, the pacing, and
the contract and price questions.

NOT YET CHECKED AGAINST TT. TT's REST documentation sits behind TT's
login and has not been read here: every address and every field name
below is written from general knowledge of TT's REST API 2.0 and is
marked [confirm]. They live in ONE table (PATHS) and a few small
`_parse_*` functions, so checking them against TT's pages is one edit.
A wrong guess fails loudly, in TT's own words - it is never read as a
price of 0, an empty book or "flat".

The app key is `key:secret`, as for the SDK bridge. It is sent only to
TT, never printed: every text this module gives out passes `blank()`.
"""

import threading
import time
import uuid

import requests

#: [confirm] TT's REST API host.
BASE = 'https://ttrestapi.trade.tt'

#: [confirm] TT's REST names of the environments Nexus offers.
ENVIRONMENTS = {
    'ProdSim': 'ext_prod_sim',
    'ProdLive': 'ext_prod_live',
    'UatCert': 'ext_uat_cert',
}

#: [confirm] every non-order address the bridge uses. The ORDER
#: addresses are in orders.py, and only there.
PATHS = {
    'token': '/ttid/{env}/token',
    'markets': '/ttpds/{env}/markets',
    'products': '/ttpds/{env}/products',
    'instruments': '/ttpds/{env}/instruments',
    'instrument': '/ttpds/{env}/instrument/{id}',
    # [confirm] the live bid / ask of one instrument: Orient says TT
    # Standard's REST API has real-time prices; the address is not yet
    # known here.
    'price': '/ttmd/{env}/marketdata/{id}',
}

#: Requests a second, at most, unless TT_REST_PER_SECOND says otherwise.
#: [confirm] TT's own limit - Orient did not know it (28 Dec). Kept low
#: on purpose: a refused request (429) slows everything down further.
PER_SECOND = 4.0

#: The login is renewed this long before TT says it expires.
RENEW_EARLY_SEC = 120


class TTError(Exception):
    """TT said no, or could not be reached - in TT's own words."""


def blank(text, secret_parts):
    """`text` with every part of the app key (4+ characters) blanked."""
    text = str(text)
    for part in secret_parts:
        if len(part) >= 4:
            text = text.replace(part, '[key]')
    return text


class TTRest:
    """One TT REST login, paced. Thread-safe: the price poller and the
    desk's questions share it."""

    def __init__(self, app_key, environment='ProdSim', base=BASE,
                 per_second=PER_SECOND, session=None, clock=time.monotonic,
                 sleep=time.sleep):
        self._key = (app_key or '').strip()
        self._secret = [p for p in self._key.split(':') if p]
        self.environment = environment
        self.env = ENVIRONMENTS.get(environment, environment)
        self.base = base.rstrip('/')
        self._gap = 1.0 / per_second if per_second and per_second > 0 else 0
        self._session = session or requests.Session()
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._next_slot = 0.0
        self._token = None
        self._expires = 0.0
        self.requests_made = 0

    # -- words -------------------------------------------------------------

    def blank(self, text):
        return blank(text, self._secret)

    # -- the login ---------------------------------------------------------

    @property
    def key_id(self):
        """The app key's public half (before the ':')."""
        return self._key.split(':', 1)[0]

    def login(self):
        """Ask TT for an access token. Raises TTError in TT's words."""
        if not self._key:
            raise TTError('no TT_APP_KEY in .env')
        if ':' not in self._key:
            raise TTError('TT_APP_KEY must be the key and its secret, '
                          'key:secret, as TT Setup shows them')
        # [confirm] TT's REST login: the key in the x-api-key header, the
        # key:secret as app_key, grant_type user_app.
        answer = self._send('POST', PATHS['token'].format(env=self.env),
                            data={'grant_type': 'user_app',
                                  'app_key': self._key},
                            authorised=False)
        token = _parse_token(answer)
        if not token[0]:
            raise TTError('TT gave no access token: '
                          + self.blank(str(answer)[:200]))
        self._token = token[0]
        self._expires = self._clock() + max(60, token[1] - RENEW_EARLY_SEC)

    @property
    def logged_in(self):
        return bool(self._token) and self._clock() < self._expires

    # -- requests ----------------------------------------------------------

    def get(self, path, params=None):
        return self._authorised('GET', path, params=params)

    def post(self, path, body=None):
        return self._authorised('POST', path, json=body)

    def path(self, name, **values):
        return PATHS[name].format(env=self.env, **values)

    def _authorised(self, method, path, **kwargs):
        if not self.logged_in:
            self.login()
        try:
            return self._send(method, path, **kwargs)
        except _Expired:
            # TT ended the login early: once more, with a new one.
            self.login()
            return self._send(method, path, **kwargs)

    def _pace(self):
        """Wait for this request's slot, so TT's limit is never hit."""
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_slot)
            self._next_slot = slot + self._gap
        if slot > now:
            self._sleep(slot - now)

    def _send(self, method, path, authorised=True, params=None, **kwargs):
        self._pace()
        headers = {'x-api-key': self.key_id, 'accept': 'application/json'}
        if authorised:
            headers['Authorization'] = 'Bearer ' + self._token
        params = dict(params or {})
        # [confirm] TT asks every request for a unique requestId.
        params['requestId'] = f'nexus-tt--{uuid.uuid4()}'
        self.requests_made += 1
        try:
            response = self._session.request(
                method, self.base + path, headers=headers, params=params,
                timeout=10, **kwargs)
        except requests.RequestException as exc:
            raise TTError(self.blank(f'TT could not be reached: {exc}'))
        if response.status_code == 401 and authorised:
            raise _Expired()
        if response.status_code == 429:
            with self._lock:      # TT says slow down: one second's pause
                self._next_slot = max(self._next_slot, self._clock() + 1.0)
            raise TTError('TT: too many requests (429) - the REST limit '
                          'was reached; lower TT_REST_PER_SECOND in .env')
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if response.status_code >= 400:
            # TT's gateway names WHY in a header (a refused key and an
            # address that does not exist are both "Forbidden" in the
            # body, 29 Dec), and the request id lets TT find the call.
            why = response.headers.get('x-amzn-ErrorType') or ''
            why = why.split(':', 1)[0].strip()
            asked = response.headers.get('x-amzn-RequestId') or ''
            raise TTError(self.blank(
                f'TT: {_words(answer) or response.text[:200]} '
                f'(HTTP {response.status_code}'
                + (f', {why}' if why else '')
                + f', {method} {path}'
                + (f', TT request id {asked}' if asked else '') + ')'))
        if isinstance(answer, dict) and str(answer.get('status', 'Ok')) \
                .lower() not in ('ok', '200', 'success'):
            raise TTError(self.blank(f'TT: {_words(answer)}'))
        return answer

    # -- contracts and prices ---------------------------------------------

    def instrument(self, instrument_id):
        """The contract dict the desk reads, or TTError."""
        answer = self.get(self.path('instrument', id=instrument_id))
        return describe(_first(answer, 'instrument'), instrument_id)

    def months(self, market, product):
        """Every listed future of `product` on `market`: [contract dict]."""
        products = self.get(self.path('products'),
                            params={'marketId': market})
        product_id = _product_id(products, product)
        if product_id is None:
            raise TTError(f'TT lists no product {product} on market '
                          f'{market}')
        answer = self.get(self.path('instruments'),
                          params={'productId': product_id})
        rows = []
        for row in _many(answer, 'instruments'):
            if str(row.get('productTypeId', row.get('productType', '')))\
                    .lower() in ('', '34', 'future'):    # [confirm] future
                described = describe(row, row.get('id'))
                if described['con_id']:
                    rows.append(described)
        return rows

    def price(self, instrument_id):
        """{bid, ask, bid_qty, ask_qty}; a side TT does not give is None."""
        answer = self.get(self.path('price', id=instrument_id))
        return _parse_price(answer)


class _Expired(Exception):
    pass


# -- TT's answers, read in one place each ([confirm] every field) ---------

def _words(answer):
    if isinstance(answer, dict):
        for name in ('message', 'statusMessage', 'error', 'status'):
            if answer.get(name):
                return str(answer[name])
    return ''


def _parse_token(answer):
    """(access token, seconds it lasts)."""
    if not isinstance(answer, dict):
        return None, 0
    seconds = answer.get('seconds_until_expiry') or \
        answer.get('expires_in') or 3600
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        seconds = 3600
    return answer.get('access_token'), seconds


def _many(answer, name):
    if isinstance(answer, dict):
        rows = answer.get(name)
        if rows is None:
            rows = answer.get(name.rstrip('s'))
        if isinstance(rows, dict):
            rows = [rows]
        return [r for r in (rows or []) if isinstance(r, dict)]
    return [r for r in (answer or []) if isinstance(r, dict)] \
        if isinstance(answer, list) else []


def _first(answer, name):
    rows = _many(answer, name) or _many(answer, name + 's')
    if not rows:
        raise TTError(f'TT gave no {name}')
    return rows[0]


def _product_id(answer, product):
    for row in _many(answer, 'products'):
        if str(row.get('symbol') or row.get('name') or '').upper() == \
                str(product).upper():
            return row.get('id')
    return None


def _number(value):
    try:
        return None if value is None or value == '' else float(value)
    except (TypeError, ValueError):
        return None


def _day(value, width):
    """'yyyymm' / 'yyyymmdd' from TT's date, or None - never guessed."""
    if value in (None, ''):
        return None
    digits = ''.join(ch for ch in str(value)[:10] if ch.isdigit())
    if len(digits) >= 8:
        return digits[:width]
    try:              # TT may give epoch nanoseconds [confirm]
        seconds = float(value)
        if seconds > 1e12:
            seconds /= 1e9
        return time.strftime('%Y%m%d', time.gmtime(seconds))[:width]
    except (TypeError, ValueError):
        return None


def describe(row, instrument_id=None):
    """TT's instrument -> the contract dict both bridges give the desk.
    A field TT does not give is None: the desk then trades nothing on it
    and says which field is missing."""
    row = row or {}
    expiry = row.get('expirationDate') or row.get('maturityDate')
    last = row.get('lastTradingDate') or expiry
    product = row.get('productSymbol') or row.get('product') or \
        row.get('symbol')
    return {
        'con_id': str(row.get('id') or instrument_id or '') or None,
        'symbol': product,
        'local_symbol': row.get('alias') or row.get('name'),
        'trading_class': product,
        'exchange': row.get('marketName') or row.get('market') or
        row.get('marketId'),
        'currency': row.get('currency') or row.get('currencyCode'),
        'multiplier': _number(row.get('pointValue')),
        'price_magnifier': 1,
        'min_tick': _number(row.get('tickSize')),
        'contract_month': _day(expiry, 6),
        'last_trade_date': _day(last, 8),
        'time_zone': 'US/Central',
        'name': row.get('name') or row.get('alias'),
    }


def _parse_price(answer):
    """[confirm] TT's market-data answer -> best bid / ask and sizes."""
    row = answer
    if isinstance(answer, dict):
        for name in ('marketData', 'prices', 'data'):
            if answer.get(name) is not None:
                row = answer[name]
                break
    if isinstance(row, list):
        row = row[0] if row else {}
    row = row if isinstance(row, dict) else {}

    def pick(*names):
        for name in names:
            if row.get(name) is not None:
                return _number(row[name])
        return None
    return {
        'bid': pick('bestBidPrice', 'bidPrice', 'bid'),
        'ask': pick('bestAskPrice', 'askPrice', 'ask'),
        'bid_qty': pick('bestBidQuantity', 'bidQuantity', 'bidQty'),
        'ask_qty': pick('bestAskQuantity', 'askQuantity', 'askQty'),
    }
