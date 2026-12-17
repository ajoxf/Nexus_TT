"""The Mirror: follows the desk's recorded POSITIONS into TT (section 2).

Each loop:
  * reads the desk's book (every `desk_poll_sec`);
  * a NEW position on a followed pair, seen within `open_window_sec` of
    being recorded: one copy per account that is switched on;
  * a position whose desk record says CLOSED: its copies close. A
    position that is merely MISSING from the book closes nothing - the
    desk is asked for its record, and until that record says closed the
    copy is held and the trader alerted;
  * a position made SMALLER (a part close): its copies come down by the
    same share, in whole ratio steps;
  * every copy's orders are worked (executor.py);
  * TT's positions are reconciled every `reconcile_sec`;
  * each TT fill price is written back to the desk.

Switches stop NEW copies only. A copy that is on always closes when the
desk's position closes (rule 3).
"""

import logging
import threading
import time

from . import config as cfgmod
from . import contracts, desk as deskmod, hours
from .atomicfile import read_json, write_json
from .executor import ACTIVE, PURPOSES, Executor, tag_prefix

log = logging.getLogger(__name__)

MAX_ALERTS = 200
WRITE_RETRY_SEC = 30.0
MAPPING_SEC = 30.0
DAY_ROLL_HOUR = 17          # the broker's day starts 17:00 Chicago


def broker_day(now):
    """The CME trading day `now` falls in, as 'YYYY-MM-DD'."""
    import datetime
    local = datetime.datetime.fromtimestamp(now, hours.CHICAGO)
    if local.hour >= DAY_ROLL_HOUR:
        local += datetime.timedelta(days=1)
    return local.strftime('%Y-%m-%d')


