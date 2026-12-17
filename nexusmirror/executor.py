"""Getting a copy ON in TT, and getting it OFF again (sections 3 and 4).

A copy is one desk position (REC-n) in one account. It moves through:

    OPENING   entry orders working (first leg, then its hedge; or the one
              listed-spread order)
    ON        both legs on at whole ratio steps; anything over that
              step is trimmed off by the reducer
    UNWINDING the copy could not be hedged: everything that went on
              comes off again (never one leg)
    CLOSING   the desk closed the position (or Flatten all): everything
              comes off, re-priced until filled, never given up
    SKIPPED   nothing went on (late, switched off, a limit, a timeout)
    FLAT      unwound to nothing
    CLOSED    closed after being on

THE REDUCER. Every way contracts come off - a close, an unwind, the
first-leg contracts that make no whole step, a part close, Flatten all
- is one rule: each leg has a TARGET (contracts it should hold), and
while it holds more, a reducing order works at TT's touch plus the exit
pay-up, re-priced every `exit_reprice_sec`, with no price cap, until the
leg is down to its target. A shut market queues it (alert); TT's refusal
is shown in TT's words and the order tried again.

PART FILLS, as W3's mirror and Mirror-MT5. The hedge follows what the
first leg actually FILLED, in whole steps of the pair's ratio (a 3:2
pair hedges 2 for each 3). When both legs are done, the copy keeps the
whole steps that filled on BOTH legs; what is left over on either leg is
trimmed off at once. Under `min_matched_fraction` of the wanted size
(Mirror-MT5's MIN_MATCHED_FRACTION) the whole copy is unwound instead.
A REJECTED hedge unwinds (Mirror-MT5: only a refusal unwinds; slow is
re-priced up to `hedge_max_ticks` past the cap first).

Every order is written into the copy, and the state saved, BEFORE it is
sent: a crash between the two leaves an order the restart can account
for (rule 6), never one it does not know about.
"""

import hashlib
import logging

from . import hours
from .contracts import beyond, worse
from .tt import DONE, TTError

log = logging.getLogger(__name__)

ACTIVE = ('OPENING', 'ON', 'UNWINDING', 'CLOSING')
TERMINAL = ('SKIPPED', 'FLAT', 'CLOSED')
REDUCING = ('exit', 'trim', 'unwind')
#: A sent order TT has not heard of this long after TT is up is LOST
#: (sent nowhere): counted as nothing filled, and said.
LOST_AFTER_SEC = 30.0
MAX_EXIT_STEP = 5
#: One letter per purpose in an order's tag.
LETTERS = {'entry': 'E', 'exit': 'X', 'trim': 'T', 'unwind': 'U'}
PURPOSES = {v: k for k, v in LETTERS.items()}


def tag_prefix(rec, account):
    """Short and fixed per copy: TT's order text field is short."""
    digest = hashlib.sha1(f'{rec}|{account}'.encode()).hexdigest()[:10]
    return f'NX{digest}-'


def opposite(side):
    return 'SELL' if side == 'BUY' else 'BUY'


