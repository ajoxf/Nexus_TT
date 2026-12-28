"""ONE ORDER PATH. Every order this desk sends to TT goes through ONE
module, `tttrader/tt_broker.py` - the ticket ledger, the IOC protection
and the "did it fill" all live there - and the bridge client's order
verbs are spelled ONCE, in `tttrader/tt_bridge.py`.

Held MECHANICALLY, by reading every module as code, and it fails the
build:

1. Only `tt_broker.py` calls an order verb on a bridge
   (`<anything>.bridge.submit / cancel / modify`).
2. W3's broker verbs (`send_market_order`, `place_pending_limit`,
   `close_position_ticket`, `modify_pending`, `cancel_pending`) are
   DEFINED in `tt_broker.py` only - the one broker.
3. The wire's order ops (`order.submit`, `order.cancel`,
   `order.modify`) are written in `tt_bridge.py` only.
4. IBKR is HISTORY ONLY (where TT gives none, as NEXUS IB reads it):
   the IB library is imported in `ib_feed.py` alone, and no IB order
   call appears anywhere - `ib_feed.py` included.
5. In the C# bridge, the TT SDK's order classes appear in
   `ttbridge/Orders.cs` only - never beside the price code.

Every rule has a CONTROL: a planted module that breaks it must make the
check fail, or the check proves nothing. Which code may ask the broker
for an Algo order (algoexec only) is W3's rule, held in
`tests/test_algo_live.py`.
"""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

BROKER = 'tt_broker.py'
CLIENT = 'tt_bridge.py'

BRIDGE_VERBS = {'submit', 'cancel', 'modify'}
BROKER_VERBS = {'send_market_order', 'place_pending_limit',
                'close_position_ticket', 'modify_pending', 'cancel_pending'}
WIRE_OPS = {'order.submit', 'order.cancel', 'order.modify'}
IB_LIBRARIES = ('ib_async', 'ib_insync', 'ibapi')
#: The one module that may import the IB library: NEXUS IB's own file.
IB_FILE = 'ib_feed.py'
IB_ORDER_CALLS = {'placeOrder', 'cancelOrder', 'reqGlobalCancel',
                  'whatIfOrder', 'bracketOrder'}


def _sources(root):
    for path in sorted((root / 'tttrader').rglob('*.py')):
        yield path
    for name in ('start.py', 'run_coordinator.py'):
        if (root / name).exists():
            yield root / name
    for path in sorted((root / 'tools').glob('*.py')):
        yield path


def _is_bridge(node):
    """`bridge` or `<x>.bridge`."""
    return (isinstance(node, ast.Name) and node.id == 'bridge') or (
        isinstance(node, ast.Attribute) and node.attr == 'bridge')


def order_paths(root=ROOT):
    """(file, line, what) for every order path outside its one place."""
    found = []
    for path in _sources(root):
        rel = path.relative_to(root).as_posix()
        name = path.name
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(
                    node.func, ast.Attribute) and \
                    node.func.attr in BRIDGE_VERBS and \
                    _is_bridge(node.func.value) and name != BROKER:
                found.append((rel, node.lineno,
                              f'calls bridge.{node.func.attr}'))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name in BROKER_VERBS and name != BROKER:
                found.append((rel, node.lineno, f'defines {node.name}'))
            if isinstance(node, ast.Constant) and isinstance(
                    node.value, str) and node.value in WIRE_OPS and \
                    name != CLIENT:
                found.append((rel, node.lineno, f'names {node.value}'))
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = getattr(node, 'module', None) or ''
                for alias in node.names:
                    top = (module or alias.name).split('.')[0]
                    if top in IB_LIBRARIES and name != IB_FILE:
                        found.append((rel, node.lineno, f'imports {top}'))
            if isinstance(node, ast.Attribute) and \
                    node.attr in IB_ORDER_CALLS:
                found.append((rel, node.lineno, f'uses {node.attr}'))
    return found


def test_every_order_to_TT_goes_through_the_one_broker():
    found = order_paths()
    assert found == [], (
        'an order path outside tt_broker.py:\n'
        + '\n'.join(f'  {f}:{line}  {what}' for f, line, what in found))


