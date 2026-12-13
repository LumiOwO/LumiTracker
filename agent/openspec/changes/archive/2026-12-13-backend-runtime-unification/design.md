# Design: Backend Runtime Unification, Dedicated Named Thread Host, Top-Level Pacing, and Black-Box Video Simulation

## 1. Non-Negotiable Performance Invariants

All abstractions below MUST preserve (or strictly improve) the established warmed ordinary steady-state performance budget (`4743926`), counting application-level synchronization locks (`FrameMailbox._cond`, `SessionController.lock`, `SessionController.frame_lock`, `ProtocolWriter.condition`, plus any host lock if touched per frame — host attachment happens once at startup and takes **0 locks per frame**):

| Thread | Warmed Steady-State Buffer Alloc / Free | Warmed Steady-State Pixel Copy | Warmed Ordinary-Frame Application Locks |
| --- | --- | --- | --- |
| `capture` (`BitBlt`) | `0` / `0` (3x `CreateDIBSection`) | `0` (direct GDI write into slot) | **1** (`AcquireWriteSlot` 0-lock + `CommitWriteSlot` 1 `[M]`) |
| `capture` (`WindowsCapture`, updated in `b4edf81`) | `0` / `0` (3x persistent D3D11 `StagingSlot`) | `0` CPU copies (direct GPU `CopySubresourceRegion`, 2-buffer pool + early `frame.close()`) | **1** (`AcquireWriteSlot` 0-lock + `CommitWriteSlot` 1 `[M]`) |
| `logic` (`BindMainThread` + `RunInline`) | `0` / `0` | `0` (zero-copy read) | **3** (`CompleteAndPop` 1 `[M]` + `SessionController` 2 `[S]`, `0` `frame_lock`)** |
| `message-out` | `0` frame buffers | `0` | **0 / quiet frame**; **3 / async msg** (`1` caller `Write()` + `2` `_DrainLoop()`) |
| `message-in` | `0` frame buffers | `0` | **0 / frame** idle (command-dependent `[S]` + `[W]` only on TCP command) |

*Note: Original `8a5ed21` used 3x `np.empty` + 1 hot-slot `np.copyto` on top of the legacy `windows-capture 1.2.0` wheel; follow-up commit `b4edf81` rebuilt the release wheel with `direct_slot=True`, GIL release (`allow_threads`), 2-buffer frame pool, early `NativeFrame.close()`, and idempotent external `stop()`, bringing `WindowsCapture` to full 0-allocation / 0-CPU-copy parity with `BitBlt` and binding `MAIN_ROLE = "logic"` once in `BackendRuntime.Run()` via `host.BindMainThread()` + re-entrant `ScopedThreadName`.
**Explicit non-ordinary frame deltas matching the `4743926` baseline: periodic `1/fps_interval` FPS telemetry emission adds `+1 [M]` (`mailbox.ConsumeMetrics()`) and `+1 [W]` (`EmitTelemetry(LogFps)`), plus `+1 [W]` every `LOG_INTERVAL` for the `PipelineFps` summary diagnostic; geometry resize frames add `+1 [S]` (`_applied_size` update). Lock-free `AcquireWriteSlot` remains safe under producer-owned release: concurrent `Close()` stops admission without freeing storage, and runtime teardown never frees slots while an abandoned producer/native callback is alive.

## 2. Dedicated Named Thread Host (`BackendThreadSlot` & `BackendThreadHost`)

### 2.1 Why Dedicated Named Thread Slots (Not a Generic Work-Stealing Job Pool)

Every backend thread executes a single session-long blocking loop with explicit OS/lifecycle affinities:
- `BitBlt` requires strict Windows GDI thread affinity (`GetWindowDC` / `CreateDIBSection` / `DeleteDC` / `DeleteObject` must execute on the same OS thread).
- `WindowsCapture` (`windows-capture 1.2.0`) runs a blocking WinRT `start()` loop that may be intentionally abandoned (`can_abandon`) on an idle window during bounded shutdown; a generic work-stealing executor cannot reclaim a WinRT-blocked worker.
- Per-frame job submission into a shared queue would add locking/allocation overhead and break the single-producer/single-consumer lock-free `AcquireWriteSlot` fast path.

Instead, we adopt the **dedicated named thread host** pattern (`BackendThreadSlot` + `BackendThreadHost`, preserving `Backend*` naming across the runtime layer without colliding with the CV `watcher/engine/` package): pre-create the three named background OS threads once in `BackendThreadHost`, park them at 0% CPU (GIL released), mount each subsystem's whole loop once in deterministic startup order, and execute `logic` inline on the calling thread. No job queues, no futures, no task-reuse scheduler.

