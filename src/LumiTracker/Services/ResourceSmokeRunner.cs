using System.IO;
using LumiTracker.Config;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Decks;
using LumiTracker.Core.Protocol;
using LumiTracker.Models;
using LumiTracker.ViewModels.Pages;
using LumiTracker.ViewModels.Windows;
using LumiTracker.Watcher;
using Microsoft.Extensions.Logging;
using Newtonsoft.Json.Linq;

namespace LumiTracker.Services
{
    internal static class ResourceSmokeRunner
    {
        public static async Task<int> RunAsync(App app)
        {
            int exitCode = 0;
            try
            {
                LumiTracker.UI.ResourceSmoke.Verify();
                await LumiTracker.UI.ResourceSmoke.VerifyPresentationAsync();
                await VerifyWatcherShutdownAsync();
                _ = App.GetService<DeckWindowViewModel>() ?? throw new InvalidOperationException("Missing overlay registration.");
                _ = App.GetService<CanvasWindowViewModel>() ?? throw new InvalidOperationException("Missing canvas registration.");
                if (app.Resources == null || !app.Resources.MergedDictionaries.Any(d => d is Wpf.Ui.Markup.ThemesDictionary)
                    || !app.Resources.MergedDictionaries.Any(d => d is Wpf.Ui.Markup.ControlsDictionary)
                    || app.TryFindResource("ExpandCollapseToggleButtonStyle") is not Style)
                {
                    throw new InvalidOperationException("WPF-UI resources are missing.");
                }
                if (app.TryFindResource("CustomExpandCollapseToggleButtonStyle") is not Style)
                {
                    throw new InvalidOperationException("Application style is missing.");
                }
                var constants = Configuration.Constants;
                if (string.IsNullOrEmpty(Lang.ResourceManager.GetString("UnknownCard"))
                    || string.IsNullOrEmpty(constants.UpdateFeeds.ReleaseMetaUrl)
                    || string.IsNullOrEmpty(constants.UpdateFeeds.ReleasePackagesUrl)
                    || string.IsNullOrEmpty(constants.UpdateFeeds.BetaMetaUrl)
                    || string.IsNullOrEmpty(constants.UpdateFeeds.BetaPackagesUrl)
                    || string.IsNullOrEmpty(constants.UpdateFeeds.GhproxyUrl)
                    || string.IsNullOrEmpty(constants.UpdateFeeds.DownloadTestMd5)
                    || string.IsNullOrEmpty(constants.NoticesUrl) || constants.TrackedCards.Count == 0)
                {
                    throw new InvalidOperationException("Localization or shared constants are missing.");
                }
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "Resource smoke failed.");
                exitCode = 1;
            }
            return exitCode;
        }

        private static async Task VerifyWatcherShutdownAsync()
        {
            static void Require(bool condition, string message)
            {
                if (!condition)
                {
                    throw new InvalidOperationException(message);
                }
            }

            var deckView = App.GetService<DeckViewModel>() ?? throw new InvalidOperationException("Missing deck service.");
            var cards = new[] { 0, 1, 2 }.Concat(Enumerable.Range(0, 30)).ToArray();
            string shareCode = DeckCoreUtils.EncodeShareCode(cards);
            Guid build = DeckCoreUtils.DeckBuildGuid(DeckCoreUtils.DecodeShareCode(shareCode));
            Require(build != Guid.Empty, "Shutdown smoke deck was invalid.");
            var summaries = new ShutdownSmokeDecks(new DeckSummary(cards.Take(3), cards.Skip(3), shareCode));
            foreach (bool failDisposal in new[] { false, true })
            {
                var backend = new ShutdownSmokeBackend { FailDisposal = failDisposal };
                var watcher = new GameWatcher(() => new DirectProcessWatcher(() => backend));
                var started = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
                var records = new ShutdownSmokeRecords();
                using var service = new MainMatchService(watcher, deckView, summaries, records);
                watcher.WindowWatcherStart += _ => started.TrySetResult();
                try
                {
                    watcher.Start(EClientType.YuanShen, ECaptureType.WindowsCapture);
                    await started.Task.WaitAsync(TimeSpan.FromSeconds(3));
                    backend.Emit(new JObject { ["type"] = "GameStart" });
                    backend.Emit(new JObject { ["type"] = "MyCharacters", ["cards"] = new JArray(0, 1, 2) });
                    Task close = watcher.CloseAsync();
                    Require(ReferenceEquals(close, watcher.CloseAsync()), "Repeated close started a second shutdown.");
                    await close.WaitAsync(TimeSpan.FromSeconds(8));
                    await records.Started.Task.WaitAsync(TimeSpan.FromSeconds(1));
                    Require(!service.FlushAsync().IsCompleted, "Shutdown smoke did not exercise pending persistence.");
                    records.Release.TrySetResult();
                    await service.FlushAsync().WaitAsync(TimeSpan.FromSeconds(3));
                    Require(records.Count == 1 && records.Build == build, "Final GameOver was not saved exactly once.");
                    Require(!failDisposal || service.Coordinator.State.TrackingIncomplete,
                        "Shutdown integrity failure did not reach the match service.");
                }
                finally
                {
                    records.Release.TrySetResult();
                    backend.Kill();
                    await watcher.CloseAsync();
                }
            }

            var retired = new ShutdownSmokeBackend();
            var replacement = new ShutdownSmokeBackend();
            int created = 0;
            var switching = new GameWatcher(() => new DirectProcessWatcher(() =>
                Interlocked.Increment(ref created) == 1 ? retired : replacement));
            var firstStart = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            switching.WindowWatcherStart += _ => firstStart.TrySetResult();
            int forwardedEnds = 0;
            switching.EventReceived += message =>
            {
                if (message.Event == EGameEvent.GameOver)
                {
                    Interlocked.Increment(ref forwardedEnds);
                }
            };
            try
            {
                switching.Start(EClientType.YuanShen, ECaptureType.WindowsCapture);
                await firstStart.Task.WaitAsync(TimeSpan.FromSeconds(3));
                switching.ChangeGameClient(EClientType.Global, ECaptureType.BitBlt);
                await retired.Disposed.Task.WaitAsync(TimeSpan.FromSeconds(3));
                Require(Volatile.Read(ref forwardedEnds) == 0, "Retired client forwarded GameOver into its replacement.");
            }
            finally
            {
                await switching.CloseAsync();
            }

            foreach (bool duringStartup in new[] { false, true })
            {
                var blocked = new ShutdownSmokeBackend { BlockStartup = duringStartup, BlockDisposal = !duringStartup };
                var watcher = new GameWatcher(() => new DirectProcessWatcher(() => blocked));
                try
                {
                    watcher.Start(EClientType.YuanShen, ECaptureType.WindowsCapture);
                    await blocked.StartEntered.Task.WaitAsync(TimeSpan.FromSeconds(3));
                    await watcher.CloseAsync(TimeSpan.FromMilliseconds(250)).WaitAsync(TimeSpan.FromSeconds(2));
                    Require(blocked.Killed && watcher.TrackingIncomplete, "Forced shutdown did not report incomplete tracking.");
                    await blocked.Disposed.Task.WaitAsync(TimeSpan.FromSeconds(1));
                }
                finally
                {
                    blocked.Kill();
                    await watcher.CloseAsync();
                }
            }

            var idle = new GameWatcher();
            await idle.CloseAsync();
            await idle.CloseAsync();
        }