def test_the_one_broker_really_is_where_orders_are_sent():
    """...and it IS there: a check that passes because orders are sent
    nowhere would pass on a desk that cannot trade."""
    tree = ast.parse((ROOT / 'tttrader' / BROKER).read_text('utf-8'))
    verbs = {n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and _is_bridge(n.func.value) and n.func.attr in BRIDGE_VERBS}
    assert verbs == BRIDGE_VERBS
    defined = {n.name for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef)}
    assert BROKER_VERBS <= defined


def _plant(tmp_path, name, source):
    package = tmp_path / 'tttrader'
    package.mkdir(exist_ok=True)
    (package / '__init__.py').write_text('')
    (package / name).write_text(source)
    return tmp_path


@pytest.mark.parametrize('source', [
    'def go(self):\n    self.broker.bridge.submit("1", "BUY", 1)\n',
    'def go(bridge):\n    bridge.cancel("7")\n',
    'def go(self):\n    self.bridge.modify("7", 1.0)\n',
    'def send_market_order(symbol, side, volume):\n    return None\n',
    'def go(c):\n    return c.call("order.submit", key="1")\n',
    'import ib_async\n',
    'from ib_insync import IB\n',
    'def go(ib):\n    ib.placeOrder(1, 2)\n',
])
def test_CONTROL_a_planted_order_path_fails_the_check(tmp_path, source):
    root = _plant(tmp_path, 'planted.py', source)
    assert order_paths(root), f'not caught: {source!r}'


def test_CONTROL_the_broker_and_the_client_may_do_their_own_jobs(tmp_path):
    root = _plant(tmp_path, BROKER,
                  'def send_market_order(self):\n'
                  '    return self.bridge.submit("1", "BUY", 1)\n')
    assert order_paths(root) == []
    root = _plant(tmp_path, CLIENT,
                  'def submit(self):\n    return self.call("order.submit")\n')
    assert order_paths(root) == []


def test_CONTROL_the_IB_history_file_may_import_IB_but_never_order(
        tmp_path):
    root = _plant(tmp_path, IB_FILE, 'import ib_async\n')
    assert order_paths(root) == []
    root = _plant(tmp_path, IB_FILE,
                  'import ib_async\ndef go(ib):\n    ib.placeOrder(1, 2)\n')
    assert order_paths(root), 'an IB order in ib_feed.py was not caught'


