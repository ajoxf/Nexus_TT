"""Start the NEXUS TT Mirror: the follower and its screen on 127.0.0.1.

    python start.py [config.json]

Every account starts OFF. Phase 1 (config.json "phase": 1) sends no order
at all: it reads TT, writes TT fill prices back to the desk and
reconciles.
"""

import logging
import os
import sys
import threading

from dotenv import load_dotenv

from nexusmirror import config as cfgmod
from nexusmirror.contracts import Mappings
from nexusmirror.desk import DeskClient
from nexusmirror.mirror import Mirror
from nexusmirror.tt import OrderGate, SocketTTClient
from nexusmirror.webapp import create_app


def main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    path = argv[1] if len(argv) > 1 else os.path.join(here, 'config.json')
    load_dotenv(os.path.join(here, '.env'))
    os.makedirs(os.path.join(here, 'logs'), exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
        handlers=[logging.StreamHandler(),
                  logging.FileHandler(os.path.join(here, 'logs',
                                                   'mirror.log'))])
    cfg = cfgmod.load(path)
    for key in ('state_path', 'mappings_path'):
        if not os.path.isabs(cfg[key]):
            cfg[key] = os.path.join(here, cfg[key])
    envs = {a['environment'] for a in cfg['accounts']} or {'SIM'}
    clients = {}
    for env in envs:
        where = cfg['tt_services'][env]
        clients[env] = OrderGate(
            SocketTTClient(env, where['host'], where['port']),
            cfgmod.orders_allowed(cfg, env))
    stop = threading.Event()
    notify = None
    token = os.environ.get('TELEGRAM_TOKEN')
    if token and cfg.get('telegram'):
        from nexusmirror.telegram import Telegram
        tg = Telegram(token, cfg['telegram']['chat_id'],
                      cfg['telegram'].get('allowed'))
        notify = tg.send
    mirror = Mirror(cfg, DeskClient(cfg['desk_url']), clients,
                    Mappings(cfg['mappings_path']), notify=notify)
    if notify:
        tg.mirror = mirror
        tg.start(stop)
    threading.Thread(target=mirror.run, args=(stop,), daemon=True,
                     name='mirror').start()
    logging.info('NEXUS TT Mirror: phase %s, screen on 127.0.0.1:%s',
                 cfg['phase'], cfg['port'])
    try:
        create_app(mirror).run(host='127.0.0.1', port=int(cfg['port']))
    finally:
        stop.set()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
