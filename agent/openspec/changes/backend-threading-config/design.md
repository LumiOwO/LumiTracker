# Design: Backend Threading Model, Async Message Mailer, Typed Event API, and Internal Config Separation (M5)

Current implementation note (2026-11-30): the live-capture and MainLoop scheduling
follow-ups in [the spec](specs/backend-threading-config/spec.md) supersede the original
owned-copy/overwrite and pacing details below. MainLoop owns normal-frame pacing and
blocks cleanly in `Pop()` when idle; capture publishes a borrowed reference and waits for
completion. Nonblocking native-buffer publication is not provided by this ownership model.

## 1. Config Separation (3-Spot Ownership Model)

### 1.1 Key Ownership Audit (All 32 Current `assets/config.json` Keys)

Every key previously stored in `assets/config.json` is assigned to exactly one clear owner:

| Owner | Location | Keys | Shipped to Users? |
| --- | --- | --- | --- |
| **Frontend / App Defaults** | `assets/config.json` | `LOG_INTERVAL`, `proc_watch_interval`, `lang`, `closing_behavior`, `theme`, `client_type`, `capture_type`, `show_ui_outside`, `show_closing_dialog`, `check_updates_on_startup`, `subscribe_to_beta_updates`, `update_retries`, `deck_window_width_ratio`, `deck_window_height_ratio`, `ob_host`, `ob_port`, `update_feeds`, `notices_url`, `tracked_cards` (19 keys) | Yes (`Package-Patch`) |
| **Python Runtime-Internal Defaults** | `src/LumiTracker.Watcher/watcher/config.py` (`INTERNAL_DEFAULTS`) | `frame_limit` (`50`), `feature_crop_box0`, `feature_crop_box1`, `feature_crop_box2`, `feature_image_size` (`[200, 300]`), `database_dir` (`"assets/database"`), `db_filename` (`"db.json"`), `hash_size` (`10`), `threshold` (`26`), `strict_threshold` (`19`), `ann_metric` (`"hamming"`), `LOG_INTERVAL` (`10`), plus dev defaults `DEBUG` (`False`), `DEBUG_SAVE` (`False`), `debug_dir` (`"temp"`), `cards_dir` (`"cards"`) | Code default (not user config) |
| **Offline Database Build Only** | `agent/scripts/build_database.py` | `DEFAULT_ANN_N_TREES = 20`, CLI `--cards-dir` / `--assets-dir` (`"assets"`) | No (dev/build script only) |

Exact IEEE 754 float values preserved verbatim in `watcher/config.py`:
- `feature_crop_box0`: `[0.16666666666666666, 0.4444444444444444, 0.23809523809523808, 0.4166666666666667]`
- `feature_crop_box1`: `[0.42857142857142855, 0.3055555555555556, 0.23809523809523808, 0.2777777777777778]`
- `feature_crop_box2`: `[0.5285714285714286, 0.7055555555555556, 0.23809523809523808, 0.1388888888888889]`

### 1.2 Shared Runtime Value Forwarding (`LOG_INTERVAL`) & Host FPS Aggregation

`LOG_INTERVAL` is the sole runtime setting shared by C# (`ProcessWatcher.cs`) and Python (`FrameManager.fps_interval = ctx.cfg.LOG_INTERVAL / 10`). Instead of having Python read frontend `assets/config.json`:

- **Additive v1 `init.json` Amendment (backward-compatible with `protocol-contract.md` Section 2.1):**
  - C# (`src/LumiTracker.Core/Protocol/ProtocolModels.cs`):
    ```csharp
    [JsonProperty("log_interval", NullValueHandling = NullValueHandling.Ignore)]
    public float? LogInterval { get; set; }
    ```
  - Valid numeric range for `LOG_INTERVAL`: `0.1 <= value <= 3600` (finite, non-bool; rejecting subnormal floats like `5e-324` and huge integer overflows like `10**400`).
  - `ProcessWatcher.RunBackend` resolves one validated `logInterval` snapshot (`0.1f..3600f`, fallback `10f`), resets `_last_fps_time = null`, `_fps_sum = 0`, `_fps_count = 0` at session start, and passes that exact resolved value into `CaptureInfo` / `PythonBackend.Init` so host aggregation and Python always share one identical snapshot (avoiding stale disk fallback when an unsaved in-memory host value is invalid).
  - `PythonBackend.Init(CaptureInfo info)`: uses `info.LogInterval` (if provided and valid) or resolves `Configuration.Get<float>("LOG_INTERVAL")` (`0.1f..3600f`, fallback `10f`).
  - `PythonBackend.Init(InitConfig customInit)`: preserves omitted `null` for custom/legacy launches; when supplied, normalizes valid `0.1f..3600f` values.
  - Python (`watcher/protocol/schema.py`): adds `log_interval: Optional[float] = None` to `InitConfig`. `InitConfig.Load` validates that when `log_interval is not None`, it MUST be `int` or `float` (excluding `bool`), convertible to finite `float` (catching `OverflowError`), and `0.1 <= value <= 3600`; otherwise raises `ProtocolError("INVALID_FRAME", "Invalid log_interval")`. Omitting `log_interval` remains 100% valid and defaults to `INTERNAL_DEFAULTS["LOG_INTERVAL"]` (`10`).
