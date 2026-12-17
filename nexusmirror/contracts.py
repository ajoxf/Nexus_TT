"""Contracts: each desk leg's TT instrument, picked once, never guessed.

The desk names a contract by its own id and description (exchange,
product, month, multiplier). The Mirror asks TT for the SAME contract by
market, product and month - the rules of the desk's `ibtrader/
ttmatch.py`, copied here so the two always agree - and the trader
confirms the match once. A leg with no confirmed match, a different
month or a different contract size is refused and the pair is not
followed (section 5).

Prices are TT's only: every order price, cap and pay-up is worked out in
TT's own units from TT's own book, so there is no unit conversion to get
wrong.
"""

import math
import threading

from .atomicfile import read_json, write_json

SCALE_MARK = '*'

#: The desk's exchange -> TT's market (desk's ttmatch.MARKETS).
MARKETS = {
    'NYMEX': 'CME', 'COMEX': 'CME', 'CBOT': 'CME', 'CME': 'CME',
    'GLOBEX': 'CME', 'ECBOT': 'CME',
    'NYBOT': 'ICE',
    'IPE': 'ICE_L',
}
PRODUCTS = {('ICE_L', 'COIL'): 'BRN'}
NO_TWIN = {
    'LMEOTC': "an OTC copy of the LME - the LME's book in TT is a "
              "different contract",
}
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep',
          'Oct', 'Nov', 'Dec')
CODES = 'FGHJKMNQUVXZ'


def split_symbol(symbol):
    """'600696482*42' -> ('600696482', 42.0); '600696482' -> (.., 1.0)."""
    text = str(symbol or '')
    if SCALE_MARK not in text:
        return text, 1.0
    raw, _, scale = text.partition(SCALE_MARK)
    try:
        value = float(scale)
    except ValueError:
        return raw, 1.0
    return raw, (value if value > 0 else 1.0)


def contract_month(meta):
    meta = meta or {}
    month = str(meta.get('contract_month') or '')
    if len(month) >= 6 and month[:6].isdigit():
        return month[:6]
    last = str(meta.get('last_trade_date') or meta.get('expiry') or '')
    local = str(meta.get('local_symbol') or '').strip().upper()
    if len(local) < 3 or local[-2] not in CODES or not local[-1].isdigit() \
            or not last[:4].isdigit():
        return None
    digit = int(local[-1])
    base = int(last[:4]) - 1
    for year in range(base, base + 11):
        if year % 10 == digit:
            return f'{year}{CODES.index(local[-2]) + 1:02d}'
    return None


def tt_request(meta):
    """The TT lookup for a desk contract, or {'error': why}."""
    meta = meta or {}
    exchange = str(meta.get('exchange') or '').upper()
    if exchange in NO_TWIN:
        return {'error': NO_TWIN[exchange]}
    market = MARKETS.get(exchange)
    if market is None:
        return {'error': f'no TT market is known for exchange '
                         f'{exchange or "-"}'}
    product = str(meta.get('trading_class') or meta.get('symbol') or '')
    product = PRODUCTS.get((market, product.upper()), product.upper())
    if not product:
        return {'error': 'the desk gave no product for this contract'}
    month = contract_month(meta)
    if month is None:
        return {'error': 'the desk gave no contract month for this '
                         'contract'}
    alias = f'{product} {MONTHS[int(month[4:6]) - 1]}{month[2:4]}'
    return {'market': market, 'product': product, 'type': 'FUT',
            'alias': alias, 'month': month}


def check_leg(meta, found):
    """What is wrong with this match, in words; [] when nothing is.

    `found`: TT's instrument answer ({'found', 'name', 'tick_size',
    'point_value', 'currency'}). Checked: TT has it, it is the month the
    desk trades, and one contract is the same size (a GC is not an MGC).
    """
    problems = []
    request = tt_request(meta)
    if 'error' in request:
        return [request['error']]
    if not found:
        return ['TT has not answered for this contract yet']
    if not found.get('found'):
        return [found.get('error') or 'TT has no such instrument']
    name = str(found.get('name') or '')
    if request['alias'].lower() not in name.lower():
        problems.append(f"TT's instrument is {name!r}, not the desk's "
                        f"{request['alias']} - a different month")
    desk_size = _number(meta.get('multiplier') or meta.get('contract_size'))
    tt_size = _number(found.get('point_value'))
    if desk_size is None or tt_size is None:
        problems.append('the contract size could not be compared (desk '
                        f'{meta.get("multiplier")!r}, TT '
                        f'{found.get("point_value")!r})')
    elif abs(desk_size - tt_size) > 1e-9 * max(desk_size, tt_size, 1.0):
        problems.append(f'one contract is {desk_size:g} on the desk and '
                        f'{tt_size:g} in TT - a different contract')
    if not _number(found.get('tick_size')):
        problems.append('TT gave no tick size')
    return problems


