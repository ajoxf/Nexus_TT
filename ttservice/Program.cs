// The NEXUS TT order service - TT's orders, fills and positions for the
// Mirror, over 127.0.0.1. One process per TT environment (SIM, LIVE).
//
// DRAFT. Written against TT's documented .NET SDK (TTAPI, InstrumentLookup,
// PriceSubscription, TradeSubscription, OrderProfile) on the pattern of the
// desk's ttbridge, and NOT YET BUILT OR RUN: it needs Windows, the TT .NET
// SDK, a TT login and an order-routing app key. Build and check it on the
// trading PC against TT SIM first; expect a round of adjustments. Lines
// marked [confirm] depend on SDK details to check in TT's documentation.
//
// It holds NO RULES. Every rule (sizes, caps, timeouts, never one leg,
// limits, modes) is in the Python Mirror. This only:
//   * logs in with TT_ORDER_APP_KEY (never logged) - a key on a TT user with
//     order routing, NOT the desk bridge's market-data-only key;
//   * listens on 127.0.0.1 only, for ONE Mirror;
//   * looks instruments up and streams their best bid / ask and state;
//   * sends, re-prices and cancels LIMIT day orders, each tagged in TextA;
//   * reports every order, fill and position of the accounts it is asked to
//     sync.
//
//   NexusTTService.exe <path to .env> <SIM|LIVE> <port>
//
// Protocol version 1: see nexusmirror/tt.py.

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using tt_net_sdk;

namespace NexusTTService
{
    internal static class Program
    {
        private static int Main(string[] args)
        {
            string envPath = args.Length > 0 ? args[0] : Path.Combine("..", ".env");
            string which = args.Length > 1 ? args[1].ToUpperInvariant() : "SIM";
            int port = args.Length > 2 ? int.Parse(args[2], CultureInfo.InvariantCulture)
                                       : (which == "LIVE" ? 8032 : 8031);
            Dictionary<string, string> env = DotEnv.Read(envPath);
            string key = env.TryGetValue("TT_ORDER_APP_KEY", out var k) ? k : "";
            if (key == "")
            {
                Console.WriteLine($"[ttservice] no TT_ORDER_APP_KEY in {Path.GetFullPath(envPath)} - "
                    + "create it in TT Setup on the ORDER-ROUTING user and put it there (never in chat).");
                return 1;
            }
            if (which != "SIM" && which != "LIVE")
            {
                Console.WriteLine("[ttservice] environment is SIM or LIVE");
                return 1;
            }
            Console.WriteLine($"[ttservice] TT {which}, listening on 127.0.0.1:{port}");
            using (WorkerDispatcher dispatcher = Dispatcher.AttachWorkerDispatcher())
            {
                var service = new Service(dispatcher, port, which);
                dispatcher.DispatchAction(() => service.Start(key));
                dispatcher.Run();
            }
            return 0;
        }
    }

    internal sealed class Service
    {
        private const int ProtocolVersion = 1;
        private readonly WorkerDispatcher _dispatcher;
        private readonly int _port;
        private readonly string _which;
        private TTAPI _api;
        private bool _ready;
        private StreamWriter _client;
        private readonly object _send = new object();
        private readonly ConcurrentQueue<string> _pending = new ConcurrentQueue<string>();
        private readonly Dictionary<string, InstrumentLookup> _lookups = new Dictionary<string, InstrumentLookup>();
        private readonly Dictionary<string, PriceSubscription> _prices = new Dictionary<string, PriceSubscription>();
        private readonly Dictionary<string, Instrument> _instruments = new Dictionary<string, Instrument>();
        private readonly Dictionary<ulong, string> _keyOf = new Dictionary<ulong, string>();   // instrument id -> Mirror key
        private readonly Dictionary<string, Order> _ordersByTag = new Dictionary<string, Order>();
        private readonly Dictionary<string, Dictionary<string, double>> _positions =
            new Dictionary<string, Dictionary<string, double>>();
        private readonly HashSet<string> _accounts = new HashSet<string>();
        private TradeSubscription _trades;

        public Service(WorkerDispatcher dispatcher, int port, string which)
        {
            _dispatcher = dispatcher;
            _port = port;
            _which = which;
        }

        // -- TT ----------------------------------------------------------

        public void Start(string appKey)
        {
            ServiceEnvironment where = _which == "LIVE" ? ServiceEnvironment.ProdLive
                                                        : ServiceEnvironment.ProdSim;
            var options = new TTAPIOptions(where, appKey, 5000);
            TTAPI.CreateTTAPI(Dispatcher.Current, options, new ApiInitializeHandler(OnApiCreated));
            new Thread(Listen) { IsBackground = true, Name = "mirror-listener" }.Start();
        }

