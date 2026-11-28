using LumiTracker.Core.Protocol;
using LumiTracker.Config;

using Microsoft.Extensions.Logging;
using Newtonsoft.Json;
using System.Collections.Concurrent;
using System.Net;
using System.IO;
using System.Net.Sockets;
using System.Text;
using LumiTracker.OB.ViewModels.Pages;
using Newtonsoft.Json.Linq;

namespace LumiTracker.OB.Services
{
    public class OBClient
    {
        public OBGameWatcherProxy? Proxy      { get; set; } = null;
        public TcpClient?          Tcp        { get; set; } = null;
        public NetworkStream?      Stream     { get; set; } = null;
        public IDisposable?        ScopeGuard { get; set; } = null;
        public ScopeState          Scope      { get; set; } = new ();
        public ClientInfo?         Info       { get; set; } = null;

        public void Close()
        {
            try
            {
                if (Stream != null)
                {
                    Stream.Flush();
                    Stream.Close();
                    Stream = null;
                }
                if (Tcp != null)
                {
                    Tcp.Close();
                    Tcp = null;
                }
                if (ScopeGuard != null)
                {
                    ScopeGuard.Dispose();
                    ScopeGuard = null;
                }
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError($"Error closing client.\n{ex.ToString()}");
            }
        }
    }

    public class OBServerService
    {
        private readonly object _clientLock = new object();
        private readonly ConcurrentDictionary<Guid, OBClient> _connectedClients = new ();
        private TcpListener? _listener = null;
        private StartViewModel? ViewModel = null;

        public OBGameWatcherProxy? GetGameWatcherProxy(Guid guid)
        {
            OBClient? client = null;
            _connectedClients.TryGetValue(guid, out client);
            return client?.Proxy;
        }

        public async Task StartAsync(StartViewModel viewModel)
        {
            ViewModel = viewModel;
            try
            {
                int port = Configuration.Get<int>("port");
                string localIp = GetLocalIpAddress();

                _listener = new TcpListener(IPAddress.Any, port);
                _listener.Start();
                Configuration.Logger.LogInformation($"Server started at IP: {localIp}, Port: {port}");

                while (true)
                {
                    TcpClient client = await _listener.AcceptTcpClientAsync();
                    _ = Task.Run(() => HandleClientAsync(client));
                }
            }
            catch (SocketException)
            {
                Configuration.Logger.LogInformation("Server closed, exit connection loop.");
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError($"Server error.\n{ex.ToString()}");
            }
            finally
            {
                Cleanup();
            }
        }

        public void Close()
        {
            _listener?.Stop();
        }

        private void Cleanup()
        {
            try
            {
                lock (_clientLock)
                { 
                    foreach (var client in _connectedClients.Values)
                    {
                        client.Proxy?.CompleteExports();
                        client.Close();
                    }
                }
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError($"Error closing Server.\n{ex.ToString()}");
            }
        }

        private async Task HandleClientAsync(TcpClient tcp)
        {
            OBClient? client = null;
            Guid clientId = Guid.Empty;
            try
            {
                // Enable TCP Keep-Alive
                tcp.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.KeepAlive, true);

                NetworkStream stream = tcp.GetStream();
                clientId = await OBHandshake.ReadClientGuidExactAsync(stream);
                string guidStr = clientId.ToString("D");
                Configuration.Logger.LogInformation($"Client is trying to connect, Guid: {clientId}");

                // Check if the client ID is valid
                client = await Application.Current.Dispatcher.InvokeAsync(
                    () => GetOrCreateClient(clientId, guidStr, tcp, stream)).Task.ConfigureAwait(false);
                if (client != null)
                {
                    // Connection accepted
                    await OBHandshake.WriteAckAsync(stream, true); // Send acceptance response
                }
                else
                {
                    // Connection rejected
                    await OBHandshake.WriteAckAsync(stream, false); // Send rejection response
                    throw new Exception("Connection rejected: client id conflict or OBClient not created.");
                }

                await foreach (var message in OBTransportCodec.ReadEventsAsync(stream,
                    error => Configuration.Logger.LogWarning("OB {Code}: {Message}", error.Code, error.Message)))
                {
                    client.Proxy!.ParseGameEventTask(message);
                }
            }
            catch (IOException)
            {
                Configuration.Logger.LogInformation($"Disconnected from client.");
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError($"Unexpected error.\n{ex.ToString()}");
            }
            finally
            {
                CloseClient(client, clientId);
                tcp.Dispose();
            }
        }

        private OBClient? GetOrCreateClient(Guid clientId, string guidStr, TcpClient tcp, NetworkStream stream)
        {
            lock (_clientLock)
            {
                if (!_connectedClients.TryGetValue(clientId, out OBClient? client))
                {
                    client = new OBClient();
                    _connectedClients[clientId] = client;
                }

                if (client.Tcp != null)
                {
                    // Already connected
                    return null;
                }

                // Begin log scope
                if (client.Scope.Guid == Guid.Empty)
                {
                    client.Scope.Guid  = clientId;
                    client.Scope.Name  = guidStr.Substring(0, 4);
                    client.Scope.Color = LogHelper.GetAnsiColorFromGuid(clientId);
                }
                client.ScopeGuard = Configuration.Logger.BeginScope(client.Scope);
                client.Tcp        = tcp;
                client.Stream     = stream;

                // Process client info
                string dataPath = Path.Combine(Configuration.OBWorkingDir, guidStr);
                if (!Directory.Exists(dataPath))
                {
                    Directory.CreateDirectory(dataPath);
                }
                if (!ViewModel!.ClientInfos.TryGetValue(clientId, out ClientInfo? clientInfo))
                {
                    string clientName = Lang.Player + guidStr.Substring(0, 4);
                    string metaPath = Path.Combine(dataPath, "meta.json");
                    if (File.Exists(metaPath))
                    {
                        var meta = Configuration.LoadJObject(metaPath);
                        if (meta.TryGetValue("name", out JToken? nameToken) && nameToken.Type == JTokenType.String)
                        {
                            clientName = nameToken.ToString();
                        }
                    }
                    clientInfo = new ClientInfo(ViewModel!, clientName, guidStr);
                    ViewModel!.ClientInfos[clientId] = clientInfo;
                }
                client.Info = clientInfo;

                // Start GameWatcher proxy
                if (client.Proxy == null)
                {
                    Configuration.Logger.LogInformation($"Client connected.");
                    client.Proxy = new OBGameWatcherProxy(client.Scope, client.Info);
                }
                else
                {
                    Configuration.Logger.LogInformation($"Client reconnected.");
                }
                client.Info.Connected = true;
                return client;
            }
        }

        private void CloseClient(OBClient? client, Guid clientId)
        {
            if (client == null || clientId == Guid.Empty) return;
            lock (_clientLock)
            {
                if (!_connectedClients.TryGetValue(clientId, out client)) return;
                client.Close();
                var info = client.Info;
                Application.Current.Dispatcher.InvokeAsync(() =>
                {
                    if (info != null)
                    {
                        info.Connected = false;
                    }
                });
            }
        }

        private string GetLocalIpAddress()
        {
            var host = Dns.GetHostEntry(Dns.GetHostName());
            var localIp = host.AddressList.FirstOrDefault(ip => ip.AddressFamily == AddressFamily.InterNetwork);
            if (localIp == null)
            {
                Configuration.Logger.LogError("No IPv4 address found.");
                return "";
            }
            {
                return localIp.ToString();
            }
        }
    }
}
