"""Set up TT without opening .env (trader, 28 Dec): the TT plan, the
environment, the account and the request rate on the Exchanges page; the
app key through SET-TT-KEY.bat on the PC - never typed on the page,
never shown, never printed."""

import os
import sys
from pathlib import Path

import pytest

from tttrader import config as cfg
from tttrader.webapp import create_app

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import set_tt_key  # noqa: E402

KEY = 'a1b2c3d4-e5f6-7788-99aa-bbccddeeff00'
SECRET = 'ffeeddcc-bbaa-9988-7766-554433221100'
ENV_VARS = ('IB_HISTORY', 'IB_APP', 'IB_PORT', 'IB_CLIENT_ID', 'IB_PAPER',
            'TT_APP_KEY', 'TT_BRIDGE_KIND', 'TT_REST_PER_SECOND',
            'TT_ENVIRONMENT', 'TT_ACCOUNT', 'TT_BRIDGE_HOST',
            'TT_BRIDGE_PORT')


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def _env(tmp_path, text='TT_ENVIRONMENT=ProdSim\nTT_ACCOUNT=TTSIM1\n'):
    path = tmp_path / '.env'
    path.write_text(text, encoding='utf-8')
    return path


def _run(env_path, answers, clipboard=None, forgot=None):
    said = []
    answers = list(answers)
    copied = list(clipboard or [])
    code = set_tt_key.main(
        [str(env_path)], ask=lambda _: answers.pop(0), say=said.append,
        clipboard=lambda: copied.pop(0) if copied else None,
        forget=lambda: (forgot.append(True) if forgot is not None
                        else None) or True)
    return code, '\n'.join(said)


# -- the key, on the PC ----------------------------------------------------

def test_the_key_is_saved_to_env_and_the_rest_of_env_is_kept(tmp_path):
    env = _env(tmp_path)
    code, said = _run(env, [KEY, SECRET])
    assert code == 0
    text = env.read_text(encoding='utf-8')
    assert f'TT_APP_KEY="{KEY}:{SECRET}"' in text
    assert 'TT_ENVIRONMENT=ProdSim' in text and 'TT_ACCOUNT=TTSIM1' in text
    assert KEY not in said and SECRET not in said       # never shown


def test_a_pasted_key_and_secret_in_one_go_is_split(tmp_path):
    env = _env(tmp_path)
    code, said = _run(env, [f'{KEY}:{SECRET}'])
    assert code == 0
    assert f'TT_APP_KEY="{KEY}:{SECRET}"' in env.read_text(encoding='utf-8')
    assert SECRET not in said


def test_an_existing_key_is_replaced_not_doubled(tmp_path):
    env = _env(tmp_path, 'TT_APP_KEY=old-old-old-old:sec-sec-sec-sec\n')
    _run(env, [KEY, SECRET])
    lines = [l for l in env.read_text(encoding='utf-8').splitlines()
             if l.startswith('TT_APP_KEY=')]
    assert lines == [f'TT_APP_KEY="{KEY}:{SECRET}"']


@pytest.mark.parametrize('answers', [
    ['', ''] * 3,
    ['has a space in it', SECRET] * 3,
    [KEY, KEY] * 3,
])
def test_a_key_that_cannot_be_tts_is_not_saved(tmp_path, answers):
    env = _env(tmp_path)
    code, said = _run(env, answers)
    assert code == 1 and 'Nothing was saved' in said
    assert 'TT_APP_KEY' not in env.read_text(encoding='utf-8')
    for answer in answers:
        if answer:
            assert answer not in said            # not even a wrong one


def test_CONTROL_a_second_try_after_a_typo_is_saved(tmp_path):
    env = _env(tmp_path)
    code, said = _run(env, ['typo here', KEY, SECRET])
    assert code == 0 and '[X]' in said
    assert f'TT_APP_KEY="{KEY}:{SECRET}"' in env.read_text(encoding='utf-8')


