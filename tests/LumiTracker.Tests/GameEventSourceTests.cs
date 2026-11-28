using LumiTracker.Config;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Protocol;
using LumiTracker.Core.State;
using LumiTracker.Watcher;
using Newtonsoft.Json.Linq;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class GameEventSourceTests
    {
        [Fact]
        public void WatcherSourceForwardsGameplayAndPresentationEventsExactlyOnce()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var backend = new GameEventHook();
            var watcher = new GameEventHook();
            watcher.HookTo(backend);
            IGameEventSource source = watcher;
            var coordinator = new MatchEventCoordinator(new MatchSessionState(Array.Empty<int>()));
            source.EventReceived += coordinator.Process;
            List<EGameEvent> events = [];
            coordinator.EventReceived += message => events.Add(message.Event);
            backend.ParseGameEventMessage(new GameEventMessage { Event = EGameEvent.GameStart });
            backend.ParseGameEventMessage(new GameEventMessage
            {
                Event = EGameEvent.ActiveIndices,
                Data = new() { ["my"] = 0, ["op"] = 1 },
            });
            backend.ParseGameEventMessage(new GameEventMessage
            {
                Event = EGameEvent.LogFps,
                Data = new() { ["fps"] = 30 },
            });
            Assert.Equal(new[] { EGameEvent.GameStart, EGameEvent.ActiveIndices, EGameEvent.LogFps }, events);
            watcher.UnhookFrom(backend);
            backend.ParseGameEventMessage(new GameEventMessage { Event = EGameEvent.GameStart });
            Assert.Equal(3, events.Count);
        }
    }
}
