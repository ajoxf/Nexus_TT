// The Nexus TT bridge - TT for Nexus, over 127.0.0.1: prices, instruments,
// and (in Orders.cs, and only there) orders, positions and fills.
//
// Builds against TT.NET.SDK 3.5.3.3 (pinned in NexusTTBridge.csproj) and has
// NOT YET RUN against TT: that needs Windows, a TT login and an app key.
// Behaviour still to check on the trading PC is marked [confirm].
//
// What it does, and all it does:
//   * reads TT_APP_KEY, TT_ENVIRONMENT and TT_ACCOUNT from Nexus's .env
//     (the key is never printed or logged);
//   * logs in to TT with them;
//   * listens on 127.0.0.1 only; the Nexus engine and the Nexus web page
//     each connect (the web page asks contract questions only);
//   * answers protocol version 2 (written out in tttrader/tt_bridge.py):
//     one JSON object a line, each request {"id", "op", "args"} answered by
//     {"type":"reply","id","ok","result"|"error"}; prices pushed.
//
// It decides nothing. Nexus's tttrader/tt_broker.py decides every order;
// Orders.cs passes it to TT and passes TT's answer back, in TT's words.
//
//   NexusTTBridge.exe [path to Nexus .env] [port, default 8040]

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using tt_net_sdk;

namespace NexusTTBridge
{
    internal static class Program
    {
        private static int Main(string[] args)
        {
            string envPath = args.Length > 0 ? args[0] : Path.Combine("..", ".env");
            Dictionary<string, string> env = DotEnv.Read(envPath);
            int port = args.Length > 1 ? int.Parse(args[1], CultureInfo.InvariantCulture)
                : env.TryGetValue("TT_BRIDGE_PORT", out var p) && p != "" ? int.Parse(p, CultureInfo.InvariantCulture)
                : 8040;
            string key = env.TryGetValue("TT_APP_KEY", out var k) ? k : "";
            string environment = env.TryGetValue("TT_ENVIRONMENT", out var e) && e != "" ? e : "ProdSim";
            string account = env.TryGetValue("TT_ACCOUNT", out var a) ? a : "";
            // TT's app key types: a "TT.NET SDK Client Side" key logs in in
            // client mode; a "TT Core SDK / TT.NET SDK Server Side" key in
            // server mode. TT says which one a key is if they do not match.
            string mode = env.TryGetValue("TT_SDK_MODE", out var m) && m.Trim().ToLowerInvariant() == "server"
                ? "server" : "client";
            if (key == "")
            {
                Console.WriteLine($"[ttbridge] no TT_APP_KEY in {Path.GetFullPath(envPath)} - "
                    + "create the key in TT Setup and put it there (never in chat).");
                return 1;
            }
            Console.WriteLine($"[ttbridge] TT environment {environment}, {mode} mode, listening on 127.0.0.1:{port}");
            using (WorkerDispatcher dispatcher = Dispatcher.AttachWorkerDispatcher())
            {
                // TT's own log, where the SDK writes why it would not start
                // ("CoreSDK failed to initialize. Please see the log file"):
                // in NEXUS TT's logs folder, beside the desk's own logs.
                string sdkLogs = Path.Combine(Path.GetDirectoryName(Path.GetFullPath(envPath)), "logs", "ttsdk");
                Directory.CreateDirectory(sdkLogs);
                Console.WriteLine($"[ttbridge] TT's own log is in {sdkLogs}");
                var bridge = new Bridge(dispatcher, port, environment, account, mode == "server", sdkLogs);
                dispatcher.DispatchAction(() => bridge.Start(key));
                dispatcher.Run();
            }
            return 0;
        }
    }

    /// <summary>One connected Nexus process.</summary>
    internal sealed class Client
    {
        public StreamWriter Writer;
        public readonly object Lock = new object();
        public readonly HashSet<string> Subscribed = new HashSet<string>();
    }

    /// <summary>TT on one side, the Nexus processes on the other.</summary>
    internal sealed class Bridge
    {
        private const int ProtocolVersion = 2;
        private readonly WorkerDispatcher _dispatcher;
        private readonly int _port;
        private readonly string _environment;
        private readonly string _accountName;
        private readonly bool _serverMode;
        private readonly string _sdkLogs;
        private TTAPI _api;
        private bool _ready;
        private Orders _orders;
        private readonly List<Client> _clients = new List<Client>();
        private readonly Dictionary<string, Instrument> _instruments = new Dictionary<string, Instrument>();
        private readonly Dictionary<string, PriceSubscription> _prices = new Dictionary<string, PriceSubscription>();
        private readonly ConcurrentQueue<Action> _pending = new ConcurrentQueue<Action>();
        private string[] _secret = new string[0];   // only to blank it out of a printed line
        // TT's last word, blanked, for a desk that connects after TT spoke:
        // TT refuses a key once, at the start, and the desk usually comes
        // later - it must see TT's reason, not "waiting for TT".
        private volatile string _lastStatus = "waiting for TT";

