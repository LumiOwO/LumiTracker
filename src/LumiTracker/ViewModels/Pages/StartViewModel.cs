using LumiTracker.Views.Windows;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Protocol;
using Newtonsoft.Json.Linq;
using LumiTracker.Config;
using LumiTracker.Models;
using Microsoft.Extensions.Logging;
using System.Windows.Media;
using System.Windows.Data;
using LumiTracker.Services;
using System.Diagnostics;

namespace LumiTracker.ViewModels.Pages
{
    public partial class StartViewModel : ObservableObject
    {
        private bool Inited { get; set; } = false;
        private EClientType activeClientType;
        private bool updatingCaptureSelection;

        private DeckWindow _deckWindow;

        private GameWatcher _gameWatcher;
        private readonly IGameEventSource events;

        private readonly StyledContentDialogService _contentDialogService;
        private int unsupportedRatioWarningPending;
        private System.Windows.Window? unsupportedRatioWarningWindow;

        [ObservableProperty]
        private LocalizationTextItem[] _clientTypes = new LocalizationTextItem[(int)EClientType.NumClientTypes];

        [ObservableProperty]
        private int _selectedClientIndex = -1;

        [ObservableProperty]
        private EGameWatcherState _gameWatcherState = EGameWatcherState.Invalid;

        [ObservableProperty]
        private LocalizationTextItem _gameWatcherStateText = new ();

        [ObservableProperty]
        private Brush _gameWatcherStateBrush = Brushes.DarkGray;

        [ObservableProperty]
        private float _FPS = 0.0f;

        [ObservableProperty]
        private string _FPSText = "";

        [ObservableProperty]
        private Brush _FPSBrush = Brushes.LimeGreen;

        [ObservableProperty]
        private Visibility _FPSVisibility = Visibility.Collapsed;

        [ObservableProperty]
        private bool _isGenshinWindowMinimized = false;

        [ObservableProperty]
        private string[] _captureTypes = new string[(int)ECaptureType.NumCaptureTypes];

        [ObservableProperty]
        private int _selectedCaptureIndex = -1;

        [ObservableProperty]
        private Visibility _captureTestButtonVisibility = Visibility.Collapsed;

        [ObservableProperty]
        private LocalizationTextItem _cloudGameHint = new ();

        [ObservableProperty]
        private LocalizationTextItem _cloudGameHint_Web = new();

        [ObservableProperty]
        private bool _captureSelectionEnabled = true;

        [ObservableProperty]
        private bool _showUIOutside = false;

        [ObservableProperty]
        private double _deckWindowHeightRatio = 1.0;

        private void ConfigureCaptureSelection()
        {
            updatingCaptureSelection = true;
            try
            {
                BindingOperations.ClearBinding(CloudGameHint, LocalizationTextItem.TextProperty);
                CloudGameHint.Text = "";
                BindingOperations.ClearBinding(CloudGameHint_Web, LocalizationTextItem.TextProperty);
                CloudGameHint_Web.Text = "";
                if (EnumHelpers.BitBltUnavailable(activeClientType))
                {
                    BindingOperations.SetBinding(CloudGameHint, LocalizationTextItem.TextProperty,
                        LocalizationExtension.Create("CaptureType_CloudGameHint"));
                    if (activeClientType == EClientType.CloudWeb)
                    {
                        BindingOperations.SetBinding(CloudGameHint_Web, LocalizationTextItem.TextProperty,
                            LocalizationExtension.Create("CaptureType_CloudGameHint_Web"));
                    }
                }
                SelectedCaptureIndex = (int)EnumHelpers.ResolveCaptureType(activeClientType,
                    Configuration.GetToken(EnumHelpers.GetCapturePreferenceKey(activeClientType))?.ToString());
                CaptureSelectionEnabled = !EnumHelpers.BitBltUnavailable(activeClientType);
            }
            finally
            {
                updatingCaptureSelection = false;
            }
        }

        partial void OnGameWatcherStateChanged(EGameWatcherState oldValue, EGameWatcherState newValue)
        {
            var binding = LocalizationExtension.Create(newValue);
            BindingOperations.SetBinding(GameWatcherStateText, LocalizationTextItem.TextProperty, binding);

            if (newValue == EGameWatcherState.NoWindowFound)
            {
                IsGenshinWindowMinimized = false;
                GameWatcherStateBrush = Brushes.DarkGray;
                FPSVisibility = CaptureTestButtonVisibility = Visibility.Collapsed;
            }
            else if (newValue == EGameWatcherState.StartingWindowWatcher)
            {
                GameWatcherStateBrush = Brushes.DarkOrange;
                FPSVisibility = CaptureTestButtonVisibility = Visibility.Collapsed;
            }
            else if (newValue == EGameWatcherState.WindowWatcherStarted)
            {
                GameWatcherStateBrush = Brushes.LimeGreen;
                FPSVisibility = CaptureTestButtonVisibility = Visibility.Visible;
                FPS = -1;
            }
            else
            {
                GameWatcherStateBrush = Brushes.DarkGray;
                FPSVisibility = CaptureTestButtonVisibility = Visibility.Collapsed;
            }
        }