### 2.2 `BackendThreadSlot` & `BackendThreadHost` (`watcher/threading_utils.py`)

```python
class BackendThreadSlot:
    """One-shot dedicated named OS thread: Spawn (idle) -> Mount (single task) -> Exit."""
    def __init__(self, name: str, daemon: bool = True):
        self.name = name
        self.daemon = daemon
        self._cond = threading.Condition(threading.Lock())
        self._thread = None
        self._os_started = False
        self._mounted = False
        self._finished = False
        self._cancelled = False
        self._stop_called = False
        self._loop_succeeded = False
        self._task = None          # (loop_fn, on_stop, on_error, on_exit)
        self.error = None

    @property
    def thread(self) -> Optional[threading.Thread]: return self._thread  # Native Thread for full test/API compat
    @property
    def os_started(self) -> bool: return self._os_started and self._thread is not None and self._thread.ident is not None
    @property
    def mounted(self) -> bool: return self._mounted
    @property
    def finished(self) -> bool: return self._finished
    @property
    def loop_succeeded(self) -> bool: return self._loop_succeeded
    @property
    def is_task_alive(self) -> bool:
        return self._mounted and not self._finished and self._thread is not None and self._thread.is_alive()

    def Spawn(self) -> None: ...                                   # Pre-creates OS thread -> SetCurrentThreadName -> waits for Mount or Cancel
    def Mount(self, loop, on_stop=None, on_error=None, on_exit=None) -> None: ...  # One-shot atomic task attachment (resolves loop at mount time)
    def RequestStop(self) -> None: ...                             # Cancels idle waiter OR calls mounted on_stop() OUTSIDE self._cond
    def Join(self, timeout: float = 0.0) -> bool: ...              # Self-join safe; joins OS thread if os_started
    def StopAndJoin(self, timeout: float = 0.0) -> bool: ...
```

```python
class BackendThreadHost:
    """Pre-creates named background backend threads and runs inline logic."""
    DEFAULT_ROLES = ("message-out", "message-in", "capture")

    def __init__(self, roles=DEFAULT_ROLES): ...
    def SpawnAll(self) -> None: ...          # Spawns all slots; on partial failure cancels & joins already-spawned idle slots before re-raising
    def Get(self, name: str) -> BackendThreadSlot: ...
    def Mount(self, name: str, loop, on_stop=None, on_error=None, on_exit=None) -> BackendThreadSlot: ...
    def ShutdownUnmounted(self, timeout: float = 0.2) -> None: ...  # Wakes & joins any pre-created slot that was never mounted
    @staticmethod
    def RunInline(name: str, loop, on_error=None, on_exit=None) -> None: ...  # Runs under ScopedThreadName(name), preserving first error
```

Key concurrency & safety invariants inside `BackendThreadSlot`:
1. **Strict 3-state separation (`os_started` vs `mounted` vs `finished`):**
   - `Spawn()` sets `self._os_started = True` ONLY AFTER `self._thread.start()` succeeds (rolling back `self._thread = None` on native thread-creation failure).
   - Before `Mount()`, the parked OS thread waits on `self._cond.wait_for(lambda: self._task is not None or self._cancelled)` (0% CPU, GIL released). If `_cancelled` is set before `Mount()`, the thread exits immediately without running task hooks.
   - `Mount()` is strictly one-shot: under `self._cond` it verifies `not self._mounted and not self._cancelled` (raising `RuntimeError` if called a second time or after cancellation), stores `(loop, on_stop, on_error, on_exit)`, sets `self._mounted = True`, and calls `self._cond.notify_all()`. If `Spawn()` was not yet called (e.g., standalone unit-test convenience), `Mount()` calls `Spawn()` first.
   - **Exact `_finished` publication point:** The OS thread sets `self._finished = True` ONLY in its outermost `finally:` block **after `loop()`, `on_error()`, AND `on_exit()` have ALL completed**. That guarantees `is_task_alive` remains `True` throughout `CapturePipeline._OnCaptureExit()` (`mailbox.Finish()`, `source.Close()`, `mailbox.CloseAndReleaseOwnedSlots()`, `session.Stop()`) so a timed-out `Join()` never misreports cleanup as finished or allows concurrent `ctx.db.Close()`. An unmounted idle waiter or a completely finished slot always has `is_task_alive == False`.