- **Host FPS Averaging (`src/LumiTracker.Watcher/ProcessWatcher.cs`):**
  - Remove `private static readonly float LOG_INTERVAL = ...` and use the per-session validated snapshot.
  - Fix `ProcessWatcher.OnLogFPS(float fps)` to average received telemetry samples by sample count (`_fps_sum / _fps_count`, resetting `_fps_count = 0` alongside `_fps_sum = 0`) instead of `_fps_sum / elapsedSeconds`, so non-default `LOG_INTERVAL` values and Lane 2 telemetry drops do not bias logged FPS.

### 1.3 `LoadConfig` Resolution, Import-Time Plan & Post-Overlay Validation

`watcher/config.py` defines an immutable template `INTERNAL_DEFAULTS` (deep-copied per `LoadConfig()` call) and removes `_public_config_path()`:

```python
def LoadConfig(user_config_path=None, overrides=None, base_config_path=None):
```

Resolution order (lowest -> highest precedence):
1. `copy.deepcopy(INTERNAL_DEFAULTS)` (zero filesystem reads).
2. Optional `base_config_path` (explicit caller/test injection only; default `None` so production never reads `assets/config.json`).
3. Optional `user_config_path` JSON file (local developer override at `%Documents%\LumiTracker\config\config.json` when non-empty and readable; missing/unreadable file is silently ignored, invalid non-dict JSON raises `ValueError`).
4. Optional `overrides` dict (applied last for non-`None` keys, e.g., `{"LOG_INTERVAL": params.log_interval}` forwarded from C#'s resolved session snapshot).

Post-overlay validation (executed inside `LoadConfig` after all layers merge, catching `OverflowError`/`TypeError`):
- `LOG_INTERVAL`: must be non-bool `int`/`float`, finite, and `0.1 <= val <= 3600`; otherwise log a warning and reset to `INTERNAL_DEFAULTS["LOG_INTERVAL"]` (`10`).
- `frame_limit`: must be non-bool `int`/`float`, finite, and `1 <= val <= 1000`; otherwise log a warning and reset to `INTERNAL_DEFAULTS["frame_limit"]` (`50`).

Import-time and caller migration plan:
- Module-level initialization in `watcher/config.py` changes from `cfg = LoadConfig(_public_config_path())` to `cfg = LoadConfig()` — zero filesystem reads on import.
- Global `cfg.DEBUG` remains `False` at import time (so `logging.basicConfig` and `override` default safely without reading any file); per-session debugging uses `ctx.cfg.DEBUG` propagated through `RuntimeContext`. Standalone fallback consumers (`db/runtime.py`, `feature.py`, `stream_filter.py`) continue reading `ctx.cfg` when supplied and fall back to module `cfg` defaults when constructed standalone.
- `agent/scripts/build_database.py`: defines `DEFAULT_ANN_N_TREES = 20`, switches `DatabaseBuilder.__init__` from `LoadConfig(SOURCE_ROOT / "assets/config.json")` to `LoadConfig()`, and updates `ann.build(self.cfg.ann_n_trees)` to `ann.build(self.ann_n_trees)`.
- `watcher/test/test_runtime.py`: migrates positional `config.LoadConfig(public, private)` calls to explicit keyword arguments (`base_config_path=..., user_config_path=...`).
- `watcher/test/pipeline/backend.py`: continues calling `LoadConfig()` (zero arguments, `user_config_path=None`), preserving 100% Stage 1A isolation.
- `agent/README.md`: update Fresh-Clone Setup / configuration guidance to reflect the 3-spot config layout.
- Packaging preservation: `Package-Assets` packs only `assets/images/` and `Package-Python` packs only `python/`, so trimming `assets/config.json` touches only `Package-Patch` and preserves both `Package-Python` and `Package-Assets` IDs.

---

## 2. 4-Subsystem Python Thread Architecture (`threading`)

### 2.1 Thread Topology & Ownership

Python's `threading` module (rather than `asyncio` or `multiprocessing`) is used because hot workloads execute blocking OS/C/C++/Rust calls that release the GIL (`windows-capture` Rust WGC callback, Win32 GDI `BitBlt`, OpenCV C++ image ops, Annoy C++ Hamming queries, and socket/pipe I/O), and sharing `numpy` buffers in-process avoids IPC frame copies.

Four explicitly owned subsystems inside `watcher.window_watcher`:

| Subsystem | Thread Name(s) | Ownership & Role |
| --- | --- | --- |
| **1. Capture** | `backend-capture` (+ WGC internal Rust thread for `WindowsCapture`) | Acquires raw client-area frames from OS (`BitBlt` or `WindowsCapture`) and publishes atomic `FramePacket`s to `FrameMailbox` without running CV or sleeping in WGC callbacks. |
| **2. Main Engine** | Coordinator / `backend-main` (`MainLoop`) | Permit-aware, self-owned loop popping fresh `FramePacket`s from `FrameMailbox`, applying resize when geometry changes, running `SessionController.OnFrameArrived` -> `FrameManager.OnFrameArrived`, and pacing at `frame_limit`. |
| **3. Control (Inbound)** | `backend-command-reader`, `backend-commands` | Existing `CommandServer` loopback TCP reader and command dispatcher (`CaptureTest`, `start`, `pause`, `step`, `resume`, `status`, `stop`), responsive even at 0 FPS or while paused. |
| **4. Mailer (Outbound)** | `backend-event-writer` | Dedicated `ProtocolWriter` thread draining bounded 2-lane queues, assigning contiguous `seq`, encoding NDJSON, and flushing `stderr`. |

### 2.2 Atomic `FramePacket` & `FrameMailbox` (`watcher/capture/mailbox.py`)

To prevent frame/geometry skew (where a consumer pops Frame A alongside Resize B or an aborted WGC crop's resize), geometry travels atomically with every published frame:

```python
@dataclass(frozen=True)
class FramePacket:
    frame: Any          # owned BGRA ndarray (height, width, 4)
    width: int          # client width == frame.shape[1]
    height: int         # client height == frame.shape[0]
    generation: int     # strictly increasing publication counter (1, 2, ...)

class FrameMailbox:
    def PublishFrame(self, frame, width=None, height=None) -> bool: ...
    def Pop(self, min_generation=0, stop_event=None, timeout=None) -> Optional[FramePacket]: ...
    def Close(self) -> None: ...
    @property
    def generation(self) -> int: ...
    @property
    def dropped_frames(self) -> int: ...
    @property
    def closed(self) -> bool: ...
```

Design invariants:
1. **Atomic frame + geometry binding:** `PublishFrame(frame, width=None, height=None)` validates `frame.ndim >= 2` and derives `(width, height) = (frame.shape[1], frame.shape[0])` when omitted (validating equality when explicit). No separate mutable `_pending_size` exists on `FrameMailbox`, so a consumer can **never** observe Frame A paired with Size B.
2. **Non-blocking O(1) latest-frame-wins publish:** Under a short `threading.Condition` lock, if `self._closed` is true returns `False`; otherwise increments `self._generation += 1`, increments `self._dropped_frames += 1` if an unconsumed packet was overwritten, stores `FramePacket`, calls `notify()`, and returns `True`. Never blocks capture on recognition.
3. **Strict single-consume slot clearing & generation filtering:** `Pop(min_generation=0, stop_event=None, timeout=None)` blocks until `(self._slot is not None and self._slot.generation > min_generation)` or `self._closed` or `stop_event.is_set()` (or `timeout` expires). When returning a packet, it atomically sets `self._slot = None`, guaranteeing a packet is never processed twice. If a stale packet exists with `generation <= min_generation`, `Pop` clears it and waits for a strictly newer packet (`generation > min_generation`).
4. **Shared cancellation wakeup:** Passing a shared `stop_event` (or invoking `mailbox.Wake()` / `mailbox.Close()`) wakes `Pop()` immediately without waiting for `capture.Start()` to return.
5. **Future 1-to-N extensibility seam:** Producers publish via a simple callback (`on_frame(frame)`). A future `FrameFanout` dispatcher can fan out to multiple `FrameMailbox` consumers without changing `BitBlt`, `WindowsCapture`, or `MainLoop`.

### 2.3 Unified `Capture` -> `FrameMailbox` -> `MainLoop` Pipeline (`watcher/capture/pipeline.py`)

#### Timer Lease & Pacing (`FramePacer` in `watcher/capture/base.py`)
- `FramePacer(frame_limit)` manages one balanced `winmm.timeBeginPeriod(1)` / `winmm.timeEndPeriod(1)` lease (matching Windows' ref-counted timer semantics; `Close()` is idempotent with `__del__` fallback).
- `WaitRemaining(elapsed_time, stop_event=None)` sleeps `dt = frame_interval - elapsed_time` when `dt > 0`. When `stop_event` is supplied, uses `stop_event.wait(dt)` (honoring 1 ms timer resolution while waking immediately on stop, even for low `frame_limit` values); otherwise uses `kernel32.Sleep(int(dt * 1000))`.
- **Lease ownership per mode:**
  - `WindowsCapture`: does **not** acquire a `FramePacer` lease and does **not** sleep inside `on_frame_arrived`. Only `MainLoop` holds a `FramePacer` lease (1 acquire -> 1 release).
  - `BitBlt`: owns 1 polling `FramePacer` lease on `backend-capture` (pacing GDI capture at `frame_limit` using the shared `stop_event`, skipping minimized windows without publishing) and `MainLoop` owns 1 consumer `FramePacer` lease (2 balanced acquisitions -> 2 balanced releases). Producer polling and consumer processing run independently at `frame_limit` with bounded 1-slot overwrite tolerance (no artificial lock-step coupling).
  - `SyntheticFrameSource`: preserves its existing `CaptureBase` timer cleanup behavior tested in `test_runtime.py`.

#### Capture Producer Details (`backend-capture`)
- **`WindowsCapture` (`watcher/capture/windows_capture.py`):**
  - **Pinned wheel duplicate-callback guard:** `cicd/wheels/windows_capture-1.2.0-cp39-abi3-win_amd64.whl` (`windows_capture/__init__.py:250-255`) calls `frame_handler(frame, control)` twice with the identical `Frame` object when Direct3D `row_pitch != width * 4`. `on_frame_arrived` records `self._last_wgc_frame` and immediately returns if `frame is self._last_wgc_frame`, neutralizing the duplicate callback without modifying `Package-Python`.
  - **Owned buffer copy & non-blocking publish:** `on_frame_arrived` checks `_stop`, refreshes window/client border offsets on dimension change, validates crop bounds, crops the client rect, takes a safe owned copy (`np.array(cropped.frame_buffer, copy=True)`), and calls `self.OnFrameArrived(owned_frame)` -> `mailbox.PublishFrame(owned_frame)`. Zero recognition work and zero sleep occur inside WGC callbacks.
  - **Callback exception capture & clean stop:** `on_frame_arrived` catches unexpected exceptions into `self._callback_error` (first error wins), calls `capture_control.stop()`, and signals `self.RequestStop()`. `MainLoop` / `CaptureBase.Start()` polls `control.is_finished()` (calling `control.stop()` on `_stop` and waiting up to the remaining shutdown budget for `control.is_finished()`), then re-raises `self._callback_error` if set.
- **`BitBlt` (`watcher/capture/bit_blt.py`):**
  - Captures client frames via Win32 GDI on `backend-capture`, refreshes compatible bitmap on size change, skips `BitBlt.MINIMIZED` without publishing, and exits on `BitBlt.FAILED` or `_stop`.
  - **GDI handle safety:** GDI handles (`DeleteObject`, `DeleteDC`, `ReleaseDC`) are released ONLY on the owning `backend-capture` thread's `finally:` block (or after `capture_thread.join()` confirms the producer thread has terminated). If `capture_thread.join()` times out during abnormal shutdown, the pipeline records a shutdown failure and does **not** free live GDI handles from another thread.

#### Permit-Aware `MainLoop` & Atomic Packet Admission (`SessionController.OnPacketArrived`)
`SessionController` exposes an advisory permit gate (`WaitConsumePermit(stop_event)`) backed by `self._permit_cond` (notified on `start`, `resume`, `pause`, `step`, `stop`, and `stop_event`) **and** a single atomic packet-admission method `OnPacketArrived(packet: FramePacket)` (while preserving `OnFrameArrived(frame)` for direct synchronous/replay callers):

1. Advisory `WaitConsumePermit(stop_event)`:
   - If `_stopping`, `state == "stopped"`, or `stop_event.is_set()`: returns `(False, 0)` immediately.
   - If `state == "running"`: returns `(True, 0)` immediately.
   - If `state == "paused"` and `steps_remaining > 0`: returns `(True, self.step_min_generation)` where `self.step_min_generation = mailbox.generation` was captured atomically inside `Handle("step")`.
   - Otherwise (`idle`, or `paused` with `steps_remaining == 0`): waits quietly on `self._permit_cond` at ~0% CPU until woken by a command or stop.
2. `MainLoop` per iteration (no cached `_last_size` on `MainLoop`):
   - `allowed, min_gen = session.WaitConsumePermit(stop_event)` -> break if `not allowed`.
   - `packet = mailbox.Pop(min_generation=min_gen, stop_event=stop_event)` -> break if `packet is None`.
   - `tick_start = ctx.clock.PerfCounter()`.
   - `processed = session.OnPacketArrived(packet)`.
   - If `processed`: `pacer.WaitRemaining(ctx.clock.PerfCounter() - tick_start, stop_event)`.
3. Authoritative `SessionController.OnPacketArrived(packet: FramePacket)`:
   - Acquires `frame_lock`, then acquires `self.lock` to perform **final atomic admission**:
     - If `_stopping`, `state in {"idle", "stopped"}`, or `(state == "paused" and (steps_remaining == 0 or packet.generation <= step_min_generation))`: release `self.lock` and return `False` with **zero mutation** to `steps_remaining` or geometry! (Closes both the `A -> rejected B -> A` geometry bug and the post-`Pop` pre-step TOCTOU race!)
     - Otherwise: claim the packet (`steps_remaining -= 1` if stepping, `frame_active = True`, compute `needs_resize = ((packet.width, packet.height) != self._applied_size)`), release `self.lock`!
   - Outside `self.lock` (still under `frame_lock`): if `needs_resize`, invoke `frame_manager.Resize(packet.width, packet.height)` and update `self._applied_size = (packet.width, packet.height)`; then invoke `frame_manager.OnFrameArrived(packet.frame)`.
   - Under `self.lock`: increment `last_frame`, clear `frame_active`, complete `step` if `steps_remaining == 0`, and run `_CompleteStop()` if `_stopping`.

#### Honest Real-Frame FPS & Pause Semantics
- `FrameManager.OnFrameArrived` increments `frame_count` ONLY when a fresh `FramePacket` is admitted and processed.
- `pause` suspends `MainLoop` recognition at ~0% CPU while capture remains non-blocking (avoiding fragile OS WGC session teardown/restart on pause).
- While minimized, static (WGC emits no frames), or paused, **zero `LogFps` telemetry ticks are emitted** (silence indicates inactivity; no synthetic zero-FPS timer is added and `FrameManager`'s FPS formula stays unchanged).
- **WGC (`WindowsCapture`):** OS pushes unique presentation frames (with the 1.2.0 padded-row duplicate filtered out): a 24 FPS game reports ~24 FPS, and a 60+ FPS game is capped at `frame_limit` (~50 FPS) with `mailbox.dropped_frames` counting skipped excess frames.
- **`BitBlt`:** Polls window pixels up to `frame_limit` while visible (reporting captured/processed samples per second up to `frame_limit`), and publishes nothing while minimized.

#### `SyntheticFrameSource` & Replay Capability Boundary
- `SessionController` checks explicit replay capability (`hasattr(source, "Pause") and hasattr(source, "Resume") and hasattr(source, "Step")`) when `session_mode == "replay"`.
- `WindowWatcher.Run` runs `SyntheticFrameSource` (and `session_mode == "replay"`) via the existing synchronous zero-drop `capture.Start(hwnd, session.OnFrameArrived, session.Resize)` path, preserving instant deterministic `step(count=N)` and `replay_equivalent=True`.
- `WindowWatcher.Run` runs all live capture sources (`BitBlt`, `WindowsCapture`, or custom live `IFrameSource` injected in tests) through `CapturePipeline` (`backend-capture` -> `FrameMailbox` -> `MainLoop`).

### 2.4 Terminal-State Ownership, Failure-Safe Control Ordering & Shutdown Budget

`SessionController` is the **single terminal-state owner**, with internal `self._stopping: bool`, `self._pending_stops: list[Envelope]`, and `self._fatal_reported: bool` (v1 wire `state` strings remain `"idle" | "running" | "paused" | "stopped"`):

- **Stop-reason precedence** (highest wins if concurrent triggers race before quiescence):
  `frame_error` > `capture_error` > `writer_error` > `command` > `source_closed` > `closed`.
- **Failure-safe ordered control emission:**
  - All `SessionController` control/lifecycle writes (`ack`, `lifecycle:stopping`, `lifecycle:stopped`, `lifecycle:error`) enqueue through a helper `_EmitControl(...)` into `ProtocolWriter`'s reserved **non-blocking control headroom** (so holding `session.lock` guarantees strict `stopping -> stopped` wire order while **never** blocking on `stderr` I/O!).
  - `_EmitControl` catches `ProtocolError` (e.g., if writer is already `FAILED`/`CLOSING`) so a failed writer NEVER interrupts local `_stopping`, step cancellation, `stop_event.set()`, `source.RequestStop()`, or `_CompleteStop()`.
  - Mutating commands (`CaptureTest`, `start`, `pause`, `step`, `resume`) received while `_stopping` is true are immediately rejected with `INVALID_STATE`.
- **State rules:**
  - `Stop(reason, request=None)`:
    - If already quiesced (`state == "stopped"`): if `request` is supplied (and not already cached), emit `ack:completed` immediately.
    - If first stop: set `_stopping = True`, store `stop_reason = reason`, queue `request` (if any), cancel active `step`, signal shared `stop_event` and `source.RequestStop()`, wake `WaitConsumePermit`, emit `lifecycle:stopping` ONCE, and if `not frame_active` call `_CompleteStop()`.
    - If already `_stopping` (waiting for in-flight frame): upgrade `stop_reason` if higher priority, append `request` (if any, deduped by `request_id`) to `_pending_stops` -- a 2nd `stop` command with a different `request_id` waits alongside the 1st until `_CompleteStop()`.
  - `_CompleteStop()`: runs when `_stopping and not frame_active` (and on normal `CapturePipeline` teardown, after bounded `capture_thread.join` finishes if capture hadn't exited yet). Sets `state = "stopped"`, emits `ack:completed` for every queued stop request, emits `lifecycle:stopped` ONCE with winning `stop_reason` and real `last_frame`, and sets `self.stopped`.
- **Exactly-once fatal reporting:**
  - `SessionController.ReportFatal(error, reason)` guards with `_fatal_reported`, emits `lifecycle:error (fatal=True, last_frame=self.last_frame)` ONCE (failure-safe), then calls `Stop(reason)`.
  - `window_watcher.main()` checks `not watcher.fatal_reported` before emitting a startup/top-level fallback `lifecycle:error (fatal=True, last_frame=watcher.last_frame)`.

| Race Scenario | Expected Behavior |
| --- | --- |
| `stop` command while frame in-flight + 2nd `stop` (`req-2`) | Both `req-1` and `req-2` receive `accepted`; neither receives `completed` until the in-flight frame finishes; then both complete and one `lifecycle:stopped` emits with `last_frame = N`. |
| Frame error during `stop` command | `frame_error` outranks `command`; one `lifecycle:error(fatal=True, last_frame=N)` emits; `stop` ack completes; one `lifecycle:stopped(reason="frame_error")` emits; `main()` does NOT emit a 2nd `lifecycle:error`. |
| Capture source exits (`BitBlt.FAILED` / WGC `on_closed`) | `backend-capture` closes `mailbox` and calls `session.Stop("source_closed")`; `MainLoop` exits; `lifecycle:stopped(reason="source_closed")` drains before exit `0`. |
| Startup failure (missing DB / bad `init.json`) | `main()` emits one `lifecycle:error(fatal=True, last_frame=0)`, calls `writer.Close()` to drain it, and exits `1`. |
| Broken/stalled `stderr` pipe | Broken pipe transitions writer to `FAILED` immediately, wakes all waiters, triggers `Stop("writer_error")`. A permanently wedged pipe hits the shared Python shutdown deadline (`1.2s`), `writer.Close()` returns `False`, Python exits non-zero (`daemon=True` writer), and C# `PythonBackend.StopAsync()` + `Kill()` acts as the supervised fallback. |

**Coordinated teardown order & ONE shared shutdown deadline:**
- Python teardown establishes **one absolute deadline** `deadline = monotonic() + 1.2` (comfortably inside C# `PythonBackend.StopAsync()`'s `2.0s` graceful budget), passing remaining budget across phases:
  1. Trigger sets `stop_event` + `capture.RequestStop()` + `mailbox.Close()`.
  2. `MainLoop` finishes any in-flight frame and exits.
  3. `capture_thread.join(timeout=min(0.4, remaining))` (if joined, `capture.Close()` is idempotent; if timed out, skip cross-thread GDI free and flag shutdown timeout).
  4. `_CompleteStop()` finalizes `ack:completed` + `lifecycle:stopped` (incorporating any `capture_error` raised before join completed).
  5. `SessionController.Close()` closes `CommandServer` and joins command threads within remaining budget (`<= 0.3s`).
  6. `ctx.db.Close()` and `ResetLogListener()` (listener detached **before** closing writer; no further log emission after detach).
  7. Writer owner (`WindowWatcher.Run` if self-created; `main()` in its `finally:` if caller-created) calls `writer.Close(timeout=max(0.2, remaining))` to drain Lane 1 and join `backend-event-writer`. If `writer.Close()` returns `False`, `main()` exits non-zero (`1`).

---

## 3. Dedicated Async Outbound Message Mailer (`ProtocolWriter`)

### 3.1 State Machine, 2-Lane Queues & Return/Error Contract

`ProtocolWriter(session_id, stream=None, clock=None, async_writer=False, max_reliable=512, max_disposable=256, reliable_timeout=0.5, on_failure=None)` supports two modes:

- **Synchronous mode (`async_writer=False`, default for direct unit tests):**
  - `Write(kind, payload, request_id=None, error=None, indent=None)` validates, assigns `seq`, encodes, enforces `MAX_FRAME_BYTES`, writes + flushes synchronously under `self.lock`, and **returns the written `Envelope`** (raising `ProtocolError` on validation/size errors).
- **Asynchronous mode (`async_writer=True`, enabled in `WindowWatcher.Run` / `main()`):**
  - Runs `backend-event-writer` as `daemon=True` (so a permanently wedged parent pipe cannot prevent interpreter exit once `Close()` times out).
  - States: `OPEN` -> `CLOSING` -> `CLOSED`, or `FAILED` (terminal transport/stall error).
  - `Write(...)` captures `ts_ms = self.clock()` and `copy.deepcopy(payload)` at enqueue time and **returns `None`** on admission.
  - **Consistent non-open behavior:** Reliable writes (`event`, `ack`, `lifecycle`) attempted in `CLOSING`, `CLOSED`, or `FAILED` state **always raise `ProtocolError`** (never silently returning `None`). Disposable writes in non-open states are silently dropped and counted without blocking.
  - **Lane 1 (`reliable`: `"event"`, `"ack"`, `"lifecycle"`):**
    - Pre-validates JSON serializability and worst-case encoded byte length (`<= MAX_FRAME_BYTES` using max `uint64` `seq` placeholder) **before** enqueueing -- invalid payloads or oversized reliable messages raise `ProtocolError` immediately to the caller rather than silently vanishing behind contiguous `seq`.
    - Capacity: `max_reliable = 512`, plus `16` reserved non-blocking control-headroom slots for `"ack"` and `"lifecycle"` frames (used by `SessionController._EmitControl`) so shutdown/control frames never stall behind queued gameplay events and never block under `session.lock`.
    - Bounded backpressure: if Lane 1 (`event`) is full while `OPEN`, waits on queue condition up to `reliable_timeout` (default `0.5s`), waking immediately on `CLOSING`/`CLOSED`/`FAILED` or external `cancel_event`. If timeout expires, transitions writer to `FAILED`, wakes all waiters, invokes `on_failure`, and raises `ProtocolError("QUEUE_OVERFLOW", "Reliable outbound queue stalled")`.
    - `backend-event-writer` never holds queue locks across `stream.write()` / `stream.flush()`.
  - **Lane 2 (`disposable`: `"telemetry"`, `"diagnostic"`):**
    - Capacity: `max_disposable = 256`, non-blocking `DropOldest`. When full, pops oldest item, increments `dropped_telemetry` or `dropped_diagnostics`, and appends the new item.
  - **Priority drain & post-`stopped` suppression:**
    - `backend-event-writer` always drains Lane 1 first when non-empty, then Lane 2 when Lane 1 is empty (preserving strict FIFO within Lane 1).
    - Once `CLOSING` starts (or `lifecycle:stopped` / fatal `lifecycle:error` is written), remaining Lane 2 items are dropped (incrementing drop counters) so stale diagnostics never trail after terminal lifecycle messages.
  - **Non-recursive failure handling:**
    - `ProtocolWriter` never calls `logging.*` or `config.Log*` internally (avoiding recursion via `SetLogListener(writer.Receive)`).
    - If `stream.write()` / `stream.flush()` raises any exception inside `backend-event-writer`: writer transitions to `FAILED`, records `self._error`, wakes all waiting producers/`Flush()` callers, and invokes `on_failure(exc)` once to trigger session teardown.
    - If a Lane 2 item fails JSON encoding or exceeds `MAX_FRAME_BYTES` inside `backend-event-writer`: increments `dropped_telemetry` / `dropped_diagnostics` without advancing `self.seq`, and writes a bounded compact `FRAME_TOO_LARGE` / `INVALID_FRAME` diagnostic record directly (non-recursive).

### 3.2 Contiguous `seq` Invariant & Simple Causal `status`

- **Contiguous `seq`:** `backend-event-writer` is the sole writer assigning `self.seq += 1` and updating `self.last_event_seq` (when `kind == "event"`) right before encoding and writing to `self.stream`, **after** any Lane 2 `DropOldest` eviction. Evicted disposable records never receive a `seq`, guaranteeing strictly contiguous `1, 2, 3, ...` and zero false `SEQ_GAP` faults on C#.
- **Simple causal `status` ack (no writer mutation hooks):** In `SessionController.Handle("status")`, perform a brief non-locked `writer.Flush(timeout=0.1)` BEFORE acquiring `session.lock` to snapshot `last_event_seq`, `dropped_telemetry`, and `dropped_diagnostics`, then emit and cache the exact final `status` ack payload in `self.cache`. This keeps `ProtocolWriter` simple (zero `enrich_status` / `payload_mutator` hooks) and guarantees duplicate `status` retries replay the exact cached payload!

### 3.3 `Flush()`, `Close()`, and C# Graceful Drain & Fatal Tracking Invalidation

- `Flush(timeout=2.0) -> bool`:
  - Sync mode: returns `True`.
  - Async mode: captures a monotonic enqueue watermark and waits until `backend-event-writer` has processed and flushed all items up to that watermark (including any Lane 2 items evicted before write) or `FAILED` / `timeout` occurs.
- `Close(timeout=0.7) -> bool`:
  - Idempotent and thread-safe for concurrent callers. Transitions `OPEN -> CLOSING`, wakes `backend-event-writer`, waits up to `timeout` for all queued Lane 1 messages to drain and flush, joins `backend-event-writer`, and transitions to `CLOSED` (returning `True` if fully drained, or `False` / `FAILED` if drain timed out or transport failed).
- **C# `PythonBackend.StopAsync()` graceful drain order (`src/LumiTracker.Watcher/PythonBackend.cs`):**
  - Bump graceful stop timeout to `2.0s`.
  - After `SendCommandAsync("stop")` + `process.WaitForExitAsync(timeout.Token)` complete gracefully, await `Task.WhenAll(workers).WaitAsync(remaining)` **before** calling `Kill()` / `lifetime.Cancel()` so buffered `stderr` (`lifecycle:stopped` or fatal `lifecycle:error`) drains completely through `ReadStderrAsync` and `ConsumeAsync`. Call `Kill()` only if graceful stop or worker drain times out/fails (or in `finally` after workers have drained).
- **C# post-ready fatal `lifecycle:error` & tracking invalidation (`SessionProtocolTracker.cs`, `PythonBackend.cs`, `GameEventHook.cs`, `ProcessWatcher.cs`, `MainMatchService.cs`):**
  - Add `SessionProtocolTracker.MarkIncomplete()` (sets `TrackingIncomplete = true` without fabricating a `SEQ_GAP`).
  - In `PythonBackend.ConsumeAsync`, handle `envelope.Kind == "lifecycle" && envelope.Payload.Value<string>("event") == "error"`: log error code/message, and when `fatal == true`, call `tracker.MarkIncomplete()`, fail `ready` (if pending), invoke `FatalErrorDetected`, and surface the exception via `MessageReceived(null, exc)`.
  - Wire `PythonBackend.FatalErrorDetected` -> `ProcessWatcher` `InvokeTrackingIncomplete()` -> `MainMatchService` `Coordinator.MarkTrackingIncomplete()`, ensuring post-ready fatal backend errors invalidate active match tracking end-to-end.

---

## 4. Typed Internal Event & Telemetry API

### 4.1 `RuntimeContext` API (`watcher/context.py`)

```python
class RuntimeContext:
    def EmitEvent(self, event_type: EGameEvent, **payload): ...
    def EmitTelemetry(self, telemetry_type: EGameEvent, **payload): ...
    def LogDebug(self, message_dict=None, indent=None, **kwargs): ...
    def LogInfo(self, message_dict=None, indent=None, **kwargs): ...
    def LogWarning(self, message_dict=None, indent=None, **kwargs): ...
    def LogError(self, message_dict=None, indent=None, **kwargs): ...
```

Validation and routing rules:
1. **`EmitEvent(event_type, **payload)`:**
   - Validates `isinstance(event_type, EGameEvent)` and rejects `EGameEvent.Invalid` and `EGameEvent.LogFps` with `ValueError`.
   - Rejects caller-supplied `"type"` key in `payload` with `ValueError` (so callers can never overwrite the validated enum identity).
   - Builds `data = {"type": event_type.name, **payload}` (for typed sink `EmitEvent(event_type, payload)` and callable/legacy fallbacks alike).
   - Routes to `event_sink.EmitEvent(event_type, payload)` when available (`ProtocolWriter` -> Lane 1 `kind="event"`); else callable `event_sink("INFO", data)` (Stage 1A `LogSink.Receive` & unit tests); else `event_sink.Receive("INFO", data)`; else `config._Log(logging.info, data, None)`.
2. **`EmitTelemetry(telemetry_type, **payload)`:**
   - Validates `telemetry_type == EGameEvent.LogFps` (raises `ValueError` otherwise) and rejects caller-supplied `"type"` in `payload` with `ValueError`.
   - Routes to `event_sink.EmitTelemetry(telemetry_type, payload)` when available (`ProtocolWriter` -> Lane 2 `kind="telemetry"`); else callable / `Receive` / `_Log` with `{"type": telemetry_type.name, **payload}`.
3. **`LogDebug` / `LogInfo` / `LogWarning` / `LogError`:**
   - Reserved strictly for diagnostics.
   - When `event_sink` defines `EmitDiagnostic(level, payload)` (`ProtocolWriter`), routes directly to Lane 2 `kind="diagnostic"` with `{**payload, "level": level}` without sniffing `payload.get("type")` — a diagnostic message containing `"type": "GameStart"` is **never** misclassified as a gameplay event.
   - `ProtocolWriter.Receive(level, payload)` remains intact for legacy callers and `SetLogListener`.
4. **`RegionTable` separation (`watcher/regions.py`):**
   - `RegionTable(path="assets/regions.json", sink=None, event_sink=None)` separates diagnostic fallback warnings (`sink`) from `UnsupportedRatio` events (`event_sink`).
   - `RuntimeContext.__init__` wires `RegionTable(sink=self.LogWarningSink, event_sink=self.EmitEvent)` (supporting injected tables cleanly).
   - Both explicit raw-sink overrides at `watcher/engine/frame_manager.py:73` and `watcher/tasks/characters.py:99` drop `sink=self.ctx.Emit` and call `self.ctx.regions.GetRatioType(width, height)` directly. Standalone `GetRatioType(w, h, sink=...)` stays backward-compatible.

### 4.2 Complete Call-Site Migration Inventory (All 13 Sites — Full JSON-Object Equivalence)

Parity requirement: **Full JSON-object equivalence** (every emitted event/telemetry JSON object preserves the exact keys and values produced before M5, including auxiliary `info`, `name`, and `names` fields that Stage 1A strips during comparison).

| # | File | Typed Call & Preserved Exact Payload Fields |
| --- | --- | --- |
| 1 | `watcher/engine/frame_manager.py:99` | `ctx.EmitEvent(EGameEvent.CaptureTest, filename=filename, width=..., height=...)` |
| 2 | `watcher/engine/frame_manager.py:161` | `ctx.EmitTelemetry(EGameEvent.LogFps, fps=f"{fps}")` |
| 3 | `watcher/regions.py:20` (called via `frame_manager.py:73` & `characters.py:99`) | `event_sink(EGameEvent.UnsupportedRatio, client_width=..., client_height=...)` |
| 4 | `watcher/tasks/card_flow.py:495` | `ctx.EmitEvent(event_type, cards=cards, names=[CardName(card, self.db) for card in cards])` |
| 5 | `watcher/tasks/card_played.py:56` | `ctx.EmitEvent(self.event_type, card_id=card_id, name=CardName(card_id, self.db))` |
| 6 | `watcher/tasks/card_select.py:75` | `ctx.EmitEvent(EGameEvent.MyDrawn, cards=drawn, names=[CardName(card, self.db) for card in drawn])` |
| 7 | `watcher/tasks/card_select.py:82` | `ctx.EmitEvent(EGameEvent.MyCreateDeck, cards=create, names=[CardName(card, self.db) for card in create])` |
| 8 | `watcher/tasks/characters.py:193` | `ctx.EmitEvent(EGameEvent.MyCharacters, cards=cards[:3], names=[ChracterName(card_id, self.db) for card_id in cards[:3]])` |
| 9 | `watcher/tasks/characters.py:201` | `ctx.EmitEvent(EGameEvent.OpCharacters, cards=cards, names=[ChracterName(card_id, self.db) for card_id in cards[3:]])` |
| 10 | `watcher/tasks/characters.py:246` | `ctx.EmitEvent(EGameEvent.ActiveIndices, my=self.my_active, op=self.op_active, names=[ChracterName(my_card_id, self.db), ChracterName(op_card_id, self.db)])` |
| 11 | `watcher/tasks/game_over.py:52` | `ctx.EmitEvent(self.event_type, info=f"Game Over, last dist in window = {dist}", win=..., duration=..., rounds=..., endtime=..., op=..., starting_hand=..., starts_first=...)` |
| 12 | `watcher/tasks/game_start.py:55` | `ctx.EmitEvent(self.event_type, info=f"Game Started, last dist in window = {dists[0]}")` |
| 13 | `watcher/tasks/round.py:95` | `ctx.EmitEvent(self.event_type, info="Found Round Text", round=self.fm.round)` |

Diagnostics (`preprocess.py` `[FindContentBox] Content box found.`, state transitions, error logs) stay on `ctx.LogInfo` / `LogDebug` / `LogWarning` / `LogError`.

---

## 5. Next-Stage Roadmap (Explicitly Deferred Out of M5)

The following directional items build on M5's boundaries and are intentionally deferred until dedicated future OpenSpec changes are opened:

1. **Wire Protocol v2 Schema Refinements:**
   - Switch Python `LogFps` emission from stringified `fps` (`"49.5"`) to numeric JSON `float` (note: C# v1 already accepts both numeric and string `fps`, while M5 preserves Python's string emission for v1 parity).
   - Promote `event_type` to a dedicated typed envelope/payload schema instead of untyped `JObject` extension data (`GameEventMessage`), and retire `PythonBackend`'s legacy `{"level": ..., "data": ...}` wrapper once `ProcessWatcher` consumes `ProtocolEnvelope` directly.
   - Surface capture-side `dropped_frames` and mailer queue depth as structured telemetry / `status` metrics.
2. **Backend Stage 2 (CV Accuracy & Speed):**
   - Fix the deferred Stage 2 WeMeet `OnResize` missing `ratio_type` defect in `watcher/engine/frame_manager.py`.
   - Evaluate coarse-grained multi-slot extraction parallelism if Stage 1A benchmarks show meaningful speedup.
3. **Future Native C# Backend (`CSharpBackend : IRecognitionBackend`):**
   - Implement `EBackend.CSharp` behind the existing `IRecognitionBackend` seam: WinRT `Windows.Graphics.Capture` + `BitBlt`, `OpenCvSharp4`, and exact 100-bit SIMD `BitOperations.PopCount` Hamming search over the ~1,000-entry catalog (retiring Annoy and the ~87 MB `Package-Python` runtime after 171-case Stage 1A parity verification).
