"""Algo or Manual, never both (W3): while a ladder's Algo is LIVE a NEW
manual order is refused in words, on the screen and in the engine. In
SIGNALS the Algo only says what it would do, and the ladder trades as
normal. Every Algo is OFF at a restart (W3 / Mirror-MT5); the desk
setting ALGO_ON_AT_START brings each enabled pair back in SIGNALS -
never LIVE. Each guard has its control."""

from tttrader import algo as algo_module

from test_algo_warmup import engine, give_history


def _engine(config, legs, on_at_start=False):
    config.settings['ALGO_ON_AT_START'] = on_at_start
    give_history(legs)
    coordinator, pair, clock = engine(config, legs, {'warmup_min': 0})
    return coordinator, pair, clock


def test_every_algo_is_OFF_at_a_restart(config, legs):
    coordinator, pair, _ = _engine(config, legs)
    coordinator.algos.turn_off(pair.key)
    assert coordinator.algos_on_at_start() == []
    assert not coordinator.algos.is_on(pair.key)


def test_CONTROL_the_setting_on_starts_each_algo_in_SIGNALS_never_LIVE(
        config, legs):
    coordinator, pair, _ = _engine(config, legs, on_at_start=True)
    coordinator.algos.turn_off(pair.key)
    assert coordinator.algos_on_at_start() == [pair.key]
    assert coordinator.algos.mode(pair.key) == algo_module.SIGNALS


def test_a_ladder_click_is_refused_while_the_algo_is_LIVE(config, legs):
    coordinator, pair, clock = _engine(config, legs)
    on = coordinator.set_algo(pair.key, algo_module.ALGO, algo_module.LIVE,
                              confirmed=True)
    assert on['ok'], on
    clock.now += 5
    coordinator.poll_once()
    answer = coordinator.click(pair.key, 'BUY', 0.0)
    assert not answer['ok']
    assert 'LIVE' in answer['reason']
    assert coordinator.book.positions(pair.key) == []


def test_CONTROL_in_SIGNALS_the_ladder_still_trades(config, legs):
    coordinator, pair, clock = _engine(config, legs)
    coordinator.set_algo(pair.key, algo_module.ALGO, algo_module.SIGNALS)
    clock.now += 5
    coordinator.poll_once()
    assert coordinator.algos.manual_order_refusal(pair.key) is None
    md = coordinator.market[pair.key]
    answer = coordinator.click(pair.key, 'BUY', md.get('long_spread'))
    assert 'LIVE' not in str(answer.get('reason'))
