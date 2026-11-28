using System.Runtime.CompilerServices;
using System.Text;

namespace LumiTracker.Core.Protocol
{
    public sealed record FramedLine(string? Line, ProtocolError? Error);

    public sealed class FramedNdjsonReader
    {
        private readonly byte[] buffer = new byte[ProtocolConstants.MaxFrameBytes];
        private readonly Decoder decoder = new UTF8Encoding(false, true).GetDecoder();
        private int count;
        private bool discarding;

        public IReadOnlyList<FramedLine> Feed(ReadOnlySpan<byte> chunk)
        {
            var result = new List<FramedLine>();
            foreach (byte value in chunk)
            {
                if (value == 10)
                {
                    if (!discarding)
                    {
                        int length = count > 0 && buffer[count - 1] == 13 ? count - 1 : count;
                        try
                        {
                            decoder.Reset();
                            char[] chars = new char[length];
                            int written = decoder.GetChars(buffer, 0, length, chars, 0, flush: true);
                            result.Add(new(new string(chars, 0, written), null));
                        }
                        catch (DecoderFallbackException)
                        {
                            result.Add(new(null, new(ProtocolErrorCodes.InvalidUtf8, "Invalid UTF-8 line.")));
                        }
                    }
                    count = 0;
                    discarding = false;
                    decoder.Reset();
                }
                else if (!discarding)
                {
                    if (count == buffer.Length)
                    {
                        count = 0;
                        discarding = true;
                        result.Add(new(null, new(ProtocolErrorCodes.FrameTooLarge, "Frame exceeds byte limit.")));
                    }
                    else
                    {
                        buffer[count++] = value;
                    }
                }
            }
            return result;
        }

        public async IAsyncEnumerable<FramedLine> ReadAsync(Stream stream,
            [EnumeratorCancellation] CancellationToken cancellationToken = default)
        {
            byte[] chunk = new byte[4096];
            int read;
            while ((read = await stream.ReadAsync(chunk, cancellationToken).ConfigureAwait(false)) != 0)
            {
                foreach (var line in Feed(chunk.AsSpan(0, read)))
                {
                    yield return line;
                }
            }
            if (count != 0)
            {
                count = 0;
                yield return new(null, new(ProtocolErrorCodes.InvalidFrame, "Truncated frame at EOF."));
            }
        }
    }
}