        private void OnApiCreated(TTAPI api, ApiCreationException error)
        {
            if (error != null)
            {
                Status(false, "TT refused the app key: " + error.Message);
                return;
            }
            _api = api;
            _api.TTAPIStatusUpdate += OnStatus;
            _api.Start();
        }

        private void OnStatus(object sender, TTAPIStatusUpdateEventArgs e)
        {
            _ready = e.IsReady;
            Status(e.IsReady, e.IsReady ? "TT is up" : "TT: " + e.StatusMessage);
            if (!e.IsReady) return;
            if (_trades == null)
            {
                // One subscription for every order and fill of this user.
                _trades = new TradeSubscription(Dispatcher.Current);
                _trades.OrderAdded += (s, a) => SendOrder(a.Order, null);
                _trades.OrderUpdated += (s, a) => SendOrder(a.NewOrder, null);
                _trades.OrderDeleted += (s, a) => SendOrder(a.DeletedUpdate, "CANCELLED");
                _trades.OrderRejected += (s, a) => SendOrder(a.Order, "REJECTED", a.Message);
                _trades.OrderFilled += (s, a) => OnFill(a.Fill, a.NewOrder);
                _trades.OrderBookDownload += (s, a) => { foreach (var o in a.Orders) SendOrder(o, null); };
                _trades.Start();
            }
            while (_pending.TryDequeue(out var line)) Handle(line);
        }

        private void Lookup(string key, string market, string product, string type, string alias)
        {
            Drop(key);
            if (!Enum.TryParse(market, out MarketId marketId))
            {
                Instrument(key, false, "TT has no market " + market);
                return;
            }
            // [confirm] the product type for an exchange-listed spread
            // (ProductType.Spread? MultiLeg?) and how its alias is written.
            ProductType productType = type == "SPREAD" ? ProductType.MultileggedInstrument : ProductType.Future;
            var lookup = new InstrumentLookup(Dispatcher.Current, marketId, productType, product, alias);
            lookup.OnData += (sender, e) => OnLookup(key, e);
            _lookups[key] = lookup;
            lookup.GetAsync();
        }

        private void OnLookup(string key, InstrumentLookupEventArgs e)
        {
            if (e.Event != ProductDataEvent.Found)
            {
                Instrument(key, false, $"TT: {e.Event} {e.Message}".Trim());
                return;
            }
            Instrument instrument = e.InstrumentLookup.Instrument;
            InstrumentDetails details = instrument.InstrumentDetails;
            _instruments[key] = instrument;
            _keyOf[instrument.InstrumentDetails.Id] = key;
            Send(new Dictionary<string, object>
            {
                ["type"] = "instrument", ["key"] = key, ["found"] = true,
                ["name"] = instrument.Name,
                ["tick_size"] = details.TickSize,
                ["point_value"] = details.PointValue,
                ["currency"] = details.Currency.ToString(),
            });
            var prices = new PriceSubscription(instrument, Dispatcher.Current)
            {
                Settings = new PriceSubscriptionSettings(PriceSubscriptionType.InsideMarket)
            };
            prices.FieldsUpdated += (sender, f) => OnPrices(key, f);
            _prices[key] = prices;
            prices.Start();
        }

        private void OnPrices(string key, FieldsUpdatedEventArgs e)
        {
            if (e.Error != null)
            {
                Instrument(key, false, "TT: " + e.Error.Message);
                return;
            }
            Send(new Dictionary<string, object>
            {
                ["type"] = "price", ["key"] = key,
                ["bid"] = Value(e.Fields.GetBestBidPriceField().Value),
                ["ask"] = Value(e.Fields.GetBestAskPriceField().Value),
                ["bid_qty"] = Quantity(e.Fields.GetBestBidQuantityField().Value),
                ["ask_qty"] = Quantity(e.Fields.GetBestAskQuantityField().Value),
                // [confirm] the field carrying the instrument's trading
                // state (open, pre-open, halted, closed).
                ["state"] = e.Fields.GetSeriesStatusField().Value.ToString().ToUpperInvariant(),
            });
        }

        // -- orders ------------------------------------------------------

        private Account FindAccount(string name)
        {
            return _api.Accounts.FirstOrDefault(a => a.AccountName == name);
        }