def test_the_launchers_ask_for_the_key_so_nobody_opens_env():
    start = (ROOT / 'START-TRADING.bat').read_text(encoding='utf-8')
    ask = start.index('tools\\set_tt_key.py "%~dp0.env"')
    assert '/t 30 /d N' in start              # never blocks a restart
    assert ask < start.index('START-BRIDGE.bat"')
    key_bat = (ROOT / 'SET-TT-KEY.bat').read_text(encoding='utf-8')
    assert 'tools\\set_tt_key.py "%~dp0.env"' in key_bat
    raw = (ROOT / 'SET-TT-KEY.bat').read_bytes()
    assert b'\r\n' in raw and raw.isascii()


# -- the rest, on the Exchanges page --------------------------------------

@pytest.fixture
def web(tmp_path):
    config = tmp_path / 'config.json'
    _env(tmp_path, '')
    app = create_app(str(tmp_path / 'status.json'),
                     str(tmp_path / 'commands.jsonl'),
                     str(tmp_path / 'results.json'), str(config))
    app.config.update(TESTING=True)
    return app.test_client(), tmp_path / '.env'


def test_the_tt_plan_and_request_rate_are_saved_from_the_page(web):
    client, env = web
    answer = client.post('/api/accounts/tt', json={
        'exchange': 'TT', 'environment': 'ProdSim', 'tt_account': 'TTSIM1',
        'bridge_kind': 'rest', 'rest_per_second': '3'})
    assert answer.status_code == 200, answer.get_json()
    text = env.read_text(encoding='utf-8')
    assert 'TT_BRIDGE_KIND="rest"' in text
    assert 'TT_REST_PER_SECOND="3"' in text
    row = client.get('/api/accounts').get_json()['accounts'][0]
    assert row['bridge_kind'] == 'rest' and row['rest_per_second'] == 3
    # TT Pro later: one choice on the page.
    client.post('/api/accounts/tt', json={'exchange': 'TT',
                                          'bridge_kind': 'sdk'})
    assert 'TT_BRIDGE_KIND="sdk"' in env.read_text(encoding='utf-8')


@pytest.mark.parametrize('field, value', [
    ('bridge_kind', 'fix'), ('rest_per_second', '500'),
    ('rest_per_second', 'fast'),
])
def test_a_plan_or_rate_tt_cannot_have_is_refused(web, field, value):
    client, env = web
    answer = client.post('/api/accounts/tt', json={'exchange': 'TT',
                                                   field: value})
    assert answer.status_code == 400
    assert 'TT_BRIDGE_KIND' not in env.read_text(encoding='utf-8')


def test_the_key_is_still_never_taken_by_the_page(web):
    client, env = web
    answer = client.post('/api/accounts/tt', json={'exchange': 'TT',
                                                   'app_key': KEY})
    assert answer.status_code == 400
    assert 'SET-TT-KEY.bat' in answer.get_json()['error']
    assert KEY not in env.read_text(encoding='utf-8')


def test_the_page_says_whether_a_key_is_set_never_what_it_is(web,
                                                              monkeypatch):
    client, env = web
    client.post('/api/accounts/tt', json={'exchange': 'TT'})
    monkeypatch.setenv('TT_APP_KEY', f'{KEY}:{SECRET}')
    answer = client.get('/api/accounts')
    assert answer.get_json()['accounts'][0]['has_api_key'] is True
    assert KEY not in answer.get_data(as_text=True)


def test_an_unset_plan_reads_as_tt_standard():
    assert cfg.AccountConfig('tt').bridge_kind == 'rest'
    os.environ['TT_BRIDGE_KIND'] = 'SDK'
    assert cfg.AccountConfig('tt').bridge_kind == 'sdk'


# -- IBKR price history, on the Exchanges page too ------------------------

def test_ibkr_history_is_switched_on_from_the_page(web):
    client, env = web
    assert client.get('/api/ib-history').get_json()['enabled'] is False
    answer = client.post('/api/ib-history', json={
        'enabled': True, 'app': 'GATEWAY', 'port': '', 'client_id': '27',
        'paper': True})
    assert answer.status_code == 200, answer.get_json()
    body = answer.get_json()
    assert body['enabled'] is True and body['paper'] is True
    assert body['port'] == 4002                 # IB Gateway paper default
    text = env.read_text(encoding='utf-8')
    assert 'IB_HISTORY="on"' in text and 'IB_CLIENT_ID="27"' in text


