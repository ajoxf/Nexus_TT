"""Is the market open for this instrument now?

TT's own word first: the order service passes TT's trading state with
each price ('OPEN', 'PRE_OPEN', 'CLOSED', 'HALTED', ...). Without it, a
schedule by TT market: CME Globex trades Sunday 17:00 to Friday 16:00
Chicago time, with a break every day 16:00-17:00. A market with no
schedule here is taken as open, and TT's refusal ("market closed",
"halted") is then what queues the order.

An ENTRY is not copied while the market is shut. An EXIT is queued and
sent at the reopen, with an alert (section 3, item 6).
"""

import datetime
from zoneinfo import ZoneInfo

CHICAGO = ZoneInfo('America/Chicago')

OPEN_STATES = ('OPEN', 'TRADING', 'CONTINUOUS')
SHUT_STATES = ('CLOSED', 'HALTED', 'HALT', 'PRE_OPEN', 'PREOPEN',
               'PAUSED', 'SUSPENDED', 'NO_TRADING', 'EXPIRED')

#: TT's words when an order is refused because the market is shut.
SHUT_WORDS = ('market closed', 'market is closed', 'not open', 'halt',
              'pre-open', 'preopen', 'outside trading hours',
              'trading session', 'no trading')


def globex_open(now):
    """CME Globex, by the clock: Sun 17:00 - Fri 16:00 CT, daily break
    16:00-17:00 CT. Exchange holidays are TT's to say (its state)."""
    local = datetime.datetime.fromtimestamp(now, CHICAGO)
    day, hour = local.weekday(), local.hour      # Mon 0 .. Sun 6
    if hour == 16:
        return False                              # the daily break
    if day == 5:
        return False                              # Saturday
    if day == 6:
        return hour >= 17                         # Sunday evening on
    if day == 4:
        return hour < 16                          # Friday to 16:00
    return True


SCHEDULES = {'CME': globex_open}


def market_open(market, now, tt_state=None):
    """(open: bool, why: str)."""
    state = str(tt_state or '').upper()
    if state in OPEN_STATES:
        return True, 'TT: ' + state
    if state in SHUT_STATES:
        return False, f'TT says the market is {state.lower()}'
    schedule = SCHEDULES.get(str(market or '').upper())
    if schedule is None:
        return True, 'no schedule; TT decides'
    if schedule(now):
        return True, 'in trading hours'
    return False, f'{market} is shut (outside its trading hours)'


def refused_as_shut(text):
    """True when TT refused an order because the market is shut."""
    text = str(text or '').lower()
    return any(word in text for word in SHUT_WORDS)
