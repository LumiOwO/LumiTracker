using LumiTracker.Config;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Protocol;
using Newtonsoft.Json.Linq;

namespace LumiTracker.Core.State
{
    public sealed class MatchEventCoordinator(MatchSessionState state, IDeckSummaryProvider? decks = null) : IGameEventSource
    {
        private readonly object gate = new();
        private readonly Queue<GameEventMessage> pending = [];
        private bool processing;
        public MatchSessionState State { get; } = state;
        public event Action<GameEventMessage>? EventReceived;
        public event Action<DeckSummary>? DeckMatched;

        public IDisposable ObserveIntegrity(ITrackingIntegritySource source)
        {
            ArgumentNullException.ThrowIfNull(source);
            return new IntegritySubscription(source, this);
        }

        public void Reset()
        {
            lock (gate)
            {
                State.Reset(false);
            }
        }

        public void MarkTrackingIncomplete()
        {
            lock (gate)
            {
                State.TrackingIncomplete = true;
            }
        }

        public void Process(GameEventMessage message)
        {
            lock (gate)
            {
                pending.Enqueue(message.Snapshot());
                if (processing)
                {
                    return;
                }
                processing = true;
                try
                {
                    while (pending.TryDequeue(out var next))
                    {
                        Publish(next);
                        if (next.Event == EGameEvent.MyCharacters && !State.InitialDeckApplied)
                        {
                            var match = decks?.GetSnapshot().Match(State.MyCharacters);
                            if (match != null)
                            {
                                Publish(new GameEventMessage
                                {
                                    Event = EGameEvent.InitialDeck,
                                    Data = new()
                                    {
                                        ["sharecode"] = match.ShareCode,
                                        ["cards"] = JArray.FromObject(match.ActionCards),
                                    },
                                });
                                DeckMatched?.Invoke(match);
                            }
                        }
                    }
                }
                finally
                {
                    processing = false;
                }
            }
        }

        private void Publish(GameEventMessage message)
        {
            State.Apply(message);
            EventReceived?.Invoke(message);
        }

        private sealed class IntegritySubscription : IDisposable
        {
            private readonly ITrackingIntegritySource source;
            private readonly MatchEventCoordinator coordinator;
            private int disposed;

            public IntegritySubscription(ITrackingIntegritySource source, MatchEventCoordinator coordinator)
            {
                this.source = source;
                this.coordinator = coordinator;
                source.SequenceGapDetected += OnSequenceGap;
                source.TrackingIncompleteDetected += OnTrackingIncomplete;
            }

            private void OnSequenceGap(ulong expected, ulong actual) => coordinator.MarkTrackingIncomplete();

            private void OnTrackingIncomplete() => coordinator.MarkTrackingIncomplete();

            public void Dispose()
            {
                if (Interlocked.Exchange(ref disposed, 1) != 0)
                {
                    return;
                }
                source.SequenceGapDetected -= OnSequenceGap;
                source.TrackingIncompleteDetected -= OnTrackingIncomplete;
            }
        }
    }
}