        public Bridge(WorkerDispatcher dispatcher, int port, string environment, string accountName, bool serverMode, string sdkLogs)
        {
            _serverMode = serverMode;
            _sdkLogs = sdkLogs;
            _dispatcher = dispatcher;
            _port = port;
            _environment = environment;
            _accountName = accountName;
        }

        // -- TT ----------------------------------------------------------

        public void Start(string appKey)
        {
            _secret = appKey.Split(':');
            // [confirm] the ServiceEnvironment names TT publishes for UAT.
            ServiceEnvironment where =
                _environment == "ProdLive" ? ServiceEnvironment.ProdLive
                : _environment == "UatCert" ? ServiceEnvironment.UatCert
                : ServiceEnvironment.ProdSim;
            var options = new TTAPIOptions(
                _serverMode ? TTAPIOptions.SDKMode.Server : TTAPIOptions.SDKMode.Client,
                where, appKey, 5000)
            {
                LogFileFolder = _sdkLogs,
                LogDaysToKeep = 7,
            };
            TTAPI.CreateTTAPI(Dispatcher.Current, options, new ApiInitializeHandler(OnApiCreated));
            new Thread(Listen) { IsBackground = true, Name = "nexus-listener" }.Start();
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
            if (e.IsReady && _orders == null)
            {
                _orders = new Orders(_api, _dispatcher, _accountName, Find);
                string why = _orders.Start();
                if (why != null)
                {
                    _ready = false;
                    Status(false, why);
                    return;
                }
            }
            Status(e.IsReady, e.IsReady ? "TT is up" : "TT: " + e.StatusMessage);
            if (e.IsReady)
            {
                while (_pending.TryDequeue(out var action)) action();
            }
        }

        /// <summary>A TT instrument by its id - the key Nexus saves.</summary>
        private void Find(string key, Action<Instrument, string> then)
        {
            if (_instruments.TryGetValue(key, out var known))
            {
                then(known, null);
                return;
            }
            if (!ulong.TryParse(key, out ulong id))
            {
                then(null, "not a TT instrument id: " + key);
                return;
            }
            // TT.NET SDK 3.5: an instrument is looked up by its key, made
            // from TT's instrument id.
            var lookup = new InstrumentLookup(Dispatcher.Current, new InstrumentKey(id));
            lookup.OnData += (sender, e) =>
            {
                if (e.Event == ProductDataEvent.Found)
                {
                    _instruments[key] = e.InstrumentLookup.Instrument;
                    then(e.InstrumentLookup.Instrument, null);
                }
                else
                {
                    then(null, $"TT: {e.Event} {e.Message}".Trim());
                }
                lookup.Dispose();
            };
            lookup.GetAsync();
        }

        private static Dictionary<string, object> Describe(Instrument instrument)
        {
            InstrumentDetails d = instrument.InstrumentDetails;
            // [confirm] the field names: Alias, ProductSymbol, Market, the
            // expiry, the session hours. Hours Nexus reads in the exchange's
            // own words ("YYYYMMDD:HHMM-YYYYMMDD:HHMM;..."); without them
            // the desk uses the CME Globex week.
            return new Dictionary<string, object>
            {
                ["con_id"] = instrument.InstrumentDetails.Id.ToString(CultureInfo.InvariantCulture),
                ["symbol"] = instrument.Product.Name,
                ["local_symbol"] = d.Alias,
                ["trading_class"] = instrument.Product.Name,
                ["exchange"] = instrument.Product.Market.Name,
                ["currency"] = d.Currency.ToString(),
                ["multiplier"] = d.PointValue,
                ["price_magnifier"] = 1,
                ["min_tick"] = d.TickSize,
                // Both dates are optional in the SDK; missing is null, never
                // guessed. The last trade date is TT's last trading date,
                // else its expiration date.
                ["contract_month"] = Day(d.ExpirationDate, "yyyyMM"),
                ["last_trade_date"] = Day(d.LastTradingDate_ ?? d.ExpirationDate, "yyyyMMdd"),
                ["time_zone"] = "US/Central",
                ["name"] = instrument.Name,
            };
        }

