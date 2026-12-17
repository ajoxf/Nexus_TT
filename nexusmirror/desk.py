"""The NEXUS desk, read over 127.0.0.1 - and its one write: a TT fill.

What the Mirror uses of the desk (ajoxf/IBKR_StatArb, `ibtrader/
webapp.py`):

    GET  /api/status              the recorded book: pairs[key]['positions']
                                  (open positions only), each leg's
                                  contract (meta_a / meta_b), 'engine'
    GET  /api/position/<id>       one position as recorded, open or
                                  closed: the POSITIVE close record
                                  (closed_at, close_reason)
    POST /api/command             {"kind": "amend_fill", "payload":
                                  {"position_id", "leg": "a"|"b",
                                   "which": "entry"|"exit", "price"}}
                                  - the desk's own "TT fill" edit, in
                                  TT's units

The Mirror never writes the desk's database and sends no other command.
"""

import logging

import requests

from .contracts import split_symbol

log = logging.getLogger(__name__)


class DeskError(RuntimeError):
    """The desk could not be read (down, refused, garbled)."""


class DeskClient:
    def __init__(self, base_url, session=None, timeout=2.0):
        self.base_url = base_url.rstrip('/')
        self.session = session or requests.Session()
        self.timeout = timeout

    def _get(self, path):
        try:
            response = self.session.get(self.base_url + path,
                                        timeout=self.timeout)
        except requests.ConnectionError:
            raise DeskError(f'the desk is not running at '
                            f'{self.base_url}') from None
        except requests.Timeout:
            raise DeskError(f'the desk did not answer in '
                            f'{self.timeout:g}s') from None
        except requests.RequestException as e:
            raise DeskError(f'the desk did not answer: '
                            f'{type(e).__name__}') from None
        return response

    def status(self):
        response = self._get('/api/status')
        if response.status_code != 200:
            raise DeskError(f'the desk answered {response.status_code}')
        try:
            body = response.json()
        except ValueError:
            raise DeskError('the desk answered with no JSON') from None
        if not isinstance(body, dict):
            raise DeskError('the desk answered something that is not a '
                            'status')
        return body

    def position(self, position_id):
        """('open' | 'closed' | 'unknown', row-or-None).

        'closed' ONLY when the desk's own record carries a close time.
        'unknown' is everything else that is not an open record: no such
        position, the database could not be opened, the desk is down.
        Unknown is never taken as closed."""
        try:
            response = self._get(f'/api/position/{position_id}')
        except DeskError:
            return 'unknown', None
        if response.status_code != 200:
            return 'unknown', None
        try:
            row = (response.json() or {}).get('position')
        except ValueError:
            return 'unknown', None
        if not row:
            return 'unknown', None
        if row.get('closed_at'):
            return 'closed', row
        return 'open', row

    def amend_fill(self, position_id, leg, which, price):
        """Write one leg's TT fill back to the desk. -> the desk's answer
        (`{'ok': True, 'id': ...}`) or {'ok': False, 'error': why}."""
        try:
            response = self.session.post(
                self.base_url + '/api/command', timeout=self.timeout,
                json={'kind': 'amend_fill', 'payload': {
                    'position_id': position_id, 'leg': leg,
                    'which': which, 'price': price}})
            return response.json()
        except (requests.RequestException, ValueError) as e:
            return {'ok': False, 'error': f'the desk did not take the TT '
                                          f'fill: {e}'}


def leg_view(pair_row, leg_key, fill):
    """One leg of a recorded position, as the Mirror needs it."""
    meta = (pair_row or {}).get(f'meta_{leg_key}') or {}
    fill = fill or {}
    raw, scale = split_symbol(fill.get('symbol') or '')
    con_id = str(meta.get('con_id') or raw or '')
    return {'leg': leg_key, 'con_id': con_id, 'scale': scale,
            'side': str(fill.get('side') or '').upper(),
            'volume': float(fill.get('volume') or 0.0),
            'meta': meta}


def book(status):
    """The desk's open recorded positions: {position_id: {...}}.

    `None` when the status is not a running desk's book (engine down, no
    'pairs'): then nothing can be judged from it, in either direction."""
    if not isinstance(status, dict) or status.get('engine') == 'down':
        return None
    pairs = status.get('pairs')
    if not isinstance(pairs, dict):
        return None
    out = {}
    for key, row in pairs.items():
        for pos in (row or {}).get('positions') or ():
            pid = pos.get('position_id')
            if not pid:
                continue
            out[str(pid)] = {
                'position_id': str(pid),
                'pair_key': key,
                'side': pos.get('side'),
                'quantity': pos.get('quantity'),
                'opened_at': pos.get('opened_at'),
                'source': pos.get('source'),
                'legs': {'a': leg_view(row, 'a', pos.get('leg_a')),
                         'b': leg_view(row, 'b', pos.get('leg_b'))},
            }
    return out


def pair_meta(status, pair_key):
    """meta_a / meta_b of one pair, as IBKR described the contracts (the
    desk's contract identity - used to find the SAME contract in TT)."""
    row = ((status or {}).get('pairs') or {}).get(pair_key) or {}
    return {'a': row.get('meta_a') or {}, 'b': row.get('meta_b') or {}}