def _number(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out > 0 else None


# -- prices in ticks -----------------------------------------------------

def to_tick(price, tick, side_up):
    """`price` on the tick grid, rounded towards `side_up` (True: up)."""
    steps = price / tick
    steps = math.ceil(steps - 1e-9) if side_up else math.floor(steps + 1e-9)
    return round(steps * tick, 10)


def worse(price, ticks, tick, side):
    """`price` moved `ticks` against us: up for a buy, down for a sell."""
    sign = 1 if side == 'BUY' else -1
    return round(price + sign * ticks * tick, 10)


def beyond(price, limit, side):
    """True when `price` is worse than `limit` for this side."""
    return price > limit + 1e-12 if side == 'BUY' else price < limit - 1e-12


# -- whole-contract ratios ----------------------------------------------

def ratio(qty_first, qty_hedge):
    """(r_first, r_hedge): the smallest whole step of a pair."""
    g = math.gcd(int(qty_first), int(qty_hedge)) or 1
    return int(qty_first) // g, int(qty_hedge) // g


def sizes(volumes, multiple):
    """Each leg's contracts for this account, rounded DOWN, or (None,
    why) when the ratio would change (section 6)."""
    out = {}
    for leg, volume in volumes.items():
        if abs(volume - round(volume)) > 1e-9:
            return None, (f'leg {leg.upper()} is {volume:g} lots - not '
                          f'whole contracts')
        out[leg] = int(math.floor(volume * multiple + 1e-9))
    if any(q <= 0 for q in out.values()):
        return None, (f'x{multiple:g} rounds a leg to 0 contracts')
    a, b = int(round(volumes['a'])), int(round(volumes['b']))
    if out['a'] * b != out['b'] * a:
        return None, (f'x{multiple:g} makes {out["a"]}:{out["b"]} of a '
                      f'{a}:{b} pair - the hedge ratio would change')
    return out, None


class Mappings:
    """`mappings.json`: each desk contract's confirmed TT instrument.

    {'legs': {con_id: {'request', 'found', 'confirmed': bool,
                       'problems': [...], 'confirmed_at'}},
     'spreads': {pair_key: {'found', 'confirmed', 'problems'}}}
    A confirmation is kept only for the exact TT instrument it was given
    to: a roll (a new contract) is a new mapping, confirmed again."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.data = read_json(path, None) or {'legs': {}, 'spreads': {}}
        self.data.setdefault('legs', {})
        self.data.setdefault('spreads', {})

    def save(self):
        write_json(self.path, self.data)

    def leg(self, con_id):
        return self.data['legs'].get(str(con_id))

    def note(self, con_id, meta, found, section='legs', request=None,
             env='SIM'):
        """Record what TT answered in one environment. Every environment's
        answer is kept: a problem in ANY of them refuses the match, and a
        changed instrument drops the confirmation."""
        con_id = str(con_id)
        with self.lock:
            row = self.data[section].get(con_id) or {}
            answers = row.setdefault('by_env', {})
            before = (row.get('found') or {}).get('name')
            answers[env] = found
            row['request'] = request or tt_request(meta)
            problems, names = [], set()
            for where, answer in sorted(answers.items()):
                found_here = (check_leg(meta, answer) if section == 'legs'
                              else _spread_problems(answer))
                problems += [f'{where}: {p}' for p in found_here]
                if answer and answer.get('found'):
                    names.add(answer.get('name'))
            if len(names) > 1:
                problems.append('SIM and LIVE name different instruments: '
                                + ', '.join(sorted(names)))
            row['problems'] = problems
            good = [a for a in answers.values() if a and a.get('found')]
            row['found'] = good[0] if good else found
            if row['found'] and (row['found'] or {}).get('name') != before:
                row['confirmed'] = False
                row.pop('confirmed_at', None)
            self.data[section][con_id] = row
            self.save()
            return row

    def confirm(self, con_id, at, section='legs'):
        with self.lock:
            row = self.data[section].get(str(con_id))
            if row is None:
                return {'ok': False, 'reason': 'TT has not been asked for '
                                               'this contract yet'}
            if row.get('problems'):
                return {'ok': False, 'reason': '; '.join(row['problems'])}
            row['confirmed'] = True
            row['confirmed_at'] = at
            self.save()
            return {'ok': True}

    def usable(self, con_id, section='legs'):
        """(True, found) for a confirmed match with no problem, else
        (False, why)."""
        row = self.data[section].get(str(con_id))
        if row is None:
            return False, 'not matched in TT yet'
        if row.get('problems'):
            return False, '; '.join(row['problems'])
        if not row.get('confirmed'):
            return False, 'TT match not confirmed by the trader'
        return True, row['found']


def _spread_problems(found):
    if not found:
        return ['TT has not answered for this spread yet']
    if not found.get('found'):
        return [found.get('error') or 'TT has no such spread']
    if not _number(found.get('tick_size')):
        return ['TT gave no tick size']
    return []
