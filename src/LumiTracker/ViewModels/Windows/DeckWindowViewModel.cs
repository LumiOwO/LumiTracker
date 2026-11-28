using LumiTracker.Core.Protocol;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.State;
using System.Collections.Specialized;
using System.ComponentModel;
using LumiTracker.Config;
using LumiTracker.Models;
using LumiTracker.ViewModels.Pages;
using LumiTracker.Services;
using System.Windows.Data;
using LumiTracker.Helpers;
using LumiTracker.Watcher;
using Microsoft.Extensions.Logging;
using Newtonsoft.Json.Linq;
using System.Collections.ObjectModel;

#pragma warning disable CS8618

namespace LumiTracker.ViewModels.Windows
{
    public partial class DeckWindowViewModel : ObservableObject
    {
        // ui
        [ObservableProperty]
        private double _mainContentHeightRatio = 0.0;

        [ObservableProperty]
        private bool _isShowing = false;

        [ObservableProperty]
        private LocalizationTextItem _deckWindowTitle = new ();

        // data
        enum EMy : int
        {
            Played = 0,
            InDeck,

            NumLists
        }
        [ObservableProperty]
        private ObservableCollection<CardList> _myCards;

        enum EOp : int
        {
            Played = 0,

            NumLists
        }
        [ObservableProperty]
        private ObservableCollection<CardList> _opCards;

        // TODO: add to MyCards collection
        [ObservableProperty]
        private CardList _trackedCards;

        private readonly HashSet<EActionCard> _cardsToTrack = new(Configuration.Constants.TrackedCards);

        // controls
        [ObservableProperty]
        private bool _gameStarted = false;

        [ObservableProperty]
        private int _round = 0;

        [ObservableProperty]
        private DeckViewModel _deckViewModel;

        private GameEventHook _hook;
        public MatchEventCoordinator Coordinator { get; private set; }
        private readonly SnapshotProvider snapshots = new();
        private ObservableCollection<DeckItem>? observedDecks;
        private readonly HashSet<DeckInfo> observedInfos = [];

        private sealed class SnapshotProvider : IDeckSummaryProvider
        {
            public DeckSummarySnapshot Snapshot = DeckSummarySnapshot.Empty;
            public DeckSummarySnapshot GetSnapshot() => Volatile.Read(ref Snapshot);
        }

        public DeckWindowViewModel(DeckViewModel deckViewModel, GameEventHook hook)
        {
            var binding = LocalizationExtension.Create("DeckWindowTitle");
            binding.Converter = new OverlayWindowTitleNameConverter();
            BindingOperations.SetBinding(DeckWindowTitle, LocalizationTextItem.TextProperty, binding);

            _deckViewModel = deckViewModel;
            _hook = hook;

            var my = new CardList[(int)EMy.NumLists];
            my[(int)EMy.Played] = new CardList(sortType: CardList.ESortType.TimestampDescending).SetName("SubTab_Played");
            my[(int)EMy.InDeck] = new CardList().SetName("SubTab_InDeck");
            _myCards = new (my);

            var op = new CardList[(int)EOp.NumLists];
            op[(int)EOp.Played] = new CardList(sortType: CardList.ESortType.TimestampDescending).SetName("SubTab_Played");
            _opCards = new (op);

            _trackedCards = new CardList(sortType: CardList.ESortType.TimestampDescending);

            Reset(gameStart: false);
            Coordinator = new MatchEventCoordinator(new MatchSessionState(Configuration.Constants),
                hook is GameWatcher ? snapshots : null);
            Coordinator.EventReceived += OnCoordinatedEvent;
            Coordinator.DeckMatched += match => Application.Current?.Dispatcher.InvokeAsync(() =>
            {
                if (match.DeckIndex >= 0 && match.DeckIndex < DeckViewModel.DeckItems.Count)
                {
                    DeckViewModel.ActiveDeckIndex = match.DeckIndex;
                    DeckViewModel.DeckItems[match.DeckIndex].Info.CurrentVersionIndex = match.VersionIndex;
                }
            });
            hook.GameEventMessage += Coordinator.Process;
            hook.SequenceGapDetected += (_, _) => Coordinator.State.TrackingIncomplete = true;
            hook.WindowWatcherStart += hwnd =>
            {
                Coordinator.State.Reset(false);
                Application.Current?.Dispatcher.InvokeAsync(() => OnWindowWatcherStart(hwnd));
            };
            DeckViewModel.PropertyChanged += (_, e) =>
            {
                if (e.PropertyName == nameof(DeckViewModel.DeckItems))
                {
                    RefreshSnapshot();
                }
            };
            DeckViewModel.SelectedCurrentVersionIndexChanged += _ => RefreshSnapshot();
            DeckViewModel.BuildVersionListChanged += _ => RefreshSnapshot();
            RefreshSnapshot();
        }

