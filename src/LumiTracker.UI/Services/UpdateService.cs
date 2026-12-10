using LumiTracker.Config;
using LumiTracker.Core.Updating;
using Microsoft.Extensions.Logging;
using Newtonsoft.Json;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Data;
using System.Windows.Media;
using Wpf.Ui.Controls;

namespace LumiTracker.Services
{
    public partial class UpdateContext : ObservableObject
    {
        // Settings UI
        [ObservableProperty]
        private LocalizationTextItem _promptText = new();

        [ObservableProperty]
        private Brush _promptColor = Brushes.White;

        [ObservableProperty]
        private SymbolRegular _promptIcon = SymbolRegular.Question24;

        [ObservableProperty]
        private Visibility _promptShowLoading = Visibility.Collapsed;

        [ObservableProperty]
        private Visibility _promptShowIcon = Visibility.Collapsed;

        // Controls
        public EUpdateState State;

        public Task<ContentDialogResult>? ProgressDialogTask;

        public ReleaseMeta? ReleaseMeta;

        public Stopwatch? globalStopwatch;

        public long downloadedBytes;

        public long totalBytes;

        // Progress dialog UI
        [ObservableProperty]
        private string _progressText = "";

        [ObservableProperty]
        private bool _indeterminate = true;

        [ObservableProperty]
        private string _elapsedTime = "";

        [ObservableProperty]
        private string _remainTime = "";

        [ObservableProperty]
        private string _downloadSpeed = "";

        [ObservableProperty]
        private double _progress;

        [ObservableProperty]
        private string _downloadedSize = "0.00 MB";

        [ObservableProperty]
        private string _totalSize = "0.00 MB";

        [ObservableProperty]
        bool _readyToRestart;

        [ObservableProperty]
        private string _dialogButtonText = "";

        [ObservableProperty]
        private bool _dialogButtonEnabled = true;

        public UpdateContext()
        {
            // Settings UI
            PromptText         = new ();
            PromptColor        = Brushes.White;
            PromptIcon         = SymbolRegular.Question24;
            PromptShowLoading  = Visibility.Collapsed;
            PromptShowIcon     = Visibility.Collapsed;

            Reset();
            State = EUpdateState.None;
        }

        public void Reset()
        {
            // Controls
            State              = EUpdateState.GetReleaseMeta;
            ProgressDialogTask = null;
            ReleaseMeta        = null;
            globalStopwatch    = null;
            downloadedBytes    = 0;
            totalBytes         = 0;

            // Progress dialog UI
            ProgressText       = "";
            Indeterminate      = true;
            ElapsedTime        = "";
            RemainTime         = "";
            DownloadSpeed      = "";
            Progress           = 0.0;
            DownloadedSize     = "0.00 MB";
            TotalSize          = "0.00 MB";
            ReadyToRestart     = false;
            DialogButtonText   = Lang.Cancel;
            DialogButtonEnabled = true;
        }
    }

    public sealed class UpdateService : IDisposable
    {
        private readonly StyledContentDialogService _dialogs;
        // Let PackageDownloader's per-header and per-read stall timeout govern slow links.
        private readonly HttpClient _client = new() { Timeout = Timeout.InfiniteTimeSpan };
        private readonly HttpClient _probeClient = new() { Timeout = TimeSpan.FromSeconds(10) };
        private readonly CancellationTokenSource _lifetime = new();
        private readonly UpdateCoordinator _coordinator;
        private readonly object _activeSync = new();
        private Task _activeInstall = Task.CompletedTask;
        private bool _disposed;

        public UpdateService(StyledContentDialogService contentDialogService)
        {
            _dialogs = contentDialogService;
            _client.DefaultRequestHeaders.Add("User-Agent", "CSharpApp");
            _probeClient.DefaultRequestHeaders.Add("User-Agent", "CSharpApp");
            var paths = Configuration.Current.Paths;
            var feeds = Configuration.Constants.UpdateFeeds;
            _coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(_probeClient, feeds),
                new HttpMirrorSelector(_probeClient, feeds),
                new PackageDownloader(_client, Math.Max(1, Configuration.Get<int>("update_retries"))),
                new ReleaseInstaller(paths, Configuration.Logger), paths);
        }

