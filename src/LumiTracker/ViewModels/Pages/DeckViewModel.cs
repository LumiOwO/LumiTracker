using LumiTracker.Config;
using LumiTracker.Models;
using LumiTracker.Services;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Decks;
using System.Diagnostics;
using System.Windows.Input;
using System.Windows.Data;
using System.ComponentModel;
using System.Collections.ObjectModel;
using Wpf.Ui;
using Wpf.Ui.Controls;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using Microsoft.Extensions.Logging;

namespace LumiTracker.ViewModels.Pages
{
    enum EControlButtonType : int
    {
        //SetAsActiveDeck,
        EditDeckName,
        ReimportDeck,
        ShareDeck,
        SelectedDeckOperationLast = ShareDeck,

        AddNewDeck,
        DeleteDeck,

        NumControlButtons
    }

    public partial class ControlButton : ObservableObject
    {
        public LocalizationTextItem TextItem { get; }
        public SymbolRegular Icon { get; }
        public ICommand ClickCommand { get; }
        public ControlAppearance Appearance { get; }

        [ObservableProperty]
        private bool _isEnabled = true;
        [ObservableProperty]
        private double _opacity = 1.0;
        partial void OnIsEnabledChanged(bool oldValue, bool newValue)
        {
            Opacity = IsEnabled ? 1.0 : 0.3;
        }

        public ControlButton(string textKey, SymbolRegular icon, ICommand command, ControlAppearance appearance, bool isEnabled)
        {
            TextItem = new LocalizationTextItem();
            var binding = LocalizationExtension.Create(textKey);
            BindingOperations.SetBinding(TextItem, LocalizationTextItem.TextProperty, binding);

            Icon         = icon;
            ClickCommand = command;
            Appearance   = appearance;
            IsEnabled    = isEnabled;
        }
    }

    public partial class DeckStatistics : ObservableObject
    {
        private DeckInfo Info { get; }
        private readonly DeckRepository repository;

        [ObservableProperty]
        private BuildStats _total;

        // This is ensured to have at least 1 BuildStats
        [ObservableProperty]
        private ObservableCollection<BuildStats> _allBuildStats = [];

        /////////////////////////
        // UI
        [ObservableProperty]
        private BuildStats _current;

        public BuildStats SelectedBuildVersion => 
            AllBuildStats[Math.Clamp(Info.CurrentVersionIndex ?? 0, 0, AllBuildStats.Count - 1)];

        public DeckStatistics(DeckInfo info, DeckPresentationStore store)
        {
            Info = info;
            repository = store.Repository;
            Info.PropertyChanged += OnDeckInfoPropertyChanged;

            var first = store.Create(Info.Edit);
            _allBuildStats.Add(first);
            if (info.EditVersions != null)
            {
                foreach (BuildEdit edit in info.EditVersions)
                {
                    var stats = store.Create(edit);
                    _allBuildStats.Add(stats);
                }
            }
            _total   = store.Create(null);
            _current = _allBuildStats[0];
        }

        public void UpdateCurrent(bool? IncludeAllBuildVersions, int? CurrentVersionIndex)
        {
            bool IsIncludeAllBuildVersions = IncludeAllBuildVersions ?? false;
            int index = Math.Clamp(CurrentVersionIndex ?? 0, 0, AllBuildStats.Count - 1);
            Configuration.Logger.LogDebug(
                $"[UpdateCurrent] IsTotal = {IsIncludeAllBuildVersions}, BuildIndex = {index}, Guid = {SelectedBuildVersion.Guid}");
            if (!IsIncludeAllBuildVersions)
            {
                Current = AllBuildStats[index];
                Task task = AsyncLoadAt(index);
            }
            else
            {
                Current = Total;
                Task task = AsyncLoadTotal();
            }
            OnPropertyChanged(nameof(SelectedBuildVersion));
        }

