using LumiTracker.Config;
using LumiTracker.Controls;
using Microsoft.Extensions.Logging;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Wpf.Ui;
using Wpf.Ui.Controls;

namespace LumiTracker.Services
{
    public class StyledContentDialogService
    {
        private ContentDialogService MainService    = new ContentDialogService();
        private ContentDialogService ClosingService = new ContentDialogService();

        public void SetDialogHosts(ContentPresenter MainContentDialog, ContentPresenter ClosingContentDialog)
        {
            MainService.SetDialogHost(MainContentDialog);
            ClosingService.SetDialogHost(ClosingContentDialog);
        }

        public async Task<(ContentDialogResult, bool, bool)> ShowClosingDialogAsync()
        {
            // Init
            var content = new ClosingDialogContent();
            content.MinimizeButton.IsChecked     = (Configuration.Get<EClosingBehavior>("closing_behavior") == EClosingBehavior.Minimize);
            content.QuitButton.IsChecked         = !content.MinimizeButton.IsChecked;
            content.NotShowAgainButton.IsChecked = false;

            // Show Closing dialog
            var styledDialog = new StyledContentDialog();
            styledDialog.Title = Lang.ClosingDialogTitle;
            var dialog = styledDialog.Dialog;
            dialog.Content = content;
            dialog.PrimaryButtonText = Lang.OK;
            dialog.CloseButtonText   = Lang.Cancel;
            dialog.PrimaryButtonIcon = new SymbolIcon(SymbolRegular.Checkmark24);
            dialog.CloseButtonIcon   = new SymbolIcon(SymbolRegular.Dismiss24);
            dialog.PrimaryButtonAppearance = ControlAppearance.Info;

            ContentDialogResult result = await ClosingService.ShowAsync(dialog, default);
            bool MinimizeChecked = (content.MinimizeButton.IsChecked ?? false);
            bool NotShowAgainChecked = (content.NotShowAgainButton.IsChecked ?? false);

            return (result, MinimizeChecked, NotShowAgainChecked);
        }

        public async Task<(ContentDialogResult, string)> ShowTextInputDialogAsync(string title, string text, string placeholder)
        {
            // Init
            var content = new TextInputDialogContent();
            content.TextBox.Text = text;
            content.TextBox.PlaceholderText = placeholder;

            // Show TextBox dialog
            var styledDialog = new StyledContentDialog();
            styledDialog.Title = title;
            var dialog = styledDialog.Dialog;
            dialog.Content = content;
            dialog.PrimaryButtonText   = Lang.OK;
            dialog.SecondaryButtonText = Lang.Paste;
            dialog.CloseButtonText     = Lang.Cancel;
            dialog.PrimaryButtonIcon   = new SymbolIcon(SymbolRegular.Checkmark24);
            dialog.SecondaryButtonIcon = new SymbolIcon(SymbolRegular.ClipboardPaste24);
            dialog.CloseButtonIcon     = new SymbolIcon(SymbolRegular.Dismiss24);
            dialog.PrimaryButtonAppearance = ControlAppearance.Info;
            dialog.ButtonClicked += (ContentDialog sender, ContentDialogButtonClickEventArgs args) =>
            {
                if (args.Button == ContentDialogButton.Secondary)
                {
                    content.TextBox.Paste();
                }
            };
            dialog.Closing += (ContentDialog sender, ContentDialogClosingEventArgs args) =>
            {
                if (args.Result == ContentDialogResult.Secondary)
                {
                    args.Cancel = true;
                }
            };

            ContentDialogResult result = await MainService.ShowAsync(dialog, default);
            return (result, content.TextBox.Text);
        }