        private void DecksChanged(object? sender, NotifyCollectionChangedEventArgs e) => RefreshSnapshot();
        private void DeckInfoChanged(object? sender, PropertyChangedEventArgs e) => RefreshSnapshot();

        private void RefreshSnapshot()
        {
            if (Application.Current?.Dispatcher.CheckAccess() == false)
            {
                Application.Current.Dispatcher.InvokeAsync(RefreshSnapshot);
                return;
            }
            if (observedDecks != DeckViewModel.DeckItems)
            {
                if (observedDecks != null)
                {
                    observedDecks.CollectionChanged -= DecksChanged;
                }
                observedDecks = DeckViewModel.DeckItems;
                observedDecks.CollectionChanged += DecksChanged;
            }
            foreach (var info in observedInfos)
            {
                info.PropertyChanged -= DeckInfoChanged;
            }
            observedInfos.Clear();
            var entries = new List<DeckSummary>();
            for (int index = 0; index < observedDecks.Count; index++)
            {
                var item = observedDecks[index];
                observedInfos.Add(item.Info);
                item.Info.PropertyChanged += DeckInfoChanged;
                int selected = item.Info.CurrentVersionIndex ?? 0;
                var versions = item.Stats.AllBuildStats;
                string selectedKey = selected >= 0 && selected < versions.Count
                    ? DeckUtils.CharacterIdsToKey(versions[selected].CharacterIds)
                    : DeckUtils.UnknownCharactersKey;
                // Preserve selected-build priority, then newest alternate version.
                foreach (int version in Enumerable.Range(0, versions.Count)
                    .OrderByDescending(x => x == selected).ThenByDescending(x => x))
                {
                    var build = versions[version];
                    if (build.Cards.Length == 33 && DeckUtils.CharacterIdsToKey(build.CharacterIds) == selectedKey)
                    {
                        entries.Add(new DeckSummary(build.CharacterIds, build.Cards.Skip(3), build.Edit.ShareCode,
                            build.Edit.Name, index, version, item.Info.LastModified));
                    }
                }
            }
            Volatile.Write(ref snapshots.Snapshot, new DeckSummarySnapshot(entries));
        }

        private void OnCoordinatedEvent(GameEventMessage message)
        {
            Coordinator.State.TrackingIncomplete |= _hook.TrackingIncomplete;
            if (_hook is GameWatcher watcher)
            {
                watcher.EnqueueServerEvent(message);
            }
            int[] remaining = Coordinator.State.MyInDeck.Cards
                .SelectMany(x => Enumerable.Repeat(x.Key, x.Value)).ToArray();
            Application.Current?.Dispatcher.InvokeAsync(() =>
            {
                switch (message.Event)
                {
                    case EGameEvent.GameStart: OnGameStarted(); break;
                    case EGameEvent.GameOver: OnGameOver(message.Data); break;
                    case EGameEvent.MyPlayed: OnMyActionCardPlayed(message.Data["card_id"].Value<int>()); break;
                    case EGameEvent.OpPlayed: OnOpActionCardPlayed(message.Data["card_id"].Value<int>()); break;
                    case EGameEvent.Round: OnRoundDetected(message.Data["round"].Value<int>()); break;
                    case EGameEvent.MyDrawn: OnMyCardsDrawn(message.Data["cards"].ToObject<int[]>()!); break;
                    case EGameEvent.MyCreateDeck: OnMyCardsCreateDeck(message.Data["cards"].ToObject<int[]>()!); break;
                    case EGameEvent.InitialDeck: MyCards[(int)EMy.InDeck].Reset(remaining); break;
                }
            });
        }

