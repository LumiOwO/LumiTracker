using LumiTracker.Core.Decks;
using LumiTracker.Core.Protocol;
using Newtonsoft.Json.Linq;

namespace LumiTracker.Core.Abstractions
{
    public interface IBackendTransport
    {
        Task<AckPayload> SendCommandAsync(string commandName, JObject? args = null, string? requestId = null, CancellationToken ct = default);
    }

    public interface IRecognitionBackend : IBackendTransport, IAsyncDisposable
    {
        Task<bool> StartAsync(CancellationToken ct);
        Task StopAsync(CancellationToken ct = default);
        event Action<ulong, ulong>? SequenceGapDetected;
    }

    public interface IGameEventSource
    {
        event Action<GameEventMessage>? EventReceived;
    }

    public interface ITrackingIntegritySource
    {
        event Action<ulong, ulong>? SequenceGapDetected;
        event Action? TrackingIncompleteDetected;
    }

    public interface IInitialDeckSender
    {
        void SendInitialDeck(GameEventMessage message);
    }

    public interface IDeckSummaryProvider
    {
        DeckSummarySnapshot GetSnapshot();
    }

    public interface IDuelRecordSink
    {
        Task SaveAsync(Guid buildId, DuelRecordData record, CancellationToken ct = default);
    }

    public sealed class DeckSummary
    {
        public IReadOnlyList<int> Characters { get; }
        public IReadOnlyList<int> ActionCards { get; }
        public string ShareCode { get; }
        public string? Name { get; }
        public int DeckIndex { get; }
        public int VersionIndex { get; }
        public DateTime LastModified { get; }

        public DeckSummary(IEnumerable<int> characters, IEnumerable<int> actionCards, string shareCode,
            string? name = null, int deckIndex = -1, int versionIndex = 0, DateTime lastModified = default)
        {
            Characters = Array.AsReadOnly(characters.ToArray());
            ActionCards = Array.AsReadOnly(actionCards.ToArray());
            ShareCode = shareCode;
            Name = name;
            DeckIndex = deckIndex;
            VersionIndex = versionIndex;
            LastModified = lastModified;
        }
    }

    public sealed class DeckSummarySnapshot
    {
        public static DeckSummarySnapshot Empty { get; } = new([]);
        public IReadOnlyList<DeckSummary> Decks { get; }
        public DeckSummarySnapshot(IEnumerable<DeckSummary> decks)
        {
            Decks = Array.AsReadOnly(decks.ToArray());
        }

        public DeckSummary? Match(IReadOnlyList<int> characters)
        {
            string key = DeckCoreUtils.CharacterIdsToKey(characters.ToList());
            if (key == DeckCoreUtils.UnknownCharactersKey)
            {
                return null;
            }
            return Decks.Where(x => x.Characters.SequenceEqual(characters))
                .OrderByDescending(x => x.LastModified)
                .FirstOrDefault();
        }
    }

    public sealed record CapturedFrameInfo(long FrameIndex, long TimestampMs, int Width, int Height, string? FileName = null);
    public sealed record CaptureRequest(long WindowHandle, string ClientType, string CaptureType);
}
