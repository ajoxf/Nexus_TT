"""A product of the desk's catalogue, as TT names it.

The catalogue (and the pair picker) speak in the exchanges CME Group
publishes - NYMEX, COMEX, CBOT, CME - and their product codes. TT lists
all four as ONE market, `CME`, and ICE's as two. The picker asks the
bridge for a product's months by TT's market and product; the contract
it saves is TT's own instrument id, shown with its alias, tick and point
value - never typed, never guessed.

    catalogue  CL   NYMEX
    TT         market CME  product CL  alias 'CL Feb27'
"""

#: The catalogue's exchange -> TT's market.
MARKETS = {
    'NYMEX': 'CME', 'COMEX': 'CME', 'CBOT': 'CME', 'CME': 'CME',
    'GLOBEX': 'CME', 'ECBOT': 'CME',
    'NYBOT': 'ICE',                       # ICE Futures U.S.
    'IPE': 'ICE_L',                       # ICE Futures Europe
}

#: The catalogue's product code -> TT's, where they differ.
PRODUCTS = {
    ('ICE_L', 'COIL'): 'BRN',             # ICE Brent
}

#: Exchanges with no TT twin, and why.
NO_TWIN = {
    'LMEOTC': "an OTC copy of the LME - the LME's book in TT is a "
              "different contract",
}

MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep',
          'Oct', 'Nov', 'Dec')


def tt_product(exchange, product):
    """(market, product) as TT names them, or (None, why) in words."""
    exchange = str(exchange or '').upper()
    if exchange in NO_TWIN:
        return None, NO_TWIN[exchange]
    market = MARKETS.get(exchange)
    if market is None:
        return None, f'no TT market is known for exchange {exchange or "-"}'
    product = str(product or '').upper()
    if not product:
        return None, 'no product code'
    return market, PRODUCTS.get((market, product), product)


def alias(product, month):
    """TT's alias for a month of a product: ('CL', '202702') ->
    'CL Feb27'."""
    month = str(month or '')
    if len(month) < 6 or not month[:6].isdigit():
        return None
    return f'{product} {MONTHS[int(month[4:6]) - 1]}{month[2:4]}'