        public async Task AsyncLoadTotal()
        {
            await Total.LoadGate.WaitAsync();
            try
            {
                if (Total.IsLoaded)
                {
                    return;
                }
                Total.LoadState = ELoadState.Loading;
                await Task.WhenAll(Enumerable.Range(0, AllBuildStats.Count).Select(AsyncLoadAt));
                if (AllBuildStats.Any(x => !x.IsLoaded))
                {
                    throw new InvalidOperationException("A build could not be loaded.");
                }
                Total.SetRecords(AllBuildStats.SelectMany(x => x.DuelRecords).ToList());
                Total.LoadState = ELoadState.Loaded;
            }
            catch (Exception ex)
            {
                Total.LoadState = ELoadState.NotLoaded;
                Configuration.Logger.LogError(ex, "Failed to load total deck statistics.");
            }
            finally
            {
                Total.LoadGate.Release();
            }
        }

        public async Task AsyncLoadAt(int index)
        {
            BuildStats stats = AllBuildStats[index];
            await stats.LoadGate.WaitAsync();
            try
            {
                if (stats.IsLoaded)
                {
                    return;
                }
                stats.LoadState = ELoadState.Loading;
                await stats.LoadDataAsync();
                stats.LoadState = ELoadState.Loaded;
            }
            catch (Exception ex)
            {
                stats.LoadState = ELoadState.NotLoaded;
                Configuration.Logger.LogError(ex, "Failed to load deck statistics.");
            }
            finally
            {
                stats.LoadGate.Release();
            }
        }

        public async Task AddRecord(DuelRecord record)
        {
            var stats = SelectedBuildVersion;
            await AsyncLoadAt(AllBuildStats.IndexOf(stats));
            await repository.SaveRecordAsync(new DeckBuildData { Guid = stats.Guid, ShareCode = stats.Edit.ShareCode },
                DeckPresentationMapper.ToData(record));
            AddPersistedRecord(stats, record);
        }

        public void AddPersistedRecord(BuildStats stats, DuelRecord record)
        {
            record.Expired = record.EndTime <= stats.Edit.CreatedAt;
            if (stats.IsLoaded)
            {
                stats.AddRecord(record);
            }
            if (Total.IsLoaded)
            {
                Total.AddRecord(record);
            }
        }

        public async Task RemoveRecord(DuelRecord record)
        {
            var stats = SelectedBuildVersion;
            try
            {
                await repository.RemoveRecordAsync(stats.Guid, record.EndTime);
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "Failed to remove duel record.");
                return;
            }
            stats.RemoveRecord(record);
            if (Total.IsLoaded)
            {
                Total.RemoveRecord(record);
            }
        }

        private void OnDeckInfoPropertyChanged(object? sender, PropertyChangedEventArgs e)
        {
            if (e.PropertyName == nameof(DeckInfo.IncludeAllBuildVersions) || e.PropertyName == nameof(DeckInfo.CurrentVersionIndex))
            {
                UpdateCurrent(Info.IncludeAllBuildVersions, Info.CurrentVersionIndex);
            }
        }

        public int FindMatchedBuildVersionIndex(int cid0, int cid1, int cid2)
        {
            string sortedKey = DeckUtils.CharacterIdsToKey(cid0, cid1, cid2, ignoreOrder: true);
            string originKey = DeckUtils.CharacterIdsToKey(cid0, cid1, cid2, ignoreOrder: false);
            return FindMatchedBuildVersionIndex(sortedKey, originKey);
        }

