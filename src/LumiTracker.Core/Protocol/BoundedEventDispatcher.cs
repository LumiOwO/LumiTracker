using System.Threading.Channels;

namespace LumiTracker.Core.Protocol
{
    public sealed class BoundedEventDispatcher : IDisposable
    {
        private long droppedTelemetry;
        private long droppedDiagnostics;
        private readonly Channel<ProtocolEnvelope> gameplay;
        private readonly Channel<ProtocolEnvelope> disposable;
        public ChannelReader<ProtocolEnvelope> Gameplay => gameplay.Reader;
        public ChannelReader<ProtocolEnvelope> Telemetry => disposable.Reader;
        public long DroppedTelemetryCount => Interlocked.Read(ref droppedTelemetry);
        public long DroppedDiagnosticCount => Interlocked.Read(ref droppedDiagnostics);
        public TimeSpan OverflowTimeout { get; init; } = TimeSpan.FromSeconds(2);

        public BoundedEventDispatcher(int gameplayCapacity = 512, int telemetryCapacity = 256)
        {
            gameplay = Channel.CreateBounded<ProtocolEnvelope>(new BoundedChannelOptions(gameplayCapacity)
            {
                FullMode = BoundedChannelFullMode.Wait,
                SingleReader = true,
            });
            disposable = Channel.CreateBounded<ProtocolEnvelope>(new BoundedChannelOptions(telemetryCapacity)
            {
                FullMode = BoundedChannelFullMode.DropOldest,
                SingleReader = true,
            }, item =>
            {
                if (item.Kind == "telemetry")
                {
                    Interlocked.Increment(ref droppedTelemetry);
                }
                else
                {
                    Interlocked.Increment(ref droppedDiagnostics);
                }
            });
        }

        public async ValueTask DispatchAsync(ProtocolEnvelope envelope, CancellationToken ct = default)
        {
            if (envelope.Kind is "telemetry" or "diagnostic")
            {
                await disposable.Writer.WriteAsync(envelope, ct).ConfigureAwait(false);
                return;
            }
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
            timeout.CancelAfter(OverflowTimeout);
            try
            {
                await gameplay.Writer.WriteAsync(envelope, timeout.Token).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (!ct.IsCancellationRequested)
            {
                var fault = new IOException(ProtocolErrorCodes.QueueOverflow);
                gameplay.Writer.TryComplete(fault);
                throw fault;
            }
        }

        public void Dispose()
        {
            gameplay.Writer.TryComplete();
            disposable.Writer.TryComplete();
        }
    }
}