2. **No `stderr` protocol corruption & contained error/exit hooks:**
   - Once mounted, the OS thread invokes `loop()`, sets `self._loop_succeeded = True` only on normal return, preserves the first failure in `self.error`, invokes `on_error(exc)` wrapped in `try/except Exception: pass`, and always runs `on_exit()` in `finally` (wrapped in containment so exit errors record first error and call `on_error` safely without leaking raw Python tracebacks to `sys.stderr`).
3. **Stop hooks run outside `self._cond` and roles do NOT share a blanket stop event:**
   - `RequestStop()` sets `_cancelled = True`, extracts `on_stop` once (`_stop_called`), notifies idle waiters under `self._cond`, and invokes `on_stop()` **outside `self._cond`** (preventing lock inversion and supporting self-close from command dispatch).
   - `capture` stops first while `message-out` remains open to drain `stop:completed` and `lifecycle:stopped` within the `0.3 s` reserve.
4. **Native `.thread` exposure (no proxy):**
   - `BackendThreadSlot.thread` returns the underlying `threading.Thread` (or `None` before `Spawn`). `ProtocolWriter.thread`, `CommandServer.thread`, and `CapturePipeline.thread` all return `self._worker.thread` directly, preserving `threading.current_thread()` identity comparisons and `.join()` calls in `test_protocol.py`.

### 2.3 Pure Business Components with Optional Slot Injection (Idempotent `Start()` & Unmounted `Close()`)

All four per-component thread subclasses (`MessageOutThread`, `MessageInThread`, `CaptureThread`, `LogicThread`) are eliminated, while keeping component `Start()` atomically idempotent and component `Close()` safe even before `Start()`/`Mount()`:
- **`ProtocolWriter` (`protocol/mailer.py`)**:
  - Accepts optional `auto_start=True, worker=None`. When `async_writer=True`: uses injected `worker` (production `"message-out"` slot) or creates a standalone `BackendThreadSlot("message-out")`.
  - `Start()` is atomically idempotent under `self.condition` (if already started/mounted, returns immediately; otherwise mounts `(self._DrainLoop, on_stop=self._RequestClose, on_error=self._Fail)`, resolving `self._DrainLoop` at mount time so test patches installed after construction take effect).
  - `_RequestClose()` performs idempotent `OPEN -> CLOSING` + `_SuppressDisposable()` + `condition.notify_all()` under `self.condition`.
  - `Close()` invokes `self._RequestClose()` directly BEFORE `self._worker.RequestStop()`, so closing an unmounted writer (`not self._worker.mounted`) still transitions `OPEN -> CLOSING -> CLOSED` cleanly (or fails cleanly if reliable frames are queued, matching `test_backend_runtime.py:402`).
- **`CommandServer` (`protocol/command_server.py`)**:
  - Accepts optional `on_error=None, worker=None`. Uses injected `worker` (production `"message-in"` slot) or creates a standalone `BackendThreadSlot("message-in")`.
  - `Start()` is atomically idempotent under `self.lock` (if already started/mounted, returns harmlessly, preserving `test_protocol.py:415` calling `server.Start()` twice; otherwise mounts `(self._ServeLoop, on_stop=self._CloseSockets, on_error=self._OnFatal)`).
  - `_CloseSockets()` sets `self.stop.set()` **FIRST** (preventing buffered commands from dispatching after close, preserving `test_protocol.py:557`), then under `self.lock` shuts down/closes `self.conn` and calls `_CloseListenerLocked()`.
  - `Close()` calls `self._CloseSockets()` directly BEFORE `self._worker.StopAndJoin(timeout=max(0, timeout))`, ensuring the bound listener socket created in `__init__` never leaks even if `Close()` is called before `Start()`.
- **`CapturePipeline` (`watcher/main.py`)**:
  - Accepts optional `capture_worker=None`. Uses injected `capture_worker` (production `"capture"` slot) or creates a standalone `BackendThreadSlot("capture")`; `Run(hwnd)` mounts `(self._RunCaptureLoop, on_stop=self.source.RequestStop, on_error=self._OnCaptureError, on_exit=self._OnCaptureExit)` and runs `BackendThreadHost.RunInline("logic", self.RunLogicLoop, on_error=self._OnLogicError, on_exit=self._OnLogicExit)`.
  - In `Close()`: checks `not self._capture_worker.mounted` (so if startup fails before mounting capture — e.g. `CommandServer` bind fails — `source.Close()` and `mailbox.CloseAndReleaseOwnedSlots(0.0)` still run on the caller thread, matching `test_m5_threading.py:1249-1273`).
  - When mounted: stops session with `reason = "source_closed" if self.mailbox.eof else "closed"`, joins `self._capture_worker.Join(max(0.0, remaining - 0.3))`, and checks `self._capture_worker.is_task_alive` for `can_abandon` / timeout fatal!

