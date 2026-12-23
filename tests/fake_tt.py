"""A TT made of a table, behind the real bridge protocol, for the picker
and history tests.

    tt = FakeTT()
    tt.add_future(1001, 'GC', 'GCG7', 'COMEX', 100, 0.10, '20270224')
    tt.quote(1001, 2650.0, 2650.3)
    tt.bars[1001] = [...]
    feed = tt_feed(tt)          # a tt_bridge.BridgeClient, connected

Every question goes over a socket to `fake_ttbridge.FakeTTBridge`, which
answers from this table - so what the desk reads is what the bridge
client parsed, as on the trading PC.
"""

import time

from fake_ttbridge import FakeTTBridge
from tttrader.tt_bridge import BridgeClient


class FakeTT:
    def __init__(self):
        self.contracts = {}
        self.prices = {}
        self.bars = {}
        self.refused = {}              # market -> TT's words
        self.history_calls = []
        self.connected = False

    # -- the table -------------------------------------------------------

    def add_future(self, con_id, symbol, local_symbol, exchange,
                   multiplier, min_tick, last_trade_date, trading_class=None,
                   currency='USD', price_magnifier=1, contract_month=None,
                   hours='20261130:1700-20261201:1600',
                   liquid_hours='20261201:0830-20261201:1330',
                   expired=False):
        self.contracts[int(con_id)] = dict(
            expired=expired, con_id=int(con_id), symbol=symbol,
            local_symbol=local_symbol, exchange=exchange,
            multiplier=multiplier, min_tick=min_tick,
            last_trade_date=last_trade_date,
            trading_class=trading_class or symbol, currency=currency,
            price_magnifier=price_magnifier,
            contract_month=contract_month or last_trade_date[:6],
            hours=hours, liquid_hours=liquid_hours, time_zone='US/Central')
        return int(con_id)

    def quote(self, con_id, bid, ask):
        self.prices[int(con_id)] = (bid, ask)

    def refuse(self, exchange, words=None):
        self.refused[exchange] = words or (
            f'TT: no market data permission for {exchange}')

    # -- what the fake bridge asks ----------------------------------------

    def initialize(self):
        self.connected = True
        return True

    def _row(self, key):
        try:
            return self.contracts.get(int(str(key)))
        except ValueError:
            return None

    def contract(self, key):
        row = self._row(key)
        return None if row is None else dict(row)

    def refusal(self, key):
        row = self._row(key)
        return self.refused.get((row or {}).get('exchange'))

    def symbol_tick(self, key):
        row = self._row(key)
        if row is None or self.refusal(key):
            return None
        bid, ask = self.prices.get(row['con_id'], (None, None))
        if bid is None or ask is None:
            return None
        from types import SimpleNamespace
        return SimpleNamespace(bid=bid, ask=ask, bid_size=5, ask_size=7)

    def find_symbols(self, pattern, limit=40):
        needle = str(pattern or '').upper()
        return [{'symbol': str(r['con_id']), 'description': r['local_symbol']}
                for r in self.contracts.values()
                if needle in r['local_symbol'] or needle in r['symbol']
                ][:limit]

    def _months(self, symbol, exchange, trading_class, expired):
        rows = [dict(r) for r in self.contracts.values()
                if r['symbol'] == symbol
                and (exchange is None or r['exchange'] == exchange)
                and (trading_class is None
                     or r['trading_class'] == trading_class)
                and (expired or not r['expired'])]
        rows.sort(key=lambda r: r['last_trade_date'])
        return rows

    def contract_months(self, symbol, exchange=None, trading_class=None):
        rows = self._months(symbol, exchange, trading_class, False)
        return rows, (None if rows else f'TT lists no {symbol}')

    def all_months(self, symbol, exchange=None, trading_class=None,
                   back_months=30):
        return self._months(symbol, exchange, trading_class, True), None

    def history_between(self, key, timeframe_min, start, end):
        self.history_calls.append((int(str(key)), timeframe_min, start, end))
        rows = self.bars.get(int(str(key))) or []
        out = []
        for bar in rows:
            at = bar.get('time', bar.get('date'))
            if start <= at < end:
                out.append({'time': at, 'open': bar['open'],
                            'high': bar['high'], 'low': bar['low'],
                            'close': bar['close'],
                            'volume': bar.get('volume', 0)})
        return (out or None), ('TT' if out else 'no bars')

    def rates(self, key, timeframe_min, count):
        rows = self.bars.get(int(str(key))) or []
        out = [{'time': b.get('time', b.get('date')), 'open': b['open'],
                'high': b['high'], 'low': b['low'], 'close': b['close'],
                'volume': b.get('volume', 0)} for b in rows]
        return out[-int(count):] or None

    def account_info(self):
        from types import SimpleNamespace
        return SimpleNamespace(balance=None)

    def net_positions(self):
        return {}

    def fills(self, since=None):
        return []


def tt_feed(tt, wait=3.0):
    """A BridgeClient connected to a fake bridge serving `tt`."""
    bridge = FakeTTBridge(sim=tt)
    client = BridgeClient(host='127.0.0.1', port=bridge.port)
    client.initialize()
    end = time.time() + wait
    while not client.is_alive() and time.time() < end:
        time.sleep(0.02)
    stop = client.shutdown

    def shutdown():
        stop()
        bridge.stop()
    client.shutdown = shutdown
    client.fake_bridge = bridge
    return client
