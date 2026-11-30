using LumiTracker.Config;
using LumiTracker.Core.Protocol;
using Microsoft.Extensions.Logging;
using System.IO;
using System.Net.Sockets;
using System.Threading.Channels;
using System.Diagnostics;

namespace LumiTracker.Core.Protocol
{
    public delegate void OnServerDisconnectedCallback();

    public sealed class OBClientService
    {
        private readonly string host;
        private readonly int port;
        private readonly CancellationTokenSource lifetime = new();
        private readonly Channel<GameEventMessage> outbound = Channel.CreateBounded<GameEventMessage>(
            new BoundedChannelOptions(512) { SingleReader = true, FullMode = BoundedChannelFullMode.Wait });
        private TcpClient? client;
        private NetworkStream? stream;
        private Task? writer;
        private Task? monitor;
        private int closed;
        private int completing;
        private int outboundDrained;
        public event OnServerDisconnectedCallback? ServerDisconnected;

        public OBClientService(string host, int port)
        {
            this.host = host;
            this.port = port;
        }

        public async Task<bool> ConnectAsync()
        {
            if (Volatile.Read(ref closed) != 0 || Volatile.Read(ref completing) != 0) return false;
            try
            {
                client = new TcpClient { NoDelay = true };
                using var timeout = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
                timeout.CancelAfter(TimeSpan.FromSeconds(5));
                await client.ConnectAsync(host, port, timeout.Token).ConfigureAwait(false);
                stream = client.GetStream();
                await OBHandshake.WriteClientGuidAsync(stream, Configuration.GetOrCreateGuid(out _), timeout.Token).ConfigureAwait(false);
                if (!await OBHandshake.ReadAckAsync(stream, ct: timeout.Token).ConfigureAwait(false)
                    || Volatile.Read(ref closed) != 0 || Volatile.Read(ref completing) != 0)
                {
                    Close();
                    return false;
                }
                writer = WriteAsync();
                monitor = CheckConnectionStatusAsync();
                return Connected();
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "OB connection failed.");
                client?.Dispose();
                Close();
                return false;
            }
        }

        public void Enqueue(GameEventMessage message)
        {
            if (!Connected())
            {
                return;
            }
            if (!outbound.Writer.TryWrite(message.Snapshot()))
            {
                Configuration.Logger.LogError("OB outbound QUEUE_OVERFLOW; connection closed to avoid incomplete tracking.");
                Close();
            }
        }

        public Task SendMessageAsync(GameEventMessage message)
        {
            Enqueue(message);
            return Task.CompletedTask;
        }

        private async Task WriteAsync()
        {
            try
            {
                await foreach (var message in outbound.Reader.ReadAllAsync(lifetime.Token).ConfigureAwait(false))
                {
                    await OBTransportCodec.WriteEventAsync(stream!, message, lifetime.Token).ConfigureAwait(false);
                }
                Volatile.Write(ref outboundDrained, 1);
            }
            catch (OperationCanceledException) when (lifetime.IsCancellationRequested)
            {
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "OB writer failed.");
            }
            finally
            {
                Close();
            }
        }

        public async Task CheckConnectionStatusAsync()
        {
            try
            {
                byte[] buffer = new byte[1];
                while (await stream!.ReadAsync(buffer, lifetime.Token).ConfigureAwait(false) != 0)
                {
                }
            }
            catch (Exception ex) when (ex is IOException or OperationCanceledException or ObjectDisposedException)
            {
                Configuration.Logger.LogDebug(ex, "OB connection ended.");
            }
            finally
            {
                Close();
            }
        }

        public bool Connected() => Volatile.Read(ref closed) == 0 && Volatile.Read(ref completing) == 0
            && stream != null && client?.Connected == true;

        public async Task<bool> CloseGracefullyAsync(TimeSpan timeout)
        {
            var elapsed = Stopwatch.StartNew();
            TimeSpan Remaining() => TimeSpan.FromMilliseconds(Math.Max(0, (timeout - elapsed.Elapsed).TotalMilliseconds));
            Interlocked.Exchange(ref completing, 1);
            outbound.Writer.TryComplete();
            try
            {
                if (writer != null)
                {
                    await writer.WaitAsync(Remaining()).ConfigureAwait(false);
                }
                if (Volatile.Read(ref outboundDrained) == 0)
                {
                    Configuration.Logger.LogWarning("OB connection closed before orderly outbound drain completed.");
                    return false;
                }
                return true;
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogWarning(ex, "OB outbound drain failed or exceeded the shutdown budget.");
                return false;
            }
            finally
            {
                // A completed write confirms transport handoff, not remote application receipt.
                Close();
                if (monitor != null)
                {
                    try
                    {
                        await monitor.WaitAsync(Remaining()).ConfigureAwait(false);
                    }
                    catch (Exception ex)
                    {
                        Configuration.Logger.LogDebug(ex, "OB monitor did not finish within the shutdown budget.");
                    }
                }
            }
        }

        public void Close(bool fromCheckTask = false)
        {
            if (Interlocked.Exchange(ref closed, 1) != 0)
            {
                return;
            }
            outbound.Writer.TryComplete();
            lifetime.Cancel();
            client?.Dispose();
            try
            {
                ServerDisconnected?.Invoke();
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "OB disconnect callback failed.");
            }
        }
    }
}