        partial void OnFPSChanged(float oldValue, float newValue)
        {
            if (newValue < 20)
            {
                FPSBrush = Brushes.Red;
            }
            else if (newValue < 30)
            {
                FPSBrush = Brushes.Yellow;
            }
            else
            {
                FPSBrush = Brushes.LimeGreen;
            }

            if (newValue < 0)
            {
                FPSText = "FPS : -";
            }
            else
            {
                FPSText = $"FPS : {newValue:F1}";
            }
        }

        partial void OnIsGenshinWindowMinimizedChanged(bool oldValue, bool newValue)
        {
            if (newValue)
            {
                FPS = 0.0f;
            }
        }

        public StartViewModel(IDeckWindow deckWindow, GameWatcher gameWatcher, StyledContentDialogService contentDialogService, IGameEventSource events)
        {
            this.events = events;
            _deckWindow  = (deckWindow as DeckWindow)!;
            _gameWatcher = gameWatcher;
            _contentDialogService = contentDialogService;
        }

        public void Init()
        {
            // Capture types
            for (ECaptureType i = 0; i < ECaptureType.NumCaptureTypes; i++)
            {
                CaptureTypes[(int)i] = i.ToString();
            }

            // Client types
            for (EClientType i = 0; i < EClientType.NumClientTypes; i++)
            {
                var textItem = new LocalizationTextItem();
                var binding  = LocalizationExtension.Create(i);
                BindingOperations.SetBinding(textItem, LocalizationTextItem.TextProperty, binding);
                ClientTypes[(int)i] = textItem;
            }
            activeClientType = Configuration.Get<EClientType>("client_type");
            SelectedClientIndex = (int)activeClientType < (int)EClientType.NumClientTypes
                ? (int)activeClientType : -1;
            ConfigureCaptureSelection();

            Configuration.Logger.LogInformation($"ClientType = {activeClientType}, CaptureType = {(ECaptureType)SelectedCaptureIndex}");

            // Game Watcher State
            GameWatcherState = EGameWatcherState.NoWindowFound;

            ShowUIOutside = Configuration.Get<bool>("show_ui_outside");
            DeckWindowHeightRatio = Configuration.Get<double>("deck_window_height_ratio");
            _deckWindow.SetLocation(ShowUIOutside, DeckWindowHeightRatio);

            // Start game watcher
            _gameWatcher.GenshinWindowFound += OnGenshinWindowFound;
            _gameWatcher.WindowWatcherStart += OnWindowWatcherStart;
            _gameWatcher.WindowWatcherExit  += OnWindowWatcherExit;
            events.EventReceived += OnEventReceived;

            _gameWatcher.Start(activeClientType, (ECaptureType)SelectedCaptureIndex);

            Inited = true;
        }

        private void OnEventReceived(GameEventMessage message)
        {
            switch (message.Event)
            {
                case EGameEvent.CaptureTest:
                    OnCaptureTestDone(message.Data["filename"].Value<string>()!,
                        message.Data["width"].Value<int>(), message.Data["height"].Value<int>());
                    break;
                case EGameEvent.LogFps:
                    OnLogFPS(message.Data["fps"].Value<float>());
                    break;
                case EGameEvent.UnsupportedRatio:
                    OnUnsupportedRatio();
                    break;
            }
        }

        private void OnGenshinWindowFound()
        {
            Application.Current?.Dispatcher.InvokeAsync(() => GameWatcherState = EGameWatcherState.StartingWindowWatcher);
        }

        private void OnWindowWatcherStart(IntPtr hwnd)
        {
            Application.Current?.Dispatcher.InvokeAsync(() =>
            {
                GameWatcherState = EGameWatcherState.WindowWatcherStarted;
                _deckWindow.ShowWindow();
                _deckWindow.AttachTo(hwnd);
                _deckWindow.Snapper!.GenshinWindowResized += OnGenshinWindowResized;
            });
        }

        private void OnWindowWatcherExit()
        {
            Application.Current?.Dispatcher.InvokeAsync(() =>
            {
                unsupportedRatioWarningWindow?.Close();
                GameWatcherState = EGameWatcherState.NoWindowFound;
                if (_deckWindow.Snapper != null)
                {
                    _deckWindow.Snapper.GenshinWindowResized -= OnGenshinWindowResized;
                }
                _deckWindow.Detach();
                _deckWindow.HideWindow();
            });
        }
        private void OnGenshinWindowResized(int width, int height, bool isMinimized, float dpiScale)
        {
            Application.Current?.Dispatcher.InvokeAsync(() => IsGenshinWindowMinimized = isMinimized);
        }