## 3. Unified Entrypoint (`watcher/main.py` + `watcher/__main__.py`) & C# Compiled Contract

### 3.1 Single Cohesive Runtime Module: `watcher/main.py` + `watcher/__main__.py`

Consolidate `window_watcher.py`, `runtime.py`, and `main_loop.py` into ONE cohesive **`watcher/main.py`** (~350 lines) and remove the three legacy files plus the redundant `WindowWatcher` wrapper class:
- **`watcher/main.py`** contains:
  1. `CapturePipeline`: frame-driven pipeline wiring capture -> `FrameMailbox` -> `SessionController` -> `FrameManager`, single-domain wall/virtual clock handling, replay pause-retention, `0.3 s` capture-join reserve, and unmounted-capture cleanup.
  2. `BackendRuntime`: central 4-thread orchestrator owning `BackendThreadHost`:
     ```text
     Startup sequence inside BackendRuntime.Run(params, capture=None, writer=None):
       1. Lazy-import runtime dependencies (config, context, engine, capture, mailbox, session) INSIDE try:
       2. Create BackendThreadHost(("message-out", "message-in", "capture")) and call host.SpawnAll()
          (if SpawnAll fails, idle slots unwind cleanly and fallback sync writer emits framed fatal with params.session_id)
       3. Mount "message-out" on ProtocolWriter(auto_start=False, worker=host.Get("message-out")) -> writer.Start()
       4. SetLogListener(writer.Receive, suppress_logging=True)
       5. Load config, DPI awareness (skipped for Synthetic/VideoFile), CardDatabase, FrameManager, capture driver, SessionController, CapturePipeline(capture_worker=host.Get("capture"))
       6. session.Start(params.port, server_worker=host.Get("message-in")) -> mounts "message-in" & emits lifecycle:ready(port)
       7. pipeline.Run(params.hwnd) -> mounts "capture" on host.Get("capture"), runs "logic" via RunInline("logic", ...)

     Shutdown sequence (shared 1.2 s deadline, strict nested try/finally):
       - Pre-ready exception: if session exists -> session.ReportFatal(exc, "capture_error"); else emit framed fatal once with params.session_id (marking self.fatal_reported = True); re-raise.
       - 4. Logic RunInline exits (on_exit releases active_slot)
       - 3. pipeline.Close() (unmounted capture -> caller-thread source.Close(); mounted -> Join(max(0, Remaining() - 0.3)), can_abandon, pacer.Close(), session._CompleteStop())
       - 2. session.Close() (stops & joins "message-in" within min(0.3, Remaining()))
       -    host.ShutdownUnmounted(timeout=min(0.2, Remaining())) (wakes & joins any pre-created idle slot never mounted)
       -    ctx.db.Close() (skipped only if capture worker is_task_alive)
       -    ResetLogListener()
       - 1. if owns_writer: drained = writer.Close(timeout=Remaining())
       - Return drained and not fatal_reported.
     ```
  3. `main(argv=None)`: instantiates `runtime = BackendRuntime()` and `params = None` before `try:`, validates `len(argv) == 1`, loads `params = InitConfig.Load(argv[0])`, delegates to `runtime.Run(params)`, and in `except:` retains the **`if not runtime.fatal_reported:`** guard (guaranteeing strictly one fatal envelope, preserving `test_m5_threading.py:1216`) before emitting synchronous framed `lifecycle:error(fatal=True, last_frame=runtime.last_frame)` using **`params.session_id` when loaded** (fallback `uuid.uuid4()` only if `InitConfig.Load` itself failed).
  - **Import-time protection**: Top-level imports in `watcher/main.py` are strictly pure-Python / lightweight (stdlib + `.protocol.schema`, `.protocol.mailer`, `.threading_utils`, `.clock`); heavy and Win32/OS modules (`.pacer`, `win32gui`, `cv2`, `numpy`, `annoy`, `capture/*`, `engine/*`) stay lazy inside `BackendRuntime.Run()` / `CapturePipeline.__init__()` so missing dependencies or Win32 DLL load failures never leak raw tracebacks before `main()`'s framed fatal handler (and always preserve loaded `params.session_id`).
- **`watcher/__main__.py`** (4 lines): `import sys; from .main import main; sys.exit(main())`, enabling BOTH `python -m watcher <init.json>` and `python -m watcher.main <init.json>`.

