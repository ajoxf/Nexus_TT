"""Leg interface: the coordinator's view of the TT account.

`LocalLeg` wraps the TT broker in-process (`tt_broker.TTBroker`, over
the TT bridge or the simulator; a fake in the tests). Every method
speaks plain dicts, so the coordinator, the executor and the UI never
depend on the broker's own objects. Prices AND orders: this is W3's
leg (and Mirror-MT5's), with NEXUS IB's quote scale.

One convention in here is load-bearing and easy to lose in a rewrite:
`positions()` and `pending_orders()` return None for "unknown (TT did
not answer)", which is NOT the same as "flat" / "no orders".

A leg's `symbol` is the contract key the broker resolves: TT's
instrument id as a string, with an optional quote scale (`id*42`).
Every PRICE coming back is x scale and every price SENT is / scale, so
nothing past this class knows the difference; volumes are contracts
either way.
"""

import logging
import time

from .contracts import scaled_report, split_symbol
from .models import OrderSide


class LocalLeg:
    def __init__(self, broker):
        self.broker = broker
        self.name = broker.account.name

    @property
    def bars_utc(self):
        """True when this feed's history bars are stamped in true UTC
        epoch seconds (TT, the simulator) - no broker-clock offset to
        take off them."""
        return bool(getattr(self.broker, 'bars_utc', False))

    def connect(self):
        return self.broker.initialize()

    def close(self):
        self.broker.shutdown()

    def ping(self):
        return self.broker.is_alive()

    def account_info(self):
        """The TT account's money, where TT gives it, and the
        connection's own description. A figure TT does not give is None
        ("—"), never 0. Cached by the caller."""
        info = self.broker.account_info()
        if not info:
            return None
        equity = getattr(info, 'equity', None)
        margin = getattr(info, 'margin', None)
        level = getattr(info, 'margin_level', None)
        if level is None and margin and equity is not None:
            level = 100.0 * equity / margin
        out = {
            'account': self.name,
            'login': getattr(info, 'login', None),
            'server': getattr(info, 'server', None),
            'company': getattr(info, 'company', None) or None,
            'name': getattr(info, 'name', ''),
            'currency': getattr(info, 'currency', 'USD'),
            'leverage': getattr(info, 'leverage', None),
            'balance': getattr(info, 'balance', None),
            'credit': getattr(info, 'credit', None),
            'equity': equity,
            'margin': margin,
            'margin_free': getattr(info, 'margin_free', None),
            'margin_level': level,
            'margin_so_call': getattr(info, 'margin_so_call', None),
            'margin_so_so': getattr(info, 'margin_so_so', None),
            'profit': getattr(info, 'profit', None),
            'fee_level': None,
        }
        reader = getattr(self.broker, 'connection_info', None)
        connection = reader() if reader else None
        if connection:
            out.update({k: v for k, v in connection.items()
                        if k not in out or out[k] is None})
        return out

    # A symbol may carry a quote scale (`conId*42`): the feed is asked for
    # the contract itself, and every PRICE coming back is x scale, every
    # contract size / scale. Nothing past this class knows the difference.

    def ensure_symbol(self, symbol):
        raw, scale = split_symbol(symbol)
        if scale != 1.0:
            self._scaled[raw] = symbol
        info = self.broker.ensure_symbol(raw)
        if not info:
            return {'ok': False, 'error': f'contract {raw} not found'}
        point = getattr(info, 'point', None)
        tick = (getattr(info, 'trade_tick_size', 0) or point)
        return {
            'ok': True,
            'volume_min': getattr(info, 'volume_min', 1.0),
            'volume_max': getattr(info, 'volume_max', 1000.0),
            'volume_step': getattr(info, 'volume_step', 1.0),
            'point': None if point is None else point * scale,
            'tick_size': None if tick is None else tick * scale,
        }

    def tick(self, symbol):
        raw, scale = split_symbol(symbol)
        t = self.broker.symbol_tick(raw)
        if not t:
            return None

        def x(value):
            return None if value is None else value * scale
        return {'bid': x(t.bid), 'ask': x(t.ask), 'last': x(t.last),
                'time': getattr(t, 'time', time.time()),
                'time_msc': getattr(t, 'time_msc', None),
                'bid_size': getattr(t, 'bid_size', None),
                'ask_size': getattr(t, 'ask_size', None),
                'visible': getattr(self.broker, 'last_visible',
                                   {}).get(raw)}

    def feed_state(self, symbol):
        """Why this leg has (or has no) prices, in TT's words:
        {'state': LIVE | EMPTY | REFUSED | NO_SUCH_CONTRACT | NO_SESSION,
        'code', 'text'}. None when the feed cannot say."""
        reader = getattr(self.broker, 'feed_state', None)
        return reader(split_symbol(symbol)[0]) if reader else None

    def session_stats(self, symbol):
        """Volume and open interest: counts of contracts, not prices."""
        return self.broker.session_stats(split_symbol(symbol)[0])

    def depth(self, symbol):
        raw, scale = split_symbol(symbol)
        book = self.broker.depth(raw)
        if not book or scale == 1.0:
            return book
        try:
            return [dict(level, price=level['price'] * scale)
                    if isinstance(level, dict) and 'price' in level
                    else level for level in book]
        except TypeError:
            return book

    def rates(self, symbol, timeframe_min, count):
        """History bars, oldest first, or None when there are none."""
        raw, scale = split_symbol(symbol)
        reader = getattr(self.broker, 'rates', None)
        bars = reader(raw, timeframe_min, count) if reader else None
        if not bars or scale == 1.0:
            return bars
        out = []
        for bar in bars:
            row = dict(bar)
            for key in ('open', 'high', 'low', 'close'):
                if row.get(key) is not None:
                    row[key] = row[key] * scale
            out.append(row)
        return out

    def history_from(self, symbol):
        """Where this leg's history bars came from, and why there are
        none: (source, note). TT first, then IBKR (`ib_history.py`); the
        simulator says it is the simulator. (None, None) when nothing
        has been asked yet."""
        raw = str(split_symbol(symbol)[0])
        sources = getattr(self.broker, 'history_source', None)
        notes = getattr(self.broker, 'history_note', None)
        source = sources.get(raw) if isinstance(sources, dict) else None
        note = notes.get(raw) if isinstance(notes, dict) else None
        if source is None and not isinstance(sources, dict):
            # A price source with no fallback: its bars are its own.
            account = getattr(self.broker, 'account', None)
            source = 'simulator' if getattr(account, 'is_sim', False) \
                else 'TT'
        return source, note

    def history_between(self, symbol, timeframe_min, start, end):
        """One contract's bars between two times (UTC epoch seconds), in
        the quoted units, for the long backtest: (bars, source) or
        (None, why)."""
        raw, scale = split_symbol(symbol)
        reader = getattr(self.broker, 'history_between', None)
        if reader is None:
            return None, 'this price source keeps no dated history'
        bars, source = reader(raw, timeframe_min, start, end)
        if not bars or scale == 1.0:
            return bars, source
        out = []
        for bar in bars:
            row = dict(bar)
            for key in ('open', 'high', 'low', 'close'):
                if row.get(key) is not None:
                    row[key] = row[key] * scale
            out.append(row)
        return out, source

    def resubscribe(self, symbol):
        raw, scale = split_symbol(symbol)
        tick = self.broker.resubscribe(raw)
        if not tick:
            return None
        def x(value):
            return None if value is None else value * scale
        return {'bid': x(tick.bid), 'ask': x(tick.ask), 'last': x(tick.last),
                'time': getattr(tick, 'time', time.time())}

    def margin_for(self, symbol, side, volume, price=None):
        raw, scale = split_symbol(symbol)
        reader = getattr(self.broker, 'margin_for', None)
        if reader is None:
            return None
        return reader(raw, side, volume,
                      None if price is None else price / scale)

    # -- orders: W3's, with the quote scale both ways ---------------------

    def order(self, symbol, side, volume, slippage_points=1.0, comment=""):
        """Send a market order and report WHAT IS AT THE BROKER.

        `ok` is the broker's verdict on the request. `filled_volume`
        and `position_tickets` are the answer to a different and more
        important question - is anything of ours on? - and they are
        filled in EITHER WAY: a partial fill, and a rejection that
        arrives after part of the order has already dealt, both leave
        something on that the unwind must see.
        """
        raw, scale = split_symbol(symbol)
        result = self.broker.send_market_order(
            raw, OrderSide(side), volume,
            slippage_points=slippage_points, comment=comment)
        filled = float(result.volume or 0.0) if result.success else 0.0
        price = result.executed_price
        position_tickets = []
        if result.ticket:
            state = self.broker.order_fill_state(result.ticket)
            measured = float(state.get('filled_volume') or 0.0)
            tickets = list(state.get('position_tickets') or [])
            if result.success:
                filled = measured or filled
                position_tickets = tickets or [result.ticket]
            elif measured or tickets:
                # REFUSED, AND ON ANYWAY. The refusal stands - it is
                # TT's own word and it reaches the screen - but the
                # position it left behind is visible to the unwind.
                logging.critical(
                    "%s: TT refused this order (%s) but %s lots are ON, "
                    "tickets %s - it is not a clean refusal",
                    symbol, result.error, measured,
                    ', '.join(str(t) for t in tickets) or 'unknown')
                filled = measured
                position_tickets = tickets
                price = state.get('price') or price
        return {
            'ok': result.success,
            'filled_volume': filled,
            'price': None if price is None else price * scale,
            'requested_price': (None if result.requested_price is None
                                else result.requested_price * scale),
            'ticket': result.ticket,
            'position_tickets': position_tickets,
            'error': result.error,
        }

    def place_limit(self, symbol, side, volume, price, comment="",
                    post_only=None, position_ticket=None):
        raw, scale = split_symbol(symbol)
        extra = {}
        if post_only is not None:
            extra['post_only'] = post_only
        if position_ticket is not None:
            extra['position_ticket'] = position_ticket
        return self.broker.place_pending_limit(
            raw, OrderSide(side), volume, price / scale, comment=comment,
            **extra)

    def _scaled_rows(self, rows, asked=None,
                     keys=('price', 'price_open', 'price_current')):
        """Broker rows with every price in quoted units and the leg's
        own symbol (scale included) - so a row matches the pair's. Rows
        read for one symbol take THAT symbol's scale; rows read for all
        take the scale a pair asked for the instrument with."""
        if rows is None:
            return None
        out = []
        for row in rows:
            row = dict(row)
            symbol = asked if asked is not None else self._scaled.get(
                row.get('symbol'), row.get('symbol'))
            scale = split_symbol(symbol)[1] if symbol else 1.0
            for key in keys:
                if row.get(key) is not None:
                    row[key] = row[key] * scale
            if symbol:
                row['symbol'] = symbol
            out.append(row)
        return out

    @property
    def _scaled(self):
        """raw instrument id -> the symbol a pair asked for (with its
        scale), learned from `ensure_symbol`."""
        return self.__dict__.setdefault('_scaled_symbols', {})

    def _scale_of(self, raw):
        return split_symbol(self._scaled.get(raw, raw))[1]

    def pending_orders(self, symbol=None):
        raw = None if symbol is None else split_symbol(symbol)[0]
        return self._scaled_rows(self.broker.pending_orders_by_magic(raw),
                                 symbol)

    def modify_order(self, ticket, price):
        scale = 1.0
        for row in self.broker.pending_orders_by_magic(None) or ():
            if str(row.get('ticket')) == str(ticket):
                scale = self._scale_of(row.get('symbol'))
        return self.broker.modify_pending(ticket, price / scale)

    def cancel_order(self, ticket):
        return self.broker.cancel_pending(ticket)

    def order_state(self, ticket):
        state = dict(self.broker.order_fill_state(ticket) or {})
        if state.get('price') is not None and state.get('symbol'):
            state['price'] = state['price'] * self._scale_of(state['symbol'])
        return state

    def close_ticket(self, symbol, ticket, volume, entry_side,
                     slippage_points=1.0, comment=""):
        raw, scale = split_symbol(symbol)
        result = self.broker.close_position_ticket(
            raw, ticket, volume, OrderSide(entry_side),
            slippage_points=slippage_points, comment=comment)
        return {
            'ok': result.success,
            'filled_volume': result.volume if result.success else 0.0,
            'price': (None if result.executed_price is None
                      else result.executed_price * scale),
            'requested_price': (None if result.requested_price is None
                                else result.requested_price * scale),
            'error': result.error,
        }

    def positions(self, symbol=None):
        raw = None if symbol is None else split_symbol(symbol)[0]
        return self._scaled_rows(self.broker.positions_by_magic(raw),
                                 symbol)

    def order_log(self, hours=24):
        """This account's recent TT order/fill activity, each row
        stamped with the account it came from."""
        rows = self.broker.order_log(hours)
        if rows is None:
            return None
        return [dict(row, account=self.name)
                for row in (self._scaled_rows(rows) or ())]

    def verify_order(self, ticket):
        """What TT itself holds for this ticket - proof the order
        reached TT, not just that the send returned ok."""
        return dict(self.broker.verify_ticket(ticket), account=self.name)

    def terminal_report(self):
        return dict(self.broker.terminal_report(), account=self.name)

    def server_offset(self):
        """Seconds the feed's clock runs ahead of ours, or None."""
        return self.broker.server_time_offset_sec()

    def symbol_report(self, symbol):
        raw, scale = split_symbol(symbol)
        report_row = scaled_report(self.broker.symbol_report(raw), scale)
        return dict(report_row, account=self.name)

    def find_symbols(self, pattern, limit=40):
        return self.broker.find_symbols(pattern, limit)

    def line_count(self):
        """(lines streaming now, the limit) or None."""
        reader = getattr(self.broker, 'line_count', None)
        return reader() if reader else None
