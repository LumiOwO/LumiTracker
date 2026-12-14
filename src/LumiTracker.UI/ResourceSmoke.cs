using LumiTracker.Controls;
using LumiTracker.Config;
using LumiTracker.Core.Protocol;
using LumiTracker.Core.State;
using LumiTracker.Models;
using LumiTracker.ViewModels.Windows;
using Newtonsoft.Json.Linq;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Threading;
using System.Collections.Specialized;
using System.Windows.Media;

namespace LumiTracker.UI
{
    public static class ResourceSmoke
    {
        public static async Task VerifyPresentationAsync()
        {
            var plainStyle = (Style)Application.Current.FindResource("PlainListViewItemStyle");
            var list = new Wpf.Ui.Controls.ListView();
            list.Resources[typeof(Wpf.Ui.Controls.ListViewItem)] = plainStyle;
            list.BeginInit();
            list.Items.Add("resource smoke");
            list.EndInit();
            await Application.Current.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            list.ApplyTemplate();
            list.Measure(new Size(300, 300));
            list.Arrange(new Rect(0, 0, 300, 300));
            list.UpdateLayout();
            var item = list.ItemContainerGenerator.ContainerFromIndex(0) as Wpf.Ui.Controls.ListViewItem
                ?? throw new InvalidOperationException("Ordinary list container was not generated.");
            list.Items.Clear();
            list.UpdateLayout();
            await Application.Current.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            Assert(item.Style != null, "Detached list container lost its application style.");
            for (Style? style = item.Style; style != null; style = style.BasedOn)
            {
                Assert(style.Triggers.Count == 0,
                    "Detached list container fell back to ancestor-dependent view triggers.");
            }

            var coordinator = new MatchEventCoordinator(new MatchSessionState(Configuration.Constants));
            using var model = new DeckWindowViewModel(coordinator);
            int tracked = (int)Configuration.Constants.TrackedCards.First();
            int ordinary = Enumerable.Range(0, (int)EActionCard.NumSharables)
                .First(id => !Configuration.Constants.TrackedCards.Contains((EActionCard)id));
            var keepZero = new CardList(keepZero: true);
            var chronological = new CardList(sortType: CardList.ESortType.TimestampDescending);

            await Task.Run(() =>
            {
                coordinator.Process(new GameEventMessage { Event = EGameEvent.GameStart });
                coordinator.Process(Cards(EGameEvent.MyDrawn, [ordinary]));
                coordinator.Process(Cards(EGameEvent.MyCreateDeck, [tracked, ordinary]));
                coordinator.Process(Cards(EGameEvent.InitialDeck, Enumerable.Repeat(ordinary, 30).ToArray()));
                coordinator.Process(new GameEventMessage { Event = EGameEvent.MyPlayed, Data = new() { ["card_id"] = ordinary } });
                coordinator.Process(new GameEventMessage { Event = EGameEvent.OpPlayed, Data = new() { ["card_id"] = ordinary } });
                coordinator.Process(Cards(EGameEvent.OpCreateDeck, [tracked, tracked]));
                coordinator.Process(new GameEventMessage { Event = EGameEvent.Round, Data = new() { ["round"] = 2 } });
                keepZero.Add(ordinary).Remove(ordinary);
                chronological.Add(ordinary).Add(tracked);
            });
            await Application.Current.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);

