using LumiTracker.Core.Protocol;
using LumiTracker.Config;
using LumiTracker.Watcher;
using System.Diagnostics;
using Microsoft.Extensions.Logging;

namespace LumiTracker.Models
{
    public enum EGameWatcherState
    {
        NoWindowFound,
        StartingWindowWatcher,
        WindowWatcherStarted,

        NumGameWatcherStates,
        Invalid = NumGameWatcherStates,
    }

    public class GameWatcher : GameEventHook
    {
        private Task? MainLoopTask = null;

        private OBClientService? client = null;
        private volatile bool _closed = false;

        // Critical section
        private SpinLock mLock = new SpinLock();
        private CaptureInfo? info = null;
        private ProcessWatcher? processWatcher = null;
        private readonly List<(ProcessWatcher Watcher, Task Disposal)> stoppingWatchers = [];

        public GameWatcher()
        {
        }

        public void EnqueueServerEvent(GameEventMessage message)
        {
            client?.Enqueue(message);
        }

        public void Start(EClientType clientType, ECaptureType captureType)
        {
            _closed = false;
            using (new SpinLockGuard(ref mLock))
            {
                info = new CaptureInfo 
                { 
                    ClientType = clientType, 
                    CaptureType = captureType,
                };
            }
            MainLoopTask = MainLoop();
        }

        public void Close()
        {
            List<(ProcessWatcher Watcher, Task Disposal)> pending;
            using (new SpinLockGuard(ref mLock))
            {
                _closed = true;
                RetireCurrentWatcher();
                pending = [.. stoppingWatchers];
            }

            if (pending.Count > 0)
            {
                try
                {
                    // Allow the backend's graceful-stop and reader-drain budgets to finish.
                    Task disposal = Task.WhenAll(pending.Select(item => item.Disposal));
                    if (!disposal.Wait(TimeSpan.FromSeconds(5)))
                    {
                        Configuration.Logger.LogWarning("Watcher shutdown timed out; forcing backend termination.");
                        foreach (var item in pending.Where(item => !item.Disposal.IsCompleted))
                        {
                            item.Watcher.ForceStop();
                        }
                        if (!disposal.Wait(TimeSpan.FromSeconds(1)))
                        {
                            Configuration.Logger.LogError("Watcher cleanup did not finish after backend termination.");
                        }
                    }
                }
                catch (Exception ex)
                {
                    Configuration.Logger.LogError(ex, "Failed to stop the game watcher.");
                    foreach (var item in pending)
                    {
                        item.Watcher.ForceStop();
                    }
                }
            }

            if (client != null)
            {
                client.Close();
                client = null;
            }
        }

        public void ChangeGameClient(EClientType clientType, ECaptureType captureType)
        {
            using (new SpinLockGuard(ref mLock))
            {
                info = new CaptureInfo
                {
                    ClientType = clientType,
                    CaptureType = captureType,
                };
            }
            StopCurrentProcessWatcher();
        }

        public EClientType? ClientType
        {
            get
            {
                using var guard = new SpinLockGuard(ref mLock);
                return info?.ClientType;
            }
        }

        public async Task DumpToBackend(object message_obj)
        {
            var watcher = SpinLockGuard.Scope(ref mLock, () => processWatcher);
            if (watcher != null)
            {
                await watcher.DumpToBackend(message_obj);
            }
        }

        public async Task<bool> ConnectToServer(string host, int port)
        {
            client = new OBClientService(host, port);
            bool success = await client.ConnectAsync();
            return success;
        }

        public void AddServerDisconnectedCallback(OnServerDisconnectedCallback callback)
        {
            if (client != null)
            {
                client.ServerDisconnected += callback;
            }
        }

        public async Task SendMessageToServer(GameEventMessage message)
        {
            if (client == null || !client.Connected())
                return;

            await client.SendMessageAsync(message);
        }

        private async Task MainLoop()
        {
            int interval = Configuration.Get<int>("proc_watch_interval") * 1000;
            while (!_closed)
            {
                ProcessWatcher? watcher = null;
                while (!_closed)
                {
                    watcher = SpinLockGuard.Scope(ref mLock, () => processWatcher);
                    if (watcher == null) break;

                    await Task.Delay(interval);
                }
                if (_closed) break;

                watcher = new ProcessWatcher();
                this.HookTo(watcher);

                var curInfo = SpinLockGuard.Scope(ref mLock, () =>
                {
                    if (_closed) return null;
                    Debug.Assert(info != null);
                    processWatcher = watcher;
                    return info;
                });
                if (curInfo == null)
                {
                    this.UnhookFrom(watcher);
                    await watcher.DisposeAsync();
                    break;
                }
                watcher.Start(curInfo);
            }
        }

        private void StopCurrentProcessWatcher()
        {
            using (new SpinLockGuard(ref mLock))
            {
                RetireCurrentWatcher();
            }
        }

        private void RetireCurrentWatcher()
        {
            // Called under mLock; retain switching sessions until their cleanup completes.
            stoppingWatchers.RemoveAll(item => item.Disposal.IsCompletedSuccessfully);
            var watcher = processWatcher;
            processWatcher = null;
            if (watcher != null)
            {
                this.UnhookFrom(watcher);
                Task disposal = Task.Run(async () =>
                {
                    try
                    {
                        await watcher.DisposeAsync().ConfigureAwait(false);
                    }
                    catch (Exception ex)
                    {
                        Configuration.Logger.LogError(ex, "Failed to dispose a retired game watcher.");
                        watcher.ForceStop();
                    }
                });
                stoppingWatchers.Add((watcher, disposal));
            }
        }
    }
}
