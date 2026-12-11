using LumiTracker.Config;
using LumiTracker.Core.State;
using System.Windows.Threading;
using System.Windows.Media;
using LumiTracker.Helpers;
using LumiTracker.Services;
using Microsoft.Extensions.Logging;
using System.Collections.ObjectModel;
using System.Windows.Data;
using System.Windows.Controls;

namespace LumiTracker.Models
{
    public partial class ActionCardView : ObservableObject
    {
        [ObservableProperty]
        private  int        _cardId;
        [ObservableProperty]
        private  ECostType  _costType;
        [ObservableProperty]
        private  int        _cost;
        [ObservableProperty]
        private  int        _count = 0;
        [ObservableProperty]
        private  double     _opacity = 1.0;
        [ObservableProperty]
        private  LocalizationTextItem  _cardName = new ();

        // For blink animation
        private CardList? Parent;
        private int OperationIndex { get; set; } = 1;
        internal int NotificationVersion => OperationIndex;
        private DateTime NotifiedTime { get; set; } = DateTime.Now;

        public ActionCardView(CardList? parent, int card_id, bool inGame, int count = 1)
        {
            Parent       = parent;

            ECostType costType = ECostType.Any;
            int cost = -1;
            if (card_id >= 0 && card_id < (int)EActionCard.NumActions)
            {
                var info  = Configuration.Database["actions"]![card_id]!;
                var jCost = info["cost"]!;
                cost      = jCost[0]!.ToObject<int>();
                costType  = jCost[1]!.ToObject<ECostType>();
            }

            CardId       = card_id;
            CostType     = costType;
            Cost         = cost;
            Count        = count;
            Opacity      = 1.0;
            UiDispatcher.Run(() =>
            {
                CardName = new ();
                var binding = LocalizationExtension.Create();
                binding.Converter = new ActionCardNameConverter();
                binding.ConverterParameter = card_id;
                BindingOperations.SetBinding(CardName, LocalizationTextItem.TextProperty, binding);
            });
        }

        partial void OnCountChanged(int oldValue, int newValue)
        {
            Opacity = (Count == 0) ? 0.3 : 1.0;

            if (Parent != null)
            {
                OperationIndex = Parent.OperationCount + 1;
                NotifiedTime = DateTime.Now;
            }
        }

        public bool ShouldNotify()
        {
            return (OperationIndex == Parent?.OperationCount) && (DateTime.Now - NotifiedTime).TotalSeconds <= 1;
        }
    }

    internal static class UiDispatcher
    {
        public static void Run(Action action)
        {
            var dispatcher = Application.Current?.Dispatcher;
            if (dispatcher == null || dispatcher.CheckAccess())
            {
                action();
            }
            else
            {
                dispatcher.InvokeAsync(action, DispatcherPriority.Normal);
            }
        }
    }

    public partial class CardList : ObservableObject
    {
        public enum ESortType
        {
            Default,
            TimestampDescending
        }

        private readonly CardCollection cards;
        private readonly Func<int>? countOverride;
        private bool autoExpanded;
        public Brush AccentBrush { get; set; } = Brushes.SlateGray;
        public bool DefaultIsExpanded { get; set; }
        public bool AutoExpandOnNonEmpty { get; set; }
        public int EffectiveCount => countOverride?.Invoke() ?? cards.Count;

        public void ResetExpansion()
        {
            autoExpanded = false;
            IsExpanded = DefaultIsExpanded;
        }
        private readonly Dictionary<int, ActionCardView> data = [];
        private readonly ObservableCollection<KeyValuePair<int, ActionCardView>> view = [];
        public IReadOnlyDictionary<int, ActionCardView> Data => data;
        public ReadOnlyObservableCollection<KeyValuePair<int, ActionCardView>> View { get; }
        public bool InGame { get; }
        public ESortType SortType { get; }
        public bool KeepZero => cards.KeepZero;
        public int OperationCount { get; private set; }
        [ObservableProperty]
        private int _count;
        [ObservableProperty]
        private LocalizationTextItem _name = new();
        [ObservableProperty]
        private ScrollBarVisibility _scrollBarVisibility = ScrollBarVisibility.Hidden;
        [ObservableProperty]
        private bool _isExpanded;

        public CardList(bool inGame = true, ESortType sortType = ESortType.Default, bool keepZero = false)
            : this(new CardCollection((ECardSortType)sortType, keepZero), inGame)
        {
        }

        internal CardList(CardCollection cards, bool inGame = true, Func<int>? countOverride = null)
        {
            this.cards = cards;
            this.countOverride = countOverride;
            View = new(view);
            InGame = inGame;
            SortType = (ESortType)cards.SortType;
        }

        public CardList SetName(string name, bool isBindingKey = true)
        {
            UiDispatcher.Run(() =>
            {
                if (isBindingKey)
                {
                    BindingOperations.SetBinding(Name, LocalizationTextItem.TextProperty, LocalizationExtension.Create(name));
                }
                else
                {
                    BindingOperations.ClearBinding(Name, LocalizationTextItem.TextProperty);
                    Name.Text = name;
                }
            });
            return this;
        }

        public CardList SetIsExpanded(bool value)
        {
            DefaultIsExpanded = value;
            UiDispatcher.Run(() => IsExpanded = value);
            return this;
        }

        public CardList Reset(int[]? card_ids = null)
        {
            int[] snapshot = card_ids?.ToArray() ?? [];
            UiDispatcher.Run(() =>
            {
                cards.Reset(snapshot);
                Refresh(reset: true);
            });
            return this;
        }

        public CardList Add(int card_id) => Add([card_id]);
        public CardList Remove(int card_id) => Remove([card_id]);

        public CardList Add(int[]? card_ids)
        {
            int[] snapshot = card_ids?.ToArray() ?? [];
            if (snapshot.Length > 0)
            {
                UiDispatcher.Run(() =>
                {
                    cards.Add(snapshot);
                    Refresh();
                });
            }
            return this;
        }

        public CardList Remove(int[]? card_ids)
        {
            int[] snapshot = card_ids?.ToArray() ?? [];
            if (snapshot.Length > 0)
            {
                UiDispatcher.Run(() =>
                {
                    cards.Remove(snapshot);
                    Refresh();
                });
            }
            return this;
        }

        internal void Refresh(bool reset = false)
        {
            var snapshot = cards.Cards;
            var keys = snapshot.Select(pair => pair.Key).ToHashSet();
            for (int index = view.Count - 1; index >= 0; index--)
            {
                if (reset || !keys.Contains(view[index].Key))
                {
                    data.Remove(view[index].Key);
                    view.RemoveAt(index);
                }
            }
            for (int index = 0; index < snapshot.Count; index++)
            {
                var pair = snapshot[index];
                if (!data.TryGetValue(pair.Key, out var item))
                {
                    item = new ActionCardView(this, pair.Key, InGame, pair.Value);
                    data.Add(pair.Key, item);
                    view.Insert(index, new(pair.Key, item));
                }
                else
                {
                    item.Count = pair.Value;
                    int previousIndex = view.IndexOf(new(pair.Key, item));
                    if (previousIndex != index)
                    {
                        view.Move(previousIndex, index);
                    }
                }
            }
            OperationCount++;
            Count = EffectiveCount;
            if (AutoExpandOnNonEmpty && !autoExpanded && Count > 0)
            {
                autoExpanded = true;
                IsExpanded = true;
            }
        }
    }
}