### 3.2 C# Compiled Internal Constant (`LumiTracker.Config`) & Forward-Compatible Updater Contract

- **Compiled C# Constant (NOT in `assets/config.json`)**:
  - Add `src/LumiTracker.Config/BackendEntrypoint.cs` using the existing `LumiTracker.Config` `public const` convention:
    ```csharp
    namespace LumiTracker.Config;

    public static class BackendEntrypoint
    {
        public const string PythonModule = "watcher.main";
    }
    ```
  - Update `src/LumiTracker.Watcher/PythonBackend.cs` (`Arguments = $"-E -B -m {BackendEntrypoint.PythonModule} \"{initFilePath}\""`) and `tests/LumiTracker.Tests/LivePythonBackendIntegrationTests.cs` to reference `BackendEntrypoint.PythonModule`.
- **Forward-Compatible Consumer Contract in `ReleaseInstaller` — Scheme A (`src/LumiTracker.Core/Updating/ReleaseInstaller.cs`)**:
  - Previously `ReleaseInstaller.cs:24-45` hardcoded **22 filenames** (4 root/entry executables & scripts, `python/python.exe`, and **17 internal implementation files** including internal DLLs, `.deps.json`, `.runtimeconfig.json`, locale satellites, `assets/*.json`, `assets/database/db.json`, and `watcher/window_watcher.py`) plus 3 unconditional directory checks (`assets/images`, `python`, `watcher`), and `Activate()`'s `ReplaceRootFile()` threw `FileNotFoundException` if `VersionSelector.exe` or `Utils.bat` were absent — regressing from `v1.3.14`'s optional root-file updates.
  - **Consumer vs Producer boundary:** An installed old client's updater (Consumer) is strictly a verified-archive extraction + atomic switch + rollback engine; it MUST NOT assert any concrete business filename of future releases (including `LumiTrackerOB.exe` if OB is later retired, or `LumiTrackerApp.exe` if renamed alongside an updated `VersionSelector.exe` in Step 2 of `Activate()`). Current-release completeness validation belongs at build/packaging time on the Producer side (`cicd/packaging/package.py` / release acceptance gate, tracked in Roadmap #5).
  - **Remove `RequiredLayoutFiles` completely.** In `ReleaseInstaller.ValidateLayout(string directory)`:
    - Enforce ONLY filename-agnostic structural guards preventing empty or mis-nested archives from committing a broken `LumiTracker.ini`:
      - Top-level staging directory contains at least one executable (`Directory.EnumerateFiles(directory, "*.exe", SearchOption.TopDirectoryOnly).Any()`).
      - If `Directory.Exists(Path.Combine(directory, "python"))`, verify it is non-empty (`Directory.EnumerateFileSystemEntries(Path.Combine(directory, "python")).Any()`, rejecting an empty Python ZIP without hardcoding filenames).
    - Zero hardcoded business filenames (`LumiTrackerApp.exe`, `LumiTrackerOB.exe`, `VersionSelector.exe`, `Utils.bat`, internal DLLs, `watcher/*.py`, etc.).
  - **Optional root-file updates in `ReleaseInstaller.Activate()`:**
    - In `ReplaceRootFile(string sourceName, string destinationName, string step)`: if `!File.Exists(source)`, return cleanly without throwing (restoring original `v1.3.14` optional copy semantics so future `VersionSelector.exe` renames or `Utils.bat` removal never block upgrades). When `source` exists, retain full `FileBackup.Prepare()`, `Step(step)`, `File.Copy(..., overwrite: true)`, and pre-commit rollback semantics (preserving `ActualCopyErrorsRestoreFilesAfterPartialDestinationWrite`).
  - **Explicit Scope Boundary:** `UpdateCoordinator.cs`, `ReleaseInstaller.StageAsync()`'s reuse copy, and `ValidateInstalledLayout()` preserve the current 3-package (`Patch`/`Assets`/`Python`) contract in this change; transitioning the package feed / `ValidateInstalledLayout()` for future OB or Python removal and adding producer-side packaging completeness checks in `cicd/packaging/package.py` are explicitly tracked in Roadmap #4 & #5.
  - Update `ReleaseInstallerTests.cs` & `UpdateTestSupport.cs`: verify an empty Patch ZIP, a mis-nested Patch ZIP with no top-level `*.exe`, and an empty `python/` directory are rejected before touching live files; add a forward-compatibility test confirming a staged Patch with a renamed app executable (and omitting `LumiTrackerApp.exe`, `LumiTrackerOB.exe`, internal DLLs, `watcher/*.py`, `VersionSelector.exe`, and `Utils.bat`) activates cleanly while preserving existing root `LumiTracker.exe` and `Utils.bat`.