        private void Subscribe(string key)
        {
            if (_prices.ContainsKey(key)) return;
            Find(key, (instrument, why) =>
            {
                if (instrument == null)
                {
                    Push(key, new Dictionary<string, object> { ["type"] = "price", ["key"] = key, ["error"] = why });
                    return;
                }
                var prices = new PriceSubscription(instrument, Dispatcher.Current)
                {
                    Settings = new PriceSubscriptionSettings(PriceSubscriptionType.InsideMarket)
                };
                prices.FieldsUpdated += (sender, f) => OnPrices(key, f);
                _prices[key] = prices;
                prices.Start();
            });
        }

        private void OnPrices(string key, FieldsUpdatedEventArgs e)
        {
            if (e.Error != null)
            {
                // TT's own words: a market-data permission, most often.
                Push(key, new Dictionary<string, object> { ["type"] = "price", ["key"] = key, ["error"] = "TT: " + e.Error.Message });
                return;
            }
            Push(key, new Dictionary<string, object>
            {
                ["type"] = "price", ["key"] = key,
                ["bid"] = Value(e.Fields.GetBestBidPriceField().Value),
                ["ask"] = Value(e.Fields.GetBestAskPriceField().Value),
                ["bid_qty"] = Quantity(e.Fields.GetBestBidQuantityField().Value),
                ["ask_qty"] = Quantity(e.Fields.GetBestAskQuantityField().Value),
            });
        }

        private static string Day(DateTime? when, string format) =>
            when.HasValue ? when.Value.ToString(format, CultureInfo.InvariantCulture) : null;

        private static object Value(Price p) => p.IsValid ? (object)(double)p.ToDecimal() : null;

        private static object Quantity(Quantity q) => q.IsValid ? (object)(double)q.ToDecimal() : null;

        private void Months(Client client, long id, JsonElement args)
        {
            // The catalogue's exchange is mapped to TT's market by Nexus
            // (tttrader/ttmatch.py) and sent as "market" / "product".
            string market = Text(args, "market");
            string product = Text(args, "product");
            if (!Enum.TryParse(market, out MarketId marketId))
            {
                Reply(client, id, false, "TT has no market " + market);
                return;
            }
            // [confirm] InstrumentCatalog: every listed instrument of a product.
            var catalog = new InstrumentCatalog(marketId, ProductType.Future, product, Dispatcher.Current);
            catalog.OnData += (sender, e) =>
            {
                if (e.Event != ProductDataEvent.Found)
                {
                    Reply(client, id, false, $"TT: {e.Event} {e.Message}".Trim());
                    catalog.Dispose();
                    return;
                }
                var rows = new List<Dictionary<string, object>>();
                foreach (Instrument instrument in catalog.InstrumentList)
                {
                    _instruments[instrument.InstrumentDetails.Id.ToString(CultureInfo.InvariantCulture)] = instrument;
                    rows.Add(Describe(instrument));
                }
                Reply(client, id, true, rows);
                catalog.Dispose();
            };
            catalog.GetAsync();
        }

        // -- Nexus -------------------------------------------------------

        private void Listen()
        {
            var listener = new TcpListener(IPAddress.Loopback, _port);
            listener.Start();
            while (true)
            {
                TcpClient socket = listener.AcceptTcpClient();
                new Thread(() => Serve(socket)) { IsBackground = true, Name = "nexus-client" }.Start();
            }
        }

        private void Serve(TcpClient socket)
        {
            Console.WriteLine("[ttbridge] Nexus connected");
            var client = new Client();
            using (socket)
            using (var reader = new StreamReader(socket.GetStream(), new UTF8Encoding(false)))
            using (var writer = new StreamWriter(socket.GetStream(), new UTF8Encoding(false)) { AutoFlush = true })
            {
                client.Writer = writer;
                lock (_clients) _clients.Add(client);
                Send(client, new Dictionary<string, object>
                {
                    ["type"] = "hello", ["bridge"] = "nexus-ttbridge",
                    ["version"] = ProtocolVersion, ["environment"] = _environment,
                    ["account"] = _accountName,
                });
                Send(client, StatusMessage(_ready, _ready ? "TT is up" : _lastStatus));
                try
                {
                    string line;
                    while ((line = reader.ReadLine()) != null)
                    {
                        string copy = line;
                        _dispatcher.DispatchAction(() =>
                        {
                            if (_ready) Handle(client, copy);
                            else _pending.Enqueue(() => Handle(client, copy));
                        });
                    }
                }
                catch (IOException) { }
                lock (_clients) _clients.Remove(client);
                client.Writer = null;
                Console.WriteLine("[ttbridge] Nexus disconnected");
            }
        }