        public async Task<ContentDialogResult> ShowDeleteConfirmDialogAsync(string deckName)
        {
            // Init
            var content = new DeleteConfirmDialogContent();
            content.TextPrefix.Text = Lang.DeleteConfirm_Message;
            content.TextMain.Text   = deckName;

            // Show dialog
            var styledDialog = new StyledContentDialog();
            styledDialog.Title = Lang.DeleteConfirm_Title;
            var dialog = styledDialog.Dialog;
            dialog.Content = content;
            dialog.PrimaryButtonText = Lang.DeleteConfirm_All;
            dialog.PrimaryButtonIcon = new SymbolIcon(SymbolRegular.Delete24);
            dialog.PrimaryButtonAppearance = ControlAppearance.Danger;
            dialog.SecondaryButtonText = Lang.DeleteConfirm_Current;
            dialog.SecondaryButtonIcon = new SymbolIcon(SymbolRegular.Delete24);
            dialog.SecondaryButtonAppearance = ControlAppearance.Caution;
            dialog.CloseButtonText = Lang.Cancel;
            dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Dismiss24);

            ContentDialogResult result = await MainService.ShowAsync(dialog, default);
            return result;
        }

        private StyledContentDialog? UpdateDialog = null;
        private bool _hidingUpdateDialog = false;

        private StyledContentDialog GetReleaseLogDialog(string title, string body, bool isStartup)
        {
            return GetReleaseLogDialog(title, body, isStartup, out bool allWhiteSpace);
        }

        private StyledContentDialog GetReleaseLogDialog(string title, string body, bool isStartup, out bool allWhiteSpace)
        {
            // Init
            var content = new LatestReleaseDialogContent();
            // Get update info of current language
            string[] textMultiLangs = body.Split("----------");
            if (textMultiLangs.Length == (int)ELanguage.NumELanguages - 1)
            {
                body = textMultiLangs[(int)Configuration.GetELanguage() - 1];
                body = body.TrimStart();
            }
            allWhiteSpace = string.IsNullOrWhiteSpace(body);
            MarkdownParser.ParseMarkdown(content.MainContent.Document, body);

            // Show latest release info dialog
            var styledDialog = new StyledContentDialog();
            styledDialog.Title = title;
            var dialog = styledDialog.Dialog;
            dialog.Content = content;
            dialog.CloseButtonText   = Lang.UpdatePrompt_Later;
            dialog.CloseButtonIcon   = new SymbolIcon(SymbolRegular.Dismiss24);
            if (isStartup)
            {
                dialog.PrimaryButtonText = Lang.Donate_ButtonText;
                dialog.PrimaryButtonIcon = new SymbolIcon(SymbolRegular.Heart24);
                dialog.PrimaryButtonAppearance = ControlAppearance.Danger;
            }
            else
            {
                dialog.PrimaryButtonText = Lang.UpdatePrompt_UpdateNow;
                dialog.PrimaryButtonIcon = new SymbolIcon(SymbolRegular.Checkmark24);
                dialog.PrimaryButtonAppearance = ControlAppearance.Success;
            }

            return styledDialog;
        }

        private readonly string noticesUrl = Configuration.Constants.NoticesUrl;
        private async Task<StyledContentDialog?> GetNoticesDialog()
        {
            string body = "";
            try
            {
                using (HttpClient client = new HttpClient())
                {
                    client.DefaultRequestHeaders.Add("User-Agent", "CSharpApp");
                    client.Timeout = TimeSpan.FromSeconds(5);

                    HttpResponseMessage response = await client.GetAsync(noticesUrl);
                    response.EnsureSuccessStatusCode();
                    body = await response.Content.ReadAsStringAsync();
                }
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError($"Failed to fetch notices: {ex.Message}");
                return null;
            }

            // Debug
            //body = @"teststring";
            if (string.IsNullOrWhiteSpace(body))
            {
                return null;
            }

            var styledDialog = GetReleaseLogDialog(Lang.Notices, body, false, out bool allWhiteSpace);
            if (allWhiteSpace)
            {
                return null;
            }

            var dialog = styledDialog.Dialog;
            dialog.IsPrimaryButtonEnabled = false;
            dialog.CloseButtonText = Lang.OK;
            dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Checkmark24);
            dialog.CloseButtonAppearance = ControlAppearance.Success;

