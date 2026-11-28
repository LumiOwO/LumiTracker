using LumiTracker.Core.Protocol;
using LumiTracker.Config;
using LumiTracker.Models;
using LumiTracker.OB.ViewModels.Pages;
using LumiTracker.ViewModels.Windows;
using LumiTracker.Core.State;
using Microsoft.Extensions.Logging;
using Newtonsoft.Json.Linq;
using System.IO;

namespace LumiTracker.OB
{
    public class OBGameWatcherProxy
    {
        private ScopeState          Scope;
        private readonly MatchEventCoordinator coordinator;
        public  DeckWindowViewModel DeckWindowViewModel { get; }
        private string              WorkingDir;

        private ClientInfo          ClientInfo;

        public OBGameWatcherProxy(ScopeState scope, ClientInfo clientInfo)
        {
            ClientInfo = clientInfo;
            Scope = scope;
            WorkingDir = Path.Combine(Configuration.OBWorkingDir, scope.Guid.ToString());

            coordinator = new MatchEventCoordinator(new MatchSessionState(Configuration.Constants));
            DeckWindowViewModel = new DeckWindowViewModel(coordinator);

            ResetOBData();

            coordinator.EventReceived += message =>
            {
                if (message.Event is EGameEvent.GameStart or EGameEvent.GameOver or EGameEvent.MyDrawn or EGameEvent.MyCreateDeck)
                {
                    UpdateOBData();
                    bool started = coordinator.State.GameStarted;
                    Application.Current?.Dispatcher.InvokeAsync(() => ClientInfo.GameStarted = started);
                }
            };
            snapshotWriter = Task.Run(WriteSnapshotsAsync);
        }

        public void ParseGameEventTask(GameEventMessage message)
        {
            coordinator.Process(message);
        }
        private sealed record ExportSnapshot(KeyValuePair<int, int>[] Cards, int Maximum, string IconDirectory);
        private readonly System.Threading.Channels.Channel<ExportSnapshot> snapshots =
            System.Threading.Channels.Channel.CreateBounded<ExportSnapshot>(new System.Threading.Channels.BoundedChannelOptions(256)
            {
                SingleReader = true,
                FullMode = System.Threading.Channels.BoundedChannelFullMode.DropOldest,
            });
        private readonly Task snapshotWriter;

        private void ResetOBData() => UpdateOBData();

        private void UpdateOBData()
        {
            var cards = coordinator.State.GameStarted
                ? coordinator.State.TrackedCards.Cards.ToArray() : [];
            snapshots.Writer.TryWrite(new(cards, ClientInfo.ViewModel.MaxTrackedTokens, ClientInfo.ViewModel.TokensIconDir));
        }

        private async Task WriteSnapshotsAsync()
        {
            await foreach (var snapshot in snapshots.Reader.ReadAllAsync().ConfigureAwait(false))
            {
                try
                {
                    Directory.CreateDirectory(WorkingDir);
                    for (int i = 0; i < snapshot.Maximum; i++)
                    {
                        int token = i < snapshot.Cards.Length ? snapshot.Cards[i].Key - (int)EActionCard.NumSharables : -1;
                        string source = Path.Combine(Configuration.AssetsDir, "images", "empty.png");
                        if (token >= 0)
                        {
                            string icon = Path.Combine(snapshot.IconDirectory, $"{token}.png");
                            if (File.Exists(icon))
                            {
                                source = icon;
                            }
                        }
                        File.Copy(source, Path.Combine(WorkingDir, $"token{i + 1}.png"), overwrite: true);
                        string count = token >= 0 ? snapshot.Cards[i].Value.ToString(System.Globalization.CultureInfo.InvariantCulture) : "";
                        await File.WriteAllTextAsync(Path.Combine(WorkingDir, $"token{i + 1}.txt"), count).ConfigureAwait(false);
                    }
                }
                catch (Exception ex)
                {
                    Configuration.Logger.LogError(ex, "OBS snapshot export failed.");
                }
            }
        }

        public void CompleteExports()
        {
            DeckWindowViewModel.Dispose();
            snapshots.Writer.TryComplete();
        }
    }
}
