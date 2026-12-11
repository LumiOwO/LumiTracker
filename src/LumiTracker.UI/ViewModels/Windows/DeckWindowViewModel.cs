using LumiTracker.Config;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Protocol;
using LumiTracker.Core.State;
using LumiTracker.Core.Decks;
using LumiTracker.Helpers;
using LumiTracker.Models;
using LumiTracker.Services;
using System.Collections.ObjectModel;
using System.Windows.Data;
using System.Windows.Media;
using System.Globalization;
using Newtonsoft.Json.Linq;

namespace LumiTracker.ViewModels.Windows
{
    public partial class DeckWindowViewModel : ObservableObject, IDisposable
    {
        [ObservableProperty]
        private double _mainContentHeightRatio;
        [ObservableProperty]
        private bool _isShowing;
        [ObservableProperty]
        private LocalizationTextItem _deckWindowTitle = new();
        [ObservableProperty]
        private ObservableCollection<CardList> _myCards;
        [ObservableProperty]
        private ObservableCollection<CardList> _opCards;
        [ObservableProperty]
        private CardList _trackedCards;
        [ObservableProperty]
        private bool _gameStarted;
        [ObservableProperty]
        private int _round;
        public CardList MyHandList { get; }
        public CardList MyInDeckList { get; }
        public CardList MyPlayedList { get; }
        public CardList MyTunedList { get; }
        public CardList MyDiscardedList { get; }
        public LocalizationTextItem ActiveDeckName { get; } = new();
        private readonly IDeckSummaryProvider? summaries;
        private string? activeShareCode;

        private readonly IGameEventSource source;
        private readonly MatchSessionState presentationState = new(Configuration.Constants);
        private readonly HashSet<int> tracked = Configuration.Constants.TrackedCards.Select(card => (int)card).ToHashSet();
        private volatile bool disposed;

        public DeckWindowViewModel(IGameEventSource source, IDeckSummaryProvider? summaries = null)
        {
            this.source = source;
            this.summaries = summaries;
            var binding = LocalizationExtension.Create("DeckWindowTitle");
            binding.Converter = new OverlayWindowTitleNameConverter();
            BindingOperations.SetBinding(DeckWindowTitle, LocalizationTextItem.TextProperty, binding);
            var nameBinding = LocalizationExtension.Create();
            nameBinding.Converter = new DeckNameConverter(this);
            BindingOperations.SetBinding(ActiveDeckName, LocalizationTextItem.TextProperty, nameBinding);
            MyHandList = Zone(presentationState.MyHand, "SubTab_InHand", "#ff2dd4bf", true,
                countOverride: () => presentationState.MyHandCount);
            MyInDeckList = Zone(presentationState.MyInDeck, "SubTab_InDeck", "#ff38bdf8", true,
                countOverride: () => presentationState.MyInDeckCount);
            MyPlayedList = Zone(presentationState.MyPlayed, "SubTab_Played", "#ff818cf8", true);
            MyTunedList = Zone(presentationState.MyTuned, "SubTab_Tuned", "#fff59e0b", false, true);
            MyDiscardedList = Zone(presentationState.MyDiscarded, "SubTab_Discarded", "#fff43f5e", false, true);
            _myCards = [MyHandList, MyInDeckList, MyPlayedList, MyTunedList, MyDiscardedList];
            _opCards = [new CardList(presentationState.OpPlayed).SetName("SubTab_Played").SetIsExpanded(true)];
            _trackedCards = new CardList(presentationState.TrackedCards);
            source.EventReceived += OnEventReceived;
        }

        private static CardList Zone(CardCollection cards, string key, string color, bool expanded,
            bool autoExpand = false, Func<int>? countOverride = null)
        {
            var brush = (Brush)new BrushConverter().ConvertFromString(color)!;
            brush.Freeze();
            return new CardList(cards, countOverride: countOverride)
            {
                AccentBrush = brush,
                AutoExpandOnNonEmpty = autoExpand,
            }.SetName(key).SetIsExpanded(expanded);
        }

        private void OnEventReceived(GameEventMessage message)
        {
            var snapshot = message.Snapshot();
            // Always enqueue: lifecycle resets and protocol events retain their FIFO order.
            Application.Current?.Dispatcher.InvokeAsync(() => Apply(snapshot));
        }

        private void Apply(GameEventMessage message)
        {
            if (disposed)
            {
                return;
            }
            presentationState.Apply(message);
            if (message.Event == EGameEvent.GameStart)
            {
                activeShareCode = null;
                RefreshDeckName();
            }
            else if (message.Event == EGameEvent.InitialDeck)
            {
                activeShareCode = message.Data.GetValueOrDefault("sharecode")?.ToString();
                RefreshDeckName();
            }
            switch (message.Event)
            {
                case EGameEvent.GameStart:
                case EGameEvent.GameOver:
                    RefreshAll();
                    break;
                case EGameEvent.MyPlayed:
                    MyPlayedList.Refresh();
                    MyHandList.Refresh();
                    break;
                case EGameEvent.OpPlayed:
                    OpCards[0].Refresh();
                    break;
                case EGameEvent.MyDrawn:
                case EGameEvent.MyCreateDeck:
                    MyInDeckList.Refresh();
                    MyHandList.Refresh();
                    if ((message.Data["cards"].ToObject<int[]>() ?? []).Any(tracked.Contains))
                    {
                        TrackedCards.Refresh();
                    }
                    break;
                case EGameEvent.MyCreateHand:
                    MyHandList.Refresh();
                    break;
                case EGameEvent.MyDiscard:
                    MyHandList.Refresh();
                    MyTunedList.Refresh();
                    MyDiscardedList.Refresh();
                    break;
                case EGameEvent.InitialDeck:
                    MyInDeckList.Refresh(reset: true);
                    break;
            }
            Round = presentationState.Round;
            GameStarted = presentationState.GameStarted;
        }

        public void RefreshDeckName()
        {
            UiDispatcher.Run(() => BindingOperations.GetBindingExpression(ActiveDeckName, LocalizationTextItem.TextProperty)?.UpdateTarget());
        }

        private sealed class DeckNameConverter(DeckWindowViewModel owner) : IValueConverter
        {
            public object Convert(object value, Type targetType, object parameter, CultureInfo culture)
            {
                var deck = owner.summaries?.GetSnapshot().Decks.FirstOrDefault(x => x.ShareCode == owner.activeShareCode);
                return deck == null ? $"<{Lang.UnknownDeck}>" : DeckCoreUtils.GetActualDeckName(deck.Characters,
                    deck.Name, id => Configuration.GetCharacterName(id, is_short: true));
            }

            public object ConvertBack(object value, Type targetType, object parameter, CultureInfo culture)
                => throw new NotSupportedException();
        }

        public void Reset()
        {
            Application.Current?.Dispatcher.InvokeAsync(() =>
            {
                presentationState.Reset(false);
                RefreshAll();
                Round = 0;
                GameStarted = false;
            });
        }

        private void RefreshAll()
        {
            foreach (var list in MyCards.Concat(OpCards))
            {
                list.Refresh(reset: true);
                list.ResetExpansion();
            }
            TrackedCards.Refresh(reset: true);
        }

        public void Dispose()
        {
            disposed = true;
            source.EventReceived -= OnEventReceived;
        }
    }
}
