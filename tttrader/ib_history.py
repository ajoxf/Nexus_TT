"""PRICE HISTORY: TT first, then IBKR - the source NEXUS IB uses.

TT's .NET SDK streams prices but keeps no bars, so the Nexus TT bridge
answers a history question with "TT: no price history". Where TT gives
no history, the bars come from where NEXUS IB reads them:
`reqHistoricalData` on IB Gateway (or TWS), MIDPOINT, then BID_ASK's
mid - through `ib_feed.py`, the SAME file as NEXUS IB's (only the
package name differs), so a fix carries across as SHARED.md says.

IBKR here is HISTORY ONLY:

- `ib_feed` connects READ-ONLY (`readonly=True`, no orders or positions
  fetched), and this module asks it for contracts and bars and nothing
  else: no live price is ever read from IBKR - the desk's prices are
  TT's. `tests/test_one_order_path.py` fails the build if an IB order
  call appears anywhere, or the IB library is imported outside
  `ib_feed.py`.
- It connects only when a history question is asked and TT had none,
  and only when `.env` says IB_HISTORY=on. Nothing logs in: the trader
  logs into IB Gateway themselves; no IBKR password exists here.

WHICH IBKR CONTRACT. A TT instrument is matched to ONE IBKR future by
its product, its LAST TRADE DATE, its multiplier and its currency -
never by the symbol alone (GC and MGC differ by 10x). TT's
`contract_month` is the EXPIRY month (CL Feb27 expires in January), so
it is not compared. If no IBKR contract matches, or more than one does,
the leg has no history and says so in words; nothing is guessed.

`history_source[key]` says where each leg's bars came from ("TT",
"IBKR MIDPOINT", "IBKR BID_ASK"), and `history_note[key]` why there are
none.
"""

import logging
import os
import threading
from types import SimpleNamespace

log = logging.getLogger(__name__)

#: NEXUS IB uses client id 17; a different default lets both desks share
#: one IB Gateway.
DEFAULT_CLIENT_ID = 27

#: IB Gateway 4001 live / 4002 paper, TWS 7496 / 7497 - NEXUS IB's.
PORTS = {'GATEWAY': (4001, 4002), 'TWS': (7496, 7497)}

#: TT lists NYMEX, COMEX, CBOT and CME as ONE market, `CME`, so IBKR is
#: asked for the product across its exchanges and the match below - last
#: trade date, multiplier, currency - decides.

ON_WORDS = ('1', 'on', 'true', 'yes')


def settings(env=None):
    """The IB Gateway connection for history, from `.env`: the same keys
    as NEXUS IB (IB_APP, IB_HOST, IB_PORT, IB_CLIENT_ID, IB_PAPER) plus
    IB_HISTORY=on to use it. Nothing here is a secret."""
    env = os.environ if env is None else env

    def word(name, default=''):
        return str(env.get(name, default) or '').strip()

    app = 'TWS' if word('IB_APP', 'GATEWAY').upper() == 'TWS' else 'GATEWAY'
    paper = word('IB_PAPER', 'false').lower() in ON_WORDS + ('paper',)
    live, paper_port = PORTS[app]
    try:
        port = int(word('IB_PORT')) if word('IB_PORT') else (
            paper_port if paper else live)
    except ValueError:
        port = paper_port if paper else live
    try:
        client_id = int(word('IB_CLIENT_ID')) if word('IB_CLIENT_ID') \
            else DEFAULT_CLIENT_ID
    except ValueError:
        client_id = DEFAULT_CLIENT_ID
    return SimpleNamespace(
        enabled=word('IB_HISTORY').lower() in ON_WORDS, name='ibkr-history',
        app=app, host=word('IB_HOST') or '127.0.0.1', port=port,
        client_id=client_id, paper=paper)


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _day(value):
    text = str(value or '').strip()[:8]
    return text if len(text) == 8 and text.isdigit() else None


def match(tt_contract, ib_rows):
    """The ONE IBKR contract for a TT instrument: (row, None) or
    (None, why). Product, last trade date, multiplier and currency must
    all agree; the symbol alone never decides."""
    tt = tt_contract or {}
    product = str(tt.get('symbol') or '').upper()
    day = _day(tt.get('last_trade_date'))
    mult = _number(tt.get('multiplier'))
    ccy = str(tt.get('currency') or '').upper()
    name = tt.get('local_symbol') or tt.get('con_id')
    if not product or day is None or mult is None or not ccy:
        missing = [w for w, v in (('product', product), ('last trade date',
                                  day), ('multiplier', mult),
                                  ('currency', ccy)) if not v]
        return None, (f'TT gave no {", ".join(missing)} for {name}, so '
                      f'no IBKR contract can be matched')
    found = []
    for row in ib_rows or ():
        if product not in (str(row.get('symbol') or '').upper(),
                           str(row.get('trading_class') or '').upper()):
            continue
        if _day(row.get('last_trade_date')) != day:
            continue
        if _number(row.get('multiplier')) != mult:
            continue
        if str(row.get('currency') or '').upper() != ccy:
            continue
        found.append(row)
    if len(found) == 1:
        return found[0], None
    if not found:
        return None, (f'IBKR lists no {product} future last trading '
                      f'{day} with multiplier {mult:g} {ccy} (TT {name})')
    names = ', '.join(str(r.get('local_symbol') or r.get('con_id'))
                      for r in found)
    return None, (f'IBKR lists {len(found)} contracts that fit TT {name} '
                  f'({names}) - not choosing one')


