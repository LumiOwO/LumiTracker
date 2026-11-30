using LumiTracker.Services;
using LumiTracker.ViewModels.Pages;
using LumiTracker.ViewModels.Windows;
using LumiTracker.Views.Pages;
using LumiTracker.Views.Windows;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using System.IO;
using System.Reflection;
using System.Windows.Threading;
using System.Windows.Media;
using Wpf.Ui;

using Microsoft.Extensions.Logging;
using LumiTracker.Config;
using LumiTracker.Models;
using Wpf.Ui.Appearance;
using Microsoft.Win32;
using System.Diagnostics;
using LumiTracker.Watcher;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Decks;
using LumiTracker.Core.State;
using LumiTracker.Core.Updating;
using LumiTracker.Core.Protocol;
using Newtonsoft.Json.Linq;

namespace LumiTracker
{
    /// <summary>
    /// Interaction logic for App.xaml
    /// </summary>
    public partial class App
    {
        // The.NET Generic Host provides dependency injection, configuration, logging, and other services.
        // https://docs.microsoft.com/dotnet/core/extensions/generic-host
        // https://docs.microsoft.com/dotnet/core/extensions/dependency-injection
        // https://docs.microsoft.com/dotnet/core/extensions/configuration
        // https://docs.microsoft.com/dotnet/core/extensions/logging
        private static readonly IHost _host = Host
            .CreateDefaultBuilder()
            .ConfigureAppConfiguration(c => { c.SetBasePath(Path.GetDirectoryName(Assembly.GetEntryAssembly()!.Location)!); })
            .ConfigureServices((context, services) =>
            {
                services.AddHostedService<ApplicationHostService<MainWindow>>();

                // Page resolver service
                services.AddSingleton<IPageService, PageService>();

                // Theme manipulation
                services.AddSingleton<IThemeService, ThemeService>();

                // TaskBar manipulation
                services.AddSingleton<ITaskBarService, TaskBarService>();

                // Service containing navigation, same as INavigationWindow... but without window
                services.AddSingleton<INavigationService, NavigationService>();
                services.AddSingleton<ISnackbarService, SnackbarService>();
                services.AddSingleton<StyledContentDialogService>();
                services.AddSingleton<UpdateService>();

                // Localization
                services.AddSingleton<ILocalizationService, LocalizationService>();

                services.AddSingleton<GameWatcher>();
                services.AddSingleton<GameEventHook>(provider => provider.GetRequiredService<GameWatcher>());
                services.AddSingleton(provider =>
                {
                    var repository = new DeckRepository(Configuration.Current);
                    repository.ReadFailed += (path, error) => Configuration.Logger.LogError(error, "Failed to read deck data: {Path}", path);
                    return repository;
                });
                services.AddSingleton<DeckPresentationStore>();
                services.AddSingleton<IDeckSummaryProvider>(provider => provider.GetRequiredService<DeckViewModel>());
                services.AddSingleton<IDuelRecordSink>(provider => provider.GetRequiredService<DeckViewModel>());
                services.AddSingleton<MainMatchService>();
                services.AddSingleton<MatchEventCoordinator>(provider => provider.GetRequiredService<MainMatchService>().Coordinator);
                services.AddSingleton<IGameEventSource>(provider => provider.GetRequiredService<MatchEventCoordinator>());

                // Main window with navigation
                services.AddSingleton<INavigationWindow, MainWindow>();
                services.AddSingleton<MainWindowViewModel>();

                // Deck window
                services.AddSingleton<IDeckWindow, DeckWindow>();
                services.AddSingleton(provider =>
                {
                    var model = new DeckWindowViewModel(provider.GetRequiredService<IGameEventSource>(),
                        provider.GetRequiredService<IDeckSummaryProvider>());
                    provider.GetRequiredService<GameWatcher>().WindowWatcherStart += _ => model.Reset();
                    provider.GetRequiredService<DeckViewModel>().SnapshotChanged += model.RefreshDeckName;
                    return model;
                });

                // Canvas window
                services.AddSingleton<ICanvasWindow, CanvasWindow>();
                services.AddSingleton<CanvasWindowViewModel>();

                services.AddSingleton<StartPage>();
                services.AddSingleton<StartViewModel>();
                services.AddSingleton<DeckPage>();
                services.AddSingleton<DeckViewModel>();
                services.AddSingleton<RankPage>();
                services.AddSingleton<RankViewModel>();
                services.AddSingleton<AboutPage>();
                services.AddSingleton<AboutViewModel>();
                services.AddSingleton<SettingsPage>();
                services.AddSingleton<SettingsViewModel>();

            }).Build();

        private readonly bool _smokeResources = Environment.GetCommandLineArgs().Contains("--smoke-resources");
        private string? _ephemeralSmokeDataRoot;

        public App()
        {
            if (_smokeResources) return;
            SystemEvents.SessionSwitch += SystemEvents_SessionSwitch;
        }