            Assert(model.GameStarted && model.Round == 2, "Overlay event ordering failed.");
            Assert(model.MyInDeckList.Count == 31 && !model.MyInDeckList.Data.ContainsKey(-1), "Late initial deck lost prior changes.");
            Assert(model.TrackedCards.Count == 1 && model.TrackedCards.Data.ContainsKey(tracked)
                && !model.TrackedCards.Data.ContainsKey(ordinary), "Tracked card filtering failed.");
            Assert(model.MyPlayedList.Data[ordinary].Count == 1, "Played card notification failed.");
            Assert(keepZero.Count == 0 && keepZero.Data[ordinary].Count == 0 && keepZero.Data[ordinary].Opacity == 0.3,
                "Zero-count card presentation failed.");
            Assert(chronological.View[0].Key == tracked, "Timestamp sorting failed.");
            var originalView = chronological.View;
            var originalTrackedItem = chronological.Data[tracked];
            var changes = new List<NotifyCollectionChangedAction>();
            ((INotifyCollectionChanged)chronological.View).CollectionChanged += (_, e) => changes.Add(e.Action);
            chronological.Add(ordinary);
            Assert(chronological.View[0].Key == ordinary && chronological.Data[ordinary].ShouldNotify(), "Card blink notification failed.");
            Assert(ReferenceEquals(originalView, chronological.View)
                && ReferenceEquals(originalTrackedItem, chronological.Data[tracked]), "Routine updates replaced presentation objects.");
            Assert(changes.SequenceEqual([NotifyCollectionChangedAction.Move]), "Count/order update regenerated list items.");
            changes.Clear();
            chronological.Remove(tracked);
            Assert(chronological.View.Count == 1 && !chronological.Data.ContainsKey(tracked)
                && changes.SequenceEqual([NotifyCollectionChangedAction.Remove]), "Card removal reset the list.");
            chronological.Reset();
            Assert(ReferenceEquals(originalView, chronological.View) && chronological.View.Count == 0,
                "Match reset replaced the observable view.");

            Assert(model.MyCards.SequenceEqual([model.MyDiscardedList,
                model.MyInDeckList,
                model.MyPlayedList]), "Overlay zone order failed.");
            Assert(model.MyDiscardedList.IsExpanded && model.MyInDeckList.IsExpanded && !model.MyPlayedList.IsExpanded,
                "Zone expansion defaults failed.");
            Assert(model.OpCards.SequenceEqual([model.OpInDeckList, model.OpPlayedList]),
                "Opponent overlay zone order failed.");
            Assert(model.OpInDeckList.IsExpanded && model.OpPlayedList.IsExpanded,
                "Opponent zone expansion defaults failed.");
            Assert(model.OpInDeckList.Count == 2 && model.OpInDeckList.Data[tracked].Count == 2
                && !model.OpInDeckList.Data.ContainsKey(-1),
                "Opponent created deck cards failed.");
            Assert(model.OpPlayedList.Count == 1 && model.OpPlayedList.Data[ordinary].Count == 1,
                "Opponent played card notification failed.");
            var tab = new DeckWindowCardListTab
            {
                ViewModel = model,
                CardLists = model.MyCards,
                WindowHeight = 900,
                WindowWidth = 300,
            };
            tab.RaiseEvent(new RoutedEventArgs(FrameworkElement.LoadedEvent));
            void ArrangeTab()
            {
                tab.Measure(new Size(300, 700));
                tab.Arrange(new Rect(0, 0, 300, 700));
                tab.UpdateLayout();
            }
            double ZoneHeight(CardList zone) => VisualChildren<ListView>(tab)
                .First(view => ReferenceEquals(view.ItemsSource, zone.View)).ActualHeight;
            ArrangeTab();
            double emptyHeight = ZoneHeight(model.MyDiscardedList);
            int beforeTouch = tab.NumberToTouch;
            var tuned = Cards(EGameEvent.MyDiscard, [ordinary]);
            tuned.Data["reason"] = "tuned";
            coordinator.Process(tuned);
            coordinator.Process(Cards(EGameEvent.MyDiscard, [tracked]));
            await Application.Current.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            ArrangeTab();
            Assert(model.MyDiscardedList.Count == 2 && tab.NumberToTouch != beforeTouch
                && ZoneHeight(model.MyDiscardedList) > emptyHeight,
                "Merged tuned/discarded zone did not refresh arranged layout.");
            model.MyDiscardedList.IsExpanded = false;
            model.MyPlayedList.IsExpanded = true;
            coordinator.Process(tuned);
            await Application.Current.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            Assert(!model.MyDiscardedList.IsExpanded && model.MyDiscardedList.Count == 3,
                "Manual collapse did not stick on merged discard updates.");

