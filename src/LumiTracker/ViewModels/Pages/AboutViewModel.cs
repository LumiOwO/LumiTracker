using LumiTracker.UI.Services;
using Wpf.Ui.Controls;
using LumiTracker.Config;

namespace LumiTracker.ViewModels.Pages
{
    public partial class AboutViewModel : ObservableObject, INavigationAware
    {
        private bool _isInitialized = false;

        [ObservableProperty]
        private string _appVersion = "";

        [ObservableProperty]
        private string _gameVersion = "";

        [ObservableProperty]
        private Visibility _gameVersionVisibility = Visibility.Collapsed;

        public void OnNavigatedTo()
        {
            if (!_isInitialized)
            {
                InitializeViewModel();
            }
        }

        public void OnNavigatedFrom() { }

        private void InitializeViewModel()
        {
            AppVersion = $"{Lang.AppName} v{Configuration.AppVersion}";
            GameVersion = Configuration.GameVersion;
            GameVersionVisibility = string.IsNullOrEmpty(GameVersion)
                ? Visibility.Collapsed
                : Visibility.Visible;
            _isInitialized = true;
        }

        [RelayCommand]
        public async Task OnLocateLogFile()
        {
            await ShellHelper.RevealInExplorerAsync(Configuration.LogFilePath);
        }

        [RelayCommand]
        public async Task OnLocateAppDir()
        {
            await ShellHelper.RevealInExplorerAsync(Configuration.AppDir);
        }
    }
}