        private void Reset(bool gameStart)
        {
            MyCards[(int)EMy.Played]
                .Reset()
                .SetIsExpanded(true)
                ;
            if (gameStart)
            {
                MyCards[(int)EMy.InDeck]
                    .Reset(Enumerable.Repeat(-1, 30).ToArray())
                    .SetIsExpanded(true)
                    ;
                DeckViewModel.ActiveDeckIndex = -1;
            }
            else
            {
                MyCards[(int)EMy.InDeck]
                    .Reset()
                    .SetIsExpanded(true)
                    ;
            }

            OpCards[(int)EOp.Played]
                .Reset()
                .SetIsExpanded(true)
                ;

            TrackedCards.Reset();

            Round = 0;
            GameStarted = gameStart;
        }

        public void InitDeckOnGameStart(int[] action_cards)
        {
            Coordinator.Process(new GameEventMessage
            {
                Event = EGameEvent.InitialDeck,
                Data = new() { ["cards"] = JArray.FromObject(action_cards) },
            });
        }
        private void UpdatePlayedActionCard(int card_id, bool is_op)
        {
            CardList ActionCardsPlayed = is_op ? OpCards[(int)EOp.Played] : MyCards[(int)EMy.Played];
            ActionCardsPlayed.Add(card_id);
        }

        private void OnGameStarted()
        {
            Reset(gameStart: true);
        }

        private void OnMyActionCardPlayed(int card_id)
        {
            UpdatePlayedActionCard(card_id, is_op: false);
        }

        private void OnOpActionCardPlayed(int card_id)
        {
            UpdatePlayedActionCard(card_id, is_op: true);
        }

        private void OnGameOver(Dictionary<string, JToken> record)
        {
            try
            {
                var duelRecord = JObject.FromObject(record).ToObject<DuelRecord>();
                if (duelRecord == null)
                {
                    throw new Exception("[OnGameOver] Failed to parse DuelRecord.");
                }

                DeckViewModel.AddRecordToActiveDeck(duelRecord);
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError($"JSON deserialization Error: {ex.Message}");
            }

            Reset(gameStart: false);
        }

        private void OnRoundDetected(int round)
        {
            Round = round;
        }

        private void OnMyCardsDrawn(int[] card_ids)
        {
            MyCards[(int)EMy.InDeck].Remove(card_ids);
            var tracked = card_ids.Where(x => _cardsToTrack.Contains((EActionCard)x)).ToArray();
            if (tracked.Length > 0)
            {
                TrackedCards.Remove(tracked);
            }
        }

        private void OnMyCardsCreateDeck(int[] card_ids)
        {
            MyCards[(int)EMy.InDeck].Add(card_ids);
            var tracked = card_ids.Where(x => _cardsToTrack.Contains((EActionCard)x)).ToArray();
            if (tracked.Length > 0)
            {
                TrackedCards.Add(tracked);
            }
        }

        private void OnOpCardsCreateDeck(int[] card_ids)
        {

        }

        private void OnOpCharacters(int[] card_ids)
        {
            if (card_ids.Length != 6)
            {
                Configuration.Logger.LogError($"Number of (my + op) characters is not 6!");
                return;
            }
        }

        private void OnWindowWatcherStart(IntPtr hwnd)
        {
            Reset(gameStart: false);
        }

    }
}