        [RelayCommand]
        public void OnSelectedClientChanged()
        {
            if (!Inited || SelectedClientIndex < 0 || SelectedClientIndex >= (int)EClientType.NumClientTypes
                || activeClientType == (EClientType)SelectedClientIndex)
            {
                return;
            }
            activeClientType = (EClientType)SelectedClientIndex;
            ConfigureCaptureSelection();
            SaveCaptureSelectionAndRestart();
        }

        [RelayCommand]
        public void OnSelectedCaptureChanged()
        {
            if (!Inited || updatingCaptureSelection || !CaptureSelectionEnabled
                || SelectedCaptureIndex < 0 || SelectedCaptureIndex >= (int)ECaptureType.NumCaptureTypes)
            {
                return;
            }
            SaveCaptureSelectionAndRestart();
        }

        private void SaveCaptureSelectionAndRestart()
        {
            ECaptureType SelectedCaptureType = (ECaptureType)SelectedCaptureIndex;
            Configuration.Logger.LogInformation($"ClientType = {activeClientType}, CaptureType = {SelectedCaptureType}");

            GameWatcherState = EGameWatcherState.NoWindowFound;
            unsupportedRatioWarningWindow?.Close();

            Configuration.Set("client_type", activeClientType.ToString(), auto_save: false);
            if (!EnumHelpers.BitBltUnavailable(activeClientType))
            {
                Configuration.Set(EnumHelpers.GetCapturePreferenceKey(activeClientType), SelectedCaptureType.ToString(), auto_save: false);
            }
            Configuration.Save();

            _gameWatcher.ChangeGameClient(activeClientType, SelectedCaptureType);
        }

        [RelayCommand]
        public void OnChangeUIOutside(string newValue)
        {
            ShowUIOutside = (newValue == "1");
        }

        partial void OnShowUIOutsideChanged(bool oldValue, bool newValue)
        {
            if (!Inited) return;
            Configuration.Set("show_ui_outside", newValue);
            _deckWindow.SetLocation(ShowUIOutside, DeckWindowHeightRatio);
        }

        partial void OnDeckWindowHeightRatioChanged(double oldValue, double newValue)
        {
            if (!Inited) return;
            Configuration.Set("deck_window_height_ratio", newValue);
            _deckWindow.SetLocation(ShowUIOutside, DeckWindowHeightRatio);
        }

        [RelayCommand]
        public async Task OnCaptureTest()
        {
            if (IsGenshinWindowMinimized)
                return;

            await _gameWatcher.DumpToBackend(new
            {
                input_type = EInputType.CaptureTest.ToString(),
            });
        }

        public void OnCaptureTestDone(string filename, int width, int height)
        {
            Application.Current?.Dispatcher.InvokeAsync(() =>
            {
                Task task = _contentDialogService.ShowCaptureTestDialogAsync(filename, width, height);
            });
        }

        public void OnLogFPS(float fps)
        {
            Application.Current?.Dispatcher.InvokeAsync(() => FPS = fps);
        }

        private void OnUnsupportedRatio()
        {
            EClientType? clientType = _gameWatcher.ClientType;
            var application = Application.Current;
            if (clientType == null || !EnumHelpers.ShouldShowUnsupportedRatioWarning(clientType.Value)
                || application == null || application.Dispatcher.HasShutdownStarted
                || Interlocked.CompareExchange(ref unsupportedRatioWarningPending, 1, 0) != 0)
            {
                return;
            }
            application.Dispatcher.InvokeAsync(() =>
            {
                try
                {
                    if (_gameWatcher.ClientType != clientType || GameWatcherState != EGameWatcherState.WindowWatcherStarted)
                    {
                        return;
                    }
                    var window = new System.Windows.Window
                    {
                        Title = Lang.AppName,
                        Owner = application.MainWindow,
                        ShowInTaskbar = false,
                        ShowActivated = false,
                        SizeToContent = SizeToContent.WidthAndHeight,
                        Content = new System.Windows.Controls.TextBlock
                        {
                            Text = $"{Lang.UnsupportedRatioWarning}\n{Lang.SupportedRatioInfo}",
                            Margin = new Thickness(24),
                        },
                    };
                    window.Closed += (_, _) =>
                    {
                        unsupportedRatioWarningWindow = null;
                        Interlocked.Exchange(ref unsupportedRatioWarningPending, 0);
                    };
                    unsupportedRatioWarningWindow = window;
                    window.Show();
                }
                catch (Exception ex)
                {
                    unsupportedRatioWarningWindow = null;
                    Configuration.Logger.LogError(ex, "Failed to display the unsupported-ratio warning.");
                }
                finally
                {
                    if (unsupportedRatioWarningWindow == null)
                    {
                        Interlocked.Exchange(ref unsupportedRatioWarningPending, 0);
                    }
                }
            });
        }
    }
}
