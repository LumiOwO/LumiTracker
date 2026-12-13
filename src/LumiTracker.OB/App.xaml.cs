using LumiTracker.Config;
using LumiTracker.Core.Updating;
using LumiTracker.OB.ViewModels.Pages;
using LumiTracker.OB.ViewModels.Windows;
using LumiTracker.OB.Views.Pages;
using LumiTracker.OB.Views.Windows;
using LumiTracker.OB.Services;
using LumiTracker.Services;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using System.IO;
using System.Reflection;
using System.Diagnostics;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Extensions.Logging;
using Microsoft.Win32;
using Wpf.Ui;
using Wpf.Ui.Appearance;

namespace LumiTracker.OB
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
                services.AddSingleton<OBServerService>();

                // Localization
                services.AddSingleton<ILocalizationService, LocalizationService>();

                // Main window with navigation
                services.AddSingleton<INavigationWindow, MainWindow>();
                services.AddSingleton<MainWindowViewModel>();

                services.AddSingleton<StartPage>();
                services.AddSingleton<StartViewModel>();
                services.AddSingleton<DuelPage>();
                services.AddSingleton<DuelViewModel>();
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
                Shutdown(await ElevatedUpdateRunner.RunAsync(e.Args, new AppPaths(EAppFlavor.OB)));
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
                Configuration.Initialize(new AppEnvironment(new AppPaths(EAppFlavor.OB, userDataRoot: dataRoot)));
                RunResourceSmoke();
                return;
            }

            SingleInstanceGuard = new AppSingleInstanceGuard();
            SingleInstanceGuard.Init(this);
            if (!SingleInstanceGuard.IsAppRunning)
            {
                return;
            }
            Configuration.Initialize(new AppEnvironment(new AppPaths(EAppFlavor.OB)));
            RegisterGlobalExceptionHandlers();
            Configuration.Logger.LogInformation(
                "[App] Started {Version} (Flavor={Flavor}, OS={Os}, DotNet={Runtime}, AppDir={AppDir})",
                Configuration.AppVersion.FullName,
                EAppFlavor.OB,
                Environment.OSVersion,
                Environment.Version,
                Configuration.AppDir);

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

            // Release the single-instance mutex before spawning the replacement OB process.
            SingleInstanceGuard.Release();

            if (Configuration.Get<string>("updated_to") is string version && !string.IsNullOrEmpty(version))
            {
                var plan = UpdateRestartPlan.Build(EAppFlavor.OB, Configuration.RootDir, version);
                ProcessStartInfo startInfo = new ProcessStartInfo
                {
                    FileName = plan.Executable,
                    Arguments = plan.Arguments,
                    WorkingDirectory = plan.WorkingDirectory,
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
            int exitCode = 0;
            try
            {
                LumiTracker.UI.ResourceSmoke.Verify();
                await LumiTracker.UI.ResourceSmoke.VerifyPresentationAsync();
                if (Resources == null || !Resources.MergedDictionaries.Any(d => d is Wpf.Ui.Markup.ThemesDictionary)
                    || !Resources.MergedDictionaries.Any(d => d is Wpf.Ui.Markup.ControlsDictionary)
                    || TryFindResource("ExpandCollapseToggleButtonStyle") is not Style)
                {
                    throw new InvalidOperationException("WPF-UI resources are missing.");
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
