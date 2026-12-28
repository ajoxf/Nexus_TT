"""TT broker session: the ONLY module that sends an order to TT.

It stands where Mirror-MT5's `BrokerSession` and W3's `OKXBroker` stood
and answers the same interface, so the engine above it - coordinator,
executor, quoter, reconciler, Algo - runs unchanged. Below it is a TT
BRIDGE: the C# program on the trading PC (`ttbridge/`, over
`tt_bridge.BridgeClient`) or the simulator (`tt_sim.SimTT`). Both speak
the same calls; nothing here knows which.

The translation, as W3 wrote it for OKX:

  MT5                         TT
  -------------------------   ------------------------------------------
  lots, contract size         contracts, point value (the multiplier)
  volume_min / volume_step    1 / 1 (whole contracts)
  point / tick size           TT's tick size
  hedging account             NOT hedging: TT nets each instrument
  position TICKET             our own ticket per opening fill, kept in a
                              persisted ledger and checked against TT's
                              own net position per instrument
  magic number                every order's tag starts 'nx' (TT's
                              order text), and the ledger holds it
  close by ticket             the opposite side for THAT ticket's size,
                              capped to what TT holds - never an order
                              that could open a position
  market order + deviation    IOC limit at the touch +/- a protection
                              in ticks, so a fill is never worse than
                              the cap
  pending limit               a GTC limit at TT (the quoter's TRIGGER
                              mode holds levels here instead, as
                              Mirror-MT5's does; this is for the rare
                              resting order and for the sweeps)
  broker clock                the exchange's (US Central), as NEXUS IB

THE LEDGER exists because TT nets: two clicks long CL Feb27 are one TT
position, and a BUY spread and a SELL spread on two ladders sharing a
leg cancel out at TT. The desk's book wants one position per click,
closed on its own, and the ledger is that book of tickets. It is
persisted (a restart must not orphan every position) and trimmed to
what TT actually holds, so a position closed outside the desk - by hand
in TT, by Orient's risk desk - shows up as gone instead of believed.

What it never does:
- send anything to close a ticket while TT's positions cannot be read
  (unknown is not flat);
- size a close beyond what TT holds in that ticket's direction once
  the other tickets on the instrument are counted;
- log or hold a credential. The TT app key lives in `.env` and only the
  bridge reads it.
"""

import json
import logging
import os
import threading
import time
from pathlib import Path

from .models import OrderSide

#: Every order of ours carries a tag starting with this: the magic
#: number of this system, as W3's clOrdId prefix was.
TAG_PREFIX = 'nx'

#: Default cap on an IOC "market" order, in ticks from the touch it was
#: sent at: never filled further than this.
DEFAULT_PROTECTION_TICKS = 3.0

#: How long an IOC is waited for to reach a final state.
ORDER_WAIT_SEC = 2.0

_EPS = 1e-9


class OrderResult:
    """Outcome of a market order - the shape the engine always had."""

    def __init__(self, success, requested_price=None, executed_price=None,
                 ticket=None, error=None, volume=0.0):
        self.success = success
        self.requested_price = requested_price
        self.executed_price = executed_price
        self.ticket = ticket
        self.error = error
        self.volume = volume