        public int FindMatchedBuildVersionIndex(string sortedKey, string originKey)
        {
            if (sortedKey == DeckUtils.UnknownCharactersKey || originKey == DeckUtils.UnknownCharactersKey) return -1;

            // Check selected build first
            string selected_sortedKey = DeckUtils.CharacterIdsToKey(SelectedBuildVersion.CharacterIds, ignoreOrder: true);
            if (sortedKey != selected_sortedKey) return -1;
            string selected_originKey = DeckUtils.CharacterIdsToKey(SelectedBuildVersion.CharacterIds, ignoreOrder: false);
            if (originKey == selected_originKey) return Info.CurrentVersionIndex ?? 0;

            // Check other builds, latest version first
            for (int i = AllBuildStats.Count - 1; i >= 0; i--)
            {
                BuildStats stats = AllBuildStats[i];
                if (stats == SelectedBuildVersion) continue;

                if (originKey == DeckUtils.CharacterIdsToKey(stats.CharacterIds, ignoreOrder: false))
                {
                    return i;
                }
            }

            return -1;
        }
    }

    public partial class DeckItem : ObservableObject
    {
        [ObservableProperty]
        private DeckInfo _info;

        [ObservableProperty]
        private DeckStatistics _stats;

        [ObservableProperty]
        private bool _isActive = false;

        public DeckItem(DeckInfo deckInfo, DeckPresentationStore store)
        {
            _info  = deckInfo;
            _stats = new DeckStatistics(deckInfo, store);
        }

        public void LoadCurrent()
        {
            Stats.UpdateCurrent(Info.IncludeAllBuildVersions, Info.CurrentVersionIndex);
        }
    }

    public delegate void OnSelectedCurrentVersionIndexChangedCallback(DeckItem? SelectedDeckItem);

    public delegate void OnBuildVersionListChangedCallback(DeckItem? SelectedDeckItem);

    public partial class DeckViewModel : ObservableObject, INavigationAware, IDeckSummaryProvider, IDuelRecordSink
    {
        [ObservableProperty]
        private ObservableCollection<DeckItem> _deckItems = [];

        [ObservableProperty]
        private int _selectedIndex = -1;

        [ObservableProperty]
        private int _activeDeckIndex = -1;

        [ObservableProperty]
        private DeckItem? _selectedDeckItem = null;

        public event OnSelectedCurrentVersionIndexChangedCallback? SelectedCurrentVersionIndexChanged;

        public event OnBuildVersionListChangedCallback? BuildVersionListChanged;

        public bool IsChangingDeckItem { get; private set; } = false;

        [ObservableProperty]
        private ControlButton[] _buttons = new ControlButton[(int)EControlButtonType.NumControlButtons];

        private ISnackbarService? SnackbarService;

        private StyledContentDialogService? ContentDialogService;

        private readonly DeckPresentationStore store;
        private readonly object _saveSync = new();
        private Task _pendingDeckSave = Task.CompletedTask;
        public event Action? SnapshotChanged;
        private DeckSummarySnapshot snapshot = DeckSummarySnapshot.Empty;
        private IReadOnlyDictionary<Guid, string> _buildShareCodes = new Dictionary<Guid, string>();

        public DeckSummarySnapshot GetSnapshot() => Volatile.Read(ref snapshot);

        public DeckViewModel(ISnackbarService? snackbarService, StyledContentDialogService? contentDialogService,
            DeckPresentationStore store)
        {
            this.store = store;
            /////////////////////////
            // Services
            SnackbarService = snackbarService;
            ContentDialogService = contentDialogService;

            /////////////////////////
            // Init buttons
            //Buttons[(int)EControlButtonType.SetAsActiveDeck] = new ControlButton(
            //    textKey    : "SetAsActiveDeck",
            //    icon       : SymbolRegular.Checkmark24,
            //    command    : SetAsActiveDeckClickedCommand,
            //    appearance : ControlAppearance.Caution,
            //    isEnabled  : false
            //);
            Buttons[(int)EControlButtonType.EditDeckName] = new ControlButton(
                textKey    : "EditDeckName",
                icon       : SymbolRegular.Pen24,
                command    : EditDeckNameClickedCommand,
                appearance : ControlAppearance.Secondary,
                isEnabled  : false
            );
            Buttons[(int)EControlButtonType.ReimportDeck] = new ControlButton(
                textKey    : "ReimportDeck",
                icon       : SymbolRegular.ArrowSync24,
                command    : ReimportDeckClickedCommand,
                appearance : ControlAppearance.Secondary,
                isEnabled  : false
            );
            Buttons[(int)EControlButtonType.ShareDeck] = new ControlButton(
                textKey    : "ShareDeck",
                icon       : SymbolRegular.Share24,
                command    : ShareDeckClickedCommand,
                appearance : ControlAppearance.Secondary,
                isEnabled  : false
            );
            Buttons[(int)EControlButtonType.AddNewDeck] = new ControlButton(
                textKey    : "AddNewDeck",
                icon       : SymbolRegular.AddCircle24,
                command    : AddNewDeckClickedCommand,
                appearance : ControlAppearance.Info,
                isEnabled  : true
            );
            Buttons[(int)EControlButtonType.DeleteDeck] = new ControlButton(
                textKey    : "DeleteDeck",
                icon       : SymbolRegular.Delete24,
                command    : DeleteDeckClickedCommand,
                appearance : ControlAppearance.Danger,
                isEnabled  : true
            );

            LoadDeckInformations();
            DeckItems.CollectionChanged += (_, _) => RefreshSnapshot();
            SelectedCurrentVersionIndexChanged += _ => RefreshSnapshot();
            BuildVersionListChanged += _ => RefreshSnapshot();
            RefreshSnapshot();
        }

        partial void OnSelectedIndexChanged(int oldValue, int newValue)
        {
            Configuration.Logger.LogDebug($"[OnSelectedIndexChanged] {oldValue} -> {newValue}");
            Select(newValue);
        }

        partial void OnActiveDeckIndexChanged(int oldValue, int newValue)
        {
            Configuration.Logger.LogDebug($"[OnActiveDeckIndexChanged] {oldValue} -> {newValue}");
            if (oldValue >= 0 && oldValue < DeckItems.Count)
            {
                DeckItems[oldValue].IsActive = false;
            }
            if (newValue >= 0 && newValue < DeckItems.Count)
            {
                DeckItems[newValue].IsActive = true;
                DeckItems[newValue].LoadCurrent();
            }
        }

        public void AddRecordToActiveDeck(DuelRecord record)
        {
            if (ActiveDeckIndex < 0 || ActiveDeckIndex >= DeckItems.Count)
            {
                Configuration.Logger.LogError($"[AddRecordToActiveDeck] Invalid ActiveDeckIndex {ActiveDeckIndex}");
                return;
            }

            Application.Current.Dispatcher.InvokeAsync(async () =>
            {
                await DeckItems[ActiveDeckIndex].Stats.AddRecord(record);
            });
        }

        private void Select(int index)
        {
            ///////////////////////
            // Check index
            bool valid = (index >= 0);
            for (EControlButtonType i = 0; i <= EControlButtonType.SelectedDeckOperationLast; i++)
            {
                Buttons[(int)i].IsEnabled = valid;
            }

            IsChangingDeckItem = true;
            if (valid)
            {
                Configuration.Logger.LogDebug($"Select deck[{index}], {DeckItems.Count} decks in total");
                SelectedDeckItem = DeckItems[index];
                SelectedDeckItem.LoadCurrent();
            }
            else
            {
                SelectedDeckItem = null;
            }
            IsChangingDeckItem = false;
            SelectedCurrentVersionIndexChanged?.Invoke(SelectedDeckItem);
        }

        public void OnCurrentVersionIndexChanged(int CurrentVersionIndex)
        {
            if (SelectedDeckItem == null) return;

            SelectedDeckItem.Info.CurrentVersionIndex = CurrentVersionIndex;
        }

        public void LoadDeckInformations()
        {
            try
            {
                var data = store.Repository.LoadDecksAsync().GetAwaiter().GetResult();
                foreach (var item in DeckItems)
                {
                    item.Info.PropertyChanged -= OnDeckInfoPropertyChanged;
                }
                DeckItems.Clear();
                foreach (var item in data)
                {
                    var info = DeckPresentationMapper.ToInfo(item);
                    info.PropertyChanged += OnDeckInfoPropertyChanged;
                    DeckItems.Add(new DeckItem(info, store));
                }
                RefreshSnapshot();
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "Failed to load user decks.");
            }
        }

        public void SaveDeckInformations()
        {
            RefreshSnapshot();
            var payload = DeckItems.Select(x => DeckPresentationMapper.ToData(x.Info)).ToArray();
            lock (_saveSync)
            {
                Task previous = _pendingDeckSave;
                _pendingDeckSave = SaveDecksAfterAsync(previous, payload);
            }
        }

        private async Task SaveDecksAfterAsync(Task previous, DeckInfoData[] payload)
        {
            try
            {
                await previous.ConfigureAwait(false);
                await store.Repository.SaveDecksAsync(payload).ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "Failed to save user decks.");
            }
        }

        public Task FlushPendingSavesAsync()
        {
            lock (_saveSync)
            {
                return _pendingDeckSave;
            }
        }

        private void RefreshSnapshot()
        {
            var entries = new List<DeckSummary>();
            var shareCodes = new Dictionary<Guid, string>();
            for (int index = 0; index < DeckItems.Count; index++)
            {
                var item = DeckItems[index];
                int selected = item.Info.CurrentVersionIndex ?? 0;
                var versions = item.Stats.AllBuildStats;
                foreach (var versionBuild in versions)
                {
                    if (versionBuild.Guid != Guid.Empty && !shareCodes.ContainsKey(versionBuild.Guid))
                    {
                        shareCodes[versionBuild.Guid] = versionBuild.Edit.ShareCode;
                    }
                }
                string selectedKey = selected >= 0 && selected < versions.Count
                    ? DeckCoreUtils.CharacterIdsToKey(versions[selected].CharacterIds)
                    : DeckCoreUtils.UnknownCharactersKey;
                foreach (int version in Enumerable.Range(0, versions.Count)
                    .OrderByDescending(x => x == selected).ThenByDescending(x => x))
                {
                    var build = versions[version];
                    if (build.Cards.Length == 33 && DeckCoreUtils.CharacterIdsToKey(build.CharacterIds) == selectedKey)
                    {
                        entries.Add(new DeckSummary(build.CharacterIds, build.Cards.Skip(3), build.Edit.ShareCode,
                            build.Edit.Name, index, version, item.Info.LastModified));
                    }
                }
            }
            Volatile.Write(ref _buildShareCodes, shareCodes);
            Volatile.Write(ref snapshot, new DeckSummarySnapshot(entries));
            SnapshotChanged?.Invoke();
        }

        public async Task SaveAsync(Guid buildId, DuelRecordData record, CancellationToken ct = default)
        {
            var shareCodes = Volatile.Read(ref _buildShareCodes);
            if (!shareCodes.TryGetValue(buildId, out string? shareCode))
            {
                return;
            }

            // Persist off the UI thread so synchronous shutdown flushes cannot deadlock.
            await store.Repository.SaveRecordAsync(new DeckBuildData { Guid = buildId, ShareCode = shareCode }, record, ct)
                .ConfigureAwait(false);

            var dispatcher = Application.Current?.Dispatcher;
            if (dispatcher != null && !dispatcher.HasShutdownStarted && !dispatcher.HasShutdownFinished)
            {
                _ = dispatcher.InvokeAsync(() => ApplyPersistedRecordToUiAsync(buildId, record));
            }
        }

        private async Task ApplyPersistedRecordToUiAsync(Guid buildId, DuelRecordData record)
        {
            try
            {
                var matches = DeckItems.SelectMany(item => item.Stats.AllBuildStats
                    .Where(build => build.Guid == buildId).Select(build => (item.Stats, Build: build))).ToArray();
                if (matches.Length == 0)
                {
                    return;
                }

                foreach (var match in matches)
                {
                    if (match.Build.IsLoading)
                    {
                        int buildIndex = match.Stats.AllBuildStats.IndexOf(match.Build);
                        if (buildIndex >= 0)
                        {
                            await match.Stats.AsyncLoadAt(buildIndex);
                        }
                    }
                }

                var build = matches[0].Build;
                var view = DeckPresentationMapper.ToRecord(record);
                view.Expired = view.EndTime <= build.Edit.CreatedAt;
                if (build.IsLoaded && !build.DuelRecords.Any(x => x.EndTime == view.EndTime))
                {
                    build.AddRecord(view);
                }
                foreach (var stats in matches.Select(x => x.Stats).Distinct())
                {
                    if (stats.Total.IsLoaded && !stats.Total.DuelRecords.Any(x => x.EndTime == view.EndTime))
                    {
                        stats.Total.AddRecord(view);
                    }
                }
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "Failed to update UI after saving duel record.");
            }
        }

        private bool DisableAutoSaveWhenDeckInfoChanged { get; set; } = false;
        private void OnDeckInfoPropertyChanged(object? sender, PropertyChangedEventArgs e)
        {
            RefreshSnapshot();
            if (e.PropertyName == nameof(DeckInfo.LastModified))
            {
                return;
            }

            if (SelectedDeckItem != null && SelectedDeckItem.Info == sender)
            {
                SelectedDeckItem.Info.LastModified = DateTime.Now;
            }
            if (e.PropertyName == nameof(DeckInfo.CurrentVersionIndex))
            {
                SelectedCurrentVersionIndexChanged?.Invoke(SelectedDeckItem);
            }

            if (!DisableAutoSaveWhenDeckInfoChanged)
            {
                SaveDeckInformations();
            }
        }

        private void AddNewDeck(string sharecode, int[] cards)
        {
            var info = new DeckInfo()
            {
                LastModified  = DateTime.Now,
                Edit = {
                    ShareCode = sharecode,
                    CreatedAt = DateTime.Now,
                },
            };
            info.PropertyChanged += OnDeckInfoPropertyChanged;
            DeckItems.Add(new DeckItem(info, store));
            SelectedIndex = DeckItems.Count - 1;
            SaveDeckInformations();
        }

        private void ReimportDeck(string sharecode, int[] cards)
        {
            var item = SelectedDeckItem!;
            // If characters changed, create a new deck
            string oldKey = DeckUtils.CharacterIdsToKey(item.Stats.SelectedBuildVersion.CharacterIds, ignoreOrder: true);
            string newKey = DeckUtils.CharacterIdsToKey(cards[0], cards[1], cards[2], ignoreOrder: true);
            if (oldKey != newKey)
            {
                AddNewDeck(sharecode, cards);
                return;
            }

            // If build already added, change current build version to it
            Guid guid = DeckUtils.DeckBuildGuid(cards);
            var allStats = item.Stats.AllBuildStats;
            for (int i = 0; i < allStats.Count; i++)
            {
                if (allStats[i].Guid == guid)
                {
                    DisableAutoSaveWhenDeckInfoChanged = true;

                    item.Info.CurrentVersionIndex = i;
                    if (i == 0)
                    {
                        item.Info.Edit.ShareCode = sharecode;
                    }
                    else
                    {
                        item.Info.EditVersions![i - 1].ShareCode = sharecode;
                    }
                    
                    DisableAutoSaveWhenDeckInfoChanged = false;
                    SaveDeckInformations();
                    return;
                }
            }

            // Add new build version
            DisableAutoSaveWhenDeckInfoChanged = true;
            BuildEdit edit = new BuildEdit(item.Info) 
            { 
                ShareCode = sharecode, 
                Name      = item.Stats.SelectedBuildVersion.Edit.Name,
                CreatedAt = DateTime.Now,
            };
            if (item.Info.EditVersions != null)
            {
                item.Info.EditVersions.Add(edit);
            }
            else
            {
                item.Info.EditVersions = [edit];
            }
            item.Stats.AllBuildStats.Add(store.Create(edit));
            item.Info.CurrentVersionIndex = item.Stats.AllBuildStats.Count - 1;

            DisableAutoSaveWhenDeckInfoChanged = false;
            SaveDeckInformations();

            BuildVersionListChanged?.Invoke(item);
        }

        [RelayCommand]
        private void OnSetAsActiveDeckClicked()
        {
            Configuration.Logger.LogDebug("OnSetAsActiveDeckClicked");
            if (SelectedIndex < 0 || SelectedDeckItem == null)
            {
                return;
            }

            ActiveDeckIndex = SelectedIndex;
            //SaveDeckInformations();

            string deckName = DeckUtils.GetActualDeckName(SelectedDeckItem.Stats.SelectedBuildVersion);
            SnackbarService?.Show(
                Lang.SetAsActiveSuccess_Title,
                Lang.SetAsActiveSuccess_Message + deckName,
                ControlAppearance.Success,
                new SymbolIcon(SymbolRegular.CheckmarkCircle24),
                TimeSpan.FromSeconds(2)
            );
        }

        [RelayCommand]
        private async Task OnEditDeckNameClicked()
        {
            Configuration.Logger.LogDebug("OnEditDeckNameClicked");
            if (SelectedIndex < 0 || SelectedDeckItem == null || ContentDialogService == null)
            {
                return;
            }

            string? placeholder = SelectedDeckItem.Stats.SelectedBuildVersion.Edit.Name;
            if (string.IsNullOrWhiteSpace(placeholder))
            {
                placeholder = "";
            }
            var (result, name) = await ContentDialogService.ShowTextInputDialogAsync(
                Lang.EditDeckName_Title,
                placeholder,
                Lang.EditDeckName_Placeholder
            );

            if (result == ContentDialogResult.Primary)
            {
                if (string.IsNullOrWhiteSpace(name)) name = null;
                SelectedDeckItem.Stats.SelectedBuildVersion.Edit.Name = name;
            }
        }

        [RelayCommand]
        private async Task OnReimportDeckClicked()
        {
            Configuration.Logger.LogDebug("OnReimportDeckClicked");
            if (SelectedIndex < 0 || SelectedDeckItem == null || ContentDialogService == null)
            {
                return;
            }

            var (result, sharecode) = await ContentDialogService.ShowTextInputDialogAsync(
                Lang.ReimportDeck_Title,
                "",
                Lang.ImportDeck_Placeholder
            );

            if (result == ContentDialogResult.Primary)
            {
                int[]? cards = DeckUtils.DecodeShareCode(sharecode);
                if (cards != null)
                {
                    ReimportDeck(sharecode, cards);
                }
                else
                {
                    Configuration.Logger.LogWarning($"[OnReimportDeckClicked] Invalid share code: {sharecode}");
                    SnackbarService?.Show(
                        Lang.InvalidSharingCode_Title,
                        Lang.InvalidSharingCode_Message + sharecode,
                        ControlAppearance.Danger,
                        new SymbolIcon(SymbolRegular.DismissCircle24),
                        TimeSpan.FromSeconds(3)
                    );
                }
            }
        }

        [RelayCommand]
        private void OnShareDeckClicked()
        {
            Configuration.Logger.LogDebug("OnShareDeckClicked");
            if (SelectedIndex < 0 || SelectedDeckItem == null)
            {
                return;
            }

            string sharecode = SelectedDeckItem.Stats.SelectedBuildVersion.Edit.ShareCode;
            Clipboard.SetText(sharecode);
            SnackbarService?.Show(
                Lang.CopyToClipboard,
                $"{sharecode}",
                ControlAppearance.Success,
                new SymbolIcon(SymbolRegular.CheckmarkCircle24),
                TimeSpan.FromSeconds(2)
            );
        }

        [RelayCommand]
        private async Task OnAddNewDeckClicked()
        {
            Configuration.Logger.LogDebug("OnAddNewDeckClicked");
            if (ContentDialogService == null)
            {
                return;
            }

            var (result, sharecode) = await ContentDialogService.ShowTextInputDialogAsync(
                Lang.ImportDeck_Title, 
                "",
                Lang.ImportDeck_Placeholder
            );

            if (result == ContentDialogResult.Primary)
            {
                int[]? cards = DeckUtils.DecodeShareCode(sharecode);
                if (cards != null)
                {
                    AddNewDeck(sharecode, cards);
                }
                else
                {
                    Configuration.Logger.LogWarning($"[OnAddNewDeckClicked] Invalid share code: {sharecode}");
                    SnackbarService?.Show(
                        Lang.InvalidSharingCode_Title,
                        Lang.InvalidSharingCode_Message + sharecode,
                        ControlAppearance.Danger,
                        new SymbolIcon(SymbolRegular.DismissCircle24),
                        TimeSpan.FromSeconds(3)
                    );
                }
            }
        }

        [RelayCommand]
        private async Task OnDeleteDeckClicked()
        {
            Configuration.Logger.LogDebug("OnDeleteDeckClicked");
            if (SelectedIndex < 0 || SelectedDeckItem == null || ContentDialogService == null)
            {
                return;
            }

            string name = DeckUtils.GetActualDeckName(SelectedDeckItem.Stats.SelectedBuildVersion);
            var result = await ContentDialogService.ShowDeleteConfirmDialogAsync(name);

            bool deleteAll = (result == ContentDialogResult.Primary)
                || (result == ContentDialogResult.Secondary && SelectedDeckItem.Stats.AllBuildStats.Count <= 1);
            bool deleteCurrent = (!deleteAll) && (result == ContentDialogResult.Secondary);

            if (deleteAll)
            {
                Configuration.Logger.LogDebug($"Before delete: SelectedIndex = {SelectedIndex}, ActiveDeckIndex = {ActiveDeckIndex}");

                int prevSelectedIndex = SelectedIndex;
                DeckItems.RemoveAt(SelectedIndex); // SelectedIndex -> -1

                // Update active index
                if (prevSelectedIndex == ActiveDeckIndex)
                {
                    ActiveDeckIndex = -1;
                }
                else if (prevSelectedIndex < ActiveDeckIndex)
                {
                    ActiveDeckIndex--;
                }
                else // (prevSelectedIndex > ActiveDeckIndex)
                {

                }

                // Restore SelectedIndex
                SelectedIndex = Math.Min(prevSelectedIndex, DeckItems.Count - 1);

                Configuration.Logger.LogDebug($"After delete: SelectedIndex = {SelectedIndex}, ActiveDeckIndex = {ActiveDeckIndex}");

                SaveDeckInformations();
            }
            else if (deleteCurrent)
            {
                DisableAutoSaveWhenDeckInfoChanged = true;

                int index = SelectedDeckItem.Info.CurrentVersionIndex ?? 0;
                Configuration.Logger.LogDebug($"Before delete: CurrentVersionIndex = {index}, Totals = {SelectedDeckItem.Stats.AllBuildStats.Count}");
                
                if (index == 0)
                {
                    SelectedDeckItem.Info.Edit = SelectedDeckItem.Stats.AllBuildStats[1].Edit;
                    SelectedDeckItem.Info.EditVersions?.RemoveAt(0);
                    SelectedDeckItem.Stats.AllBuildStats.RemoveAt(0);
                }
                else
                {
                    SelectedDeckItem.Info.EditVersions?.RemoveAt(index - 1);
                    SelectedDeckItem.Stats.AllBuildStats.RemoveAt(index);
                }
                SelectedDeckItem.Info.CurrentVersionIndex = Math.Min(index, SelectedDeckItem.Stats.AllBuildStats.Count - 1);

                Configuration.Logger.LogDebug($"After delete: CurrentVersionIndex = {index}, Totals = {SelectedDeckItem.Stats.AllBuildStats.Count}");
                DisableAutoSaveWhenDeckInfoChanged = false;
                SaveDeckInformations();

                BuildVersionListChanged?.Invoke(SelectedDeckItem);
            }
        }

        public void OnNavigatedTo()
        {
            if (ActiveDeckIndex >= 0 && ActiveDeckIndex < DeckItems.Count)
            {
                SelectedIndex = ActiveDeckIndex;
            }
            else if (SelectedIndex < 0 && DeckItems.Count > 0)
            {
                SelectedIndex = 0;
            }
        }

        public void OnNavigatedFrom() 
        {

        }
    }
}
