using LumiTracker.Config;
using Newtonsoft.Json;
using Newtonsoft.Json.Converters;
using Newtonsoft.Json.Linq;

namespace LumiTracker.Core.Protocol
{
    public static class ProtocolConstants
    {
        public const int MaxFrameBytes = 65536;
        public const int ProtocolVersion = 1;
    }

    public static class ProtocolErrorCodes
    {
        public const string InvalidFrame = "INVALID_FRAME";
        public const string FrameTooLarge = "FRAME_TOO_LARGE";
        public const string InvalidUtf8 = "INVALID_UTF8";
        public const string UnsupportedVersion = "UNSUPPORTED_VERSION";
        public const string StaleSession = "STALE_SESSION";
        public const string SeqGap = "SEQ_GAP";
        public const string UnknownCommand = "UNKNOWN_COMMAND";
        public const string InvalidState = "INVALID_STATE";
        public const string QueueOverflow = "QUEUE_OVERFLOW";
        public const string InternalError = "INTERNAL_ERROR";
    }

    public sealed record ProtocolError(
        [property: JsonProperty("code")] string Code,
        [property: JsonProperty("message")] string Message);

    public class GameEventMessage
    {
        [JsonProperty("type")]
        [JsonConverter(typeof(StringEnumConverter))]
        public EGameEvent Event { get; set; } = EGameEvent.Invalid;

        [JsonExtensionData]
        public Dictionary<string, JToken> Data { get; set; } = [];

        public GameEventMessage Snapshot() => new()
        {
            Event = Event,
            Data = Data.ToDictionary(x => x.Key, x => x.Value.DeepClone()),
        };
    }

    public sealed class ProtocolEnvelope
    {
        [JsonProperty("protocol_version", Required = Required.Always)]
        public int ProtocolVersion { get; set; } = ProtocolConstants.ProtocolVersion;
        [JsonProperty("session_id", Required = Required.Always)]
        public string SessionId { get; set; } = "";
        [JsonProperty("kind", Required = Required.Always)]
        public string Kind { get; set; } = "";
        [JsonProperty("seq", NullValueHandling = NullValueHandling.Ignore)]
        public ulong? Seq { get; set; }
        [JsonProperty("request_id", NullValueHandling = NullValueHandling.Ignore)]
        public string? RequestId { get; set; }
        [JsonProperty("ts_ms", Required = Required.Always)]
        public long TimestampMs { get; set; }
        [JsonProperty("payload", Required = Required.Always)]
        public JObject Payload { get; set; } = new();
        [JsonProperty("error", NullValueHandling = NullValueHandling.Ignore)]
        public ProtocolError? Error { get; set; }
    }

    public sealed class ReadyPayload
    {
        [JsonProperty("event")] public string Event { get; set; } = "ready";
        [JsonProperty("port")] public int Port { get; set; }
        [JsonProperty("mode")] public string Mode { get; set; } = "live";
        [JsonProperty("capabilities")] public string[] Capabilities { get; set; } = [];
    }

    public sealed class CommandPayload
    {
        [JsonProperty("name")] public string Name { get; set; } = "";
        [JsonProperty("args")] public JObject Args { get; set; } = new();
    }

    public sealed class AckPayload
    {
        [JsonProperty("command")] public string Command { get; set; } = "";
        [JsonProperty("stage")] public string Stage { get; set; } = "";
        [JsonProperty("ok")] public bool Ok { get; set; }
        [JsonProperty("state")] public string State { get; set; } = "";
        [JsonProperty("mode")] public string Mode { get; set; } = "";
        [JsonProperty("last_frame")] public long LastFrame { get; set; }
        [JsonProperty("duplicate")] public bool Duplicate { get; set; }
        [JsonProperty("status", NullValueHandling = NullValueHandling.Ignore)]
        public JObject? Status { get; set; }
        [JsonIgnore] public ProtocolError? Error { get; set; }
        [JsonExtensionData] public Dictionary<string, JToken> Extra { get; set; } = [];
    }

    public sealed class InitConfig
    {
        [JsonProperty("protocol_version")] public int ProtocolVersion { get; set; } = 1;
        [JsonProperty("session_id")] public string SessionId { get; set; } = "";
        [JsonProperty("hwnd")] public long Hwnd { get; set; }
        [JsonProperty("client_type")] public string ClientType { get; set; } = "";
        [JsonProperty("capture_type")] public string CaptureType { get; set; } = "";
        [JsonProperty("can_hide_border")] public int CanHideBorder { get; set; }
        [JsonProperty("port")] public int Port { get; set; }
        [JsonProperty("log_dir")] public string LogDir { get; set; } = "";
        [JsonProperty("test_on_resize")] public int TestOnResize { get; set; }
        [JsonProperty("user_config_path")] public string UserConfigPath { get; set; } = "";
        [JsonProperty("session_mode")] public string SessionMode { get; set; } = "live";
        [JsonProperty("log_interval", NullValueHandling = NullValueHandling.Ignore)]
        public float? LogInterval { get; set; }
    }
}