class TTBroker:
    """The one TT account every leg is routed to."""

    def __init__(self, account, bridge, ledger_path=None, clock=time.time,
                 sleep=time.sleep):
        self.account = account
        self.bridge = bridge
        self.clock = clock
        self.sleep = sleep
        self.connected = False
        self.last_error = ''
        self._lock = threading.RLock()
        self._net_cache = None                 # (at, {key: signed net})
        self._shortfall = {}                   # (symbol, side) -> first seen
        try:
            self.protection_ticks = float(os.environ.get(
                'TT_IOC_PROTECTION_TICKS', DEFAULT_PROTECTION_TICKS))
        except ValueError:
            self.protection_ticks = DEFAULT_PROTECTION_TICKS
        name = getattr(account, 'name', 'tt')
        self.ledger_path = Path(ledger_path or os.environ.get(
            'TT_LEDGER_DIR', 'data')) / f'tt_ledger_{name}.json'
        self.ledger = {'next': 1000, 'positions': {}, 'orders': {},
                       'ords': {}}
        self._load_ledger()

    # -- the ledger ----------------------------------------------------------

    def _load_ledger(self):
        try:
            with open(self.ledger_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            for key in ('positions', 'orders', 'ords'):
                data.setdefault(key, {})
            self.ledger = data
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            logging.critical('TT ledger %s could not be read (%s) - open '
                             'positions will look like strangers until it '
                             'is restored', self.ledger_path, exc)

    def _save_ledger(self):
        try:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.ledger_path.with_suffix('.tmp')
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.ledger, f)
            os.replace(tmp, self.ledger_path)
        except OSError as exc:
            logging.error('could not save the TT ledger: %s', exc)

    def _new_ticket(self):
        self.ledger['next'] = int(self.ledger.get('next', 1000)) + 1
        return int(self.ledger['next'])

    @staticmethod
    def _tag(ticket, comment=''):
        """TT's order text: ours by its prefix, the ticket after it, and
        the desk's comment (`P12:A`, `UNWIND`) for the trader's audit
        trail. TT keeps order text short: cut at 32 characters."""
        return f'{TAG_PREFIX}{ticket} {comment}'.strip()[:32]

    # -- session -------------------------------------------------------------

    def initialize(self):
        try:
            ok = bool(self.bridge.initialize())
        except Exception as exc:                 # a refused connect
            ok, self.last_error = False, str(exc)
        self.connected = ok
        if not ok:
            self.last_error = (getattr(self.bridge, 'last_error', None)
                               or self.last_error
                               or 'the TT bridge did not answer')
            # Once per reason, not once per retry (see run_coordinator).
            if self.last_error != getattr(self, '_said_error', None):
                self._said_error = self.last_error
                logging.error('TT %s: %s', getattr(self.account, 'name', ''),
                              self.last_error)
        else:
            self.last_error = ''
            self._said_error = None
        return ok

    def shutdown(self):
        self.connected = False
        try:
            self.bridge.shutdown()
        finally:
            self._save_ledger()

    def is_alive(self):
        try:
            return bool(self.bridge.is_alive())
        except Exception:
            return False

    def is_paper(self):
        reader = getattr(self.bridge, 'is_paper', None)
        return bool(reader()) if reader else False

    def connection_info(self):
        reader = getattr(self.bridge, 'connection_info', None)
        return reader() if reader else None

    def server_time_offset_sec(self):
        return self.bridge.server_time_offset_sec()

    def terminal_report(self):
        report = dict(self.bridge.terminal_report() or {})
        report['read_only'] = False
        report['ledger'] = str(self.ledger_path)
        return report

    # -- prices and contracts: the bridge's, as they are -----------------

    @property
    def last_visible(self):
        return getattr(self.bridge, 'last_visible', {})

    @property
    def bars_utc(self):
        return bool(getattr(self.bridge, 'bars_utc', True))

    def __getattr__(self, name):
        # The price and contract questions (symbol_tick, depth,
        # feed_state, contract_months, all_months, rates,
        # history_between, session_stats, liquidity, line_count,
        # ensure_symbol, symbol_report, find_symbols, resubscribe,
        # combo_quote...) are the bridge's own answers: nothing here
        # changes a price. Orders are NOT forwarded - every order goes
        # through the methods below and the ledger.
        if name.startswith('_') or name in _ORDER_CALLS:
            raise AttributeError(name)
        bridge = self.__dict__.get('bridge')
        if bridge is None:
            raise AttributeError(name)
        return getattr(bridge, name)

    def _tick_size(self, symbol):
        info = self.bridge.ensure_symbol(symbol)
        tick = getattr(info, 'trade_tick_size', None) or getattr(
            info, 'point', None)
        return float(tick) if tick else None

    # -- the account ------------------------------------------------------

    def account_info(self):
        """TT's figures for the account, where the bridge gives them
        (an object with balance / equity / margin...), else None."""
        reader = getattr(self.bridge, 'account_info', None)
        return reader() if reader else None

    def margin_for(self, symbol, side, volume, price=None):
        """TT does not price a hypothetical order's margin: None, and
        the desk uses the margin the trader entered from Orient."""
        return None

    def symbol_info(self, symbol):
        return self.bridge.ensure_symbol(symbol)

    # -- TT's own positions -----------------------------------------------

    def _tt_net(self, fresh=False):
        """{instrument key: signed contracts} TT holds, or None unread."""
        now = self.clock()
        if not fresh and self._net_cache and now - self._net_cache[0] < 1.0:
            return self._net_cache[1]
        try:
            rows = self.bridge.net_positions()
        except Exception as exc:
            self.last_error = str(exc)
            rows = None
        if rows is None:
            return None
        table = {str(k): float(v or 0.0) for k, v in rows.items()}
        self._net_cache = (now, table)
        return table

    def _ours(self, symbol, exclude=None):
        """(long, short) contracts our tickets hold on `symbol`."""
        long_ = short = 0.0
        for ticket, p in self.ledger['positions'].items():
            if p['symbol'] != symbol or ticket == exclude:
                continue
            if p['side'] == 'BUY':
                long_ += p['volume']
            else:
                short += p['volume']
        return long_, short

    def _resting_closes(self, symbol, side, exclude_order=None):
        return sum(o['volume'] - o.get('filled', 0.0)
                   for t, o in self.ledger['orders'].items()
                   if t != exclude_order
                   and o.get('position_ticket') is not None
                   and o.get('symbol') == symbol
                   and o.get('entry_side') == side
                   and o.get('state') in ('working', 'partially_filled'))

    def _closable(self, symbol, ticket, position, volume,
                  exclude_order=None):
        """(volume this close may send, refusal or None).

        A close must REDUCE the position it belongs to - never be an
        order that opens one. TT nets, so "what is there for this
        ticket" is TT's net position less what our OTHER tickets on the
        instrument account for: a long ticket may sell at most the long
        TT holds beyond them (and beyond closes already resting).

        Unreadable is not flat: when TT cannot be read, nothing is sent.
        """
        volume = min(float(volume), float(position['volume']))
        net = self._tt_net(fresh=True)
        if net is None:
            return 0.0, ('TT positions could not be read - nothing was '
                         'sent, so a close cannot open anything')
        held = net.get(symbol, 0.0)
        other_long, other_short = self._ours(symbol, exclude=str(ticket))
        other = other_long - other_short
        if position['side'] == 'BUY':
            room = held - other
        else:
            room = other - held
        room -= self._resting_closes(symbol, position['side'], exclude_order)
        if room <= _EPS:
            return 0.0, (f'already flat at TT - TT holds {held:+g} of '
                         f'{symbol} and the other tickets account for '
                         f'{other:+g}, so no order was sent')
        return min(volume, room), None

    def _trim_to_exchange(self):
        """Shrink the ledger to what TT holds. A position closed outside
        the desk must read as gone, never be believed. Newest tickets are
        trimmed first. Returns False when TT could not be read."""
        net = self._tt_net()
        if net is None:
            return False
        symbols = {p['symbol'] for p in self.ledger['positions'].values()}
        now = self.clock()
        changed = False
        for key in list(self._shortfall):
            if key[0] not in symbols:
                self._shortfall.pop(key, None)
        for symbol in symbols:
            long_, short = self._ours(symbol)
            held = net.get(symbol, 0.0)
            ours = long_ - short
            # Too much LONG believed (TT holds less long than we do),
            # or too much SHORT. The other way round - TT holding more
            # than our tickets - is not ours to trim: it is the trader's
            # own trade in TT, or an unhedged fill the reconciler names.
            if ours - held > 1e-8:
                side, excess = 'BUY', ours - held
            elif held - ours > 1e-8 and short > 0:
                side, excess = 'SELL', min(held - ours, short)
            else:
                self._shortfall.pop((symbol, 'BUY'), None)
                self._shortfall.pop((symbol, 'SELL'), None)
                continue
            if side == 'BUY':
                excess = min(excess, long_)
            if excess <= 1e-8:
                continue
            # A shortfall must PERSIST before it is believed: TT's
            # position view can trail a fill by a moment.
            first = self._shortfall.setdefault((symbol, side), now)
            if now - first < self.TRIM_PERSIST_SEC:
                continue
            tickets = [t for t, p in self.ledger['positions'].items()
                       if p['symbol'] == symbol and p['side'] == side]
            for ticket in sorted(tickets, key=int, reverse=True):
                if excess <= 1e-12:
                    break
                p = self.ledger['positions'][ticket]
                if now - float(p.get('filled_at') or 0) < self.TRIM_GRACE_SEC:
                    continue                  # too new to be doubted
                cut = min(p['volume'], excess)
                p['volume'] -= cut
                excess -= cut
                logging.warning(
                    'TT: ticket %s (%s %s) - %g no longer at TT (closed '
                    'outside the desk?)', ticket, p['symbol'], p['side'], cut)
                if p['volume'] <= 1e-12:
                    del self.ledger['positions'][ticket]
                changed = True
        if changed:
            self._save_ledger()
        return True

    #: A shortfall against TT must last this long before a ticket is
    #: trimmed, and a ticket this young is never trimmed at all.
    TRIM_PERSIST_SEC = 5.0
    TRIM_GRACE_SEC = 10.0

    def positions_by_magic(self, symbol=None):
        """Our open tickets, or None when TT could not be read."""
        with self._lock:
            self._sync_open_orders()
            if not self._trim_to_exchange():
                return None                   # unknown is not flat
            return [{'ticket': int(t), 'symbol': p['symbol'],
                     'side': p['side'], 'volume': p['volume'],
                     'price_open': p['price_open'],
                     'comment': p.get('comment', '')}
                    for t, p in sorted(self.ledger['positions'].items(),
                                       key=lambda kv: int(kv[0]))
                    if symbol is None or p['symbol'] == symbol]

    def tt_positions(self):
        """TT's own net position per instrument beside our tickets', for
        the Accounts tab: they should agree."""
        net = self._tt_net()
        rows = []
        symbols = set(net or {}) | {p['symbol'] for p in
                                    self.ledger['positions'].values()}
        for symbol in sorted(symbols):
            long_, short = self._ours(symbol)
            held = None if net is None else net.get(symbol, 0.0)
            rows.append({'symbol': symbol, 'tt_net': held,
                         'ours': long_ - short,
                         'agrees': (None if held is None
                                    else abs(held - (long_ - short)) < 1e-8)})
        return rows

    def verify_ticket(self, ticket, attempts=3, delay=0.4):
        p = self.ledger['positions'].get(str(int(ticket)))
        if p is None:
            return {'ticket': ticket, 'confirmed': False,
                    'error': 'not an open position of this desk'}
        return {'ticket': ticket, 'confirmed': True, 'position_open': True,
                'symbol': p['symbol'], 'volume': p['volume'],
                'price': p['price_open'], 'source': 'open position'}

    # -- orders ------------------------------------------------------------

    def _protected_price(self, symbol, side, slippage_points):
        tick = self.bridge.symbol_tick(symbol)
        if not tick or tick.bid is None or tick.ask is None:
            raise TTError(f'no price for {symbol}')
        size = self._tick_size(symbol)
        if not size:
            raise TTError(f'no tick size for {symbol}')
        touch = tick.ask if side is OrderSide.BUY else tick.bid
        ticks = max(float(slippage_points or 0.0), self.protection_ticks)
        price = touch + ticks * size if side is OrderSide.BUY \
            else touch - ticks * size
        return touch, round(round(price / size) * size, 10)

    def _submit_ioc(self, symbol, side, volume, price, tag):
        """One IOC limit, waited for to its final state:
        (order id, filled, average price, TT's words or None)."""
        if volume <= 0 or abs(volume - round(volume)) > 1e-9:
            raise TTError(f'{volume:g} is not a whole number of contracts')
        answer = self.bridge.submit(symbol, side.value, int(round(volume)),
                                    'LIMIT', 'IOC', price=price, tag=tag)
        order_id = answer.get('order_id')
        deadline = self.clock() + ORDER_WAIT_SEC
        while answer.get('state') not in FINAL_STATES and order_id:
            if self.clock() >= deadline:
                break
            self.sleep(0.02)
            answer = self.bridge.order_status(order_id) or answer
        return (order_id, float(answer.get('filled') or 0.0),
                answer.get('avg'), answer.get('error'),
                answer.get('state'))

    def send_market_order(self, symbol, side, volume, slippage_points=1.0,
                          comment=''):
        """OPEN a position: an IOC limit at the touch plus the protection.
        Never closes anything - closes go through close_position_ticket."""
        with self._lock:
            ticket = self._new_ticket()
            try:
                touch, price = self._protected_price(symbol, side,
                                                     slippage_points)
                order_id, filled, avg, error, state = self._submit_ioc(
                    symbol, side, volume, price, self._tag(ticket, comment))
            except TTError as exc:
                return OrderResult(False, error=str(exc))
            except Exception as exc:                 # the bridge went away
                return OrderResult(False, error=f'TT bridge: {exc}')
            if order_id:
                self.ledger['ords'][str(order_id)] = {
                    'ticket': ticket, 'entry': 'open', 'comment': comment,
                    'order_type': 'market'}
            if filled > 0:
                self.ledger['positions'][str(ticket)] = {
                    'symbol': symbol, 'side': side.value, 'volume': filled,
                    'price_open': avg, 'comment': comment,
                    'order_id': order_id, 'filled_at': self.clock()}
            self._save_ledger()
            self._net_cache = None
            if filled >= volume - 1e-12:
                return OrderResult(True, requested_price=touch,
                                   executed_price=avg, ticket=ticket,
                                   volume=filled)
            if error:
                words = f'TT: {error}'
            elif state not in FINAL_STATES:
                words = (f'TT did not confirm the order within '
                         f'{ORDER_WAIT_SEC:g}s - {filled:g} of {volume:g} '
                         f'known filled')
            elif filled > 0:
                words = (f'TT filled {filled:g} of {volume:g} inside the '
                         f'{self.protection_ticks:g}-tick cap - the rest was '
                         f'not there')
            else:
                words = (f'TT found nothing within '
                         f'{self.protection_ticks:g} ticks of {touch:g} - '
                         f'not filled')
            return OrderResult(False, requested_price=touch,
                               executed_price=avg,
                               ticket=ticket if filled > 0 else None,
                               error=words, volume=filled)

    def close_position_ticket(self, symbol, ticket, volume, entry_side,
                              slippage_points=1.0, comment=''):
        """Close THIS ticket's size: the opposite side, capped so that it
        can only reduce what TT holds for it."""
        with self._lock:
            p = self.ledger['positions'].get(str(int(ticket)))
            if p is None:
                return OrderResult(False, error=f'no open position {ticket} '
                                                f'on this desk')
            close_side = OrderSide(entry_side).opposite
            volume, refusal = self._closable(symbol, str(int(ticket)), p,
                                             volume)
            if refusal is not None:
                if 'already flat' in refusal:
                    self._net_cache = None
                    self._trim_to_exchange()
                return OrderResult(False, error=refusal)
            try:
                touch, price = self._protected_price(symbol, close_side,
                                                     slippage_points)
                order_id, filled, avg, error, state = self._submit_ioc(
                    symbol, close_side, volume, price,
                    self._tag(ticket, comment))
            except TTError as exc:
                return OrderResult(False, error=str(exc))
            except Exception as exc:
                return OrderResult(False, error=f'TT bridge: {exc}')
            if order_id:
                self.ledger['ords'][str(order_id)] = {
                    'ticket': int(ticket), 'entry': 'close',
                    'comment': comment, 'order_type': 'market'}
            if filled > 0:
                p['volume'] -= filled
                if p['volume'] <= 1e-12:
                    del self.ledger['positions'][str(int(ticket))]
            self._save_ledger()
            self._net_cache = None
            if filled >= volume - 1e-12:
                return OrderResult(True, requested_price=touch,
                                   executed_price=avg, ticket=int(ticket),
                                   volume=filled)
            return OrderResult(
                False, requested_price=touch, executed_price=avg,
                ticket=int(ticket), volume=filled,
                error=(f'TT: {error}' if error else
                       f'TT closed {filled:g} of {volume:g} inside the '
                       f'{self.protection_ticks:g}-tick cap'))

    # -- resting orders ---------------------------------------------------

    def place_pending_limit(self, symbol, side, volume, price, comment='',
                            post_only=None, position_ticket=None):
        """A GTC limit resting at TT. With `position_ticket` it CLOSES
        that ticket (capped like any close); otherwise it opens."""
        with self._lock:
            entry_side = None
            if position_ticket is not None:
                p = self.ledger['positions'].get(str(int(position_ticket)))
                if p is None:
                    return {'ok': False, 'error': f'no open position '
                                                  f'{position_ticket}'}
                volume, refusal = self._closable(
                    symbol, str(int(position_ticket)), p, volume)
                if refusal is not None:
                    return {'ok': False, 'error': refusal}
                entry_side = p['side']
            ticket = self._new_ticket()
            size = self._tick_size(symbol)
            if size:
                price = round(round(price / size) * size, 10)
            try:
                answer = self.bridge.submit(
                    symbol, OrderSide(side).value, int(round(volume)),
                    'LIMIT', 'GTC', price=price,
                    tag=self._tag(ticket, comment))
            except Exception as exc:
                return {'ok': False, 'error': f'TT bridge: {exc}'}
            if answer.get('state') == 'rejected' or not answer.get(
                    'order_id'):
                return {'ok': False,
                        'error': f"TT: {answer.get('error') or 'rejected'}"}
            self.ledger['orders'][str(ticket)] = {
                'order_id': answer['order_id'], 'symbol': symbol,
                'side': OrderSide(side).value, 'volume': float(volume),
                'filled': 0.0, 'price': price, 'comment': comment,
                'position_ticket': position_ticket,
                'entry_side': entry_side, 'state': 'working',
                'placed_at': self.clock()}
            self.ledger['ords'][str(answer['order_id'])] = {
                'ticket': ticket, 'entry': 'close' if position_ticket
                else 'open', 'comment': comment, 'order_type': 'limit'}
            self._save_ledger()
            return {'ok': True, 'ticket': ticket, 'price': price}

    def _apply_order_row(self, ticket, row):
        """A resting order's new fills into the ledger: an opening order
        becomes (or grows) its own position ticket; a closing order
        shrinks the ticket it closes."""
        o = self.ledger['orders'][ticket]
        filled = float(row.get('filled') or 0.0)
        new = filled - float(o.get('filled') or 0.0)
        if new > _EPS:
            if o.get('position_ticket') is not None:
                p = self.ledger['positions'].get(str(o['position_ticket']))
                if p is not None:
                    p['volume'] -= new
                    if p['volume'] <= 1e-12:
                        del self.ledger['positions'][str(o['position_ticket'])]
            else:
                p = self.ledger['positions'].setdefault(ticket, {
                    'symbol': o['symbol'], 'side': o['side'], 'volume': 0.0,
                    'price_open': row.get('avg'), 'comment': o['comment'],
                    'order_id': o['order_id'], 'filled_at': self.clock()})
                p['volume'] += new
                p['price_open'] = row.get('avg') or p['price_open']
            o['filled'] = filled
            o['avg'] = row.get('avg')
        state = row.get('state')
        if state in FINAL_STATES:
            o['state'] = state
        elif filled > _EPS:
            o['state'] = 'partially_filled'

    def _sync_open_orders(self):
        changed = False
        for ticket, o in list(self.ledger['orders'].items()):
            if o.get('state') not in ('working', 'partially_filled'):
                continue
            try:
                row = self.bridge.order_status(o['order_id'])
            except Exception:
                row = None
            if not row:
                continue
            before = (o.get('filled'), o.get('state'))
            self._apply_order_row(ticket, row)
            changed = changed or (o.get('filled'), o.get('state')) != before
        if changed:
            self._save_ledger()
            self._net_cache = None

    def order_fill_state(self, ticket):
        """What became of one of our tickets: an opening fill (a market
        order's ticket) or a resting order."""
        key = str(int(ticket))
        with self._lock:
            o = self.ledger['orders'].get(key)
            if o is not None:
                try:
                    row = self.bridge.order_status(o['order_id'])
                except Exception:
                    row = None
                if row:
                    self._apply_order_row(key, row)
                    self._save_ledger()
                return {'ticket': int(ticket), 'symbol': o['symbol'],
                        'state': o.get('state'),
                        'filled_volume': float(o.get('filled') or 0.0),
                        'price': o.get('avg'),
                        'position_tickets': ([int(ticket)]
                                             if key in self.ledger['positions']
                                             and o.get('position_ticket')
                                             is None else [])}
            p = self.ledger['positions'].get(key)
            if p is not None:
                return {'ticket': int(ticket), 'symbol': p['symbol'],
                        'state': 'filled', 'filled_volume': p['volume'],
                        'price': p['price_open'],
                        'position_tickets': [int(ticket)]}
            return {'ticket': int(ticket), 'state': None,
                    'filled_volume': 0.0, 'position_tickets': []}

    def pending_orders_by_magic(self, symbol=None):
        """Our orders resting at TT, or None when TT could not be read."""
        with self._lock:
            try:
                working = self.bridge.working_orders()
            except Exception:
                working = None
            if working is None:
                return None
            self._sync_open_orders()
            rows = []
            ours = {o['order_id']: t for t, o in self.ledger['orders'].items()}
            for order in working:
                tag = str(order.get('tag') or '')
                if not tag.startswith(TAG_PREFIX):
                    continue                 # the trader's own, in TT
                ticket = ours.get(order.get('order_id'))
                if ticket is None:
                    # Ours by its tag, from a previous life: the sweep
                    # still cancels it.
                    ticket = f"tt{order.get('order_id')}"
                if symbol is not None and order.get('key') != symbol:
                    continue
                rows.append({'ticket': ticket, 'order_id': order['order_id'],
                             'symbol': order.get('key'),
                             'side': order.get('side'),
                             'volume': float(order.get('qty') or 0.0),
                             'filled': float(order.get('filled') or 0.0),
                             'price': order.get('price'),
                             'comment': tag})
            return rows

    def _order_id_of(self, ticket):
        key = str(ticket)
        if key.startswith('tt'):
            return key[2:]
        o = self.ledger['orders'].get(key)
        return None if o is None else o['order_id']

    def modify_pending(self, ticket, price):
        with self._lock:
            order_id = self._order_id_of(ticket)
            if order_id is None:
                return {'ok': False, 'error': f'no resting order {ticket}'}
            try:
                answer = self.bridge.modify(order_id, price)
            except Exception as exc:
                return {'ok': False, 'error': f'TT bridge: {exc}'}
            if answer.get('ok') and str(ticket) in self.ledger['orders']:
                self.ledger['orders'][str(ticket)]['price'] = price
                self._save_ledger()
            return {'ok': bool(answer.get('ok')),
                    'error': answer.get('error')}

    def cancel_pending(self, ticket):
        """Cancel one resting order, and say what filled before it went:
        a fill that beat the cancel is a position, not a tidy cancel."""
        with self._lock:
            order_id = self._order_id_of(ticket)
            if order_id is None:
                return {'cancelled': False,
                        'error': f'no resting order {ticket}'}
            try:
                answer = self.bridge.cancel(order_id)
            except Exception as exc:
                return {'cancelled': False, 'error': f'TT bridge: {exc}'}
            row = None
            try:
                row = self.bridge.order_status(order_id)
            except Exception:
                pass
            filled = float((row or answer or {}).get('filled') or 0.0)
            key = str(ticket)
            tickets = []
            if key in self.ledger['orders'] and row:
                self._apply_order_row(key, row)
                if key in self.ledger['positions']:
                    tickets = [int(key)]
            self._save_ledger()
            ok = bool(answer.get('ok')) or (row or {}).get('state') in \
                FINAL_STATES
            return {'cancelled': ok, 'filled_volume': filled,
                    'position_tickets': tickets,
                    'error': None if ok else (answer.get('error')
                                              or 'TT did not cancel it')}

    def order_log(self, hours=24):
        """TT's fills of the last `hours`, ours marked: the journal's
        source, in the row shape W3's journal reads (`Store.record_fills`)
        and no richer. Stamped on the BROKER's clock (the exchange's,
        as every other broker time on this desk), with the offset beside
        it. None when TT could not be read - unknown, not "nothing"."""
        try:
            rows = self.bridge.fills(self.clock() - hours * 3600.0)
        except Exception:
            rows = None
        if rows is None:
            return None
        try:
            offset = float(self.server_time_offset_sec() or 0.0)
        except Exception:
            offset = 0.0
        out = []
        for row in rows:
            tag = str(row.get('tag') or '')
            ours = tag.startswith(TAG_PREFIX)
            ticket = None
            if ours:
                head = tag[len(TAG_PREFIX):].split(' ', 1)[0]
                ticket = int(head) if head.isdigit() else None
            order = self.ledger['ords'].get(str(row.get('order_id'))) or {}
            if order.get('ticket') is not None:
                ticket = order['ticket']
            qty = float(row.get('qty') or 0.0)
            at = row.get('time')
            fee = row.get('fee')
            out.append({
                'order_id': str(row.get('order_id') or ''),
                'deal_id': str(row.get('fill_id') or ''),
                'symbol': row.get('key'), 'inst_type': 'DEAL',
                'side': str(row.get('side') or '').lower(),
                'pos_side': order.get('entry'),
                'order_type': order.get('order_type') or (
                    'manual' if not ours else None),
                'quantity': qty, 'fill_qty': qty,
                'fill_price': row.get('price'),
                # TT gives the fill's fee where it gives one; nothing is
                # split out of it, and a fee TT did not give is None.
                'commission': None, 'swap': None, 'fee': fee,
                'fee_ccy': row.get('fee_ccy'), 'pnl': None,
                'state': 'filled',
                'filled_at': None if at is None
                else int((float(at) + offset) * 1000),
                'position_id': ticket, 'magic': ours, 'is_bot': ours,
                'comment': tag, 'server_offset_sec': offset})
        return out


#: Order states after which nothing more will fill.
FINAL_STATES = ('filled', 'cancelled', 'rejected', 'expired')

#: Never forwarded to the bridge by `__getattr__`: every order goes
#: through the ledger.
_ORDER_CALLS = frozenset({'submit', 'cancel', 'modify', 'order_status',
                          'working_orders', 'net_positions', 'fills'})


class TTError(Exception):
    pass


def make_broker(account, ledger_path=None):
    """The broker for one configured account: TT through the bridge, or
    the simulator when the account is SIM."""
    if getattr(account, 'is_sim', False):
        from .tt_sim import SimTT
        bridge = SimTT(account)
    else:
        from .tt_bridge import BridgeClient
        from .ib_history import with_ib_history
        # History from IBKR where TT has none (NEXUS IB's source).
        bridge = with_ib_history(
            BridgeClient(account, host=account.host, port=account.port))
    return TTBroker(account, bridge, ledger_path=ledger_path)


def sim_broker(account=None, ledger_path=None, **kwargs):
    """A TTBroker over the simulator: the whole order path, no TT."""
    from .tt_sim import SimTT
    sim = SimTT(account, **kwargs)
    broker = TTBroker(account, sim, ledger_path=ledger_path)
    return broker