@pytest.mark.parametrize('payload, words', [
    ({'app': 'MT5'}, 'IB Gateway or TWS'),
    ({'port': 'abc'}, 'port is a number'),
    ({'client_id': 'x1'}, 'client id is a'),
    ({'client_id': '17'}, "NEXUS IB's"),
])
def test_ibkr_settings_ibkr_cannot_use_are_refused(web, payload, words):
    client, env = web
    answer = client.post('/api/ib-history', json=dict(enabled=True,
                                                      **payload))
    assert answer.status_code == 400
    assert words in answer.get_json()['error']
    assert 'IB_HISTORY' not in env.read_text(encoding='utf-8')


# -- 29 Dec: Ctrl+V does not paste in a hidden prompt on Windows ----------

def test_enter_on_an_empty_line_takes_the_copied_key(tmp_path):
    env = _env(tmp_path)
    forgot = []
    code, said = _run(env, [''], clipboard=[f'  {KEY}:{SECRET}\r\n'],
                      forgot=forgot)
    assert code == 0, said
    assert f'TT_APP_KEY="{KEY}:{SECRET}"' in env.read_text(encoding='utf-8')
    assert forgot == [True] and 'clipboard was emptied' in said
    assert KEY not in said and SECRET not in said


def test_the_key_then_its_secret_can_each_be_copied(tmp_path):
    env = _env(tmp_path)
    code, said = _run(env, ['', ''], clipboard=[KEY, SECRET])
    assert code == 0, said
    assert f'TT_APP_KEY="{KEY}:{SECRET}"' in env.read_text(encoding='utf-8')


def test_ctrl_v_is_named_not_called_a_bad_key(tmp_path):
    env = _env(tmp_path)
    code, said = _run(env, ['\x16', SECRET] * 3)
    assert code == 1
    assert 'Ctrl+V does not paste in this window' in said
    assert 'TT_APP_KEY' not in env.read_text(encoding='utf-8')


@pytest.mark.parametrize('pasted, words', [
    ('', 'was empty'),
    ('abc', 'only 3 characters'),
    ('a1b2c3d4 e5f6', 'space or a line break'),
])
def test_each_wrong_paste_says_what_is_wrong_without_repeating_it(
        tmp_path, pasted, words):
    code, said = _run(_env(tmp_path), [pasted, SECRET] * 3)
    assert code == 1 and words in said
    if pasted:
        assert pasted not in said


def test_CONTROL_a_typed_key_does_not_touch_the_clipboard(tmp_path):
    forgot = []
    code, said = _run(_env(tmp_path), [KEY, SECRET], clipboard=['junk'],
                      forgot=forgot)
    assert code == 0 and forgot == []
    assert 'clipboard' not in said.split('EASIEST')[-1].split(
        'Pick the same')[-1]


# -- 29 Dec: TT Setup's page copies more than the key ---------------------

@pytest.mark.parametrize('copied', [
    f'Secret\n{KEY}:{SECRET}\n',
    f'Key {KEY}\tSecret {SECRET}',
    f'{KEY}\r\n{SECRET}',
    f'App key secret:  {KEY} : {SECRET}  (copy it now)',
])
def test_the_key_is_found_in_what_tt_setup_copied(tmp_path, copied):
    env = _env(tmp_path)
    code, said = _run(env, [''], clipboard=[copied])
    assert code == 0, said
    assert f'TT_APP_KEY="{KEY}:{SECRET}"' in env.read_text(encoding='utf-8')
    assert KEY not in said and SECRET not in said


@pytest.mark.parametrize('copied', [
    f'{KEY}:{SECRET} and {SECRET}:{KEY}',          # two pairs
    f'{KEY} {SECRET} 11111111-2222-3333-4444-555555555555',  # three ids
    'some words that are not a key at all',
])
def test_CONTROL_nothing_is_guessed_when_it_is_not_clear(tmp_path, copied):
    env = _env(tmp_path)
    code, said = _run(env, [''] * 3, clipboard=[copied] * 3)
    assert code == 1 and 'pieces of text' in said
    assert 'TT_APP_KEY' not in env.read_text(encoding='utf-8')
    assert KEY not in said and SECRET not in said
