// The bridge's ORDER side - the one file that touches TT's orders, trades,
// fills and positions (tests/test_one_order_path.py fails the Nexus build if
// any of it appears anywhere else in ttbridge/).
//
// DRAFT, as Program.cs: written against TT's documented .NET SDK
// (TradeSubscription, InstrumentTradeSubscription, OrderProfile) and not yet
// built. Every SDK call whose exact shape could not be checked is marked
// [confirm].
//
// It decides NOTHING. tttrader/tt_broker.py on the Nexus side decides every
// order, its price, its quantity and its time in force, and keeps the ticket
// ledger. This file sends exactly that to TT and reports TT's answer back in
// TT's own words. It never retries, never re-prices and never sends an order
// Nexus did not ask for.
//
// Ops (protocol version 2, tttrader/tt_bridge.py):
//   order.submit  {key, side, qty, type, tif, price, tag} -> order row
//   order.status  {order_id}                              -> order row
//   order.working                                         -> [order row]
//   order.cancel  {order_id}                              -> {ok, filled}
//   order.modify  {order_id, price}                       -> {ok}
//   positions                                             -> {key: signed}
//   fills         {since}                                 -> [fill]
//   account                                               -> {account, ...}

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json;
using tt_net_sdk;

namespace NexusTTBridge
{
    internal sealed class Orders
    {
        private readonly TTAPI _api;
        private readonly WorkerDispatcher _dispatcher;
        private readonly string _accountName;
        private readonly Action<string, Action<Instrument, string>> _find;
        private Account _account;
        private TradeSubscription _trades;
        private readonly Dictionary<string, InstrumentTradeSubscription> _byInstrument =
            new Dictionary<string, InstrumentTradeSubscription>();
        // Nexus's own view of every order it sent, by TT's order key.
        private readonly Dictionary<string, Dictionary<string, object>> _rows =
            new Dictionary<string, Dictionary<string, object>>();
        // An order sent and not yet acknowledged: its row waits for the
        // OrderAdded / OrderRejected that carries TT's order key.
        private readonly Dictionary<string, Action<bool, object>> _awaiting =
            new Dictionary<string, Action<bool, object>>();
        private readonly List<Dictionary<string, object>> _fills = new List<Dictionary<string, object>>();
        private readonly Dictionary<string, double> _net = new Dictionary<string, double>();

        public Orders(TTAPI api, WorkerDispatcher dispatcher, string accountName,
                      Action<string, Action<Instrument, string>> find)
        {
            _api = api;
            _dispatcher = dispatcher;
            _accountName = accountName;
            _find = find;
        }

        /// <summary>Pick the ONE account and watch its orders and fills.
        /// Returns why it cannot, or null.</summary>
        public string Start()
        {
            // [confirm] api.Accounts and Account.AccountName.
            foreach (Account account in _api.Accounts)
            {
                if (_accountName == "" || account.AccountName == _accountName)
                {
                    _account = account;
                    break;
                }
            }
            if (_account == null)
                return _accountName == ""
                    ? "TT: this user has no account - set TT_ACCOUNT in .env"
                    : $"TT: no account {_accountName} for this user";
            // [confirm] TradeSubscription over every order of the user.
            _trades = new TradeSubscription(Dispatcher.Current);
            _trades.OrderAdded += (s, e) => OnOrder(e.Order, null);
            _trades.OrderUpdated += (s, e) => OnOrder(e.NewOrder, null);
            _trades.OrderDeleted += (s, e) => OnOrder(e.DeletedUpdate, null);
            _trades.OrderRejected += (s, e) => OnOrder(e.Order, e.Message);
            _trades.OrderFilled += (s, e) => OnFill(e.Fill, e.NewOrder);
            _trades.Start();
            return null;
        }