            var content = (dialog.Content as LatestReleaseDialogContent)!;
            content.ShowDonationPrompt = false;
            content.MainContent.Margin = new Thickness(10, 0, 10, 0);

            return styledDialog;
        }

        public async Task<Task<ContentDialogResult>?> ShowUpdateDialogAsync(UpdateContext ctx, Action? onCancelRequested = null)
        {
            Debug.Assert(ctx.ReleaseMeta != null);
            // Init latest release info dialog content
            AppVersion version = ctx.ReleaseMeta.version;
            string title = version.HasPatch
                ? $"{Lang.LatestRelease_Title} : {version.FullName}"
                : $"{Lang.LatestRelease_Title} : {version.InfoName}";
            string body = version.HasPatch
                ? ctx.ReleaseMeta.patch_log
                : ctx.ReleaseMeta.body;

            UpdateDialog = GetReleaseLogDialog(title, body, false);
            ContentDialogResult result = await MainService.ShowAsync(UpdateDialog.Dialog, default);
            if (result == ContentDialogResult.None)
            {
                return null;
            }

            // Init progress dialog content
            var progressContent = new UpdateProgressDialogContent();
            var binding = new Binding(".")
            {
                Source = ctx,
                Mode = BindingMode.OneWay,
            };
            progressContent.SetBinding(UpdateProgressDialogContent.ContextProperty, binding);

            // Show progress dialog
            UpdateDialog = new StyledContentDialog();
            UpdateDialog.TitleCloseButtonVisibility = Visibility.Hidden;
            var dialog = UpdateDialog.Dialog;
            dialog.Content = progressContent;
            dialog.CloseButtonText = Lang.Cancel;
            dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Dismiss24);
            dialog.CloseButtonAppearance = ControlAppearance.Secondary;
            dialog.IsPrimaryButtonEnabled   = false;
            dialog.IsSecondaryButtonEnabled = false;
            binding = new Binding("ProgressText")
            {
                Source = ctx,
                Mode = BindingMode.OneWay,
            };
            UpdateDialog.SetBinding(StyledContentDialog.TitleProperty, binding);
            binding = new Binding("DialogButtonText")
            {
                Source = ctx,
                Mode = BindingMode.OneWay,
            };
            dialog.SetBinding(ContentDialog.CloseButtonTextProperty, binding);
            binding = new Binding("DialogButtonEnabled")
            {
                Source = ctx,
                Mode = BindingMode.OneWay,
            };
            dialog.SetBinding(ContentDialog.IsEnabledProperty, binding);
            bool confirmingCancel = false;
            var confirmTimer = new DispatcherTimer
            {
                Interval = TimeSpan.FromMilliseconds(3500),
            };
            void SyncButtonVisuals()
            {
                if (ctx.ReadyToRestart)
                {
                    dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Checkmark24);
                    dialog.CloseButtonAppearance = ControlAppearance.Success;
                }
                else if (confirmingCancel)
                {
                    dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Dismiss24);
                    dialog.CloseButtonAppearance = ControlAppearance.Danger;
                }
                else
                {
                    dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Dismiss24);
                    dialog.CloseButtonAppearance = ControlAppearance.Secondary;
                }
            }
            void ResetConfirmCancel()
            {
                confirmTimer.Stop();
                if (!confirmingCancel)
                {
                    return;
                }
                confirmingCancel = false;
                if (!ctx.ReadyToRestart)
                {
                    ctx.DialogButtonText = Lang.Cancel;
                }
                SyncButtonVisuals();
            }
            confirmTimer.Tick += (_, _) => ResetConfirmCancel();
            SyncButtonVisuals();
            PropertyChangedEventHandler onContextChanged = (_, args) =>
            {
                if (args.PropertyName == nameof(UpdateContext.ReadyToRestart))
                {
                    ResetConfirmCancel();
                    SyncButtonVisuals();
                }
                else if (args.PropertyName == nameof(UpdateContext.DialogButtonEnabled) && !ctx.DialogButtonEnabled)
                {
                    ResetConfirmCancel();
                }
            };
            ctx.PropertyChanged += onContextChanged;
            dialog.Closed += (_, _) =>
            {
                confirmTimer.Stop();
                ctx.PropertyChanged -= onContextChanged;
                if (ReferenceEquals(UpdateDialog?.Dialog, dialog))
                {
                    UpdateDialog = null;
                }
            };
            dialog.Closing += (ContentDialog sender, ContentDialogClosingEventArgs args) =>
            {
                if (_hidingUpdateDialog || ctx.ReadyToRestart)
                {
                    confirmTimer.Stop();
                    return;
                }
                if (!ctx.DialogButtonEnabled)
                {
                    args.Cancel = true;
                    return;
                }
                if (!confirmingCancel)
                {
                    args.Cancel = true;
                    confirmingCancel = true;
                    ctx.DialogButtonText = Lang.UpdatePrompt_ConfirmCancel;
                    SyncButtonVisuals();
                    confirmTimer.Start();
                    return;
                }
                confirmTimer.Stop();
                confirmingCancel = false;
                onCancelRequested?.Invoke();
            };

            return MainService.ShowAsync(dialog, default);
        }

        public void ClearUpdateDialog()
        {
            if (UpdateDialog != null)
            {
                _hidingUpdateDialog = true;
                try
                {
                    UpdateDialog.Dialog.Hide();
                    UpdateDialog = null;
                }
                finally
                {
                    _hidingUpdateDialog = false;
                }
            }
        }

        public async Task<ContentDialogResult> ShowCaptureTestDialogAsync(string filename, int width, int height)
        {
            // Init
            var content = new CaptureTestDialogContent();
            content.CapturedImage.Source = new BitmapImage(new Uri(Path.Combine(Configuration.LogDir, filename), UriKind.Absolute));

            // Show dialog
            var styledDialog = new StyledContentDialog();
            styledDialog.Title = $"{Lang.CaptureType_FrameSizePrompt} {width} x {height}";
            var dialog = styledDialog.Dialog;
            dialog.Content = content;
            dialog.CloseButtonText = Lang.OK;
            dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Checkmark24);
            dialog.CloseButtonAppearance    = ControlAppearance.Success;
            dialog.IsPrimaryButtonEnabled   = false;
            dialog.IsSecondaryButtonEnabled = false;
            dialog.DialogMargin = new Thickness(0, -20, 0, -5);

            ContentDialogResult result = await MainService.ShowAsync(dialog, default);
            return result;
        }

        public async Task ShowDonateDialogAsync()
        {
            // Init
            var content = new DonateDialogContent();

            // Show dialog
            var styledDialog = new StyledContentDialog();
            styledDialog.Title = Lang.Donate;
            var dialog = styledDialog.Dialog;
            dialog.Content = content;
            dialog.CloseButtonText = Lang.UpdatePrompt_Later;
            dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Dismiss24);
            dialog.IsPrimaryButtonEnabled = false;
            dialog.IsSecondaryButtonEnabled = false;
            dialog.DialogMargin = new Thickness(0, -20, 0, -5);

            ContentDialogResult result = await MainService.ShowAsync(dialog, default);
        }

        public async Task<ContentDialogResult> ShowWelcomeDialogAsync()
        {
            // Init
            var content = new WelcomeDialogContent();

            // Show dialog
            var styledDialog = new StyledContentDialog();
            styledDialog.Title = Lang.Welcome_Title;
            var dialog = styledDialog.Dialog;
            dialog.Content = content;
            dialog.PrimaryButtonText = Lang.Donate_ButtonText;
            dialog.PrimaryButtonIcon = new SymbolIcon(SymbolRegular.Heart24);
            dialog.PrimaryButtonAppearance = ControlAppearance.Danger;
            dialog.CloseButtonText = Lang.UpdatePrompt_Later;
            dialog.CloseButtonIcon = new SymbolIcon(SymbolRegular.Dismiss24);
            dialog.IsSecondaryButtonEnabled = false;
            dialog.DialogMargin = new Thickness(0, -20, 0, -5);

            ContentDialogResult result = await MainService.ShowAsync(dialog, default);
            return result;
        }

        private async Task _ShowWelcomeOrChangelogAsync()
        {
            // Welcome dialog & Changelog dialog
            bool guid_newly_created = Configuration.Get<bool>("guid_newly_created");
            bool just_updated = Configuration.Get<bool>("just_updated");

            if (!guid_newly_created && just_updated)
            {
                StyledContentDialog? styledDialog = null;
                try
                {
                    string version = Configuration.AppVersion.InfoName;
                    string changeLogPath = Path.Combine(Configuration.ChangeLogDir, $"{version}.md");
                    if (File.Exists(changeLogPath))
                    {
                        string body = File.ReadAllText(changeLogPath);
                        styledDialog = GetReleaseLogDialog($"{Lang.CurrentVersion_Title} : v{version}", body, true);
                    }
                    else
                    {
                        Configuration.Logger.LogWarning($"[ShowStartupDialog] Just updated, but release log file not found.");
                    }
                }
                catch (Exception ex)
                { 
                    Configuration.Logger.LogError($"[ShowStartupDialog] Failed to read release log: {ex.Message}");
                }

                if (styledDialog != null)
                {
                    ContentDialogResult result = await MainService.ShowAsync(styledDialog.Dialog, default);
                    if (result == ContentDialogResult.Primary)
                    {
                        await ShowDonateDialogAsync();
                    }
                    return;
                }
            }

            if (just_updated || guid_newly_created)
            {
                ContentDialogResult result = await ShowWelcomeDialogAsync();
                if (result == ContentDialogResult.Primary)
                {
                    await ShowDonateDialogAsync();
                }
            }
        }

        public async Task ShowStartupDialogIfNeededAsync(Func<Task> OnDialogClosed)
        {
            // Start notice fetch task
            var fetchNoticesTask = GetNoticesDialog();

            await _ShowWelcomeOrChangelogAsync();

            // Show notice if needed
            StyledContentDialog? noticesDialog = await fetchNoticesTask;
            if (noticesDialog != null)
            {
                await MainService.ShowAsync(noticesDialog.Dialog, default);
            }

            await OnDialogClosed();
        }

        public async Task<ContentDialogResult> ShowPlainTextDialogAsync(
            string title, string text, ControlAppearance confirmAppearance, SymbolRegular confirmIcon)
        {
            var content = new PlainTextDialogContent();
            content.TextBlock.Text = text;
            // Show dialog
            var styledDialog = new StyledContentDialog();
            styledDialog.Title = title;
            var dialog = styledDialog.Dialog;
            dialog.Content = content;
            dialog.PrimaryButtonText = Lang.Yes;
            dialog.CloseButtonText   = Lang.No;
            dialog.PrimaryButtonAppearance = confirmAppearance;
            dialog.PrimaryButtonIcon = new SymbolIcon(confirmIcon);
            dialog.CloseButtonIcon   = new SymbolIcon(SymbolRegular.Dismiss24);
            dialog.IsSecondaryButtonEnabled = false;
            dialog.DialogMargin = new Thickness(0, -20, 0, -5);

            ContentDialogResult result = await MainService.ShowAsync(dialog, default);
            return result;
        }

        public async Task ShowRestartDialogAsync()
        {
            ContentDialogResult result = await ShowPlainTextDialogAsync(
                Lang.Restart_Title, Lang.Restart_Prompt, ControlAppearance.Success, SymbolRegular.Checkmark24);
            if (result == ContentDialogResult.Primary)
            {
                Configuration.SetTemporal("restart", true);
                Application.Current.Shutdown();
            }
        }
    }
}