        public async Task TryUpdateAsync(UpdateContext ctx, CancellationToken cancellationToken = default)
        {
            var dispatcher = Application.Current.Dispatcher;
            if (!dispatcher.CheckAccess())
            {
                await dispatcher.InvokeAsync(() => TryUpdateAsync(ctx, cancellationToken)).Task.Unwrap();
                return;
            }
            if (_disposed || ctx.State != EUpdateState.None)
            {
                return;
            }
            using var userCancel = new CancellationTokenSource();
            using var linked = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken, _lifetime.Token, userCancel.Token);
            CancellationToken token = linked.Token;
            bool installing = false;
            ctx.Reset();
            SetPrompt(ctx, "UpdatePrompt_Fetching", Colors.Gray, SymbolRegular.Question24, loading: true);
            try
            {
                int attempts = Math.Max(1, Configuration.Get<int>("update_retries"));
                ReleaseMeta release = await _coordinator.DiscoverWithRetryAsync(
                    Configuration.Get<bool>("subscribe_to_beta_updates"), Lang.UpdatePrompt_DefaultPatchLog,
                    token, attempts);
                token.ThrowIfCancellationRequested();
                Configuration.SetTemporal("releaseMeta", release);
                ctx.ReleaseMeta = release;
                if (Configuration.AppVersion >= release.version)
                {
                    ctx.State = EUpdateState.AlreadyLatest;
                    SetPrompt(ctx, "UpdatePrompt_AlreadyLatest", Colors.Green, SymbolRegular.Checkmark24);
                    return;
                }
                try
                {
                    Directory.CreateDirectory(Configuration.ChangeLogDir);
                    await File.WriteAllTextAsync(Path.Combine(Configuration.ChangeLogDir, release.version.InfoName + ".md"), release.body, token);
                }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
                {
                    Configuration.Logger.LogWarning(ex, "[Update] Failed to save release notes.");
                }
                ctx.ProgressDialogTask = await _dialogs.ShowUpdateDialogAsync(ctx, () =>
                {
                    try
                    {
                        userCancel.Cancel();
                    }
                    catch (ObjectDisposedException)
                    {
                    }
                }).WaitAsync(token);
                if (ctx.ProgressDialogTask == null)
                {
                    SetPrompt(ctx, "UpdatePrompt_UpdateAvailable", Colors.Orange, SymbolRegular.Alert24);
                    return;
                }
                installing = true;
                ctx.ProgressText = Lang.UpdatePrompt_Connecting;
                ctx.DialogButtonText = Lang.Cancel;
                ctx.DialogButtonEnabled = true;
                var progress = new Progress<UpdateDownloadProgress>(value =>
                {
                    if (!installing || ctx.State != EUpdateState.Download)
                    {
                        return;
                    }
                    ctx.downloadedBytes = value.DownloadedBytes;
                    ctx.totalBytes = value.TotalBytes;
                    ctx.ElapsedTime = UpdateFormatting.FormatTime(value.ElapsedSeconds);
                    ctx.RemainTime = UpdateFormatting.FormatTime(value.RemainingSeconds);
                    ctx.DownloadSpeed = UpdateFormatting.FormatBytes(value.BytesPerSecond) + "/s";
                    ctx.DownloadedSize = UpdateFormatting.FormatBytes(value.DownloadedBytes);
                    ctx.TotalSize = UpdateFormatting.FormatBytes(value.TotalBytes);
                    ctx.Progress = value.Progress;
                });
                var stages = new Progress<EUpdateState>(state =>
                {
                    if (!installing)
                    {
                        return;
                    }
                    ctx.State = state;
                    ctx.Indeterminate = state != EUpdateState.Download;
                    ctx.DialogButtonEnabled = state is EUpdateState.ProcessMetadata or EUpdateState.Download;
                    ctx.ProgressText = state switch
                    {
                        EUpdateState.Download => Lang.UpdatePrompt_Downloading,
                        EUpdateState.UnzipAndCopy or EUpdateState.UpdateLauncher or EUpdateState.ReadyToRestart => Lang.UpdatePrompt_Unpacking,
                        _ => Lang.UpdatePrompt_Connecting
                    };
                });
                // Run download, staging, and activation off the UI thread so shutdown can cancel and wait cleanly.
                Task<UpdateInstallResult> installTask = Task.Run(
                    () => InstallAsync(release, progress, stages, token));
                lock (_activeSync)
                {
                    _activeInstall = installTask;
                }
                UpdateInstallResult result;
                try
                {
                    result = await installTask;
                }
                finally
                {
                    lock (_activeSync)
                    {
                        if (ReferenceEquals(_activeInstall, installTask))
                        {
                            _activeInstall = Task.CompletedTask;
                        }
                    }
                }
                installing = false;
                ctx.State = EUpdateState.ReadyToRestart;
                ctx.Indeterminate = false;
                ctx.Progress = 1;
                ctx.ProgressText = Lang.UpdatePrompt_Complete;
                ctx.DialogButtonEnabled = true;
                ctx.ReadyToRestart = true;
                Configuration.SetTemporal("updated_to", result.ActivatedDirectoryToken);
                Configuration.SetTemporal("restart", true);
                await WaitForRestartAsync(ctx, _lifetime.Token);
                if (!_lifetime.IsCancellationRequested)
                {
                    Application.Current.Shutdown();
                }
            }
            catch (OperationCanceledException) when (userCancel.IsCancellationRequested && !_lifetime.IsCancellationRequested && !cancellationToken.IsCancellationRequested)
            {
                Configuration.Logger.LogInformation("[Update] Download cancelled by user; partial cache retained for resume.");
                _dialogs.ClearUpdateDialog();
                SetPrompt(ctx, "UpdatePrompt_UpdateAvailable", Colors.Orange, SymbolRegular.Alert24);
            }
            catch (OperationCanceledException) when (token.IsCancellationRequested)
            {
                _dialogs.ClearUpdateDialog();
                SetPrompt(ctx, "UpdatePrompt_Failed", Colors.Red, SymbolRegular.Dismiss24);
            }
            catch (Win32Exception ex) when (ex.NativeErrorCode == 1223)
            {
                Configuration.Logger.LogInformation("[Update] Elevation was cancelled; verified packages were retained.");
                _dialogs.ClearUpdateDialog();
                SetPrompt(ctx, "UpdatePrompt_Failed", Colors.Red, SymbolRegular.Dismiss24);
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "[Update] Update failed.");
                _dialogs.ClearUpdateDialog();
                SetPrompt(ctx, "UpdatePrompt_Failed", Colors.Red, SymbolRegular.Dismiss24);
            }
            finally
            {
                installing = false;
                ctx.State = EUpdateState.None;
            }
        }

        private async Task WaitForRestartAsync(UpdateContext ctx, CancellationToken lifetimeToken)
        {
            const int restartCountdownSeconds = 3;
            Task<ContentDialogResult>? dialogTask = ctx.ProgressDialogTask;
            for (int remaining = restartCountdownSeconds; remaining > 0; remaining--)
            {
                ctx.DialogButtonText = FormattableString.Invariant($"{Lang.OK} ({remaining})");
                if (dialogTask == null || dialogTask.IsCompleted || lifetimeToken.IsCancellationRequested)
                {
                    return;
                }
                using var delayCts = CancellationTokenSource.CreateLinkedTokenSource(lifetimeToken);
                Task delayTask = Task.Delay(TimeSpan.FromSeconds(1), delayCts.Token);
                Task finished = await Task.WhenAny(dialogTask, delayTask);
                if (finished == dialogTask || lifetimeToken.IsCancellationRequested)
                {
                    delayCts.Cancel();
                    return;
                }
            }
            _dialogs.ClearUpdateDialog();
            if (dialogTask != null && !dialogTask.IsCompleted)
            {
                await dialogTask;
            }
        }

        private async Task<UpdateInstallResult> InstallAsync(ReleaseMeta release,
            IProgress<UpdateDownloadProgress> progress, IProgress<EUpdateState> stages, CancellationToken token)
        {
            var paths = Configuration.Current.Paths;
            if (InstallRootAccess.CanWrite(paths.InstallRoot))
            {
                return await _coordinator.InstallAsync(Configuration.AppVersion, release, Configuration.Ini,
                    progress, stages, token).ConfigureAwait(false);
            }

            string cacheDir = UpdateCoordinator.GetCacheDir(paths);
            using var cacheLock = UpdateInstallLock.TryAcquire(cacheDir)
                ?? throw new IOException("Another process is preparing an update.");
            PreparedUpdate prepared = await _coordinator.PreparePackagesAsync(Configuration.AppVersion, release,
                cacheDir, progress, stages, token).ConfigureAwait(false);
            if (prepared.AlreadyInstalled is { } alreadyInstalled)
            {
                return alreadyInstalled;
            }
            PreparedUpdatePlan plan = prepared.Plan ?? throw new InvalidDataException("The prepared update plan is missing.");
            string id = Guid.NewGuid().ToString("N");
            string planPath = Path.Combine(cacheDir, $".update-plan-{id}.json");
            string resultPath = Path.Combine(cacheDir, $".update-result-{id}.json");
            Process? child = null;
            bool succeeded = false;
            try
            {
                byte[] bytes = Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(plan));
                await File.WriteAllBytesAsync(planPath, bytes, token).ConfigureAwait(false);
                string planSha256 = Convert.ToHexString(SHA256.HashData(bytes));
                using var planLock = new FileStream(planPath, FileMode.Open, FileAccess.Read, FileShare.Read);
                var startInfo = new ProcessStartInfo
                {
                    FileName = Environment.ProcessPath ?? throw new InvalidOperationException("The executable path is unavailable."),
                    Arguments = $"--apply-update \"{planPath}\" \"{resultPath}\" {planSha256}",
                    Verb = "runas",
                    UseShellExecute = true,
                    WindowStyle = ProcessWindowStyle.Hidden,
                    WorkingDirectory = paths.AppDir
                };
                stages.Report(EUpdateState.UnzipAndCopy);
                token.ThrowIfCancellationRequested();
                child = Process.Start(startInfo) ?? throw new IOException("The elevated updater did not start.");
                // Activation remains independent of parent cancellation after the child starts.
                await child.WaitForExitAsync().ConfigureAwait(false);
                if (!File.Exists(resultPath))
                {
                    throw new IOException($"Elevated update failed (exit {child.ExitCode}) without writing a result.");
                }
                ElevatedUpdateResult result = JsonConvert.DeserializeObject<ElevatedUpdateResult>(
                    await File.ReadAllTextAsync(resultPath).ConfigureAwait(false))
                    ?? throw new InvalidDataException("The elevated updater result is missing.");
                if (child.ExitCode != 0 || !result.Success || result.Result == null)
                {
                    throw new IOException($"Elevated update failed (exit {child.ExitCode}): {result.Error}");
                }
                Configuration.Logger.LogInformation("[Update] Elevated updater activated {Version}.",
                    result.Result.ActivatedDirectoryToken);
                succeeded = true;
                return result.Result;
            }
            finally
            {
                if (child == null || child.HasExited)
                {
                    DeleteOwnedUpdateFile(planPath);
                    DeleteOwnedUpdateFile(resultPath);
                    if (succeeded)
                    {
                        foreach (PreparedPackage package in plan.DownloadedPackages)
                        {
                            DeleteOwnedUpdateFile(Path.Combine(cacheDir, package.ZipName));
                        }
                    }
                }
                child?.Dispose();
            }
        }

        private static void DeleteOwnedUpdateFile(string path)
        {
            try
            {
                File.Delete(path);
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                Configuration.Logger.LogDebug(ex, "[Update] Could not remove an owned update file.");
            }
        }

        private static void SetPrompt(UpdateContext ctx, string key, Color color, SymbolRegular icon, bool loading = false)
        {
            BindingOperations.SetBinding(ctx.PromptText, LocalizationTextItem.TextProperty, LocalizationExtension.Create(key));
            ctx.PromptColor = new SolidColorBrush(color);
            ctx.PromptIcon = icon;
            ctx.PromptShowLoading = loading ? Visibility.Visible : Visibility.Collapsed;
            ctx.PromptShowIcon = loading ? Visibility.Collapsed : Visibility.Visible;
        }

        public void CancelAndWaitForRollback(TimeSpan timeout)
        {
            try
            {
                _lifetime.Cancel();
            }
            catch (ObjectDisposedException)
            {
            }

            Task active;
            lock (_activeSync)
            {
                active = _activeInstall;
            }
            if (!active.IsCompleted)
            {
                try
                {
                    if (!active.Wait(timeout))
                    {
                        Configuration.Logger.LogWarning("[Update] Timed out waiting for active update rollback during shutdown.");
                    }
                }
                catch (Exception ex)
                {
                    Configuration.Logger.LogDebug(ex, "[Update] Active update ended during shutdown cancellation.");
                }
            }
        }

        public void Dispose()
        {
            if (_disposed)
            {
                return;
            }
            _disposed = true;
            CancelAndWaitForRollback(TimeSpan.FromSeconds(10));
            _client.Dispose();
            _probeClient.Dispose();
            _lifetime.Dispose();
        }
    }

    public static class UpdateUtils
    {
        public static void CleanupObsoleteVersions()
        {
            new ReleaseInstaller(Configuration.Current.Paths, Configuration.Logger).CleanupObsoleteVersions();
        }
    }
}
