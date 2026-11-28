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
    }
}
