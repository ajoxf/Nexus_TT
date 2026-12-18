"""The Slippage tab's journal check, at EVERY hour of the day.

TT's fills are journalled on the BROKER's clock (the exchange's, US
Central; `TTBroker.order_log`), and the window is shifted onto that
clock as W3 does. A window left in UTC against broker-clock stamps
missed the session's fills for part of every day - the start-up tests
failed at those hours (seen at 13:33 UTC). The control: a fill from
before the session is not counted."""

import json
import sqlite3

import pytest

from tttrader import webapp as webapp_module
from tttrader.database import Store
from tttrader.webapp import create_app

DAY = 86400


OFFSET = -21600                       # US Central, standard time


def _fill(db_path, deal, at):
    """One of our fills at UTC `at`, stamped on the broker's clock."""
    with sqlite3.connect(db_path) as c:
        c.execute(
            """INSERT INTO fills (deal_id, account, order_id,
               position_ticket, symbol, side, entry, order_type, volume,
               price, commission, swap, profit, fee, broker_time_ms,
               server_offset_s, seen_at, magic, is_ours, comment, pair_key,
               leg) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (deal, 'tt', '1', '7', '1', 'buy', 'open', 'market',
             1.0, 70.0, None, None, None, None, int((at + OFFSET) * 1000),
             OFFSET, at, 1, 1, 'nx7', 'K', 'A'))


@pytest.mark.parametrize('hour', range(24))
def test_a_fill_a_minute_ago_is_in_the_journal_check(
        tmp_path, monkeypatch, hour):
    now = 1_800_000_000 - (1_800_000_000 % DAY) + hour * 3600 + 1800
    db = str(tmp_path / 'desk.db')
    Store(db)
    _fill(db, 'now', now - 60)
    _fill(db, 'old', now - 2 * DAY)                       # CONTROL
    status = tmp_path / 's.json'
    status.write_text(json.dumps({'broker_clock': {'offset_sec': OFFSET},
                                  'pairs': {}, 'accounts': {}}))
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'accounts': {}, 'pairs': {}}))
    app = create_app(str(status), str(tmp_path / 'c.jsonl'),
                     str(tmp_path / 'r.json'), str(config), db)
    app.config.update(TESTING=True)
    monkeypatch.setattr(webapp_module.time, 'time', lambda: now)
    body = app.test_client().get('/api/slippage').get_json()
    assert body['journal']['fills'] == 1, (hour, body['window'])