        private void Handle(Client client, string line)
        {
            JsonElement message;
            try { message = JsonDocument.Parse(line).RootElement; }
            catch (JsonException) { return; }
            long id = message.TryGetProperty("id", out var i) && i.ValueKind == JsonValueKind.Number ? i.GetInt64() : 0;
            string op = Text(message, "op");
            JsonElement args = message.TryGetProperty("args", out var a) ? a : default;
            string key = Text(args, "key");
            switch (op)
            {
                case "subscribe":
                    lock (client.Lock) client.Subscribed.Add(key);
                    Subscribe(key);
                    return;
                case "unsubscribe":
                    lock (client.Lock) client.Subscribed.Remove(key);
                    return;
                case "instrument":
                    Find(key, (instrument, why) => Reply(client, id, true,
                        instrument == null ? null : Describe(instrument)));
                    return;
                case "months":
                    Months(client, id, args);
                    return;
                case "find":
                    // [confirm] TT's instrument search; until then the picker
                    // finds a product by the catalogue and reads its months.
                    Reply(client, id, true, new List<object>());
                    return;
                case "history":
                case "rates":
                    // The TT .NET SDK gives no historical bars. [confirm] with
                    // TT / Orient which history service the account can read;
                    // until then the Algo warms up on live prices.
                    Reply(client, id, false, "TT: no price history through the .NET SDK");
                    return;
                default:
                    if (_orders == null)
                    {
                        Reply(client, id, false, "TT is not up yet");
                        return;
                    }
                    _orders.Handle(op, args, (ok, result) => Reply(client, id, ok, result));
                    return;
            }
        }

        public static string Text(JsonElement message, string name) =>
            message.ValueKind == JsonValueKind.Object && message.TryGetProperty(name, out var v)
                ? (v.ValueKind == JsonValueKind.String ? v.GetString()
                   : v.ValueKind == JsonValueKind.Number ? v.GetRawText() : "")
                : "";

        private void Reply(Client client, long id, bool ok, object result)
        {
            var message = new Dictionary<string, object> { ["type"] = "reply", ["id"] = id, ["ok"] = ok };
            if (ok) message["result"] = result; else message["error"] = result;
            Send(client, message);
        }

        private static Dictionary<string, object> StatusMessage(bool up, string text) =>
            new Dictionary<string, object> { ["type"] = "status", ["state"] = up ? "UP" : "DOWN", ["text"] = text };

        private void Status(bool up, string text)
        {
            // Said in this window too, so the trader sees TT's answer to the
            // login without the desk. The key is blanked out should TT's own
            // words ever repeat it.
            string shown = text;
            foreach (string part in _secret)
                if (part.Length >= 4) shown = shown.Replace(part, "[key]");
            Console.WriteLine("[ttbridge] " + shown);
            _lastStatus = shown;
            List<Client> all;
            lock (_clients) all = new List<Client>(_clients);
            foreach (Client client in all) Send(client, StatusMessage(up, shown));
        }

        private void Push(string key, Dictionary<string, object> message)
        {
            List<Client> all;
            lock (_clients) all = new List<Client>(_clients);
            foreach (Client client in all)
            {
                bool wants;
                lock (client.Lock) wants = client.Subscribed.Contains(key);
                if (wants) Send(client, message);
            }
        }

        private static void Send(Client client, Dictionary<string, object> message)
        {
            string line = JsonSerializer.Serialize(message);
            lock (client.Lock)
            {
                try { client.Writer?.WriteLine(line); }
                catch (IOException) { client.Writer = null; }
            }
        }
    }

    /// <summary>KEY=value lines; # comments. The values are never printed.</summary>
    internal static class DotEnv
    {
        public static Dictionary<string, string> Read(string path)
        {
            var values = new Dictionary<string, string>();
            if (!File.Exists(path)) return values;
            foreach (string raw in File.ReadAllLines(path, Encoding.UTF8))
            {
                string line = raw.Trim();
                if (line == "" || line.StartsWith("#")) continue;
                int eq = line.IndexOf('=');
                if (eq <= 0) continue;
                string value = line.Substring(eq + 1).Trim().Trim('"');
                values[line.Substring(0, eq).Trim()] = value;
            }
            return values;
        }
    }
}