## 4. Top-Level Stateful Pacing (`IPacer`), Orthogonal `clock.py`, & Pull/Push `CaptureBase`

### 4.1 Why `clock.py` and `pacer.py` Remain Separate Orthogonal Modules

- `watcher/clock.py` (48 lines, pure stdlib `time`/`datetime`, zero OS side effects) defines **read-only / virtualizable time observation** (`RealClock`, `VirtualClock`) imported by pure CV recognition (`context.py` -> `FrameManager` / `CardFlow` / `NatureAndWisdom`) and offline Stage 1A (`test_pipeline.py`).
- `watcher/pacer.py` (106 lines, loads Win32 `ctypes.WinDLL('kernel32')` and `ctypes.WinDLL('winmm')` at import time) defines **real-wall-clock sleep scheduling and Windows 1 ms timer-resolution leases** (`IPacer`, `FramePacer`, `NoOpPacer`), imported only by capture drivers and runtime.
- Keeping them separate preserves clean Layer 0/2/3 isolation (pure CV and Stage 1A never load Win32 timer DLLs) and matches their orthogonal semantics (`fast_forward` pairs `VirtualClock` with `NoOpPacer`).

### 4.2 Stateful `FramePacer` & `NoOpPacer` (`watcher/pacer.py`)

```python
class IPacer(ABC):
    frame_interval: float
    @abstractmethod
    def Pace(self, stop_event: Optional[threading.Event] = None) -> None: ...
    @abstractmethod
    def Reset(self, anchor_now: bool = False) -> None: ...
    @abstractmethod
    def Close(self) -> None: ...
```

`FramePacer(IPacer)` owns both the balanced `winmm.timeBeginPeriod(1)` lease and the cross-frame monotonic deadline `self._next_frame`:
- On Frame 0 (`_next_frame == 0.0`): anchors `_next_frame = now + frame_interval` and returns immediately.
- When `now < _next_frame`: calls `WaitUntil(_next_frame, stop_event)`, then rechecks `after = time.perf_counter()` — if `after - _next_frame > jitter_limit` (`min(5 ms, interval * 0.25)`), re-anchors `_next_frame = after + frame_interval` (eliminating post-oversleep catch-up bursts); else advances `_next_frame += frame_interval` (absorbing normal `+0.7 ms` Windows timer overshoot to sustain `49.8-50.0 FPS`).
- When `now >= _next_frame` (slow frame or 24 FPS source): sleeps `0 ms` and re-anchors if `now - _next_frame > jitter_limit`.
- `NoOpPacer(IPacer)`: `frame_interval = 0.0`, all methods no-ops, zero `winmm` timer lease.
- Timer lease ownership: `BitBlt`, `WindowsCapture`, and `VideoFileCapture` pass `timer_lease=False` (`FramePacer` holds the single balanced lease when active; `NoOpPacer` holds zero). `SyntheticFrameSource` retains default `timer_lease=True` for standalone `test_runtime.py:203-227`, while `BackendRuntime` passes `timer_lease=False`.

### 4.3 `CaptureBase`, `PullCaptureBase`, `PushCaptureBase` (`watcher/capture/base.py`)

- `CaptureBase(IFrameSource)`: `AllocateSlot`, `ReleaseSlot`, `BindPipeline`, `Pace`, `ResetPacer(anchor_now=False)`, `_PublishFrameCopy(frame_buffer, timestamp=None)`, `Close()` (close-before-release), and `Start()` deferring `Close()` to `CapturePipeline._OnCaptureExit()` when pipeline-bound (`self._mailbox is not None`) while retaining standalone `finally: self.Close()`.
- `PullCaptureBase(CaptureBase)`: `OK=0, FAILED=1, SKIP=2, EOF=3`, centralized `MainLoop()` calling `ResetPacer(anchor_now=True)` and pacing both `OK` and `SKIP`. `BitBlt(PullCaptureBase)` removes `MainLoop()`, `time.perf_counter()`, and `PaceFrame()`, keeping `CaptureWindow()` compatibility.
- `PushCaptureBase(CaptureBase)`: `_DeliverFrameCopy(frame_buffer, timestamp=None)` and `_DeliverRejectedFrame()`. `WindowsCapture(PushCaptureBase)` removes `time.perf_counter()` and `PaceFrame()`.

## 5. Unified `FrameMailbox`, Dual-Clock Separation, Async Replay, & Black-Box `VideoFileCapture`