        /// <summary>
        /// Gets registered service.
        /// </summary>
        /// <typeparam name="T">Type of the service to get.</typeparam>
        /// <returns>Instance of the service or <see langword="null"/>.</returns>
        public static T? GetService<T>()
            where T : class
        {
            return _host.Services.GetService(typeof(T)) as T;
        }

        private AppSingleInstanceGuard SingleInstanceGuard = new ();

        /// <summary>
        /// Occurs when the application is loading.
        /// </summary>
        private void OnStartup(object sender, StartupEventArgs e)
        {
            if (_smokeResources)
            {
                string? dataRoot = Environment.GetEnvironmentVariable(AppPaths.DataRootEnvVar);
                if (string.IsNullOrWhiteSpace(dataRoot))
                {
                    _ephemeralSmokeDataRoot = Path.Combine(Path.GetTempPath(), $"LumiTracker-smoke-{Guid.NewGuid():N}");
                    dataRoot = _ephemeralSmokeDataRoot;
                }
                Configuration.Initialize(new AppEnvironment(new AppPaths(EAppFlavor.Main, userDataRoot: dataRoot)));
                RunResourceSmoke();
                return;
            }

            // Ensure Singleton
            SingleInstanceGuard.Init(this);
            if (!SingleInstanceGuard.IsAppRunning)
            {
                return;
            }
            Configuration.Initialize(new AppEnvironment(new AppPaths(EAppFlavor.Main)));

            // Ensures guid is created
            Guid guid = Configuration.GetOrCreateGuid(out bool guidNewlyCreated);
            if (guidNewlyCreated)
            {
                Configuration.SetTemporal("guid_newly_created", true);
            }

            if (e.Args.Length == 1 && e.Args[0] == "just_updated")
            {
                Configuration.SetTemporal("just_updated", true);
            }
            ApplicationThemeService.ChangeThemeTo(Configuration.Get<ApplicationTheme>("theme"));

            _host.Start();
        }

        /// <summary>
        /// Occurs when the application is closing.
        /// </summary>
        private void OnExit(object sender, ExitEventArgs e)
        {
            if (_smokeResources)
            {
                _host.Dispose();
                Configuration.Current.Dispose();
                if (!string.IsNullOrEmpty(_ephemeralSmokeDataRoot) && Directory.Exists(_ephemeralSmokeDataRoot))
                {
                    try
                    {
                        Directory.Delete(_ephemeralSmokeDataRoot, recursive: true);
                    }
                    catch
                    {
                    }
                }
                return;
            }

            if (!SingleInstanceGuard.IsAppRunning)
            {
                return;
            }

            var settingsViewModel = GetService<SettingsViewModel>();
            if (settingsViewModel != null)
            {
                settingsViewModel.ConnectState = EOBConnectState.None;
            }
            var gameWatcher = GetService<GameWatcher>();
            // Finish backend forwarding and bounded OB drain before snapshotting pending saves.
            gameWatcher?.Close();

            var pendingFlushes = new List<Task>();
            if (GetService<MainMatchService>() is { } matchService)
            {
                pendingFlushes.Add(matchService.FlushAsync());
            }
            if (GetService<DeckViewModel>() is { } deckViewModel)
            {
                pendingFlushes.Add(deckViewModel.FlushPendingSavesAsync());
            }
            if (pendingFlushes.Count > 0)
            {
                try
                {
                    if (!Task.WhenAll(pendingFlushes).Wait(TimeSpan.FromSeconds(5)))
                    {
                        Configuration.Logger.LogWarning("[App] Timed out waiting for pending saves during exit.");
                    }
                }
                catch (Exception ex)
                {
                    Configuration.Logger.LogError(ex, "[App] Failed while flushing pending saves during exit.");
                }
            }

            GetService<UpdateService>()?.CancelAndWaitForRollback(TimeSpan.FromSeconds(10));

            try
            {
                using var stopCts = new CancellationTokenSource(TimeSpan.FromSeconds(5));
                Task.Run(() => _host.StopAsync(stopCts.Token)).Wait(TimeSpan.FromSeconds(5));
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "[App] Failed while stopping host during exit.");
            }
            _host.Dispose();

            SingleInstanceGuard.Release();

            if (Configuration.Get<bool>("restart"))
            {
                string version = Configuration.Get<string>("updated_to") ?? "";
                var plan = UpdateRestartPlan.Build(EAppFlavor.Main, Configuration.RootDir, version);
                ProcessStartInfo startInfo = new ProcessStartInfo
                {
                    FileName = plan.Executable,
                    Arguments = plan.Arguments,
                    WorkingDirectory = plan.WorkingDirectory,
                    UseShellExecute = false,  // Required to set CreateNoWindow to true
                    CreateNoWindow = true,   // Hides the console window
                };

                var process = new Process();
                process.StartInfo = startInfo;
                if (!process.Start())
                {
                    Configuration.Logger.LogError("[Update] Failed to Restart app.");
                }
            }
            Configuration.Current.Dispose();
        }