        public void Handle(string op, JsonElement args, Action<bool, object> reply)
        {
            switch (op)
            {
                case "order.submit": Submit(args, reply); return;
                case "order.status":
                    reply(true, _rows.TryGetValue(Bridge.Text(args, "order_id"), out var row) ? row : null);
                    return;
                case "order.working":
                    var working = new List<Dictionary<string, object>>();
                    foreach (var r in _rows.Values)
                    {
                        string state = (string)r["state"];
                        if (state == "working" || state == "partially_filled") working.Add(r);
                    }
                    reply(true, working);
                    return;
                case "order.cancel": Cancel(Bridge.Text(args, "order_id"), reply); return;
                case "order.modify": Modify(args, reply); return;
                case "positions": reply(true, new Dictionary<string, double>(_net)); return;
                case "fills":
                    double since = double.TryParse(Bridge.Text(args, "since"), NumberStyles.Float,
                        CultureInfo.InvariantCulture, out var s) ? s : 0.0;
                    var fills = new List<Dictionary<string, object>>();
                    foreach (var f in _fills) if ((double)f["time"] >= since) fills.Add(f);
                    reply(true, fills);
                    return;
                case "account":
                    // [confirm] which balance / margin figures TT gives the
                    // SDK; a figure not given is null ("-"), never 0.
                    reply(true, new Dictionary<string, object>
                    {
                        ["account"] = _account.AccountName, ["currency"] = "USD",
                        ["balance"] = null, ["equity"] = null, ["margin"] = null,
                    });
                    return;
                default:
                    reply(false, "unknown op " + op);
                    return;
            }
        }

        private void Submit(JsonElement args, Action<bool, object> reply)
        {
            string key = Bridge.Text(args, "key");
            _find(key, (instrument, why) =>
            {
                if (instrument == null)
                {
                    reply(true, Row(null, key, args, "rejected", why));
                    return;
                }
                InstrumentTradeSubscription ts = TradesFor(key, instrument);
                var profile = new OrderProfile(instrument)
                {
                    Account = _account,
                    BuySell = Bridge.Text(args, "side") == "BUY" ? BuySell.Buy : BuySell.Sell,
                    OrderType = OrderType.Limit,
                    TimeInForce = Bridge.Text(args, "tif") == "IOC"
                        ? TimeInForce.ImmediateOrCancel : TimeInForce.GoodTillCancel,
                    OrderQuantity = Quantity.FromDecimal(instrument,
                        decimal.Parse(Bridge.Text(args, "qty"), CultureInfo.InvariantCulture)),
                    LimitPrice = PriceOf(instrument, Bridge.Text(args, "price")),
                    // Nexus's ticket ('nx<ticket>'), so a restart can tell
                    // its own orders from the trader's. [confirm] TextA.
                    TextA = Bridge.Text(args, "tag"),
                };
                if (!ts.SendOrder(profile))
                {
                    reply(true, Row(null, key, args, "rejected", "TT did not accept the order for sending"));
                    return;
                }
                // The reply waits for TT's own answer: added (working or
                // filled) or rejected, with its order key.
                _awaiting[profile.SiteOrderKey] = (ok, row) => reply(ok, row);
                _rows[profile.SiteOrderKey] = Row(profile.SiteOrderKey, key, args, "working", null);
            });
        }

        private InstrumentTradeSubscription TradesFor(string key, Instrument instrument)
        {
            if (!_byInstrument.TryGetValue(key, out var ts))
            {
                ts = new InstrumentTradeSubscription(Dispatcher.Current, instrument);
                ts.Start();
                _byInstrument[key] = ts;
            }
            return ts;
        }

        private void Cancel(string orderId, Action<bool, object> reply)
        {
            Order order = Find(orderId);
            if (order == null)
            {
                reply(true, new Dictionary<string, object> { ["ok"] = false, ["error"] = "TT: no working order " + orderId });
                return;
            }
            OrderProfile profile = order.GetOrderProfile();
            profile.Action = OrderAction.Delete;
            bool sent = _byInstrument.TryGetValue(KeyOf(orderId), out var ts) && ts.SendOrder(profile);
            reply(true, new Dictionary<string, object>
            {
                ["ok"] = sent, ["filled"] = _rows[orderId]["filled"],
                ["error"] = sent ? null : "TT did not accept the cancel",
            });
        }

        private void Modify(JsonElement args, Action<bool, object> reply)
        {
            string orderId = Bridge.Text(args, "order_id");
            Order order = Find(orderId);
            if (order == null)
            {
                reply(true, new Dictionary<string, object> { ["ok"] = false, ["error"] = "TT: no working order " + orderId });
                return;
            }
            OrderProfile profile = order.GetOrderProfile();
            profile.LimitPrice = PriceOf(order.Instrument, Bridge.Text(args, "price"));
            profile.Action = OrderAction.Change;
            bool sent = _byInstrument.TryGetValue(KeyOf(orderId), out var ts) && ts.SendOrder(profile);
            reply(true, new Dictionary<string, object> { ["ok"] = sent, ["error"] = sent ? null : "TT did not accept the change" });
        }

