"""Enter the TT app key on THIS PC, so nobody opens .env by hand.

    python tools/set_tt_key.py [path to .env]

SET-TT-KEY.bat runs it, and START-TRADING.bat offers it when .env has no
key yet. It asks for the key and its secret WITHOUT showing what is
typed, and writes TT_APP_KEY=key:secret into .env (atomically, the rest
of the file untouched). The key is never printed, never logged, never
sent anywhere: the bridge alone reads it from .env. It is not typed on
the desk's web page, on purpose - that page can be opened from another
machine.
"""

import getpass
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tttrader import config as cfg  # noqa: E402

#: Letters, digits and dashes: what TT's keys and secrets are made of.
PART = re.compile(r'^[A-Za-z0-9\-_]{8,}$')


def check(key, secret):
    """Why `key` / `secret` cannot be TT's, or None. Never repeats them."""
    if not key or not secret:
        return 'both the key and its secret are needed'
    if not PART.match(key):
        return ('the key does not look like a TT app key (letters, digits '
                'and dashes, no spaces) - copy it again from TT Setup')
    if not PART.match(secret):
        return ('the secret does not look like a TT secret (letters, '
                'digits and dashes, no spaces) - copy it again from TT Setup')
    if key == secret:
        return 'the key and the secret are the same - paste each one'
    return None


def save(env_path, key, secret):
    cfg.write_env_value(env_path, 'TT_APP_KEY', f'{key}:{secret}')


def main(argv=None, ask=getpass.getpass, say=print):
    argv = list(sys.argv[1:] if argv is None else argv)
    env_path = os.path.abspath(argv[0] if argv else os.path.join(ROOT,
                                                                 '.env'))
    if not os.path.exists(env_path):
        example = os.path.join(os.path.dirname(env_path), '.env.example')
        if os.path.exists(example):
            with open(example, encoding='utf-8') as f, \
                    open(env_path, 'w', encoding='utf-8') as out:
                out.write(f.read())
    say('')
    say('  Enter your TT app key. What you type or paste is NOT shown -')
    say('  that is on purpose. Right-click pastes in this window.')
    say('  (TT Standard: a "REST API" key. TT Pro: a "TT .NET SDK Client')
    say('  Side" key. Pick the same TT plan on the Exchanges page.)')
    say('')
    for _ in range(3):
        key = ask('  App key, then Enter: ').strip()
        if ':' in key:                     # pasted as key:secret
            key, secret = (p.strip() for p in key.split(':', 1))
        else:
            secret = ask('  Its secret, then Enter: ').strip()
        why = check(key, secret)
        if why is None:
            save(env_path, key, secret)
            say('')
            say('  Saved. The key is in .env on this PC and is never shown.')
            say('  If the bridge window is open, close it and start it again')
            say('  (START-BRIDGE.bat) so it logs in with this key.')
            return 0
        say(f'  [X] {why}.')
    say('  Nothing was saved.')
    return 1


if __name__ == '__main__':
    sys.exit(main())