            coordinator.Process(new GameEventMessage { Event = EGameEvent.GameStart });
            await Application.Current.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            ArrangeTab();
            double unknownHeight = ZoneHeight(model.MyInDeckList);
            beforeTouch = tab.NumberToTouch;
            coordinator.Process(Cards(EGameEvent.InitialDeck, Enumerable.Range(0, 15).SelectMany(id => new[] { id, id }).ToArray()));
            await Application.Current.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            ArrangeTab();
            Assert(model.MyInDeckList.Count == 30 && model.MyInDeckList.View.Count == 15
                && model.OpInDeckList.Count == 0
                && tab.NumberToTouch != beforeTouch && ZoneHeight(model.MyInDeckList) > unknownHeight,
                "Same-total-count initial deck did not refresh arranged layout.");
            tab.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent));

            await Task.Run(() => coordinator.Process(new GameEventMessage { Event = EGameEvent.GameOver }));
            await Application.Current.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            Assert(!model.GameStarted && model.MyCards.All(list => list.Count == 0)
                && model.OpCards.All(list => list.Count == 0)
                && model.TrackedCards.Count == 0, "Overlay reset failed.");
            Assert(model.MyDiscardedList.IsExpanded && model.MyInDeckList.IsExpanded && !model.MyPlayedList.IsExpanded
                && model.OpInDeckList.IsExpanded && model.OpPlayedList.IsExpanded,
                "Zone expansion defaults were not restored.");

            VerifyMarkdownPresentation();
        }

        private static void VerifyMarkdownPresentation()
        {
            string sample = "# \\[[v1.4.0](https://github.com/LumiOwO/LumiTracker)\\] Release\n"
                + "- ${\\color{#ed8e06}{\\textbf{[传说]}}}$ **Bold *italic*** `code` ~~old~~\n"
                + "  1. Nested step\n"
                + "[Blocked](javascript:alert(1)) https://github.com/LumiOwO/LumiTracker。\n\n"
                + "> Quoted note with `inline`\n\n"
                + "---\n\n"
                + "```json\n{\"fps\": 60}\n```\n\n"
                + "| Col A | Col B |\n| :--- | ---: |\n| **Val** | 100% |\n";

            var dialog = new LatestReleaseDialogContent();
            MarkdownParser.ParseMarkdown(dialog.MainContent.Document, sample);
            dialog.ApplyTemplate();
            dialog.Measure(new Size(650, 350));
            dialog.Arrange(new Rect(0, 0, 650, 350));
            dialog.UpdateLayout();

            FlowDocument doc = dialog.MainContent.Document;
            Assert(doc.Blocks.OfType<List>().Any(), "Markdown renderer did not produce a WPF List.");
            Assert(doc.Blocks.OfType<Section>().Count() >= 2, "Markdown renderer did not produce blockquote and code sections.");
            Assert(doc.Blocks.OfType<Table>().Any(), "Markdown renderer did not produce a WPF Table.");

            var links = EnumerateHyperlinks(doc).ToList();
            Assert(links.Count == 2, $"Expected 2 safe hyperlinks, found {links.Count}.");
            Assert(links.All(h => h.NavigateUri != null && h.NavigateUri.Scheme == Uri.UriSchemeHttps),
                "Markdown renderer emitted an unsafe hyperlink.");
        }

        private static IEnumerable<Hyperlink> EnumerateHyperlinks(FlowDocument doc)
        {
            foreach (Block block in doc.Blocks)
            {
                foreach (Hyperlink link in EnumerateBlockHyperlinks(block))
                {
                    yield return link;
                }
            }
        }

        private static IEnumerable<Hyperlink> EnumerateBlockHyperlinks(Block block)
        {
            switch (block)
            {
                case Paragraph p:
                    foreach (Hyperlink link in EnumerateInlineHyperlinks(p.Inlines))
                    {
                        yield return link;
                    }
                    break;
                case Section s:
                    foreach (Block child in s.Blocks)
                    {
                        foreach (Hyperlink link in EnumerateBlockHyperlinks(child))
                        {
                            yield return link;
                        }
                    }
                    break;
                case List l:
                    foreach (ListItem item in l.ListItems)
                    {
                        foreach (Block child in item.Blocks)
                        {
                            foreach (Hyperlink link in EnumerateBlockHyperlinks(child))
                            {
                                yield return link;
                            }
                        }
                    }
                    break;
                case Table t:
                    foreach (TableRowGroup group in t.RowGroups)
                    {
                        foreach (TableRow row in group.Rows)
                        {
                            foreach (TableCell cell in row.Cells)
                            {
                                foreach (Block child in cell.Blocks)
                                {
                                    foreach (Hyperlink link in EnumerateBlockHyperlinks(child))
                                    {
                                        yield return link;
                                    }
                                }
                            }
                        }
                    }
                    break;
            }
        }

        private static IEnumerable<Hyperlink> EnumerateInlineHyperlinks(InlineCollection inlines)
        {
            foreach (Inline inline in inlines)
            {
                if (inline is Hyperlink h)
                {
                    yield return h;
                }
                else if (inline is Span span)
                {
                    foreach (Hyperlink nested in EnumerateInlineHyperlinks(span.Inlines))
                    {
                        yield return nested;
                    }
                }
            }
        }

        private static IEnumerable<T> VisualChildren<T>(DependencyObject parent) where T : DependencyObject
        {
            for (int i = 0; i < VisualTreeHelper.GetChildrenCount(parent); i++)
            {
                var child = VisualTreeHelper.GetChild(parent, i);
                if (child is T match)
                {
                    yield return match;
                }
                foreach (var descendant in VisualChildren<T>(child))
                {
                    yield return descendant;
                }
            }
        }

        private static GameEventMessage Cards(EGameEvent type, int[] cards) => new()
        {
            Event = type,
            Data = new() { ["cards"] = JArray.FromObject(cards) },
        };

        private static void Assert(bool condition, string message)
        {
            if (!condition)
            {
                throw new InvalidOperationException(message);
            }
        }

        public static void Verify()
        {
            var plainStyle = (Style)Application.Current.FindResource("PlainListViewItemStyle");
            Assert(plainStyle.BasedOn == null && plainStyle.Triggers.Count == 0,
                "Ordinary list style inherited ancestor-dependent view triggers.");
            var plainItem = new Wpf.Ui.Controls.ListViewItem { Style = plainStyle, Content = "resource smoke" };
            plainItem.ApplyTemplate();
            Assert(plainItem.Template != null, "Ordinary list item template was not resolved.");
            string[] resources =
            [
                "pack://application:,,,/LumiTracker.UI;component/Assets/LumiTracker.png",
                "pack://application:,,,/LumiTracker.UI;component/Assets/wechat.png",
                "pack://application:,,,/LumiTracker.UI;component/Assets/alipay.png",
                "pack://application:,,,/LumiTracker.UI;component/Assets/welcome@LEMP!KA.jpg",
            ];
            foreach (string resource in resources)
            {
                var info = Application.GetResourceStream(new Uri(resource))
                    ?? throw new InvalidOperationException($"Missing shared resource: {resource}");
                using var stream = info.Stream;
                if (stream.Length == 0)
                {
                    throw new InvalidOperationException($"Empty shared resource: {resource}");
                }
            }

            Control[] controls =
            [
                new ActionCardViewListItem(),
                new AvatarsView(),
                new DeckWindowCardListTab(),
                new DeckWindowExpandableHeader(),
                new DeckWindowTabHeader(),
                new CaptureTestDialogContent(),
                new ClosingDialogContent(),
                new DeleteConfirmDialogContent(),
                new DonateDialogContent(),
                new LatestReleaseDialogContent(),
                new PlainTextDialogContent(),
                new StyledContentDialog(),
                new TextInputDialogContent(),
                new UpdateProgressDialogContent(),
                new WelcomeDialogContent(),
            ];
            foreach (var control in controls)
            {
                control.ApplyTemplate();
                control.Measure(new Size(800, 600));
                control.Arrange(new Rect(0, 0, 800, 600));
            }
        }
    }
}