        private void NewOrder(JsonElement msg)
        {
            string tag = msg.GetProperty("tag").GetString();
            string key = msg.GetProperty("key").GetString();
            if (_ordersByTag.ContainsKey(tag))
            {
                Rejected(tag, key, "order " + tag + " was already sent");
                return;
            }
            if (!_instruments.TryGetValue(key, out var instrument))
            {
                Rejected(tag, key, "the instrument was not looked up in TT");
                return;
            }
            Account account = FindAccount(msg.GetProperty("account").GetString());
            if (account == null)
            {
                Rejected(tag, key, "TT has no account " + msg.GetProperty("account").GetString() + " for this user");
                return;
            }
            var profile = new OrderProfile(instrument)
            {
                BuySell = msg.GetProperty("side").GetString() == "BUY" ? BuySell.Buy : BuySell.Sell,
                Account = account,
                OrderType = OrderType.Limit,
                TimeInForce = TimeInForce.Day,
                OrderQuantity = Quantity.FromDecimal(instrument, (decimal)msg.GetProperty("qty").GetDouble()),
                LimitPrice = Price.FromDouble(instrument, msg.GetProperty("price").GetDouble()),
                TextA = tag,
            };
            if (!_trades.SendOrder(profile))
            {
                Rejected(tag, key, "TT did not take the order: " + profile.RoutingStatus.Message);
            }
        }

        private void ChangeOrder(JsonElement msg, bool cancel)
        {
            string tag = msg.GetProperty("tag").GetString();
            if (!_ordersByTag.TryGetValue(tag, out var order))
            {
                // Not acknowledged yet: the Mirror retries on its next step.
                return;
            }
            OrderProfile profile = order.GetOrderProfile();
            if (cancel)
            {
                profile.Action = OrderAction.Delete;
            }
            else
            {
                profile.LimitPrice = Price.FromDouble(order.Instrument, msg.GetProperty("price").GetDouble());
                profile.Action = OrderAction.Change;
            }
            _trades.SendOrder(profile);
        }

        private void SendOrder(Order order, string forced, string text = null)
        {
            if (order == null) return;
            string tag = order.TextA;
            if (string.IsNullOrEmpty(tag)) return;           // not ours
            _ordersByTag[tag] = order;
            string state = forced ?? (order.IsWorking ? "WORKING"
                : order.FillQuantity >= order.OrderQuantity ? "FILLED" : "CANCELLED");
            Send(new Dictionary<string, object>
            {
                ["type"] = "order", ["tag"] = tag, ["order_id"] = order.SiteOrderKey,
                ["key"] = KeyOf(order.Instrument), ["account"] = order.Account?.AccountName,
                ["side"] = order.BuySell == BuySell.Buy ? "BUY" : "SELL",
                ["qty"] = order.OrderQuantity.ToDouble(), ["price"] = Value(order.LimitPrice),
                ["filled"] = order.FillQuantity.ToDouble(), ["state"] = state, ["text"] = text,
            });
        }

        private void OnFill(Fill fill, Order order)
        {
            string key = KeyOf(fill.Instrument);
            string account = fill.Account?.AccountName;
            string side = fill.BuySell == BuySell.Buy ? "BUY" : "SELL";
            double qty = fill.Quantity.ToDouble();
            var row = new Dictionary<string, object>
            {
                ["type"] = "fill", ["fill_id"] = fill.FillKey,
                ["tag"] = string.IsNullOrEmpty(order?.TextA) ? null : order.TextA,
                ["order_id"] = fill.SiteOrderKey, ["key"] = key, ["account"] = account,
                ["side"] = side, ["qty"] = qty, ["price"] = Value(fill.MatchPrice),
                ["at"] = new DateTimeOffset(fill.TransactTime).ToUnixTimeMilliseconds() / 1000.0,
            };
            // [confirm] how a listed-spread fill carries its legs' fills
            // (fill.LegFills? separate leg Fill events with a parent key?).
            Send(row);
            // Positions, from the fills this service has seen today plus the
            // start-of-day position TT sends on sync. [confirm] whether a
            // PositionSubscription gives TT's own net position instead.
            if (account != null && key != null)
            {
                if (!_positions.TryGetValue(account, out var book))
                    _positions[account] = book = new Dictionary<string, double>();
                book.TryGetValue(key, out var net);
                net += side == "BUY" ? qty : -qty;
                book[key] = net;
                Send(new Dictionary<string, object>
                {
                    ["type"] = "position", ["account"] = account, ["key"] = key, ["net"] = net,
                });
            }
        }

        private void Sync(string account)
        {
            _accounts.Add(account);
            foreach (var order in _ordersByTag.Values) SendOrder(order, null);
            // [confirm] replaying today's fills for an account after a
            // reconnect (TradeSubscription's fill download), and margin in
            // use (risk / account summary). Margin is not sent until then;
            // the Mirror then refuses new copies on a margin limit.
            if (_positions.TryGetValue(account, out var book))
                foreach (var kv in book)
                    Send(new Dictionary<string, object>
                    {
                        ["type"] = "position", ["account"] = account, ["key"] = kv.Key, ["net"] = kv.Value,
                    });
        }

