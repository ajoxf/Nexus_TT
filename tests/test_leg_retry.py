"""The engine's retry of an account that has not answered must reuse ONE
bridge connection. A new broker per retry left every old connection open:
on the trading PC the bridge filled with 'Nexus connected' lines while TT
was still logging in (28 Dec)."""

from types import SimpleNamespace

import run_coordinator


class Broker:
    made = []

    def __init__(self, account, up):
        self.account, self.up, self.asked = account, up, 0
        self.last_error = 'waiting for TT'
        Broker.made.append(self)

    def initialize(self):
        self.asked += 1
        return self.up[0]


def _config():
    account = SimpleNamespace(name='tt', exchange='TT')
    return SimpleNamespace(accounts={'tt': account})


def _patch(monkeypatch, up):
    Broker.made = []
    monkeypatch.setattr(run_coordinator, 'make_broker',
                        lambda account: Broker(account, up))


def test_retries_ask_the_same_connection_until_tt_is_up(monkeypatch):
    up = [False]
    _patch(monkeypatch, up)
    connect = run_coordinator.leg_factory(_config())
    assert run_coordinator.build_legs(_config(), connect) == {}
    for _ in range(5):
        assert connect('tt') is None
    up[0] = True
    leg = connect('tt')
    assert leg is not None
    assert len(Broker.made) == 1          # one connection, asked 7 times
    assert Broker.made[0].asked == 7


def test_CONTROL_separate_factories_make_separate_connections(monkeypatch):
    # The reuse is the factory's memory: without it, each try is new.
    up = [False]
    _patch(monkeypatch, up)
    for _ in range(3):
        run_coordinator.leg_factory(_config())('tt')
    assert len(Broker.made) == 3


def test_a_connected_account_is_not_kept_waiting(monkeypatch):
    up = [True]
    _patch(monkeypatch, up)
    connect = run_coordinator.leg_factory(_config())
    first = connect('tt')
    second = connect('tt')                # a later re-join is a new leg
    assert first is not None and second is not None
    assert len(Broker.made) == 2


def test_the_same_reason_is_logged_once_not_every_retry(monkeypatch, caplog):
    up = [False]
    _patch(monkeypatch, up)
    connect = run_coordinator.leg_factory(_config())
    with caplog.at_level('ERROR'):
        for _ in range(5):
            connect('tt')
    said = [r for r in caplog.records if 'did not connect' in r.getMessage()]
    assert len(said) == 1


def test_CONTROL_a_new_reason_is_logged_again(monkeypatch, caplog):
    up = [False]
    _patch(monkeypatch, up)
    connect = run_coordinator.leg_factory(_config())
    with caplog.at_level('ERROR'):
        connect('tt')
        Broker.made[0].last_error = 'TT refused the app key: wrong type'
        connect('tt')
        connect('tt')
    said = [r.getMessage() for r in caplog.records
            if 'did not connect' in r.getMessage()]
    assert len(said) == 2 and 'wrong type' in said[1]
