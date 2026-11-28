using LumiTracker.Config;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Decks;
using LumiTracker.Core.Protocol;
using LumiTracker.Core.State;
using LumiTracker.Models;
using LumiTracker.ViewModels.Pages;
using Microsoft.Extensions.Logging;
using Newtonsoft.Json.Linq;

namespace LumiTracker.Services
{
    public sealed class MainMatchService : IDisposable
    {
        private readonly GameWatcher watcher;
        private readonly DeckViewModel decks;
        private readonly IDuelRecordSink records;
        private readonly object _saveLock = new();
        private Guid activeBuild;
        private Task pendingSave = Task.CompletedTask;
        public MatchEventCoordinator Coordinator { get; }

        public MainMatchService(GameWatcher watcher, DeckViewModel decks, IDeckSummaryProvider summaries, IDuelRecordSink records)
        {
            this.watcher = watcher;
            this.decks = decks;
            this.records = records;
            Coordinator = new MatchEventCoordinator(new MatchSessionState(Configuration.Constants), summaries);
            Coordinator.EventReceived += OnEvent;
            Coordinator.DeckMatched += OnDeckMatched;
            watcher.EventReceived += Coordinator.Process;
            watcher.SequenceGapDetected += OnSequenceGap;
            watcher.WindowWatcherStart += OnWatcherStart;
        }

        private void OnSequenceGap(ulong expected, ulong actual) => Coordinator.MarkTrackingIncomplete();

        private void OnWatcherStart(IntPtr hwnd)
        {
            activeBuild = Guid.Empty;
            Coordinator.Reset();
        }

        private void OnDeckMatched(DeckSummary match)
        {
            activeBuild = DeckCoreUtils.DeckBuildGuid(DeckCoreUtils.DecodeShareCode(match.ShareCode));
            Application.Current.Dispatcher.InvokeAsync(() =>
            {
                if (match.DeckIndex >= 0 && match.DeckIndex < decks.DeckItems.Count)
                {
                    decks.ActiveDeckIndex = match.DeckIndex;
                    decks.DeckItems[match.DeckIndex].Info.CurrentVersionIndex = match.VersionIndex;
                }
            });
        }

        private void OnEvent(GameEventMessage message)
        {
            Coordinator.State.TrackingIncomplete |= watcher.TrackingIncomplete;
            if ((message.Event >= EGameEvent.GameEventFirst && message.Event <= EGameEvent.GameEventLast)
                || message.Event is EGameEvent.MyCharacters or EGameEvent.OpCharacters or EGameEvent.InitialDeck)
            {
                watcher.EnqueueServerEvent(message);
            }
            if (message.Event == EGameEvent.GameStart)
            {
                activeBuild = Guid.Empty;
                Application.Current.Dispatcher.InvokeAsync(() => decks.ActiveDeckIndex = -1);
            }
            else if (message.Event == EGameEvent.GameOver && activeBuild != Guid.Empty)
            {
                Guid build = activeBuild;
                activeBuild = Guid.Empty;
                var record = JObject.FromObject(message.Data).ToObject<DuelRecordData>();
                if (record != null)
                {
                    lock (_saveLock)
                    {
                        pendingSave = SaveAfterAsync(pendingSave, build, record);
                    }
                }
            }
        }

        private async Task SaveAfterAsync(Task previous, Guid build, DuelRecordData record)
        {
            try
            {
                await previous.ConfigureAwait(false);
                await records.SaveAsync(build, record).ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "Failed to save duel record.");
            }
        }

        public Task FlushAsync()
        {
            lock (_saveLock)
            {
                return pendingSave;
            }
        }

        public void Dispose()
        {
            watcher.EventReceived -= Coordinator.Process;
            watcher.SequenceGapDetected -= OnSequenceGap;
            watcher.WindowWatcherStart -= OnWatcherStart;
            Coordinator.EventReceived -= OnEvent;
            Coordinator.DeckMatched -= OnDeckMatched;
        }
    }
}
