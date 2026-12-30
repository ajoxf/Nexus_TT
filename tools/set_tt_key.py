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

#: A key or secret: at least 8 visible characters, no spaces, no colon
#: (the colon joins the two).
PART = re.compile(r'^[!-9;-~]{8,}$')


def problem(part, what):
    """What is wrong with `part`, in words that never repeat it."""
    if not part:
        return f'the {what} was empty'
    if '\x16' in part:
        return ('Ctrl+V does not paste in this window - copy the key in '
                'TT Setup, then just press Enter here (or right-click to '
                'paste)')
    if any(ch.isspace() for ch in part):
        return f'the {what} has a space or a line break inside it'
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in part):
        return (f'the {what} has an invisible or unusual character in it '
                '- copy it again from TT Setup')
    if len(part) < 8:
        return (f'the {what} is only {len(part)} characters - copy the '
                'whole value from TT Setup')
    if not PART.match(part):
        return f'the {what} does not look like TT\'s - copy it again'
    return None


def check(key, secret):
    """Why `key` / `secret` cannot be TT's, or None. Never repeats them."""
    why = problem(key, 'key') or problem(secret, 'secret')
    if why:
        return why
    if key == secret:
        return 'the key and the secret are the same - paste each one'
    return None


def clean(text):
    """What was pasted or copied, without the edges a copy brings along:
    spaces, line breaks, quotes."""
    return str(text or '').strip().strip('"\'').strip()


def read_clipboard():
    """The text on the Windows clipboard, or None. Read only when the
    trader presses Enter on an empty line, and never shown."""
    try:
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        try:
            return root.clipboard_get()
        finally:
            root.destroy()
    except Exception:
        pass
    try:
        import subprocess
        done = subprocess.run(['powershell', '-NoProfile', '-Command',
                               'Get-Clipboard'], capture_output=True,
                              text=True, timeout=10)
        return done.stdout if done.returncode == 0 else None
    except Exception:
        return None


def clear_clipboard():
    """The key off the clipboard once it is saved."""
    try:
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.update()
        root.destroy()
        return True
    except Exception:
        return False


#: TT's keys and secrets are ids like 1a2b3c4d-1a2b-1a2b-1a2b-1a2b3c4d5e6f.
_ID = r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-' \
      r'[0-9A-Fa-f]{12}'
_EDGE_L, _EDGE_R = r'(?<![0-9A-Za-z\-])', r'(?![0-9A-Za-z\-])'
PAIR = re.compile(_EDGE_L + '(' + _ID + r')\s*:\s*(' + _ID + ')' + _EDGE_R)
ONE = re.compile(_EDGE_L + '(' + _ID + ')' + _EDGE_R)


def pick(text):
    """(key, secret) out of text copied from TT Setup with more around
    it (29 Dec: a label, a line break) - only when it is unambiguous: ONE
    key:secret, or exactly two ids. Otherwise (None, None). Never
    guesses between candidates."""
    text = str(text or '')
    pairs = list(dict.fromkeys(PAIR.findall(text)))
    if len(pairs) == 1:
        return pairs[0]
    if pairs:
        return None, None
    ids = list(dict.fromkeys(ONE.findall(text)))
    if len(ids) == 2:
        return ids[0], ids[1]
    return None, None


def one_id(text):
    """The ONE TT id in text, or None."""
    ids = list(dict.fromkeys(ONE.findall(str(text or ''))))
    return ids[0] if len(ids) == 1 else None


def shape(text):
    """What was copied, described without any of it: how many pieces,
    how long each, whether a colon is there."""
    pieces = str(text or '').split()
    lengths = ', '.join(str(len(p)) for p in pieces[:6]) + \
        (', ...' if len(pieces) > 6 else '')
    return (f'{len(pieces)} pieces of text ({lengths} characters'
            + (', with a colon' if ':' in str(text) else ', no colon')
            + ')')


def save(env_path, key, secret):
    cfg.write_env_value(env_path, 'TT_APP_KEY', f'{key}:{secret}')


def _get(ask, prompt, clipboard, used):
    typed = ask(prompt)
    if clean(typed):
        return clean(typed)
    copied = clipboard()
    if copied:
        used.append(True)
    return clean(copied)


def _crowded(text):
    """More than one piece of text: copied with something around it."""
    return len(str(text or '').split()) > 1


def main(argv=None, ask=getpass.getpass, say=print,
         clipboard=read_clipboard, forget=clear_clipboard):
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
    say('  Enter your TT app key. Nothing you paste is shown - on purpose.')
    say('')
    say('  EASIEST: in TT Setup, copy the key (Ctrl+C) - the whole value,')
    say('  key:secret - then come back here and just press Enter.')
    say('  Or right-click here to paste it, then Enter. (Ctrl+V does not')
    say('  paste in this window.)')
    say('')
    say('  (TT Standard: a "TT REST API" key. TT Pro: a "TT .NET SDK Client')
    say('  Side" key. Pick the same TT plan on the Exchanges page.)')
    say('')
    used = []
    for _ in range(3):
        key = _get(ask, '  App key - press Enter to use the copied one: ',
                   clipboard, used)
        if _crowded(key):
            found = pick(key)
            if found[0] is None:
                say(f'  [X] what was copied holds {shape(key)}, and not '
                    'one clear TT key and secret. In TT Setup, copy ONLY '
                    'the Secret value (it looks like xxxxxxxx-xxxx-...:'
                    'xxxxxxxx-xxxx-...), not its label or the whole row.')
                say('')
                continue
            key = f'{found[0]}:{found[1]}'
            say('  Found the key and its secret in what was copied.')
        if ':' in key:                     # key:secret in one go
            key, secret = (clean(p) for p in key.split(':', 1))
        elif problem(key, 'key'):
            say(f'  [X] {problem(key, "key")}.')
            say('')
            continue
        else:
            say('  Got the key. Now copy its SECRET in TT Setup.')
            secret = _get(ask, '  Secret - press Enter to use the copied '
                          'one: ', clipboard, used)
            if _crowded(secret) and one_id(secret):
                secret = one_id(secret)
        why = check(key, secret)
        if why is None:
            save(env_path, key, secret)
            say('')
            say('  Saved. The key is in .env on this PC and is never shown.')
            if used and forget():
                say('  The clipboard was emptied, so the key is not left '
                    'on it.')
            say('  If the bridge window is open, close it and start it again')
            say('  (START-BRIDGE.bat) so it logs in with this key.')
            return 0
        say(f'  [X] {why}.')
        say('')
    say('  Nothing was saved.')
    return 1


if __name__ == '__main__':
    sys.exit(main())
