using LumiTracker.Config;
using Newtonsoft.Json;
using System.Runtime.CompilerServices;
using System.Text;

namespace LumiTracker.Core.Protocol
{
    public static class OBHandshake
    {
        public static async Task WriteClientGuidAsync(Stream stream, Guid guid, CancellationToken ct = default)
        {
            await stream.WriteAsync(Encoding.UTF8.GetBytes(guid.ToString("D")), ct).ConfigureAwait(false);
        }

        public static async Task<Guid> ReadClientGuidExactAsync(Stream stream, TimeSpan? timeout = null, CancellationToken ct = default)
        {
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
            deadline.CancelAfter(timeout ?? TimeSpan.FromSeconds(5));
            byte[] bytes = new byte[36];
            await stream.ReadExactlyAsync(bytes, deadline.Token).ConfigureAwait(false);
            if (!Guid.TryParseExact(Encoding.ASCII.GetString(bytes), "D", out Guid guid))
            {
                throw new InvalidDataException("Invalid client GUID.");
            }
            return guid;
        }

        public static async Task WriteAckAsync(Stream stream, bool accepted, CancellationToken ct = default)
        {
            await stream.WriteAsync(new byte[] { accepted ? (byte)1 : (byte)0 }, ct).ConfigureAwait(false);
        }

        public static async Task<bool> ReadAckAsync(Stream stream, TimeSpan? timeout = null, CancellationToken ct = default)
        {
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
            deadline.CancelAfter(timeout ?? TimeSpan.FromSeconds(5));
            byte[] bytes = new byte[1];
            await stream.ReadExactlyAsync(bytes, deadline.Token).ConfigureAwait(false);
            return bytes[0] == 1;
        }
    }

    public static class OBTransportCodec
    {
        public static async Task WriteEventAsync(Stream stream, GameEventMessage message, CancellationToken ct = default)
        {
            await stream.WriteAsync(EnvelopeCodec.EncodeLine(message), ct).ConfigureAwait(false);
        }

        public static async IAsyncEnumerable<GameEventMessage> ReadEventsAsync(Stream stream,
            Action<ProtocolError>? onError = null, [EnumeratorCancellation] CancellationToken ct = default)
        {
            await foreach (var frame in new FramedNdjsonReader().ReadAsync(stream, ct).ConfigureAwait(false))
            {
                if (frame.Error != null)
                {
                    onError?.Invoke(frame.Error);
                    continue;
                }
                GameEventMessage? message;
                try
                {
                    message = JsonConvert.DeserializeObject<GameEventMessage>(frame.Line!);
                    if (message == null || message.Event == EGameEvent.Invalid)
                    {
                        throw new JsonException("Invalid game event.");
                    }
                }
                catch (JsonException ex)
                {
                    onError?.Invoke(new(ProtocolErrorCodes.InvalidFrame, ex.Message));
                    continue;
                }
                yield return message;
            }
        }
    }
}
