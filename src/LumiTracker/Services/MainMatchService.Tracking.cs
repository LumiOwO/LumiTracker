using LumiTracker.Core.State;
using LumiTracker.Watcher;

namespace LumiTracker.Services
{
    public sealed partial class MainMatchService
    {
        internal static IDisposable ObserveTrackingIntegrity(GameEventHook watcher, MatchEventCoordinator coordinator)
        {
            return new TrackingSubscription(watcher, coordinator);
        }

        private sealed class TrackingSubscription : IDisposable
        {
            private readonly GameEventHook watcher;
            private readonly MatchEventCoordinator coordinator;

            public TrackingSubscription(GameEventHook watcher, MatchEventCoordinator coordinator)
            {
                this.watcher = watcher;
                this.coordinator = coordinator;
                watcher.SequenceGapDetected += OnSequenceGap;
                watcher.TrackingIncompleteDetected += coordinator.MarkTrackingIncomplete;
            }

            private void OnSequenceGap(ulong expected, ulong actual) => coordinator.MarkTrackingIncomplete();

            public void Dispose()
            {
                watcher.SequenceGapDetected -= OnSequenceGap;
                watcher.TrackingIncompleteDetected -= coordinator.MarkTrackingIncomplete;
            }
        }
    }
}
