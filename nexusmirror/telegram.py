"""Telegram: alerts out, and one way in - switching the Mirror OFF.

The desk's rule (section 7): Telegram may switch the Mirror OFF and say
what it did; it never opens a trade. Only chat ids in
`telegram.allowed` get an answer. The token is TELEGRAM_TOKEN in this
program's `.env`, and no URL carrying it is ever logged.

    /mirror          what is on: accounts, copies, alerts
    /mirror_off      every account OFF and KILL on (closes still go)
"""

import logging
import threading

import requests

log = logging.getLogger(__name__)

API = 'https://api.telegram.org/bot{token}/{method}'


class Telegram:
    def __init__(self, token, chat_id, allowed, mirror=None, session=None):
        self.token = token
        self.chat_id = chat_id
        self.allowed = {str(a) for a in (allowed or ())} | {str(chat_id)}
        self.mirror = mirror
        self.session = session or requests.Session()
        self.offset = None

    def _call(self, method, **params):
        try:
            response = self.session.post(
                API.format(token=self.token, method=method),
                json=params, timeout=35)
            return response.json()
        except (requests.RequestException, ValueError) as e:
            # Never the URL: it carries the token.
            log.warning('Telegram %s failed: %s', method,
                        type(e).__name__)
            return {}

    def send(self, text):
        self._call('sendMessage', chat_id=self.chat_id,
                   text=f'NEXUS TT Mirror: {text}')

    def handle(self, update):
        """One update. -> the reply sent, or None."""
        msg = update.get('message') or {}
        chat = str((msg.get('chat') or {}).get('id') or '')
        text = str(msg.get('text') or '').strip().lower()
        if not chat or chat not in self.allowed:
            return None
        if text.startswith('/mirror_off'):
            for name in list(self.mirror.modes):
                self.mirror.set_mode(name, 'OFF')
            self.mirror.kill('Telegram')
            reply = ('Every account OFF and KILL on. Copies already on '
                     'still close when the desk closes them.')
        elif text.startswith('/mirror'):
            state = self.mirror.public()
            on = [c for c in state['copies']
                  if c['state'] in ('OPENING', 'ON', 'CLOSING',
                                    'UNWINDING')]
            reply = '\n'.join(
                [f'phase {state["phase"]}, KILL {"on" if state["killed"] else "off"}']
                + [f'{a["name"]} {a["mode"]}: {a["open"]} open'
                   for a in state['accounts']]
                + [f'{c["rec"]} {c["account"]} {c["pair_key"]} {c["state"]}'
                   for c in on[:10]])
        else:
            reply = ('/mirror for what is on; /mirror_off to switch '
                     'every account OFF. Nothing here opens a trade.')
        self._call('sendMessage', chat_id=chat, text=reply)
        return reply

    def poll(self, stop):
        while not stop.is_set():
            answer = self._call('getUpdates', timeout=30,
                                offset=self.offset)
            for update in answer.get('result') or ():
                self.offset = update['update_id'] + 1
                try:
                    self.handle(update)
                except Exception:
                    log.exception('Telegram update failed')
            if not answer:
                stop.wait(5)

    def start(self, stop):
        threading.Thread(target=self.poll, args=(stop,), daemon=True,
                         name='telegram').start()