        private string KeyOf(Instrument instrument)
        {
            if (instrument == null) return null;
            return _keyOf.TryGetValue(instrument.InstrumentDetails.Id, out var key) ? key : instrument.Name;
        }

        private void Rejected(string tag, string key, string text)
        {
            Send(new Dictionary<string, object>
            {
                ["type"] = "order", ["tag"] = tag, ["key"] = key, ["state"] = "REJECTED",
                ["filled"] = 0, ["text"] = text,
            });
        }

        private void Drop(string key)
        {
            if (_prices.TryGetValue(key, out var prices)) { prices.Dispose(); _prices.Remove(key); }
            if (_lookups.TryGetValue(key, out var lookup)) { lookup.Dispose(); _lookups.Remove(key); }
        }

        private static object Value(Price p) => p.IsValid ? (object)p.ToDouble() : null;

        private static object Quantity(Quantity q) => q.IsValid ? (object)q.ToDouble() : null;

        // -- the Mirror --------------------------------------------------

        private void Listen()
        {
            var listener = new TcpListener(IPAddress.Loopback, _port);
            listener.Start();
            while (true)
            {
                TcpClient client = listener.AcceptTcpClient();
                Console.WriteLine("[ttservice] the Mirror connected");
                var stream = client.GetStream();
                lock (_send)
                {
                    _client = new StreamWriter(stream, new UTF8Encoding(false)) { AutoFlush = true };
                }
                Send(new Dictionary<string, object>
                {
                    ["type"] = "hello", ["service"] = "nexus-ttservice", ["version"] = ProtocolVersion,
                    ["environment"] = _which == "LIVE" ? "ProdLive" : "ProdSim", ["orders"] = true,
                });
                Status(_ready, _ready ? "TT is up" : "TT is starting");
                try
                {
                    using (var reader = new StreamReader(stream, Encoding.UTF8))
                    {
                        string line;
                        while ((line = reader.ReadLine()) != null)
                        {
                            string copy = line;
                            _dispatcher.DispatchAction(() =>
                            {
                                if (_ready) Handle(copy); else _pending.Enqueue(copy);
                            });
                        }
                    }
                }
                catch (IOException) { }
                Console.WriteLine("[ttservice] the Mirror went away");
                lock (_send) { _client = null; }
            }
        }

        private void Handle(string line)
        {
            JsonElement msg;
            try { msg = JsonDocument.Parse(line).RootElement; }
            catch (JsonException) { return; }
            string op = msg.TryGetProperty("op", out var o) ? o.GetString() : "";
            switch (op)
            {
                case "lookup":
                    Lookup(msg.GetProperty("key").GetString(), msg.GetProperty("market").GetString(),
                           msg.GetProperty("product").GetString(),
                           msg.TryGetProperty("type", out var t) ? t.GetString() : "FUT",
                           msg.GetProperty("alias").GetString());
                    break;
                case "order": NewOrder(msg); break;
                case "modify": ChangeOrder(msg, false); break;
                case "cancel": ChangeOrder(msg, true); break;
                case "sync": Sync(msg.GetProperty("account").GetString()); break;
            }
        }

        private void Instrument(string key, bool found, string error)
        {
            Send(new Dictionary<string, object>
            {
                ["type"] = "instrument", ["key"] = key, ["found"] = found, ["error"] = error,
            });
        }

        private void Status(bool up, string text)
        {
            Send(new Dictionary<string, object>
            {
                ["type"] = "status", ["state"] = up ? "UP" : "DOWN", ["text"] = text,
            });
        }

        private void Send(Dictionary<string, object> msg)
        {
            string line = JsonSerializer.Serialize(msg);
            lock (_send)
            {
                if (_client == null) return;
                try { _client.WriteLine(line); }
                catch (IOException) { _client = null; }
            }
        }
    }

    internal static class DotEnv
    {
        public static Dictionary<string, string> Read(string path)
        {
            var values = new Dictionary<string, string>();
            if (!File.Exists(path)) return values;
            foreach (string raw in File.ReadAllLines(path))
            {
                string line = raw.Trim();
                if (line == "" || line.StartsWith("#")) continue;
                int eq = line.IndexOf('=');
                if (eq <= 0) continue;
                values[line.Substring(0, eq).Trim()] = line.Substring(eq + 1).Trim().Trim('"');
            }
            return values;
        }
    }
}
