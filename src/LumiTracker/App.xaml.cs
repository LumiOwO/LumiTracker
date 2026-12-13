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
        private static readonly Lazy<IHost> _host = new(() => Host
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

            }).Build());

        private readonly bool _smokeResources = Environment.GetCommandLineArgs().Contains("--smoke-resources");
        private readonly bool _applyUpdate = Environment.GetCommandLineArgs().Contains("--apply-update");
        private string? _ephemeralSmokeDataRoot;

        public App()
        {
            if (_smokeResources || _applyUpdate)
            {
                return;
            }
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
            return _host.Value.Services.GetService(typeof(T)) as T;
        }

        private AppSingleInstanceGuard? SingleInstanceGuard;

        /// <summary>
        /// Occurs when the application is loading.
        /// </summary>
        private async void OnStartup(object sender, StartupEventArgs e)
        {
            if (_applyUpdate)
            {
                Shutdown(await ElevatedUpdateRunner.RunAsync(e.Args, new AppPaths(EAppFlavor.Main)));
                return;
            }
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
            SingleInstanceGuard = new AppSingleInstanceGuard();
            SingleInstanceGuard.Init(this);
            if (!SingleInstanceGuard.IsAppRunning)
            {
                return;
            }
            Configuration.Initialize(new AppEnvironment(new AppPaths(EAppFlavor.Main)));
            RegisterGlobalExceptionHandlers();
            Configuration.Logger.LogInformation(
                "[App] Started {Version} (Flavor={Flavor}, OS={Os}, DotNet={Runtime}, AppDir={AppDir})",
                Configuration.AppVersion.FullName,
                EAppFlavor.Main,
                Environment.OSVersion,
                Environment.Version,
                Configuration.AppDir);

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

            _host.Value.Start();
        }

        /// <summary>
        /// Occurs when the application is closing.
        /// </summary>
        private void OnExit(object sender, ExitEventArgs e)
        {
            if (_applyUpdate)
            {
                return;
            }
            if (_smokeResources)
            {
                if (_host.IsValueCreated)
                {
                    _host.Value.Dispose();
                }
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

            if (SingleInstanceGuard == null || !SingleInstanceGuard.IsAppRunning)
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
                Task.Run(() => _host.Value.StopAsync(stopCts.Token)).Wait(TimeSpan.FromSeconds(5));
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "[App] Failed while stopping host during exit.");
            }
            _host.Value.Dispose();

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
            UnregisterGlobalExceptionHandlers();
            Configuration.Current.Dispose();
        }

        private void RegisterGlobalExceptionHandlers()
        {
            AppDomain.CurrentDomain.UnhandledException += OnDomainUnhandledException;
            TaskScheduler.UnobservedTaskException += OnUnobservedTaskException;
        }

        private void UnregisterGlobalExceptionHandlers()
        {
            AppDomain.CurrentDomain.UnhandledException -= OnDomainUnhandledException;
            TaskScheduler.UnobservedTaskException -= OnUnobservedTaskException;
        }

        private void OnDomainUnhandledException(object sender, UnhandledExceptionEventArgs e)
        {
            string detail = e.ExceptionObject is Exception ex
                ? ex.ToString()
                : e.ExceptionObject?.ToString() ?? "Unknown exception";
            Configuration.Logger.LogError(
                "[App] Unhandled domain exception (IsTerminating={IsTerminating}): {Detail}",
                e.IsTerminating,
                detail);
        }

        private void OnUnobservedTaskException(object? sender, UnobservedTaskExceptionEventArgs e)
        {
            Configuration.Logger.LogError(
                "[App] Unobserved task exception: {Detail}",
                e.Exception.ToString());
        }

        /// <summary>
        /// Occurs when an exception is thrown by an application but not handled.
        /// </summary>
        private void OnDispatcherUnhandledException(object sender, DispatcherUnhandledExceptionEventArgs e)
        {
            if (_applyUpdate)
            {
                e.Handled = true;
                Shutdown(1);
                return;
            }
            // For more info see https://docs.microsoft.com/en-us/dotnet/api/system.windows.application.dispatcherunhandledexception?view=windowsdesktop-6.0
            Configuration.Logger.LogError($"[App] {e.Exception.ToString()}");
            Exception root = e.Exception.GetBaseException();
            string summary = ReferenceEquals(root, e.Exception)
                ? e.Exception.Message
                : $"{e.Exception.Message}\n{root.GetType().Name}: {root.Message}";
            MessageBox.Show($"App error occurred: {summary}", "Error", MessageBoxButton.OK, MessageBoxImage.Error);
        }

        private async void RunResourceSmoke()
        {
            Shutdown(await ResourceSmokeRunner.RunAsync(this));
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