class Mirror:
    def __init__(self, cfg, desk, clients, mappings, clock=time.time,
                 notify=None):
        self.cfg = cfg
        self.desk = desk
        self.clients = clients              # env -> OrderGate
        self.mappings = mappings
        self.clock = clock
        self.notify = notify                # (text) -> None, e.g. Telegram
        self.lock = threading.RLock()
        self.path = cfg['state_path']
        state = read_json(self.path, None) or {}
        self.copies = state.get('copies') or {}
        self.seen = state.get('seen') or {}
        self.used_fills = set(state.get('used_fills') or ())
        self.alerts = state.get('alerts') or []
        self.written = state.get('written') or {}
        # NOT kept across a restart: every switch starts OFF (section 7).
        self.modes = {a['name']: 'OFF' for a in cfg['accounts']}
        self.follow = {k: bool(p['follow']) for k, p in cfg['pairs'].items()}
        self.killed = False
        self.desk_ok_at = None
        self.desk_error = 'the desk has not been read yet'
        self.book = None
        self.status = None
        self.missing = {}                   # pid -> first missed at
        self.suspect = None
        self.mismatch = {}                  # (env, account, key) -> text
        self._next_desk = 0.0
        self._next_recon = 0.0
        self._next_match = 0.0
        self._next_map = 0.0
        self._wb_fail = {}
        self.executor = Executor(cfg, clients, clock, self.save,
                                 self._copy_alert)
        self.accounts = {a['name']: a for a in cfg['accounts']}
        for account in cfg['accounts']:
            client = clients.get(account['environment'])
            if client is not None and account.get('tt_account') and \
                    hasattr(client, 'watch_account'):
                client.watch_account(account['tt_account'])
        self._adopted = False

    # -- state ----------------------------------------------------------

    def save(self):
        with self.lock:
            write_json(self.path, {
                'copies': self.copies, 'seen': self.seen,
                'used_fills': sorted(self.used_fills),
                'alerts': self.alerts[-MAX_ALERTS:],
                'written': self.written})

    def alert(self, level, text, rec=None, account=None):
        row = {'at': self.clock(), 'level': level, 'text': text,
               'rec': rec, 'account': account}
        with self.lock:
            self.alerts.append(row)
            del self.alerts[:-MAX_ALERTS]
        getattr(log, 'warning' if level != 'info' else 'info')(
            '%s%s', f'[{rec} {account}] ' if rec else '', text)
        if self.notify and level == 'alert':
            try:
                self.notify(('' if not rec else f'{rec} {account}: ') + text)
            except Exception as e:           # never kill the loop
                log.warning('notify failed: %s', e)

    def _copy_alert(self, copy, level, text):
        self.alert(level, text, copy['rec'], copy['account'])

    # -- switches (section 7) ------------------------------------------

    def set_mode(self, account, mode, typed=None):
        """OFF / SIM / LIVE. LIVE needs the account's name typed as
        'LIVE <name>', every start, and phase 4 or later."""
        acct = self.accounts.get(account)
        if acct is None:
            return {'ok': False, 'reason': f'no account {account}'}
        if mode not in cfgmod.MODES:
            return {'ok': False, 'reason': f'mode is OFF, SIM or LIVE'}
        if mode != 'OFF':
            if mode != acct['environment']:
                return {'ok': False, 'reason': f'{account} is a '
                        f'{acct["environment"]} account'}
            if not cfgmod.orders_allowed(self.cfg, mode):
                return {'ok': False, 'reason': f'phase {self.cfg["phase"]} '
                        f'sends no orders to {mode}'}
            if mode == 'LIVE' and typed != f'LIVE {account}':
                return {'ok': False, 'reason': f'type LIVE {account} to '
                                               f'switch it on'}
        with self.lock:
            self.modes[account] = mode
        self.alert('info', f'{account} switched {mode}')
        return {'ok': True, 'mode': mode}

    def set_follow(self, pair_key, on):
        with self.lock:
            self.follow[pair_key] = bool(on)
        return {'ok': True}

    def kill(self, why='KILL'):
        """Stops every NEW copy at once. Closes still go."""
        with self.lock:
            self.killed = True
        self.alert('alert', f'KILL: no new copies ({why}). Copies on are '
                            f'still closed when the desk closes them.')
        return {'ok': True}

    def unkill(self):
        with self.lock:
            self.killed = False
        self.alert('info', 'KILL lifted')
        return {'ok': True}

    def flatten_all(self):
        """Closes EVERY Mirror copy in TT now."""
        with self.lock:
            self.killed = True
            n = 0
            for copy in self.copies.values():
                if copy['state'] in ACTIVE:
                    self.executor.close(copy, 'Flatten all in TT')
                    copy['flattened'] = True
                    n += 1
        self.alert('alert', f'FLATTEN ALL: {n} copies closing in TT; KILL on')
        return {'ok': True, 'closing': n}

    # -- the loop -------------------------------------------------------

    def run(self, stop):
        while not stop.is_set():
            try:
                self.step()
            except Exception:                   # never kill the loop
                log.exception('mirror step failed')
            stop.wait(self.cfg['loop_sec'])

    def step(self):
        now = self.clock()
        with self.lock:
            if not self._adopted:
                self._adopt()
            if now >= self._next_desk:
                self._next_desk = now + self.cfg['desk_poll_sec']
                self.observe()
            for copy in list(self.copies.values()):
                if copy['state'] in ACTIVE:
                    self.executor.tick(copy)
                self._write_back(copy)
            if now >= self._next_recon:
                self._next_recon = now + self.cfg['reconcile_sec']
                self.reconcile()
            if now >= self._next_map and self.status:
                self._next_map = now + MAPPING_SEC
                self.refresh_mappings()
            if now >= self._next_match:
                self._next_match = now + 5.0
                self.match_fills()

    def _adopt(self):
        """After a restart: every order TT holds under a copy's tag, ALL
        attempts, is counted - never sent twice (rule 6)."""
        for copy in self.copies.values():
            if copy['state'] not in ACTIVE:
                continue
            client = self.clients.get(copy['env'])
            up, _ = client.is_up() if client else (False, '')
            if not up:
                return                          # try again next loop
        for copy in self.copies.values():
            if copy['state'] not in ACTIVE:
                continue
            client = self.clients[copy['env']]
            known = {o['tag'] for o in copy['orders']}
            for row in client.orders_like(copy['prefix']):
                if row['tag'] in known:
                    continue
                rest = row['tag'][len(copy['prefix']):]
                leg, letter = rest[:1], rest[1:2]
                purpose = PURPOSES.get(letter, 'entry')
                try:
                    seq = int(rest[2:])
                except ValueError:
                    seq = 0
                copy['orders'].append({
                    'tag': row['tag'], 'leg': leg, 'purpose': purpose,
                    'side': row.get('side'), 'qty': int(row.get('qty') or 0),
                    'price': row.get('price'), 'sent_at': self.clock(),
                    'reprices': 0, 'state': 'SENT', 'adopted': True})
                copy['seq'] = max(int(copy.get('seq') or 0), seq)
                self.alert('alert', f'found {row["tag"]} at TT that the '
                           f'state did not hold - counted', copy['rec'],
                           copy['account'])
        self._adopted = True
        self.save()

    # -- the desk -------------------------------------------------------

    def observe(self):
        now = self.clock()
        try:
            status = self.desk.status()
            book = deskmod.book(status)
        except deskmod.DeskError as e:
            status, book = None, None
            self.desk_error = str(e)
        if book is None:
            if status is not None:
                self.desk_error = status.get('engine_note') or \
                    'the desk engine is not running'
            if self.desk_ok_at is None or \
                    now - self.desk_ok_at > self.cfg['desk_down_sec']:
                if self.desk_error != getattr(self, '_said_down', None):
                    self._said_down = self.desk_error
                    self.alert('alert', f'desk unreachable: '
                                        f'{self.desk_error}. New copies '
                                        f'stopped; copies on are held.')
            return
        self.desk_ok_at, self.desk_error = now, None
        self._said_down = None
        self.status, self.book = status, book
        for pid, pos in book.items():
            if pid not in self.seen:
                self._new_position(pos, now)
            else:
                self._maybe_reduced(pid, pos)
            self.missing.pop(pid, None)
        self._gone(book, now)

    def _new_position(self, pos, now):
        pid = pos['position_id']
        volumes = {leg: pos['legs'][leg]['volume'] for leg in ('a', 'b')}
        self.seen[pid] = {'pair_key': pos['pair_key'],
                          'opened_at': pos.get('opened_at'),
                          'first_seen': now, 'volumes': volumes,
                          'legs': {leg: {k: pos['legs'][leg][k] for k in
                                         ('con_id', 'side', 'volume')}
                                   for leg in ('a', 'b')}}
        if not self.follow.get(pos['pair_key']):
            return
        for account in self.cfg['accounts']:
            if account['pairs'] is not None and \
                    pos['pair_key'] not in account['pairs']:
                continue
            self._copy(pos, account, now)
        self.save()

    def _copy(self, pos, account, now):
        pid, name = pos['position_id'], account['name']
        cid = f'{pid}/{name}'
        if cid in self.copies:
            return
        env = account['environment']
        copy = {'id': cid, 'rec': pid, 'account': name,
                'tt_account': account['tt_account'], 'env': env,
                'pair_key': pos['pair_key'], 'created_at': now,
                'state': 'NEW', 'legs': {}, 'style': None,
                'state_at': now, 'orders': [], 'seq': 0, 'target': {},
                'prefix': tag_prefix(pid, name), 'desk_volumes':
                {leg: pos['legs'][leg]['volume'] for leg in ('a', 'b')}}
        self.copies[cid] = copy
        why = self._blocked(pos, account, now, copy)
        if why:
            copy.update(state='SKIPPED', why=why)
            self.alert('info', f'not copied: {why}', pid, name)
            return
        copy['state'] = 'OPENING'
        self.alert('info', f'copying {pos["pair_key"]} '
                           f'({copy["style"]}) in {env}', pid, name)
        self.save()
        self.executor.tick(copy)

    def _blocked(self, pos, account, now, copy):
        """Why this position must NOT be copied to this account, or None.
        Fills in the copy's legs and style when it may be."""
        name = account['name']
        mode = self.modes.get(name, 'OFF')
        if mode == 'OFF':
            return f'{name} is switched OFF'
        if self.killed:
            return 'KILL is on'
        if not cfgmod.orders_allowed(self.cfg, account['environment']):
            return f'phase {self.cfg["phase"]} sends no orders to ' \
                   f'{account["environment"]}'
        opened = float(pos.get('opened_at') or now)
        late = now - opened
        if late > self.cfg['open_window_sec']:
            return (f'first seen {late:.0f}s after it was recorded - not '
                    f'copied late')
        if self.suspect:
            return f'the desk book is suspect: {self.suspect}'
        client = self.clients.get(account['environment'])
        up, text = client.is_up() if client else (False, 'no TT service')
        if not up:
            return f'TT {account["environment"]}: {text}'
        # Contracts, confirmed once (section 5).
        legs = {}
        for leg in ('a', 'b'):
            view = pos['legs'][leg]
            ok, found = self.mappings.usable(view['con_id'])
            if not ok:
                return f'leg {leg.upper()}: {found}'
            if view['side'] not in ('BUY', 'SELL'):
                return f'leg {leg.upper()}: side {view["side"]!r}'
            legs[leg] = {'key': view['con_id'], 'side': view['side'],
                         'tick': float(found['tick_size']),
                         'point_value': float(found['point_value']),
                         'market': (self.mappings.leg(view['con_id'])
                                    .get('request') or {}).get('market')}
            for (env, acct, key), text in self.mismatch.items():
                if env == account['environment'] and \
                        acct == account['tt_account'] and key == legs[leg]['key']:
                    return f'TT position mismatch on leg {leg.upper()}: {text}'
        # Sizing (section 6).
        size, why = contracts.sizes(
            {leg: pos['legs'][leg]['volume'] for leg in ('a', 'b')},
            account['multiple'])
        if size is None:
            return why
        for leg in ('a', 'b'):
            legs[leg]['want'] = size[leg]
            if size[leg] > int(account['max_leg_qty']):
                return (f'leg {leg.upper()} is {size[leg]} contracts, over '
                        f'the {account["max_leg_qty"]} limit')
        # Limits (section 7): new copies only.
        why = self._limits(account, now)
        if why:
            return why
        # Exchange hours: an entry is not copied while a market is shut.
        for leg in ('a', 'b'):
            q = client.quote(legs[leg]['key']) or {}
            is_open, why = hours.market_open(legs[leg]['market'], now,
                                             q.get('state'))
            if not is_open:
                return f'leg {leg.upper()}: {why}'
        pair_cfg = self.cfg['pairs'].get(pos['pair_key']) or {}
        listed = self._listed(pair_cfg, legs, client)
        if listed:
            copy.update(style='LISTED', legs={'s': listed},
                        desk_legs=legs)
        else:
            first = pair_cfg.get('first_leg') or self._wider(legs, client)
            hedge = 'b' if first == 'a' else 'a'
            copy.update(style='LEGS', legs=legs, first=first, hedge=hedge,
                        ratio=list(contracts.ratio(legs[first]['want'],
                                                   legs[hedge]['want'])))
        # The caps: TT's touch now plus max_slip_ticks, per leg.
        copy['cap'] = {}
        for leg, spec in copy['legs'].items():
            q = client.quote(spec['key']) or {}
            touch = q.get('ask') if spec['side'] == 'BUY' else q.get('bid')
            fresh = q and now - float(q.get('at') or 0) <= \
                self.cfg['price_stale_sec']
            if touch is None or not fresh:
                return f'no fresh TT price for {leg.upper()}'
            copy['cap'][leg] = contracts.worse(
                float(touch), self.cfg['max_slip_ticks'], spec['tick'],
                spec['side'])
        return None

    def _wider(self, legs, client):
        """The less liquid leg: the wider bid-ask, in ticks, in TT."""
        width = {}
        for leg, spec in legs.items():
            q = client.quote(spec['key']) or {}
            if q.get('bid') is None or q.get('ask') is None:
                width[leg] = 0
            else:
                width[leg] = (float(q['ask']) - float(q['bid'])) / spec['tick']
        return 'a' if width['a'] >= width['b'] else 'b'

    def _listed(self, pair_cfg, legs, client):
        """The listed spread leg, or None to trade the two legs.

        Used only when the spread is confirmed in TT, its ratio is the
        desk's, and its own book is at least as good as the legs' and
        deep enough for the size (it is often thinner)."""
        spread = pair_cfg.get('listed_spread')
        if not spread:
            return None
        ok, found = self.mappings.usable(spread['key'], section='spreads')
        if not ok:
            return None
        coef = {leg: abs(float(spread['coef'][leg])) for leg in ('a', 'b')}
        steps = legs['a']['want'] / coef['a']
        if abs(steps - round(steps)) > 1e-9 or \
                abs(legs['b']['want'] / coef['b'] - steps) > 1e-9:
            return None
        steps = int(round(steps))
        q = client.quote(spread['key']) or {}
        if q.get('bid') is None or q.get('ask') is None:
            return None
        tick = float(found['tick_size'])
        width = float(q['ask']) - float(q['bid'])
        legs_width = 0.0
        for leg in ('a', 'b'):
            lq = client.quote(legs[leg]['key']) or {}
            if lq.get('bid') is None or lq.get('ask') is None:
                return None
            legs_width += coef[leg] * (float(lq['ask']) - float(lq['bid']))
        if width > legs_width + 1e-9:
            return None
        side = 'BUY' if legs['a']['side'] == spread['buy_is'] else 'SELL'
        depth = q.get('ask_qty') if side == 'BUY' else q.get('bid_qty')
        if depth is not None and float(depth) < steps:
            return None
        return {'key': str(spread['key']), 'side': side, 'want': steps,
                'tick': tick, 'point_value': float(found['point_value']),
                'market': legs['a']['market']}

    def _limits(self, account, now):
        name = account['name']
        mine = [c for c in self.copies.values() if c['account'] == name]
        on = [c for c in mine if c['state'] in ACTIVE]
        if len(on) >= int(account['max_open']):
            return f'{len(on)} copies on - the {account["max_open"]} limit'
        day = broker_day(now)
        today = [c for c in mine if broker_day(c['created_at']) == day
                 and c['state'] not in ('SKIPPED',) and c.get('orders')]
        if len(today) >= int(account['max_copies_day']):
            return f'{len(today)} copies today - the ' \
                   f'{account["max_copies_day"]} limit'
        if account.get('daily_loss') is not None:
            pnl = self.day_pnl(name, now)
            if pnl is None:
                return 'the daily loss limit cannot be judged: an open ' \
                       'copy has no TT price'
            if pnl <= -abs(float(account['daily_loss'])):
                return f'day P&L {pnl:,.2f} is past the ' \
                       f'{float(account["daily_loss"]):,.2f} loss limit'
        if account.get('max_margin') is not None:
            info = self.clients[account['environment']].account(
                account['tt_account']) or {}
            margin = info.get('margin')
            if margin is None:
                return 'the margin limit cannot be judged: TT has not ' \
                       'given the margin in use'
            if float(margin) >= float(account['max_margin']):
                return f'margin in use {float(margin):,.2f} is at the ' \
                       f'{float(account["max_margin"]):,.2f} limit'
        return None

    def day_pnl(self, account, now):
        """Today's P&L: closed copies closed today, plus every open copy
        marked at TT's mid. None when an open copy cannot be marked."""
        day, total = broker_day(now), 0.0
        for copy in self.copies.values():
            if copy['account'] != account or not copy.get('orders'):
                continue
            cash, mark, open_qty = self.executor.pnl(copy)
            if open_qty:
                if mark is None:
                    return None
                total += cash + mark
            elif broker_day(copy.get('ended_at') or copy['created_at']) \
                    == day:
                total += cash
        return total

    def _maybe_reduced(self, pid, pos):
        """A part close on the desk: its copies come down by the same
        share, in whole steps; a share that cannot be split evenly closes
        the whole copy rather than break the ratio."""
        seen = self.seen[pid]
        before = seen['volumes']
        now_v = {leg: pos['legs'][leg]['volume'] for leg in ('a', 'b')}
        if all(now_v[leg] >= before[leg] - 1e-9 for leg in now_v):
            return
        seen['volumes'] = now_v
        for copy in self.copies.values():
            if copy['rec'] != pid or copy['state'] not in ('ON', 'OPENING'):
                continue
            share = min(now_v[leg] / before[leg] for leg in now_v
                        if before[leg])
            if copy['state'] == 'OPENING':
                self.executor.close(copy, 'part closed on the desk while '
                                          'opening')
                continue
            if copy['style'] == 'LISTED':
                keep = int(copy['target']['s'] * share + 1e-9)
                target = {'s': keep}
            else:
                r1, r2 = copy['ratio']
                first, hedge = copy['first'], copy['hedge']
                steps = int(copy['target'][first] // r1 * share + 1e-9)
                exact = copy['target'][first] // r1 * share
                if abs(exact - round(exact)) > 1e-9:
                    self.executor.close(copy, f'part close of {share:.0%} '
                                        f'cannot be split in whole steps - '
                                        f'closed whole')
                    continue
                target = {first: steps * r1, hedge: steps * r2}
            self.alert('info', f'part closed on the desk: copy down to '
                               f'{target}', pid, copy['account'])
            self.executor.reduce_to(copy, target, 'part closed on the desk')
        self.save()

    def _gone(self, book, now):
        """Positions this Mirror follows that the book no longer lists.
        Closed ONLY on the desk's own close record (section 2)."""
        holding = {c['rec'] for c in self.copies.values()
                   if c['state'] in ACTIVE and not c.get('close_asked')
                   and c['state'] != 'CLOSING'}
        lost = []
        for pid in sorted(holding):
            if pid in book:
                continue
            state, row = self.desk.position(pid)
            if state == 'closed':
                self.missing.pop(pid, None)
                why = f'closed on the desk ({row.get("close_reason") or "closed"})'
                for copy in self.copies.values():
                    if copy['rec'] == pid and copy['state'] in ACTIVE:
                        self.executor.close(copy, why)
                        self.alert('info', f'closing: {why}', pid,
                                   copy['account'])
                self.seen.setdefault(pid, {})['closed_at'] = \
                    row.get('closed_at')
            else:
                if pid not in self.missing:
                    self.missing[pid] = now
                    self.alert('alert', f'{pid} is missing from the desk '
                               f'book and its record does not say closed '
                               f'({state}) - its TT copy is HELD', pid)
                lost.append(pid)
        # Positions with no copy (phase 1, not followed, skipped): their
        # close time, from the desk's record, for the exit-fill match.
        for pid, seen in self.seen.items():
            if pid in book or pid in holding or seen.get('closed_at') or \
                    seen.get('gone_unknown_since', now) < now - 3600:
                continue
            state, row = self.desk.position(pid)
            if state == 'closed':
                seen['closed_at'] = row.get('closed_at')
            else:
                seen.setdefault('gone_unknown_since', now)
        if len(lost) >= int(self.cfg['suspect_drop']):
            why = f'{len(lost)} positions missing with no close record'
            if self.suspect != why:
                self.alert('alert', f'DESK BOOK SUSPECT: {why}. No closes, '
                                    f'no new copies, until it clears.')
            self.suspect = why
        elif lost:
            self.suspect = f'{lost[0]} missing with no close record'
        else:
            self.suspect = None
        self.save()

    # -- TT -> desk -----------------------------------------------------

    def _write_back(self, copy):
        """Each TT fill price to the desk, once per leg and end."""
        if copy.get('style') is None or copy.get('flattened'):
            return
        desk_legs = ('a', 'b')
        ends = []
        if copy['state'] in ('ON', 'CLOSING', 'CLOSED') and \
                copy.get('steps') is not None:
            ends.append(('entry', ('entry',)))
        if copy['state'] == 'CLOSED':
            ends.append(('exit', ('exit',)))
        # One account's fills are written back: the first one copied.
        first = next((c for c in sorted(self.copies.values(),
                                        key=lambda c: c['created_at'])
                      if c['rec'] == copy['rec'] and c.get('steps')), None)
        if first is not copy:
            return
        for which, purposes in ends:
            for leg in desk_legs:
                key = f'{copy["rec"]}/{leg}/{which}'
                if self.written.get(key):
                    continue
                failed = self._wb_fail.get(key)
                if failed and self.clock() - failed[0] < WRITE_RETRY_SEC:
                    continue
                price = self.executor.avg_price(copy, leg, purposes)
                if price is None:
                    continue
                answer = self.desk.amend_fill(copy['rec'], leg, which, price)
                if answer.get('ok'):
                    self.written[key] = price
                    self._wb_fail.pop(key, None)
                    self.save()
                else:
                    if not failed:
                        self.alert('warn', f'TT fill {which} {leg.upper()} '
                                   f'{price:g} not written to the desk: '
                                   f'{answer.get("error") or answer.get("reason")}'
                                   f' - tried again', copy['rec'],
                                   copy['account'])
                    self._wb_fail[key] = (self.clock(),)

    def match_fills(self):
        """PHASE 1 (read only): hand trades in TT, matched to the desk's
        recorded positions by instrument, side and size, close in time;
        their prices written back to the desk. Fills the Mirror sent
        itself (tagged) are not matched here."""
        if self.book is None or not self.cfg['accounts']:
            return
        accounts = {a['tt_account'] for a in self.cfg['accounts']}
        envs = {a['environment'] for a in self.cfg['accounts']}
        fills = []
        for env in envs:
            client = self.clients.get(env)
            if client is not None:
                fills.extend(f for f in client.all_fills()
                             if not f.get('tag') and f.get('account') in
                             accounts and str(f.get('fill_id')) not in
                             self.used_fills)
        if not fills:
            return
        window = self.cfg['match_window_sec']
        for pid, seen in list(self.seen.items()):
            if any(c['rec'] == pid and c.get('orders')
                   for c in self.copies.values()):
                continue                        # the Mirror placed it
            for which, at, flip in (('entry', seen.get('opened_at'), False),
                                    ('exit', seen.get('closed_at'), True)):
                if not at:
                    continue
                for leg in ('a', 'b'):
                    key = f'{pid}/{leg}/{which}'
                    if self.written.get(key):
                        continue
                    view = (seen.get('legs') or {}).get(leg) or {}
                    side = view.get('side')
                    if flip:
                        side = 'SELL' if side == 'BUY' else 'BUY'
                    want = float(view.get('volume') or 0)
                    pick = [f for f in fills
                            if str(f.get('key')) == str(view.get('con_id'))
                            and f.get('side') == side
                            and str(f.get('fill_id')) not in self.used_fills
                            and -10.0 <= float(f.get('at') or 0) -
                            float(at) <= window]
                    pick.sort(key=lambda f: float(f.get('at') or 0))
                    got, chosen = 0.0, []
                    for f in pick:
                        if got >= want - 1e-9:
                            break
                        chosen.append(f)
                        got += float(f['qty'])
                    if not chosen or abs(got - want) > 1e-9:
                        continue
                    price = sum(float(f['qty']) * float(f['price'])
                                for f in chosen) / got
                    answer = self.desk.amend_fill(pid, leg, which, price)
                    if answer.get('ok'):
                        self.written[key] = price
                        self.used_fills.update(str(f['fill_id'])
                                               for f in chosen)
                        self.alert('info', f'TT fill {which} {leg.upper()} '
                                           f'{price:g} written to the desk',
                                   pid)
        self.save()

    # -- reconciliation (section 7) -------------------------------------

    def reconcile(self):
        """TT's positions against what the copies hold, per account and
        instrument. A mismatch stops new copies on that instrument and is
        shown with both figures; nothing is "fixed" automatically."""
        found = {}
        for account in self.cfg['accounts']:
            env, acct = account['environment'], account['tt_account']
            client = self.clients.get(env)
            if client is None or not acct:
                continue
            actual = client.positions_of(acct)
            if actual is None:
                continue                        # unknown is not flat
            expected, busy = {}, set()
            for copy in self.copies.values():
                if copy['env'] != env or copy['tt_account'] != acct or \
                        not copy.get('orders'):
                    continue
                for leg, spec in copy['legs'].items():
                    sign = 1 if spec['side'] == 'BUY' else -1
                    expected[spec['key']] = expected.get(spec['key'], 0) + \
                        sign * self.executor.held(copy, leg)
                    if self.executor.working(copy, leg, (
                            'entry', 'exit', 'trim', 'unwind')):
                        busy.add(spec['key'])
            for key in set(expected) | {k for k, v in actual.items() if v}:
                if key in busy:
                    continue
                want, have = expected.get(key, 0), actual.get(key, 0)
                if abs(want - have) > 1e-9:
                    found[(env, acct, key)] = (f'TT holds {have:g}, the '
                                               f'Mirror expects {want:g}')
        for k, text in found.items():
            if self.mismatch.get(k) != text:
                self.alert('alert', f'MISMATCH {k[0]} {k[1]} {k[2]}: {text}. '
                                    f'New copies on it stopped.')
        for k in set(self.mismatch) - set(found):
            self.alert('info', f'mismatch cleared: {k[0]} {k[1]} {k[2]}')
        self.mismatch = found

    # -- contracts ------------------------------------------------------

    def refresh_mappings(self):
        """Ask TT for every followed pair's contracts (and listed
        spreads), and note the answers for the trader to confirm."""
        if not self.status:
            return
        for pair_key, follow in self.follow.items():
            metas = deskmod.pair_meta(self.status, pair_key)
            for env, client in self.clients.items():
                for leg in ('a', 'b'):
                    meta = metas[leg]
                    con_id = str(meta.get('con_id') or '')
                    if not con_id:
                        continue
                    request = contracts.tt_request(meta)
                    if 'error' not in request and hasattr(client, 'lookup'):
                        client.lookup(con_id, request)
                    answer = client.instrument(con_id)
                    # Only a real answer is noted: an environment that is
                    # not running must not wipe a confirmed match.
                    if answer is not None:
                        self.mappings.note(con_id, meta, answer, env=env)
                spread = (self.cfg['pairs'].get(pair_key) or {}).get(
                    'listed_spread')
                if spread:
                    if hasattr(client, 'lookup'):
                        client.lookup(spread['key'], spread['request'])
                    answer = client.instrument(spread['key'])
                    if answer is not None:
                        self.mappings.note(spread['key'], None, answer,
                                           section='spreads',
                                           request=spread['request'],
                                           env=env)

    # -- the screen -----------------------------------------------------

    def public(self):
        now = self.clock()
        with self.lock:
            copies = []
            for copy in sorted(self.copies.values(),
                               key=lambda c: -c['created_at'])[:100]:
                legs = {}
                for leg, spec in (copy.get('legs') or {}).items():
                    legs[leg] = {
                        'key': spec['key'], 'side': spec['side'],
                        'want': spec.get('want'),
                        'held': self.executor.held(copy, leg)
                        if copy.get('orders') else 0,
                        'target': (copy.get('target') or {}).get(leg)}
                # Nothing traded is unmeasured: '—', never 0.
                cash, mark, open_qty = (self.executor.pnl(copy)
                                        if copy.get('orders') else
                                        (None, None, 0))
                copies.append({
                    'id': copy['id'], 'rec': copy['rec'],
                    'account': copy['account'], 'env': copy['env'],
                    'pair_key': copy['pair_key'], 'state': copy['state'],
                    'style': copy.get('style'), 'why': copy.get('why'),
                    'queued': copy.get('queued'),
                    'created_at': copy['created_at'], 'legs': legs,
                    'pnl': None if mark is None or cash is None
                    else cash + mark,
                    'orders': [dict(o, **{k: self.executor.info(copy, o)
                                          .get(k) for k in
                                          ('state', 'filled', 'avg_price',
                                           'text')})
                               for o in copy['orders']],
                    'entry_fill': {leg: self.executor.avg_price(
                        copy, leg, ('entry',)) for leg in ('a', 'b')}
                    if copy.get('orders') else {}})
            accounts = []
            for account in self.cfg['accounts']:
                name = account['name']
                client = self.clients.get(account['environment'])
                info = (client.account(account['tt_account'])
                        if client else None) or {}
                on = sum(1 for c in self.copies.values()
                         if c['account'] == name and c['state'] in ACTIVE)
                accounts.append(dict(
                    {k: account[k] for k in ('name', 'environment',
                                             'multiple', 'max_leg_qty',
                                             'max_open', 'max_margin',
                                             'daily_loss', 'max_copies_day')},
                    mode=self.modes.get(name, 'OFF'), open=on,
                    day_pnl=self.day_pnl(name, now),
                    margin=info.get('margin'),
                    tt_up=client.is_up()[0] if client else False,
                    tt_text=client.is_up()[1] if client else 'no service'))
            pairs = []
            for key in sorted(set(self.follow) | set(self.cfg['pairs'])):
                metas = deskmod.pair_meta(self.status, key)
                legs = {}
                for leg in ('a', 'b'):
                    con_id = str(metas[leg].get('con_id') or '')
                    row = self.mappings.leg(con_id) or {}
                    ok, why = self.mappings.usable(con_id) if con_id else \
                        (False, 'not in the desk book')
                    legs[leg] = {'con_id': con_id,
                                 'desk': metas[leg].get('local_symbol'),
                                 'desk_size': metas[leg].get('multiplier'),
                                 'tt': (row.get('found') or {}).get('name'),
                                 'tt_size': (row.get('found') or {}).get(
                                     'point_value'),
                                 'tt_tick': (row.get('found') or {}).get(
                                     'tick_size'),
                                 'ok': ok, 'why': None if ok else why,
                                 'problems': row.get('problems') or [],
                                 'confirmed': bool(row.get('confirmed'))}
                spread = (self.cfg['pairs'].get(key) or {}).get(
                    'listed_spread')
                pairs.append({'key': key, 'follow': self.follow.get(key,
                                                                    False),
                              'legs': legs,
                              'listed': spread['key'] if spread else None})
            return {
                'at': now, 'phase': self.cfg['phase'],
                'killed': self.killed,
                'desk': {'ok': self.desk_error is None,
                         'error': self.desk_error,
                         'suspect': self.suspect,
                         'positions': None if self.book is None
                         else len(self.book)},
                'accounts': accounts, 'pairs': pairs, 'copies': copies,
                'mismatch': [{'env': k[0], 'account': k[1], 'key': k[2],
                              'text': v} for k, v in self.mismatch.items()],
                'alerts': list(reversed(self.alerts[-50:])),
            }