### 5.1 `FrameMailbox` Extensions (`watcher/mailbox.py`)

- `FramePacket` adds optional `timestamp: Optional[float] = None` (preserving 4-arg positional callers); `FrameSlot.__slots__` adds `"timestamp"` (default `None`, zero extra allocation).
- `FrameMailbox(slot_allocator=allocate_slot, slot_releaser=release_slot, lossless=False)`:
  - **Live (`lossless=False`)**: 0-lock `AcquireWriteSlot`, 1-lock `CommitWriteSlot` (O(1) overwrite), 1-lock `CompleteAndPop` (0 notifies, 0 lambdas).
  - **Lossless (`lossless=True`)**: backpressure wait on `self._has_new_frame and not (self._closed or self._eof)` in BOTH `CommitWriteSlot` and `_AcquireSlowPath` resize (before replacing triplet, retaining active-reader `_retired` retirement); `CompleteAndPop` notifies producer via `self._cond.notify_all()`.
  - **EOF `Finish(timeout=None) -> "drained" | "aborted" | "timed_out"`**: sets `self._eof = True`, wakes consumer, waits for `self._closed or (not self._has_new_frame and not self._in_flight)`; `_CompleteLocked` notifies when `self._closed or (self._eof and not self._has_new_frame)`; `Logic` exits cleanly on `mailbox.ended` (zero EOF busy-spin); `Close()` aborts all waiters immediately.

### 5.2 `RealClock` & `VirtualClock` (`watcher/clock.py`) — Single-Domain Arithmetic

- `is_virtual = ctx is not None and isinstance(ctx.clock, VirtualClock)`.
- Operational stall/wait clock: `time.perf_counter` ONLY when `is_virtual`, else `ctx.clock.PerfCounter` (100% `LiveFpsTests` compatible).
- Under `VirtualClock`: `RunLogicLoop` uses fixed `wait_timeout = self._fps_interval` (never subtracting wall time from virtual `prev_log_time`), `_OnIdle` does not emit `0.0` FPS on frozen PTS, and `SessionController._ProcessFrame` calls `ctx.clock.AdvanceTo(timestamp)` ONLY after admission passes (before `Resize` and `OnFrameArrived`).

### 5.3 `SyntheticFrameSource` Unified into the 4-Thread Framework

- All sources run through `BackendRuntime` + `CapturePipeline` + `FrameMailbox` (no `isinstance(..., SyntheticFrameSource)` bypass).
- `SessionController` keeps `step_min_generation` live-only; `Logic` retains un-admitted slots across `pause` in `mode == "replay"` via `WaitReplayRunnable()`; `SessionController.Handle("step")` gracefully reads `get_produced = getattr(self.source, "GetProduced", None)` (computing `in_flight = get_produced() - self.admitted_frames` when callable and mailbox-bound, else `0`), invokes `self.source.Step(needed)` BEFORE mutating `self.step_request` / `self.steps_remaining` inside `self.lock` (so a source error never leaves `step_request` permanently dangling).
- `fast_forward` (non-replay lossless) explicitly rejects `pause` with `ProtocolError("INVALID_STATE", ...)` so lossless guarantees cannot be violated by external TCP commands.

### 5.4 Black-Box `VideoFileCapture` & Additive `init.json` Schema (`watcher/protocol/schema.py`, `watcher/capture/video_file.py`)

