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

                // Main window with navigation
                services.AddSingleton<INavigationWindow, MainWindow>();
                services.AddSingleton<MainWindowViewModel>();

                // Deck window
                services.AddSingleton<IDeckWindow, DeckWindow>();
                services.AddSingleton<DeckWindowViewModel>();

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
        private async void OnExit(object sender, ExitEventArgs e)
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
            gameWatcher?.Close();

            await _host.StopAsync();
            _host.Dispose();

            if (Configuration.Get<bool>("restart"))
            {
                string arguments = "--delay=1.5";
                if (Configuration.Get<string>("updated_to") is string version && !string.IsNullOrEmpty(version))
                {
                    arguments += " --just_updated";
                }

                string launcherPath = Path.Combine(Configuration.RootDir, "LumiTracker.exe");
                ProcessStartInfo startInfo = new ProcessStartInfo
                {
                    FileName = launcherPath,
                    Arguments = arguments,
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

        private void RunResourceSmoke()
        {
            int exitCode = 0;
            try
            {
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
