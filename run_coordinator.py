"""Start the engine on its own (start.py does this for you).

    python run_coordinator.py --config config.json

Connects to TT through the Nexus TT bridge (already running and logged
in on this machine) for prices AND orders, fuses the two legs' prices
into a spread per configured pair, and publishes one status snapshot
the ladders, the Market Grid and the Trading Monitor all render from.
Every order goes through `tttrader/tt_broker.py`, the one module that
sends to TT.
"""

import argparse
import logging
import signal
import sys
import threading

from tttrader.commands import CommandRunner
from tttrader.config import TraderConfig
from tttrader.coordinator import Coordinator
from tttrader.database import Store
from tttrader import logsetup
from tttrader.legs import LocalLeg
from tttrader.shutdown import should_close
from tttrader.tt_broker import make_broker


def build_legs(config, connect=None):
    """One leg per account. An account that does not answer is simply
    absent - NOT fatal: `leg_factory` tries it again."""
    connect = connect or leg_factory(config)
    legs = {}
    for name in config.accounts:
        leg = connect(name)
        if leg is not None:
            legs[name] = leg
    return legs


def feed_leg(account, waiting=None):
    """TT (through the bridge) or the simulator, as a leg. None when it
    does not answer - retried later by `leg_factory`.

    `waiting` holds the leg of an account that has not answered yet, and
    the retry asks THAT leg again. A new broker per retry would open a
    new bridge connection every LEG_RETRY_SEC and never close the old
    one: the bridge filled with connections while TT was still logging
    in. The bridge client reconnects by itself, so the one leg turns up
    as soon as TT says it is ready."""
    waiting = {} if waiting is None else waiting
    leg = waiting.get(account.name)
    if leg is None:
        leg = LocalLeg(make_broker(account))
    if leg.connect():
        waiting.pop(account.name, None)
        waiting.get('_said', {}).pop(account.name, None)
        logging.info("account '%s' connected (%s)", account.name,
                     account.exchange)
        return leg
    waiting[account.name] = leg
    why = getattr(leg.broker, 'last_error', None) or 'no answer'
    # Said when the reason CHANGES, not every LEG_RETRY_SEC: the same line
    # every 5 s for hours buried the one that mattered (28 Dec).
    said = waiting.setdefault('_said', {})
    if said.get(account.name) != why:
        said[account.name] = why
        logging.error("account '%s' did not connect: %s", account.name, why)
    return None


def leg_factory(config):
    """Try ONCE to bring up an account that was not answering, on the
    same waiting connection as the time before."""
    waiting = {}

    def connect(name):
        account = config.accounts.get(name)
        return feed_leg(account, waiting) if account is not None else None
    return connect


def main():
    parser = argparse.ArgumentParser(description='NEXUS TT engine')
    parser.add_argument('--config', default='config.json')
    parser.add_argument('--status', default='status.json')
    parser.add_argument('--commands', default='commands.jsonl')
    parser.add_argument('--results', default='results.json')
    parser.add_argument('--db', default='tttrader.db')
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - [coord] %(message)s',
        handlers=[logging.StreamHandler(sys.stdout)])
    logsetup.setup('coordinator')

    config = TraderConfig.from_file(args.config)
    connect = leg_factory(config)
    legs = build_legs(config, connect)
    if not legs:
        logging.error(
            'TT did not answer yet — starting anyway, and retrying. Is the '
            'Nexus TT bridge running and logged in to TT? (%s)', args.config)

    coordinator = Coordinator(config, legs, status_path=args.status,
                              store=Store(args.db),
                              leg_factory=connect)
    # PRIME before the first drain: a command written to a process that
    # is gone must not be replayed now, at today's prices.
    runner = CommandRunner(coordinator, args.commands, args.results)
    runner.prime()
    coordinator.commands = runner

    def stop(signum, frame):
        # Positions first, because closing them is irreversible and an
        # unanswered prompt must mean NO (spec §12). The pending sweep
        # runs either way — a pending of ours left resting can fill
        # unhedged with nobody watching.
        open_positions = coordinator.book.positions()
        if should_close(open_positions,
                        config.get('SHUTDOWN_CLOSE_POSITIONS', 'ask')):
            for position in open_positions:
                coordinator.executor.close_position(
                    config.pairs[position.pair_key], position,
                    coordinator.market.get(position.pair_key),
                    reason='shutdown')
        report = coordinator.stop()
        if report['failed'] or report['unknown']:
            logging.critical('SHUTDOWN SWEEP INCOMPLETE: %s', report)
        sys.exit(0)

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    # Clicks are drained on their own thread so one never waits for the
    # next poll: the whole product is that a click is an order.
    threading.Thread(target=coordinator.serve_commands, daemon=True).start()
    coordinator.run()


if __name__ == '__main__':
    main()
