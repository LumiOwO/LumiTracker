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
        private readonly CancellationTokenSource lifetime = new();
        private readonly Func<ProcessWatcher> watcherFactory;
        private readonly bool findWindow;
        private Task? closeTask;
        private bool connectingToServer;

        public GameWatcher() : this(() => new ProcessWatcher(), true)
        {
        }

        internal GameWatcher(Func<ProcessWatcher> watcherFactory, bool findWindow)
        {
            this.watcherFactory = watcherFactory;
            this.findWindow = findWindow;
        }

        public void EnqueueServerEvent(GameEventMessage message)
        {
            client?.Enqueue(message);
        }

        public void Start(EClientType clientType, ECaptureType captureType)
        {
            using (new SpinLockGuard(ref mLock))
            {
                if (_closed || MainLoopTask != null) return;
                info = new CaptureInfo 
                { 
                    ClientType = clientType, 
                    CaptureType = captureType,
                };
                MainLoopTask = Task.Run(MainLoop);
            }
        }

        public void Close() => CloseAsync().GetAwaiter().GetResult();

        public Task CloseAsync(TimeSpan? timeout = null)
        {
            using (new SpinLockGuard(ref mLock))
            {
                if (closeTask != null) return closeTask;
                _closed = true;
                RetireCurrentWatcher(forwardUntilStopped: true);
                var pending = stoppingWatchers.ToArray();
                closeTask = Task.Run(() => CloseCoreAsync(pending, timeout ?? TimeSpan.FromSeconds(6)));
                return closeTask;
            }
        }

        private async Task CloseCoreAsync((ProcessWatcher Watcher, Task Disposal)[] pending, TimeSpan timeout)
        {
            var elapsed = Stopwatch.StartNew();
            TimeSpan Remaining() => TimeSpan.FromMilliseconds(Math.Max(0, (timeout - elapsed.Elapsed).TotalMilliseconds));
            lifetime.Cancel();
            try
            {
                var tasks = pending.Select(item => item.Disposal).Append(MainLoopTask ?? Task.CompletedTask);
                // Reserve part of the same budget for force-stop and outbound delivery.
                await Task.WhenAll(tasks).WaitAsync(TimeSpan.FromMilliseconds(Remaining().TotalMilliseconds * 0.8))
                    .ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "Game watcher did not finish orderly shutdown.");
                InvokeTrackingIncomplete();
                foreach (var item in pending.Where(item => !item.Disposal.IsCompleted))
                {
                    item.Watcher.ForceStop();
                }
                try
                {
                    await Task.WhenAll(pending.Select(item => item.Disposal)).WaitAsync(Remaining()).ConfigureAwait(false);
                }
                catch (Exception cleanupError)
                {
                    Configuration.Logger.LogError(cleanupError, "Game watcher cleanup exceeded shutdown budget.");
                }
            }
            finally
            {
                foreach (var item in pending) this.UnhookFrom(item.Watcher);
            }

            var closingClient = Interlocked.Exchange(ref client, null);
            if (closingClient != null)
            {
                await closingClient.CloseGracefullyAsync(Remaining()).ConfigureAwait(false);
            }
        }

        public void ChangeGameClient(EClientType clientType, ECaptureType captureType)
        {
            using (new SpinLockGuard(ref mLock))
            {
                if (_closed) return;
                info = new CaptureInfo
                {
                    ClientType = clientType,
                    CaptureType = captureType,
                };
                RetireCurrentWatcher();
            }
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
            var watcher = SpinLockGuard.Scope(ref mLock, () => _closed ? null : processWatcher);
            if (watcher != null)
            {
                await watcher.DumpToBackend(message_obj);
            }
        }

        public async Task<bool> ConnectToServer(string host, int port)
        {
            var connecting = new OBClientService(host, port);
            bool admitted = SpinLockGuard.Scope(ref mLock, () =>
            {
                if (_closed || connectingToServer) return false;
                if (client?.Connected() == true) return false;
                connectingToServer = true;
                client = connecting;
                return true;
            });
            if (!admitted)
            {
                return false;
            }
            try
            {
                bool success = await connecting.ConnectAsync().ConfigureAwait(false);
                if (!success || _closed)
                {
                    Interlocked.CompareExchange(ref client, null, connecting);
                    connecting.Close();
                    return false;
                }
                return true;
            }
            finally
            {
                SpinLockGuard.Scope(ref mLock, () =>
                {
                    connectingToServer = false;
                });
            }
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
            try
            {
                while (!_closed)
                {
                    ProcessWatcher? watcher = null;
                    while (!_closed)
                    {
                        watcher = SpinLockGuard.Scope(ref mLock, () => processWatcher);
                        if (watcher == null) break;
                        await Task.Delay(interval, lifetime.Token).ConfigureAwait(false);
                    }
                    if (_closed) break;

                    watcher = watcherFactory();
                    this.HookTo(watcher);
                    var curInfo = SpinLockGuard.Scope(ref mLock, () =>
                    {
                        if (_closed) return null;
                        Debug.Assert(info != null);
                        processWatcher = watcher;
                        watcher.Start(info, findWindow);
                        return info;
                    });
                    if (curInfo == null)
                    {
                        this.UnhookFrom(watcher);
                        await watcher.DisposeAsync().ConfigureAwait(false);
                        break;
                    }
                }
            }
            catch (OperationCanceledException) when (lifetime.IsCancellationRequested)
            {
            }
        }

        private void RetireCurrentWatcher(bool forwardUntilStopped = false)
        {
            // Called under mLock; retain switching sessions until their cleanup completes.
            stoppingWatchers.RemoveAll(item => item.Disposal.IsCompletedSuccessfully);
            var watcher = processWatcher;
            processWatcher = null;
            if (watcher != null)
            {
                if (!forwardUntilStopped) this.UnhookFrom(watcher);
                Task disposal = Task.Run(async () =>
                {
                    try
                    {
                        await watcher.DisposeAsync().ConfigureAwait(false);
                    }
                    catch (Exception ex)
                    {
                        Configuration.Logger.LogError(ex, "Failed to dispose a retired game watcher.");
                        if (forwardUntilStopped) InvokeTrackingIncomplete();
                        watcher.ForceStop();
                    }
                    finally
                    {
                        if (forwardUntilStopped) this.UnhookFrom(watcher);
                    }
                });
                stoppingWatchers.Add((watcher, disposal));
            }
        }
    }
}