class TTHistory:
    """The TT bridge client, with history from IBKR where TT has none.

    Everything that is not a history question is TT's own answer
    (`__getattr__`), orders included - so `TTBroker` wraps this exactly
    as it wraps the bridge, and the one order path stays the broker's.
    """

    def __init__(self, tt, ib_settings=None, ib_factory=None):
        self.tt = tt
        self.ib_settings = ib_settings or settings()
        #: Builds the IBFeed; tests hand in one over tests/fake_ib.
        self._ib_factory = ib_factory
        self._ib = None
        self._ib_lock = threading.Lock()
        #: TT key -> IBKR con id (str), or None with the why in `history_note`
        self._matched = {}
        self.history_source = {}
        self.history_note = {}

    def __getattr__(self, name):
        if name.startswith('__') or name in ('tt',):
            raise AttributeError(name)
        return getattr(self.tt, name)

    # -- IBKR ----------------------------------------------------------------

    def ib(self):
        """The IBKR history connection, made the first time TT had no
        bars - or None, with the why in `ib_note`."""
        if not self.ib_settings.enabled:
            self.ib_note = ('TT gives no price history, and IBKR history '
                            'is off - switch it on under IBKR price '
                            'history on the Exchanges page and log '
                            'into IB Gateway, as for NEXUS IB')
            return None
        with self._ib_lock:
            if self._ib is None:
                if self._ib_factory is not None:
                    self._ib = self._ib_factory(self.ib_settings)
                else:
                    from .ib_feed import IBFeed
                    self._ib = IBFeed(self.ib_settings)
                    try:
                        self._ib.initialize()
                    except Exception as exc:      # it reconnects itself
                        log.warning('IBKR history: %s', exc)
        if not self._ib.is_alive():
            s = self.ib_settings
            self.ib_note = (f'IBKR did not answer on {s.host}:{s.port} - is '
                            f'IB Gateway running and logged in? '
                            f'({self._ib.last_error or "no answer"})')
            return None
        self.ib_note = None
        return self._ib

    def ib_contract(self, key):
        """The IBKR con id for a TT key (str), or None with the why in
        `history_note[key]`."""
        key = str(key)
        if self._matched.get(key):
            return self._matched[key]
        ib = self.ib()
        if ib is None:
            self.history_note[key] = self.ib_note
            return None
        tt = self.tt.contract(key)
        if not tt:
            self.history_note[key] = f'TT does not know instrument {key}'
            return None
        rows, why = ib.all_months(tt.get('symbol'), None)
        if not rows:
            self.history_note[key] = why or 'IBKR lists nothing'
            return None
        row, why = match(tt, rows)
        if row is None:
            self.history_note[key] = why
            return None
        self._matched[key] = str(row['con_id'])
        log.info('history for TT %s (%s) from IBKR %s (%s)', key,
                 tt.get('local_symbol'), row['con_id'],
                 row.get('local_symbol'))
        return self._matched[key]

    # -- history -------------------------------------------------------------

    def rates(self, symbol, timeframe_min, count, *args, **kwargs):
        key = str(symbol)
        bars = self.tt.rates(symbol, timeframe_min, count)
        if bars:
            self.history_source[key] = 'TT'
            return bars
        con = self.ib_contract(key)
        if con is None:
            return None
        bars = self._ib.rates(con, timeframe_min, count)
        if not bars:
            self.history_note[key] = (self._ib.last_error
                                      or 'IBKR returned no history')
            return None
        what = self._ib.history_source.get(con) or 'MIDPOINT'
        self.history_source[key] = f'IBKR {what}'
        self.history_note.pop(key, None)
        return bars

    def history_between(self, symbol, timeframe_min, start, end):
        key = str(symbol)
        reader = getattr(self.tt, 'history_between', None)
        bars, source = (reader(symbol, timeframe_min, start, end)
                        if reader else (None, None))
        if bars:
            self.history_source[key] = source or 'TT'
            return bars, source or 'TT'
        con = self.ib_contract(key)
        if con is None:
            return None, self.history_note.get(key)
        bars, what = self._ib.history_between(con, timeframe_min, start, end)
        if not bars:
            self.history_note[key] = what
            return None, what
        self.history_source[key] = f'IBKR {what}'
        return bars, f'IBKR {what}'

    def history_status(self):
        """What the screen says about history: on/off, where, connected."""
        s = self.ib_settings
        return {'enabled': s.enabled, 'host': s.host, 'port': s.port,
                'client_id': s.client_id,
                'connected': bool(self._ib is not None
                                  and self._ib.is_alive()),
                'sources': dict(self.history_source),
                'notes': dict(self.history_note)}

    def _stop_ib(self):
        if self._ib is not None:
            try:
                self._ib.shutdown()
            except Exception:
                pass

    def shutdown(self):
        self._stop_ib()
        return self.tt.shutdown()

    def close(self):
        self._stop_ib()
        closer = getattr(self.tt, 'close', None) or getattr(
            self.tt, 'shutdown', None)
        if closer is not None:
            closer()


def with_ib_history(bridge, ib_settings=None, ib_factory=None):
    """The bridge client, with IBKR history behind it."""
    return TTHistory(bridge, ib_settings=ib_settings, ib_factory=ib_factory)
