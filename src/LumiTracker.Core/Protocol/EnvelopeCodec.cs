using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System.Text;

namespace LumiTracker.Core.Protocol
{
    public static class EnvelopeCodec
    {
        public static bool TryDecode(string line, out ProtocolEnvelope? envelope, out ProtocolError? error)
        {
            envelope = null;
            error = null;
            try
            {
                var obj = JObject.Parse(line);
                foreach (string field in new[] { "protocol_version", "ts_ms" })
                {
                    if (obj[field]?.Type != JTokenType.Integer)
                    {
                        throw new JsonException("Expected integer: " + field);
                    }
                }
                if (obj["payload"] is not JObject || obj["session_id"]?.Type != JTokenType.String
                    || obj["kind"]?.Type != JTokenType.String)
                {
                    throw new JsonException("Invalid envelope fields.");
                }
                envelope = obj.ToObject<ProtocolEnvelope>()!;
                if (!Guid.TryParse(envelope.SessionId, out _) || envelope.TimestampMs < 0
                    || !new[] { "command", "ack", "event", "telemetry", "diagnostic", "lifecycle" }.Contains(envelope.Kind)
                    || (envelope.Kind != "command" && (obj["seq"]?.Type != JTokenType.Integer || envelope.Seq is null or 0))
                    || (envelope.Kind is "command" or "ack" && string.IsNullOrWhiteSpace(envelope.RequestId)))
                {
                    throw new JsonException("Missing or invalid envelope fields.");
                }
                if (envelope.ProtocolVersion != ProtocolConstants.ProtocolVersion)
                {
                    error = new(ProtocolErrorCodes.UnsupportedVersion, "Unsupported protocol version.");
                    envelope = null;
                    return false;
                }
                return true;
            }
            catch (Exception ex) when (ex is JsonException or ArgumentException or OverflowException or FormatException)
            {
                envelope = null;
                error = new(ProtocolErrorCodes.InvalidFrame, ex.Message);
                return false;
            }
        }

        public static byte[] Encode(ProtocolEnvelope envelope) => EncodeLine(envelope);

        internal static byte[] EncodeLine(object value)
        {
            string json = JsonConvert.SerializeObject(value, Formatting.None);
            byte[] bytes = Encoding.UTF8.GetBytes(json + "\n");
            if (bytes.Length - 1 > ProtocolConstants.MaxFrameBytes)
            {
                throw new InvalidDataException(ProtocolErrorCodes.FrameTooLarge);
            }
            return bytes;
        }
    }
}