        private sealed class DirectProcessWatcher(Func<IBackend> backendFactory) : ProcessWatcher(backendFactory)
        {
            protected override Task RunWatcherAsync(CaptureInfo info) => RunBackend(info, 10);
        }

        private sealed class ShutdownSmokeDecks(DeckSummary deck) : IDeckSummaryProvider
        {
            public DeckSummarySnapshot GetSnapshot() => new([deck]);
        }

        private sealed class ShutdownSmokeRecords : IDuelRecordSink
        {
            public TaskCompletionSource Started { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
            public TaskCompletionSource Release { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
            public int Count { get; private set; }
            public Guid Build { get; private set; }

            public async Task SaveAsync(Guid buildId, DuelRecordData record, CancellationToken ct = default)
            {
                Started.TrySetResult();
                await Release.Task.WaitAsync(ct).ConfigureAwait(false);
                Build = buildId;
                Count++;
            }
        }

        private sealed class ShutdownSmokeBackend : IBackend, IAsyncDisposable
        {
            public event OnMessageReceivedCallback? MessageReceived;
            public TaskCompletionSource StartEntered { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
            public TaskCompletionSource Disposed { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
            private readonly TaskCompletionSource release = new(TaskCreationOptions.RunContinuationsAsynchronously);
            private int killed;
            public bool Killed => Volatile.Read(ref killed) != 0;
            public bool FailDisposal { get; init; }
            public bool BlockStartup { get; init; }
            public bool BlockDisposal { get; init; }

            public bool Init(CaptureInfo info) => true;

            public async Task<bool> StartAsync()
            {
                StartEntered.TrySetResult();
                if (BlockStartup)
                {
                    await release.Task.ConfigureAwait(false);
                }
                return !Killed;
            }

            public bool HasExited() => Killed || Disposed.Task.IsCompleted;

            public Task Send(object message) => Task.CompletedTask;

            public void Kill()
            {
                Interlocked.Exchange(ref killed, 1);
                release.TrySetResult();
            }

            public void Emit(JObject data) => MessageReceived?.Invoke(new JObject { ["level"] = "INFO", ["data"] = data }, null);

            public async ValueTask DisposeAsync()
            {
                if (BlockDisposal)
                {
                    await release.Task.ConfigureAwait(false);
                }
                Emit(JObject.Parse("""{"type":"GameOver","win":true,"duration":90.5,"rounds":1,"endtime":"2026/01/02 03:04:05","op":[3,4,5],"starting_hand":[10,11,12,13,14],"starts_first":true}"""));
                Disposed.TrySetResult();
                if (FailDisposal)
                {
                    throw new IOException("Injected shutdown disposal failure.");
                }
            }
        }
    }
}