def test_IBKR_is_asked_for_history_and_contracts_only():
    """ib_history.py, the one caller of ib_feed, asks it for contracts
    and bars - never a live price, never a subscription."""
    tree = ast.parse((ROOT / 'tttrader' / 'ib_history.py')
                     .read_text('utf-8'))
    asked = {n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and isinstance(n.func.value, ast.Attribute)
             and n.func.value.attr == '_ib'}
    asked |= {n.func.attr for n in ast.walk(tree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and isinstance(n.func.value, ast.Name) and n.func.value.id == 'ib'}
    assert asked <= {'rates', 'history_between', 'all_months', 'is_alive',
                     'initialize', 'shutdown'}, asked
    others = [p.name for p in _sources(ROOT)
              if p.name not in ('ib_history.py', IB_FILE)
              and 'ib_feed' in p.read_text(encoding='utf-8')]
    assert others == [], f'ib_feed used outside ib_history: {others}'


def test_CONTROL_a_cancel_of_our_OWN_book_is_not_an_order(tmp_path):
    root = _plant(tmp_path, 'quoter.py',
                  'def go(self, o):\n    self.book.cancel(o.order_id)\n')
    assert order_paths(root) == []


# -- The TT bridge (C#, ttbridge/) ----------------------------------------
#
# The TT .NET SDK's order side - OrderProfile, the trade subscriptions,
# SendOrder - is used in ONE file, ttbridge/Orders.cs, which takes its
# instructions from Nexus over 127.0.0.1 only. Read off the source with
# comments and strings removed (a comment SAYING "OrderProfile" is fine).

TT_ORDER = re.compile(
    r'\b(OrderProfile|\w*TradeSubscription\w*|SendOrder|BuySell'
    r'|OrderAdded|OrderFilled|OrderRejected|OrderUpdated|OrderDeleted)\b')

ORDERS_FILE = 'Orders.cs'


def _strip_csharp(source):
    """The C# with // and /* */ comments and string literals blanked."""
    source = re.sub(r'/\*.*?\*/', ' ', source, flags=re.S)
    source = re.sub(r'@?\$?"(?:\\.|[^"\\])*"', '""', source)
    source = re.sub(r"'(?:\\.|[^'\\])'", "''", source)
    return re.sub(r'//[^\n]*', '', source)


def tt_order_paths(root=ROOT):
    found = []
    for path in sorted((root / 'ttbridge').rglob('*.cs')):
        if path.name == ORDERS_FILE:
            continue
        rel = path.relative_to(root).as_posix()
        code = _strip_csharp(path.read_text(encoding='utf-8'))
        for number, line in enumerate(code.splitlines(), 1):
            for match in TT_ORDER.finditer(line):
                found.append((rel, number, match.group(0)))
    return found


def test_the_bridges_order_code_is_in_one_file():
    assert (ROOT / 'ttbridge' / ORDERS_FILE).exists()
    code = _strip_csharp((ROOT / 'ttbridge' / ORDERS_FILE)
                         .read_text(encoding='utf-8'))
    assert TT_ORDER.search(code), 'Orders.cs sends no order at all'
    found = tt_order_paths()
    assert found == [], (
        'TT order code outside ttbridge/Orders.cs:\n'
        + '\n'.join(f'  {f}:{line}  {what}' for f, line, what in found))


@pytest.mark.parametrize('source', [
    'var profile = new OrderProfile(account, instrument);\n',
    'var ts = new InstrumentTradeSubscription(d, instrument);\n',
    'ts.SendOrder(profile);\n',
    'ts.OrderFilled += OnFill;\n',
])
def test_CONTROL_a_planted_tt_order_call_fails_the_check(tmp_path, source):
    (tmp_path / 'ttbridge').mkdir()
    (tmp_path / 'ttbridge' / 'Prices.cs').write_text(source)
    assert tt_order_paths(tmp_path), f'not caught: {source!r}'


def test_CONTROL_comments_and_strings_naming_orders_pass(tmp_path):
    (tmp_path / 'ttbridge').mkdir()
    (tmp_path / 'ttbridge' / 'Ok.cs').write_text(
        '// no OrderProfile, no SendOrder here\n'
        '/* TradeSubscription is in Orders.cs */\n'
        'Console.WriteLine("no OrderProfile");\n'
        'var p = new PriceSubscription(i, d);\n')
    assert tt_order_paths(tmp_path) == []


# -- 6. The REST bridge (ttrest/, for TT Standard): TT's order, fill,
#       position and account addresses, and the wire's order ops, are
#       written in ttrest/orders.py only.

REST_ORDERS = 'orders.py'
REST_ORDER_WORDS = ('/ttorder/', '/ttledger/', '/ttaccount/') + \
    tuple(sorted(WIRE_OPS))


def rest_order_paths(root=ROOT):
    found = []
    for path in sorted((root / 'ttrest').glob('*.py')):
        if path.name == REST_ORDERS:
            continue
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for word in REST_ORDER_WORDS:
                    if word in node.value:
                        found.append((rel, node.lineno, f'names {word}'))
    return found


def test_the_rest_bridge_sends_orders_from_one_file_only():
    found = rest_order_paths()
    assert found == [], (
        'a TT order address outside ttrest/orders.py:\n'
        + '\n'.join(f'  {f}:{line}  {what}' for f, line, what in found))


def test_the_rest_bridges_order_file_really_holds_the_orders():
    text = (ROOT / 'ttrest' / REST_ORDERS).read_text('utf-8')
    for word in REST_ORDER_WORDS:
        assert word in text, word


@pytest.mark.parametrize('source', [
    'PATH = "/ttorder/{env}/order"\n',
    'def go(rest):\n    return rest.get("/ttledger/x/positions")\n',
    'OP = "order.submit"\n',
])
def test_CONTROL_a_planted_rest_order_address_fails_the_check(tmp_path,
                                                              source):
    (tmp_path / 'ttrest').mkdir()
    (tmp_path / 'ttrest' / 'prices.py').write_text(source)
    assert rest_order_paths(tmp_path), f'not caught: {source!r}'


def test_CONTROL_the_rest_order_file_may_hold_them(tmp_path):
    (tmp_path / 'ttrest').mkdir()
    (tmp_path / 'ttrest' / REST_ORDERS).write_text(
        'PATH = "/ttorder/{env}/order"\nOP = "order.submit"\n')
    assert rest_order_paths(tmp_path) == []
