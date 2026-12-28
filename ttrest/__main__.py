"""python -m ttrest [path to Nexus .env] [port, default 8040]

The Nexus TT REST bridge, as START-BRIDGE.bat starts it when .env says
TT_BRIDGE_KIND=rest. Reads TT_APP_KEY (never printed), TT_ENVIRONMENT,
TT_ACCOUNT and TT_REST_PER_SECOND from .env.
"""

import os
import sys

from dotenv import dotenv_values

from .orders import Orders
from .server import BridgeServer, free_port_in_use
from .tt_rest import PER_SECOND, TTRest


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env_path = os.path.abspath(argv[0] if argv else '.env')
    port = int(argv[1]) if len(argv) > 1 else 8040
    if not os.path.exists(env_path):
        print(f'[ttrest] there is no .env at {env_path}', flush=True)
        return 1
    values = dotenv_values(env_path)
    environment = (values.get('TT_ENVIRONMENT') or 'ProdSim').strip()
    account = (values.get('TT_ACCOUNT') or '').strip()
    try:
        per_second = float(values.get('TT_REST_PER_SECOND') or PER_SECOND)
    except ValueError:
        per_second = PER_SECOND
    if free_port_in_use('127.0.0.1', port):
        print(f'[ttrest] something already listens on 127.0.0.1:{port} - '
              'is a bridge already running in another window?', flush=True)
        return 1
    rest = TTRest(values.get('TT_APP_KEY') or '', environment,
                  per_second=per_second)
    server = BridgeServer(rest, Orders(rest, account), port=port,
                          account=account,
                          say=lambda text: print(text, flush=True))
    server.start()
    print(f'[ttrest] TT environment {environment}, REST API, '
          f'listening on 127.0.0.1:{port}', flush=True)
    print(f'[ttrest] at most {per_second:g} TT requests a second: with N '
          f'contracts on screen each price is fresh every N / '
          f'{per_second:g} s', flush=True)
    try:
        server.wait()
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
