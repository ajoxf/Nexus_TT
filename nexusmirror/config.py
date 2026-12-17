"""The Mirror's settings: `config.json` beside the program, every value
with a default. Secrets are never here: the TT keys live in the TT order
service's own `.env`, the Telegram token in this program's `.env`."""

import copy

from .atomicfile import read_json

ENVIRONMENTS = ('SIM', 'LIVE')
MODES = ('OFF', 'SIM', 'LIVE')

DEFAULTS = {
    # Where things are.
    'desk_url': 'http://127.0.0.1:8010',
    'port': 8030,
    'state_path': 'mirror_state.json',
    'mappings_path': 'mappings.json',
    'tt_services': {
        'SIM': {'host': '127.0.0.1', 'port': 8031},
        'LIVE': {'host': '127.0.0.1', 'port': 8032},
    },
    # 1 read only, 2 SIM one click, 3 SIM automatic, 4 LIVE small,
    # 5 scale. Below 2 no order can be sent at all; below 4 no order can
    # be sent to LIVE (section 11).
    'phase': 1,
    # Timing (section 2, 3).
    'loop_sec': 0.2,
    'desk_poll_sec': 1.0,
    'desk_down_sec': 10.0,
    'open_window_sec': 20.0,
    'leg_timeout_sec': 5.0,
    'hedge_timeout_sec': 3.0,
    'hedge_reprice_sec': 1.0,
    'exit_reprice_sec': 1.0,
    'exit_alert_sec': 30.0,
    'reconcile_sec': 30.0,
    'match_window_sec': 180.0,
    'price_stale_sec': 10.0,
    # Prices, in ticks (section 3).
    'pay_up_ticks': 1,
    'max_slip_ticks': 2,
    'hedge_max_ticks': 4,
    'exit_pay_up_ticks': 1,
    # Part fills, as W3's mirror and Mirror-MT5: a copy goes on at the
    # whole ratio steps that filled on BOTH legs; first-leg contracts
    # that make no whole step are closed again at once. Below this share
    # of the wanted size the whole copy is unwound instead (Mirror-MT5's
    # MIN_MATCHED_FRACTION; 0 keeps any whole step, as W3 did).
    'min_matched_fraction': 0.0,
    # A book that loses this many positions at once with no close
    # record for any of them is suspect (section 2).
    'suspect_drop': 2,
    # Telegram: {'chat_id': ...}; the token is TELEGRAM_TOKEN in .env.
    'telegram': None,
    'accounts': [],
    'pairs': {},
}

ACCOUNT_DEFAULTS = {
    'name': None,
    'tt_account': None,
    'environment': 'SIM',
    'multiple': 1.0,
    # Limits (section 7): each stops NEW copies only.
    'max_leg_qty': 5,
    'max_open': 3,
    'max_margin': None,
    'daily_loss': None,
    'max_copies_day': 10,
    'pairs': None,          # None: every followed pair
}

PAIR_DEFAULTS = {
    'follow': False,
    # 'a' or 'b': the less liquid leg, sent first. None: the wider
    # bid-ask in the desk's prices at the time.
    'first_leg': None,
    # A listed spread (section 3, Style 1), or None:
    # {'key': 'CL-CAL-F7G7', 'request': {...TT lookup...},
    #  'coef': {'a': 1, 'b': -1}, 'buy_is': 'BUY' | 'SELL'}
    'listed_spread': None,
}


class ConfigError(ValueError):
    pass


def load(path=None, raw=None):
    """Settings from `path` (or `raw`), checked, defaults filled in."""
    if raw is None:
        raw = read_json(path, {}) if path else {}
    cfg = copy.deepcopy(DEFAULTS)
    for key, value in (raw or {}).items():
        if key in ('accounts', 'pairs', 'tt_services'):
            continue
        if key not in DEFAULTS:
            raise ConfigError(f'unknown setting {key!r}')
        cfg[key] = value
    cfg['tt_services'].update(raw.get('tt_services') or {})
    cfg['accounts'] = [account(a) for a in raw.get('accounts') or ()]
    names = [a['name'] for a in cfg['accounts']]
    if len(set(names)) != len(names):
        raise ConfigError('two accounts share a name')
    cfg['pairs'] = {k: pair(v) for k, v in (raw.get('pairs') or {}).items()}
    try:
        cfg['phase'] = int(cfg['phase'])
    except (TypeError, ValueError):
        raise ConfigError(f'phase {cfg["phase"]!r} is not 1 to 5')
    if not 1 <= cfg['phase'] <= 5:
        raise ConfigError(f'phase {cfg["phase"]} is not 1 to 5')
    return cfg


def account(raw):
    out = dict(ACCOUNT_DEFAULTS)
    for key, value in (raw or {}).items():
        if key not in ACCOUNT_DEFAULTS:
            raise ConfigError(f'unknown account setting {key!r}')
        out[key] = value
    if not out['name']:
        raise ConfigError('an account needs a name')
    if out['environment'] not in ENVIRONMENTS:
        raise ConfigError(f'account {out["name"]}: environment is SIM or '
                          f'LIVE, not {out["environment"]!r}')
    if float(out['multiple']) <= 0:
        raise ConfigError(f'account {out["name"]}: multiple must be > 0')
    out['multiple'] = float(out['multiple'])
    return out


def pair(raw):
    out = dict(PAIR_DEFAULTS)
    for key, value in (raw or {}).items():
        if key not in PAIR_DEFAULTS:
            raise ConfigError(f'unknown pair setting {key!r}')
        out[key] = value
    if out['first_leg'] not in (None, 'a', 'b'):
        raise ConfigError('first_leg is a, b or empty')
    spread = out['listed_spread']
    if spread:
        for need in ('key', 'request', 'coef', 'buy_is'):
            if need not in spread:
                raise ConfigError(f'listed_spread needs {need!r}')
        if spread['buy_is'] not in ('BUY', 'SELL'):
            raise ConfigError('listed_spread buy_is is BUY or SELL')
    return out


def orders_allowed(cfg, environment):
    """Whether this build may send ANY order to `environment`."""
    if cfg['phase'] < 2:
        return False
    if environment == 'LIVE':
        return cfg['phase'] >= 4
    return environment == 'SIM'
