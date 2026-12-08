using LumiTracker.Config;
using LumiTracker.Core.Updating;
using Microsoft.Extensions.Logging;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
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
            if (ctx.State != EUpdateState.None)
            {
                return;
            }
            using var linked = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken, _lifetime.Token);
            CancellationToken token = linked.Token;
            bool installing = false;
            ctx.Reset();
            SetPrompt(ctx, "UpdatePrompt_Fetching", Colors.Gray, SymbolRegular.Question24, loading: true);
            try
            {
                ReleaseMeta? release = Configuration.Get<ReleaseMeta>("releaseMeta");
                int attempts = Math.Max(1, Configuration.Get<int>("update_retries"));
                for (int attempt = 0; release == null; attempt++)
                {
                    try
                    {
                        release = await _coordinator.DiscoverAsync(Configuration.Get<bool>("subscribe_to_beta_updates"),
                            Lang.UpdatePrompt_DefaultPatchLog, token);
                    }
                    catch (Exception ex) when (attempt + 1 < attempts && !token.IsCancellationRequested)
                    {
                        Configuration.Logger.LogWarning(ex, "[Update] Retrying release discovery.");
                    }
                }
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
                ctx.ProgressDialogTask = await _dialogs.ShowUpdateDialogAsync(ctx).WaitAsync(token);
                if (ctx.ProgressDialogTask == null)
                {
                    SetPrompt(ctx, "UpdatePrompt_UpdateAvailable", Colors.Orange, SymbolRegular.Alert24);
                    return;
                }
                installing = true;
                ctx.ProgressText = Lang.UpdatePrompt_Connecting;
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
                    ctx.ProgressText = state switch
                    {
                        EUpdateState.Download => Lang.UpdatePrompt_Downloading,
                        EUpdateState.UnzipAndCopy or EUpdateState.UpdateLauncher => Lang.UpdatePrompt_Unpacking,
                        _ => Lang.UpdatePrompt_Connecting
                    };
                });
                // Run download, staging, and activation off the UI thread so shutdown can cancel and wait cleanly.
                Task<UpdateInstallResult> installTask = Task.Run(
                    () => _coordinator.InstallAsync(Configuration.AppVersion, release, Configuration.Ini, progress, stages, token));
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
                ctx.ReadyToRestart = true;
                Configuration.SetTemporal("updated_to", result.ActivatedDirectoryToken);
                Configuration.SetTemporal("restart", true);
                await ctx.ProgressDialogTask;
                Application.Current.Shutdown();
            }
            catch (OperationCanceledException) when (token.IsCancellationRequested)
            {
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