        private Order Find(string orderId)
        {
            foreach (var ts in _byInstrument.Values)
                if (ts.Orders.TryGetValue(orderId, out var order)) return order;   // [confirm]
            return null;
        }

        private string KeyOf(string orderId) =>
            _rows.TryGetValue(orderId, out var row) ? (string)row["key"] : "";

        private void OnOrder(Order order, string rejected)
        {
            string id = order.SiteOrderKey;
            if (!_rows.TryGetValue(id, out var row)) return;       // not ours
            double filled = (double)order.FillQuantity.ToDecimal();
            double qty = (double)row["qty"];
            // TT's order status says when an order is finished without a
            // full fill: cancelled, expired or done for the day.
            bool over = order.OrdStatus == OrdStatus.Canceled
                || order.OrdStatus == OrdStatus.Expired
                || order.OrdStatus == OrdStatus.DoneForDay;
            string state = rejected != null ? "rejected"
                : over ? (filled >= qty ? "filled" : "cancelled")
                : filled >= qty ? "filled"
                : filled > 0 ? "partially_filled" : "working";
            row["state"] = state;
            row["filled"] = filled;
            if (rejected != null) row["error"] = "TT: " + rejected;
            if (_awaiting.TryGetValue(id, out var reply))
            {
                _awaiting.Remove(id);
                reply(true, row);
            }
        }

        private void OnFill(Fill fill, Order order)
        {
            // The desk names a contract by TT's instrument id, as Describe
            // sends it; InstrumentKey.ToString() is display text.
            string key = fill.InstrumentKey.InstrumentId.ToString(CultureInfo.InvariantCulture);
            double qty = (double)fill.Quantity.ToDecimal();
            double signed = fill.BuySell == BuySell.Buy ? qty : -qty;
            _net[key] = (_net.TryGetValue(key, out var held) ? held : 0.0) + signed;
            string id = order?.SiteOrderKey ?? "";
            if (_rows.TryGetValue(id, out var row))
            {
                double before = (double)row["filled"];
                double avg = row["avg"] == null ? 0.0 : (double)row["avg"];
                double total = before + qty;
                row["avg"] = (avg * before + (double)fill.MatchPrice.ToDecimal() * qty) / total;
                row["filled"] = total;
            }
            _fills.Add(new Dictionary<string, object>
            {
                ["fill_id"] = fill.FillKey, ["order_id"] = id, ["key"] = key,
                ["side"] = fill.BuySell == BuySell.Buy ? "BUY" : "SELL",
                ["qty"] = qty, ["price"] = (double)fill.MatchPrice.ToDecimal(),
                ["time"] = (fill.TransactionDateTime - Epoch).TotalSeconds,
                ["tag"] = order?.TextA, ["fee"] = null,
            });
        }

        // The desk sends prices already on the tick; Nearest only absorbs
        // the last digit of a decimal written as text.
        // DateTime.UnixEpoch is .NET Core only; the bridge is .NET Framework.
        private static readonly DateTime Epoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);

        private static Price PriceOf(Instrument instrument, string text) =>
            Price.FromDecimal(instrument, decimal.Parse(text, CultureInfo.InvariantCulture), Rounding.Nearest);

        private static Dictionary<string, object> Row(string id, string key, JsonElement args, string state, string error) =>
            new Dictionary<string, object>
            {
                ["order_id"] = id, ["key"] = key, ["side"] = Bridge.Text(args, "side"),
                ["qty"] = double.Parse(Bridge.Text(args, "qty") == "" ? "0" : Bridge.Text(args, "qty"), CultureInfo.InvariantCulture),
                ["price"] = Bridge.Text(args, "price"), ["tif"] = Bridge.Text(args, "tif"),
                ["tag"] = Bridge.Text(args, "tag"), ["filled"] = 0.0, ["avg"] = null,
                ["state"] = state, ["error"] = error,
            };
    }
}