        /// <summary>
        /// Occurs when an exception is thrown by an application but not handled.
        /// </summary>
        private void OnDispatcherUnhandledException(object sender, DispatcherUnhandledExceptionEventArgs e)
        {
            // For more info see https://docs.microsoft.com/en-us/dotnet/api/system.windows.application.dispatcherunhandledexception?view=windowsdesktop-6.0
            Configuration.Logger.LogError($"[App] {e.Exception.ToString()}");
            MessageBox.Show($"App error occurred: {e.Exception.Message}", "Error", MessageBoxButton.OK, MessageBoxImage.Error);
        }

        private static async Task VerifyWatcherShutdownAsync()
        {
            static void Require(bool condition, string message)
            {
                if (!condition) throw new InvalidOperationException(message);
            }

            var deckView = GetService<DeckViewModel>() ?? throw new InvalidOperationException("Missing deck service.");
            var cards = new[] { 0, 1, 2 }.Concat(Enumerable.Range(0, 30)).ToArray();
            string shareCode = DeckCoreUtils.EncodeShareCode(cards);
            Guid build = DeckCoreUtils.DeckBuildGuid(DeckCoreUtils.DecodeShareCode(shareCode));
            Require(build != Guid.Empty, "Shutdown smoke deck was invalid.");
            var summaries = new ShutdownSmokeDecks(new DeckSummary(cards.Take(3), cards.Skip(3), shareCode));
            foreach (bool failDisposal in new[] { false, true })
            {
                var backend = new ShutdownSmokeBackend { FailDisposal = failDisposal };
                var watcher = new GameWatcher(() => new ProcessWatcher(() => backend), findWindow: false);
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
            var switching = new GameWatcher(() => new ProcessWatcher(() =>
                Interlocked.Increment(ref created) == 1 ? retired : replacement), findWindow: false);
            var firstStart = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            switching.WindowWatcherStart += _ => firstStart.TrySetResult();
            int forwardedEnds = 0;
            switching.EventReceived += message =>
            {
                if (message.Event == EGameEvent.GameOver) Interlocked.Increment(ref forwardedEnds);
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
                var watcher = new GameWatcher(() => new ProcessWatcher(() => blocked), findWindow: false);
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
                if (BlockStartup) await release.Task.ConfigureAwait(false);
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
                if (BlockDisposal) await release.Task.ConfigureAwait(false);
                Emit(JObject.Parse("""{"type":"GameOver","win":true,"duration":90.5,"rounds":1,"endtime":"2026/01/02 03:04:05","op":[3,4,5],"starting_hand":[10,11,12,13,14],"starts_first":true}"""));
                Disposed.TrySetResult();
                if (FailDisposal) throw new IOException("Injected shutdown disposal failure.");
            }
        }

        private async void RunResourceSmoke()
        {
            int exitCode = 0;
            try
            {
                LumiTracker.UI.ResourceSmoke.Verify();
                await LumiTracker.UI.ResourceSmoke.VerifyPresentationAsync();
                await VerifyWatcherShutdownAsync();
                _ = GetService<DeckWindowViewModel>() ?? throw new InvalidOperationException("Missing overlay registration.");
                _ = GetService<CanvasWindowViewModel>() ?? throw new InvalidOperationException("Missing canvas registration.");
                if (Resources == null || !Resources.MergedDictionaries.Any(d => d is Wpf.Ui.Markup.ThemesDictionary)
                    || !Resources.MergedDictionaries.Any(d => d is Wpf.Ui.Markup.ControlsDictionary)
                    || TryFindResource("ExpandCollapseToggleButtonStyle") is not Style)
                {
                    throw new InvalidOperationException("WPF-UI resources are missing.");
                }
                if (TryFindResource("CustomExpandCollapseToggleButtonStyle") is not Style)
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
            Shutdown(exitCode);
        }

        private void SystemEvents_SessionSwitch(object sender, SessionSwitchEventArgs e)
        {
            Configuration.Logger.LogDebug($"SystemEvents_SessionSwitch Reason={e.Reason}");
            switch (e.Reason)
            {
                case SessionSwitchReason.SessionLock:
                    // Screen locked, application might be suspended
                    break;
                case SessionSwitchReason.SessionUnlock:
                    // Screen unlocked, application might be resumed
                    break;
                case SessionSwitchReason.SessionLogoff:
                    // User logged off
                    break;
                case SessionSwitchReason.SessionLogon:
                    // User logged on
                    break;
                case SessionSwitchReason.RemoteDisconnect:
                    // Remote session disconnected
                    break;
                case SessionSwitchReason.RemoteConnect:
                    // Remote session connected
                    break;
                default:
                    // Other session switch reasons
                    break;
            }
        }
    }
}