- Sole CLI contract: `python -m watcher.main <init.json>` (or `python -m watcher <init.json>`), zero extra CLI flags.
- `InitConfig`: allows `capture_type: "VideoFile"` with `hwnd = 0`, validates additive `video` dict (`path`, `playback`, `delivery_mode`, explicit `resolution` with no `scale`, `resize_at`, `source_fps`, `callback_gap_ms`, `stall_at`, `preload_frames`, `duration_s`, `loop`), applies one shared `math.isfinite()` validator across all top-level and nested floats, rejects unknown keys, `VideoFile + replay`, and `fast_forward` with `callback_gap_ms > 0` or non-empty `stall_at`.
- `VideoFileCapture(PushCaptureBase)` (`timer_lease=False`):
  - `_ReadFrame(index)`: caches `(_last_index, _last_frame)` (0 ms on repeated frames), tracks verified sequential decoder progress (`_verified_count` updated on every successful `grab()` and `read()`), and uses `cap.grab()` for small forward hops (`<= 8` frames) to avoid expensive H.264 keyframe seeks.
  - `_WaitInterruptible(seconds, end_t)`: clips all source, callback-gap, stall, and final pacer waits to `run_start_t + duration_s`, using fast `self._stop.is_set()` when `remaining == 0.0`.
  - Realtime `pull` exact rational indexing: in `OnStart()`, precomputes `ratio = Fraction(self._native_fps / self._effective_fps).limit_denominator(1_000_000)` once (zero per-frame allocations, no NTSC lookup table) into integer `(self._pull_ratio_num, self._pull_ratio_den)`. Each frame computes `tick = math.floor(elapsed_s * self._effective_fps)` and `index = (tick * self._pull_ratio_num) // self._pull_ratio_den`, accurately recovering exact ratios for equal rates (`25/25 -> 1/1`), decimal shorthands (`29.97/59.94 -> 1/2`, `23.976/59.94 -> 2/5`), and non-terminating NTSC doubles (`(30000/1001)/60 -> 500/1001`, `(24000/1001)/60 -> 400/1001`).
  - Realtime `push`: unified physical cadence `next_delivery = max(next_source_tick, prev_exit + gap_s)` with 1.0x wall-time frame selection.
  - Realtime `loop=True` exact EOF discovery: when `CAP_PROP_FRAME_COUNT` is unavailable (`0`) or overstated and `_ReadFrame(index)` hits decoder EOF (`None`):
    - If EOF occurred along verified sequential decode/grab (no arbitrary `cap.set` jump past EOF), exact length is `actual = self._decode_index`.
    - If EOF occurred after an arbitrary `cap.set` seek past EOF (e.g., an initial stall jumping past clip length before any successful read), `_DiscoverFrameCount(end_t)` seeks once to `self._verified_count` and advances `cap.grab()` until EOF, checking `self._stop.is_set()` and `end_t` before each `grab()`. If cancelled or `end_t` expires mid-scan, returns `None` immediately without caching a partial count so `_RealtimeLoop` exits cleanly within the capture join budget.
    - When verified, caches `self._frame_count = actual`; if `actual == 0` exits cleanly, otherwise rechecks `end_t` / stop before retrying the original cumulative `index % actual` while retaining cumulative `duration_s`, `resize_at`, and `stall_at` timing.
  - `fast_forward`: sequential lossless decode with strictly monotonic cumulative PTS `pts_s = loop_offset_s + local_index / effective_fps` across loops, draining cleanly via `mailbox.Finish()` on EOF.

## 6. Architecture Docs (`architecture.html` Zero-Scroll 7-Tab Layout) & Verification Plan

- **Redesign `agent/architecture.html` as a full-viewport (`100vw x 100vh`) zero-outer-scrollbar interactive workbench** (all SVGs responsive via `viewBox` without `min-width` horizontal overflow, nothing hidden below the fold) with **7 dedicated single-screen tabs**:
  1. `1. System Flow` — 3-Process Runtime SVG + Component Inspector + scenario simulator (no stacked second SVG below).
  2. `2. Triple Buffer & Pacer` — Dedicated tab for `CaptureBase (Pull/Push) + IPacer + FrameMailbox (Live/Lossless/Finish)` SVG + 3-column contract & Abstraction 5 steady-state budget strip.
  3. `3. Python Threads` — `BackendThreadHost` / `BackendThreadSlot` pre-created 4-thread model (3 pre-created named slots + inline `logic`) + lock-sync parallel overlap SVG + 3 sync primitive cards (accurately reflecting `windows-capture 1.2.0`'s blocking `start()` loop).
  4. `4. C# & Inventory` — Side-by-side Main WPF / OB Observer cards + compact execution inventory table.
  5. `5. Modules & FSM` — Full-height `8-Project Solution DAG` / `Python Recognition & FSM` switcher.
  6. `6. Config & Layers` — Full-height in-tab switcher between `3-Spot Config (32 Keys)` and `Flat Backend Layers (L0-L4)` showing `main.py`, `__main__.py`, `threading_utils.py`, `capture/video_file.py`.
  7. `7. Milestones` — Multi-column compact milestone grid visible in one screen without scrolling.
- Sync `agent/README.md` and `agent/openspec/backend-optimization-roadmap.md`.
- Full automated verification: `cicd/verify.ps1 -Suite fast` (Debug/Release x64 MSBuild, isolated C# xUnit tests including updated `ReleaseInstallerTests` & `LivePythonBackendIntegrationTests`, Main/OB `--smoke-resources`, all 9 Python test suites using `workspace()` cleanly on fresh checkouts, `test_card_scripts.py`, `cicd/tests`, and Stage 1A fast suite) + local recorded gameplay video black-box FPS, latency, and `fast_forward` parity re-verification.