class Executor:
    def __init__(self, cfg, clients, clock, save, alert):
        self.cfg = cfg
        self.clients = clients      # env -> OrderGate
        self.clock = clock
        self.save = save            # () -> None: state to disk
        self.alert = alert          # (copy, level, text) -> None

    # -- reading a copy -------------------------------------------------

    def info(self, copy, order):
        """An order as TT reports it, or as we know it locally."""
        client = self.clients[copy['env']]
        row = client.order(order['tag'])
        if row is None:
            if order.get('state') in ('NOT_SENT', 'LOST'):
                return {'state': order['state'], 'filled': 0.0,
                        'avg_price': None, 'fills': []}
            return {'state': 'UNKNOWN', 'filled': 0.0, 'avg_price': None,
                    'fills': []}
        return row

    def held(self, copy, leg):
        """Contracts this copy holds on a leg, from TT's fills."""
        total = 0.0
        for order in copy['orders']:
            if order['leg'] != leg:
                continue
            filled = float(self.info(copy, order).get('filled') or 0.0)
            if order['purpose'] == 'entry':
                total += filled
            else:
                total -= filled
        return int(round(total))

    def filled(self, copy, leg, purpose):
        return int(round(sum(
            float(self.info(copy, o).get('filled') or 0.0)
            for o in copy['orders']
            if o['leg'] == leg and o['purpose'] == purpose)))

    def working(self, copy, leg, purposes):
        out = []
        for order in copy['orders']:
            if order['leg'] != leg or order['purpose'] not in purposes:
                continue
            row = self.info(copy, order)
            if row.get('state') not in DONE + ('NOT_SENT', 'LOST'):
                out.append((order, row))
        return out

    def avg_price(self, copy, desk_leg, purposes):
        """The average TT fill price of one DESK leg ('a' / 'b') over
        orders of these purposes, or None (unmeasured)."""
        qty = cash = 0.0
        for order in copy['orders']:
            if order['purpose'] not in purposes:
                continue
            for fill in self.info(copy, order).get('fills') or ():
                if copy['style'] == 'LISTED':
                    key = copy['desk_legs'][desk_leg]['key']
                    for part in fill.get('legs') or ():
                        if str(part.get('key')) == key:
                            qty += float(part['qty'])
                            cash += float(part['qty']) * float(part['price'])
                elif order['leg'] == desk_leg:
                    qty += float(fill['qty'])
                    cash += float(fill['qty']) * float(fill['price'])
        return cash / qty if qty else None

    def pnl(self, copy):
        """(realized cash, open mark, open contracts) in money.

        Cash from every fill; the open part marked at TT's mid. `None`
        for the mark when a leg that is on has no TT price."""
        cash, mark, open_qty = 0.0, 0.0, 0
        for leg, spec in copy['legs'].items():
            pv = float(spec.get('point_value') or 0.0)
            for order in copy['orders']:
                if order['leg'] != leg:
                    continue
                for fill in self.info(copy, order).get('fills') or ():
                    sign = -1.0 if fill.get('side', order['side']) == 'BUY' \
                        else 1.0
                    cash += sign * float(fill['qty']) * float(fill['price']) \
                        * pv
            held = self.held(copy, leg)
            if held:
                open_qty += held
                q = self.clients[copy['env']].quote(spec['key'])
                if not q or q.get('bid') is None or q.get('ask') is None:
                    mark = None
                elif mark is not None:
                    mid = (float(q['bid']) + float(q['ask'])) / 2.0
                    sign = 1.0 if spec['side'] == 'BUY' else -1.0
                    mark += sign * held * mid * pv
        return cash, mark, open_qty

    # -- prices ---------------------------------------------------------

    def touch(self, copy, leg, side):
        """TT's price to cross at for this side, and whether it is fresh."""
        q = self.clients[copy['env']].quote(copy['legs'][leg]['key'])
        if not q:
            return None, False
        price = q.get('ask') if side == 'BUY' else q.get('bid')
        if price is None:
            return None, False
        fresh = self.clock() - float(q.get('at') or 0) <= \
            self.cfg['price_stale_sec']
        return float(price), fresh

    def entry_price(self, copy, leg, extra=0):
        spec = copy['legs'][leg]
        touch, fresh = self.touch(copy, leg, spec['side'])
        if touch is None or not fresh:
            return None
        # Each re-price of a slow hedge pays one more tick, and its cap
        # moves with it, to hedge_max_ticks past the cap at most.
        price = worse(touch, self.cfg['pay_up_ticks'] + extra, spec['tick'],
                      spec['side'])
        cap = worse(copy['cap'][leg], extra, spec['tick'], spec['side'])
        return cap if beyond(price, cap, spec['side']) else price

    def exit_price(self, copy, leg, step):
        spec = copy['legs'][leg]
        side = opposite(spec['side'])
        touch, fresh = self.touch(copy, leg, side)
        if touch is None:
            return None, False
        return worse(touch, self.cfg['exit_pay_up_ticks'] +
                     min(step, MAX_EXIT_STEP), spec['tick'], side), fresh

    # -- sending --------------------------------------------------------

    def place(self, copy, leg, purpose, side, qty, price):
        copy['seq'] = int(copy.get('seq') or 0) + 1
        tag = f'{copy["prefix"]}{leg}{LETTERS[purpose]}{copy["seq"]}'
        order = {'tag': tag, 'leg': leg, 'purpose': purpose, 'side': side,
                 'qty': int(qty), 'price': price, 'sent_at': self.clock(),
                 'reprices': 0, 'state': 'SENDING'}
        copy['orders'].append(order)
        self.save()                       # written BEFORE it goes out
        try:
            self.clients[copy['env']].place(
                tag, copy['legs'][leg]['key'], copy['tt_account'], side,
                int(qty), price)
            order['state'] = 'SENT'
        except TTError as e:
            order['state'] = 'NOT_SENT'
            order['text'] = str(e)
            self.alert(copy, 'warn', f'{leg.upper()} {purpose} {side} {qty} '
                                     f'not sent: {e}')
            self.save()
            return None
        self.save()
        return order

    def modify(self, copy, order, price):
        try:
            self.clients[copy['env']].modify(order['tag'], price)
            order['price'] = price
            order['reprices'] = int(order.get('reprices') or 0) + 1
            order['repriced_at'] = self.clock()
        except TTError as e:
            self.alert(copy, 'warn', f'{order["tag"]} not re-priced: {e}')

    def cancel(self, copy, order):
        if order.get('cancel_sent'):
            return
        try:
            self.clients[copy['env']].cancel(order['tag'])
            order['cancel_sent'] = self.clock()
        except TTError as e:
            self.alert(copy, 'warn', f'{order["tag"]} not cancelled: {e}')

    def _lost(self, copy):
        """Orders TT never heard of, long after TT came up: LOST."""
        up, _ = self.clients[copy['env']].is_up()
        if not up:
            return
        now = self.clock()
        for order in copy['orders']:
            if order.get('state') in ('SENT', 'SENDING') and \
                    self.clients[copy['env']].order(order['tag']) is None \
                    and now - float(order['sent_at']) > LOST_AFTER_SEC:
                order['state'] = 'LOST'
                self.alert(copy, 'alert', f'{order["tag"]}: TT has no such '
                                          f'order - counted as not sent')

    # -- the machine ----------------------------------------------------

    def tick(self, copy):
        if copy['state'] not in ACTIVE:
            return
        self._lost(copy)
        if copy['state'] == 'OPENING':
            if copy['style'] == 'LISTED':
                self._open_listed(copy)
            else:
                self._open_legs(copy)
        if copy['state'] in ('ON', 'UNWINDING', 'CLOSING'):
            self._reduce(copy)

    def _set_state(self, copy, state, why=None):
        copy['state'] = state
        copy['state_at'] = self.clock()
        if why:
            copy['why'] = why
        if state in ('CLOSING', 'UNWINDING'):
            copy.setdefault('close_started', self.clock())
        if state in TERMINAL:
            copy['ended_at'] = self.clock()
        self.save()

    def _open_legs(self, copy):
        cfg, now = self.cfg, self.clock()
        first, hedge = copy['first'], copy['hedge']
        r1, r2 = copy['ratio']
        want = copy['legs'][first]['want']
        entries = [o for o in copy['orders'] if o['purpose'] == 'entry']
        if not any(o['leg'] == first for o in entries):
            if copy.get('close_asked'):
                return self._set_state(copy, 'SKIPPED',
                                       'the desk closed it before it was sent')
            price = self.entry_price(copy, first)
            if price is None:
                return self._set_state(copy, 'SKIPPED',
                                       f'no fresh TT price for leg '
                                       f'{first.upper()}')
            if self.place(copy, first, 'entry', copy['legs'][first]['side'],
                          want, price) is None:
                return self._set_state(copy, 'SKIPPED',
                                       'the first leg could not be sent')
            return
        first_orders = [o for o in entries if o['leg'] == first]
        hedge_orders = [o for o in entries if o['leg'] == hedge]
        f_rows = [(o, self.info(copy, o)) for o in first_orders]
        h_rows = [(o, self.info(copy, o)) for o in hedge_orders]
        filled_first = int(round(sum(float(r.get('filled') or 0)
                                     for _, r in f_rows)))
        first_done = all(r.get('state') in DONE + ('NOT_SENT', 'LOST')
                         for _, r in f_rows)
        # The first leg's time is up (or the desk closed it): what has not
        # filled is cancelled. A copy never chases.
        too_late = now - float(copy['created_at']) > cfg['leg_timeout_sec']
        if not first_done and (too_late or copy.get('close_asked')):
            for order, row in f_rows:
                if row.get('state') not in DONE:
                    self.cancel(copy, order)
        # A refused hedge: no more hedging, everything comes off.
        if any(r.get('state') == 'REJECTED' for _, r in h_rows) and \
                not copy.get('hedge_stopped'):
            copy['hedge_stopped'] = 'TT refused the hedge: ' + '; '.join(
                str(r.get('text') or 'no reason given') for _, r in h_rows
                if r.get('state') == 'REJECTED')
            for order, row in h_rows:
                if row.get('state') not in DONE:
                    self.cancel(copy, order)
        # The hedge follows what the first leg FILLED, in whole steps.
        needed = (filled_first // r1) * r2
        have = sum(int(round(float(r.get('filled') or 0)))
                   if r.get('state') in DONE + ('NOT_SENT', 'LOST')
                   else int(o['qty']) for o, r in h_rows)
        if needed > have and not copy.get('hedge_stopped') and \
                not copy.get('close_asked'):
            price = self.entry_price(copy, hedge, copy.get('hedge_extra', 0))
            if price is None:
                copy['hedge_stopped'] = 'no fresh TT price for the hedge'
            elif self.place(copy, hedge, 'entry',
                            copy['legs'][hedge]['side'], needed - have,
                            price) is None:
                copy['hedge_stopped'] = 'the hedge could not be sent'
            else:
                copy.setdefault('hedge_started', now)
                copy.setdefault('last_reprice', now)
                return
        # A slow hedge is re-priced, up to hedge_max_ticks past its cap;
        # still unfilled after that, it is given up and unwound.
        working = [(o, r) for o, r in h_rows if r.get('state') not in DONE]
        if working and not copy.get('hedge_stopped'):
            if copy.get('close_asked'):
                copy['hedge_stopped'] = 'the desk closed it while hedging'
            elif now - float(copy.get('last_reprice') or now) >= \
                    cfg['hedge_reprice_sec']:
                copy['last_reprice'] = now
                if now - float(copy['hedge_started']) > \
                        cfg['hedge_timeout_sec']:
                    if copy.get('hedge_extra', 0) < cfg['hedge_max_ticks']:
                        copy['hedge_extra'] = copy.get('hedge_extra', 0) + 1
                    else:
                        copy['hedge_stopped'] = (
                            f'the hedge did not fill {cfg["hedge_max_ticks"]}'
                            f' ticks past its cap')
                if not copy.get('hedge_stopped'):
                    price = self.entry_price(copy, hedge,
                                             copy.get('hedge_extra', 0))
                    for order, row in working:
                        if price is not None and price != order['price']:
                            self.modify(copy, order, price)
            if copy.get('hedge_stopped'):
                for order, row in working:
                    self.cancel(copy, order)
            return
        if copy.get('hedge_stopped'):
            for order, row in working:
                self.cancel(copy, order)
        if not first_done or any(r.get('state') not in DONE + (
                'NOT_SENT', 'LOST') for _, r in h_rows):
            return
        if needed > have and not copy.get('hedge_stopped') and \
                not copy.get('close_asked'):
            return
        self._settle(copy, {first: filled_first,
                            hedge: self.filled(copy, hedge, 'entry')})

    def _open_listed(self, copy):
        now = self.clock()
        entries = [o for o in copy['orders'] if o['purpose'] == 'entry']
        if not entries:
            if copy.get('close_asked'):
                return self._set_state(copy, 'SKIPPED',
                                       'the desk closed it before it was sent')
            price = self.entry_price(copy, 's')
            if price is None:
                return self._set_state(copy, 'SKIPPED',
                                       'no fresh TT price for the spread')
            if self.place(copy, 's', 'entry', copy['legs']['s']['side'],
                          copy['legs']['s']['want'], price) is None:
                return self._set_state(copy, 'SKIPPED',
                                       'the spread order could not be sent')
            return
        rows = [(o, self.info(copy, o)) for o in entries]
        if any(r.get('state') not in DONE + ('NOT_SENT', 'LOST')
               for _, r in rows):
            if now - float(copy['created_at']) > self.cfg['leg_timeout_sec'] \
                    or copy.get('close_asked'):
                for order, row in rows:
                    if row.get('state') not in DONE:
                        self.cancel(copy, order)
            return
        self._settle(copy, {'s': self.filled(copy, 's', 'entry')})

    def _settle(self, copy, got):
        """Both legs done: keep the whole steps filled on BOTH legs, trim
        the rest - or unwind it all."""
        if copy['style'] == 'LISTED':
            steps, wanted = got['s'], copy['legs']['s']['want']
            keep = {'s': steps}
        else:
            r1, r2 = copy['ratio']
            first, hedge = copy['first'], copy['hedge']
            steps = min(got[first] // r1, got[hedge] // r2)
            wanted = copy['legs'][first]['want'] // r1
            keep = {first: steps * r1, hedge: steps * r2}
        if not any(got.values()):
            why = copy.get('hedge_stopped') or (
                'the desk closed it before it filled' if
                copy.get('close_asked') else
                f'did not fill in {self.cfg["leg_timeout_sec"]:g}s - not '
                f'copied (a copy never chases)')
            return self._set_state(copy, 'SKIPPED', why)
        matched = steps / wanted if wanted else 0.0
        if copy.get('close_asked'):
            copy['target'] = {leg: 0 for leg in copy['legs']}
            return self._set_state(copy, 'CLOSING',
                                   'the desk closed it while it was opening')
        if steps == 0 or matched + 1e-9 < self.cfg['min_matched_fraction']:
            copy['target'] = {leg: 0 for leg in copy['legs']}
            why = copy.get('hedge_stopped') or (
                f'only {matched:.0%} of the size matched on both legs')
            self.alert(copy, 'alert', f'UNWINDING: {why} - what went on is '
                                      f'taken off again (never one leg)')
            return self._set_state(copy, 'UNWINDING', why)
        copy['target'] = keep
        copy['steps'] = steps
        trims = {leg: got[leg] - keep[leg] for leg in keep
                 if got[leg] > keep[leg]}
        why = None
        if steps < wanted:
            why = (f'on at {steps} of {wanted} steps (what filled)' +
                   (''.join(f'; {n} extra on {leg.upper()} trimmed off'
                            for leg, n in trims.items())))
        self._set_state(copy, 'ON', why)

    # -- the reducer ----------------------------------------------------

    def close(self, copy, why):
        """The desk closed it (or Flatten all). Never given up."""
        if copy['state'] in TERMINAL:
            return
        if copy['state'] == 'OPENING':
            copy['close_asked'] = why
            self.save()
            return
        copy['target'] = {leg: 0 for leg in copy['legs']}
        self._set_state(copy, 'CLOSING', why)

    def reduce_to(self, copy, target, why):
        """A part close: hold no more than `target` on each leg."""
        copy['target'] = {leg: min(int(copy['target'].get(leg, 0)),
                                   int(target[leg])) for leg in copy['legs']}
        copy['why'] = why
        if not any(copy['target'].values()):
            return self.close(copy, why)
        self.save()

    def _reduce(self, copy):
        now = self.clock()
        purpose = {'ON': 'trim', 'UNWINDING': 'unwind',
                   'CLOSING': 'exit'}[copy['state']]
        busy = False
        for leg, spec in copy['legs'].items():
            held = self.held(copy, leg)
            target = int(copy['target'].get(leg, 0))
            working = self.working(copy, leg, REDUCING)
            if held < 0:
                self._once(copy, f'over-{leg}', 'alert',
                           f'leg {leg.upper()} is {held} - more came off '
                           f'than went on. Check TT by hand.')
            if held <= target and not working:
                continue
            busy = True
            if working:
                for order, row in working:
                    last = float(order.get('repriced_at') or order['sent_at'])
                    if now - last >= self.cfg['exit_reprice_sec']:
                        price, _ = self.exit_price(
                            copy, leg, int(order.get('reprices') or 0) + 1)
                        if price is not None and price != order['price']:
                            self.modify(copy, order, price)
                        else:
                            order['repriced_at'] = now
                left = held - target - sum(int(o['qty']) - int(round(float(
                    r.get('filled') or 0))) for o, r in working)
                if left <= 0:
                    continue
            else:
                left = held - target
            if now < float(copy.get('retry_at', {}).get(leg) or 0):
                continue
            market = spec.get('market')
            quote = self.clients[copy['env']].quote(spec['key']) or {}
            is_open, why = hours.market_open(market, now, quote.get('state'))
            if not is_open:
                if copy.get('queued') != why:
                    copy['queued'] = why
                    self.alert(copy, 'alert', f'{purpose} of leg '
                               f'{leg.upper()} QUEUED: {why}. Sent at the '
                               f'reopen.')
                continue
            price, fresh = self.exit_price(copy, leg, 0)
            if price is None:
                self._once(copy, f'noprice-{leg}', 'alert',
                           f'no TT price to {purpose} leg {leg.upper()} - '
                           f'waiting for one')
                continue
            if not fresh:
                self._once(copy, f'stale-{leg}', 'warn',
                           f'leg {leg.upper()}: TT price is stale; '
                           f'{purpose} sent at the last one plus pay-up')
            copy.pop('queued', None)
            order = self.place(copy, leg, purpose, opposite(spec['side']),
                               left, price)
            if order is None:
                copy.setdefault('retry_at', {})[leg] = \
                    now + self.cfg['exit_reprice_sec']
        # A refused reducing order: TT's words, and tried again.
        for order in copy['orders']:
            if order['purpose'] in REDUCING and not order.get('seen_reject'):
                row = self.info(copy, order)
                if row.get('state') == 'REJECTED':
                    order['seen_reject'] = True
                    text = row.get('text') or 'no reason given'
                    if hours.refused_as_shut(text):
                        copy['queued'] = f'TT: {text}'
                    self.alert(copy, 'alert', f'{order["tag"]} refused by '
                               f'TT: {text} - tried again')
                    copy.setdefault('retry_at', {})[order['leg']] = \
                        now + self.cfg['exit_reprice_sec']
        if copy['state'] in ('CLOSING', 'UNWINDING') and busy and now - \
                float(copy.get('close_started') or now) > \
                self.cfg['exit_alert_sec']:
            self._once(copy, 'slow-close', 'alert',
                       f'{copy["state"].lower()} for more than '
                       f'{self.cfg["exit_alert_sec"]:g}s - still working')
        if not busy:
            if copy['state'] == 'CLOSING':
                self._set_state(copy, 'CLOSED')
            elif copy['state'] == 'UNWINDING':
                self._set_state(copy, 'FLAT')

    def _once(self, copy, key, level, text):
        said = copy.setdefault('said', [])
        if key not in said:
            said.append(key)
            self.alert(copy, level, text)
