## ADDED Requirements

### Requirement: 3-spot configuration ownership, post-overlay validation, and host FPS snapshot alignment

Configuration ownership SHALL be separated across three explicit locations:
1. `assets/config.json` SHALL contain only Frontend/App default keys (19 keys) and SHALL NOT contain Python runtime-internal CV/database parameters (`frame_limit`, `feature_crop_box0`, `feature_crop_box1`, `feature_crop_box2`, `feature_image_size`, `database_dir`, `db_filename`, `hash_size`, `threshold`, `strict_threshold`, `ann_metric`) or offline build parameters (`assets_dir`, `ann_n_trees`).
2. `src/LumiTracker.Watcher/watcher/config.py` SHALL define Python runtime-internal defaults (`INTERNAL_DEFAULTS`, preserving exact IEEE 754 crop-box floats, `frame_limit = 50`, thresholds, database paths, `LOG_INTERVAL = 10`, and dev defaults `DEBUG = False`, `DEBUG_SAVE = False`, `debug_dir = "temp"`, `cards_dir = "cards"`). Module import and `LoadConfig()` SHALL NOT read `assets/config.json` by default. Precedence SHALL be `INTERNAL_DEFAULTS -> optional base_config_path -> optional user_config_path -> optional non-None overrides`, followed by post-overlay numeric range validation (`0.1 <= LOG_INTERVAL <= 3600`, `1 <= frame_limit <= 1000`, catching `OverflowError`). Stage 1A SHALL invoke `LoadConfig()` with `user_config_path=None`.
3. `agent/scripts/build_database.py` SHALL own offline-only `DEFAULT_ANN_N_TREES = 20` and CLI directory defaults without reading `assets/config.json`.
4. `InitConfig` (C# and Python) SHALL support an optional `log_interval` float (`0.1..3600`, finite, non-bool), forwarded from one validated per-session snapshot resolved by `ProcessWatcher`/`PythonBackend`, remaining backward-compatible when omitted. `ProcessWatcher` SHALL reset FPS accumulators per session and compute logged host FPS by sample count (`_fps_sum / _fps_count`).

#### Scenario: Zero `assets/config.json` reads, overlay safety, and host FPS aggregation

- **WHEN** `assets/config.json` contains only the 19 frontend keys and Python runtime, `build_database.py`, and Stage 1A initialize (even with `assets/config.json` inaccessible to Python)
- **THEN** Python module import, `LoadConfig()`, and `build_database.py` never open `assets/config.json`
- **AND** `InitConfig.Load` accepts omitted or valid (`0.1..3600`) `log_interval` and rejects boolean, out-of-range, subnormal, overflow (`10**400`), or non-finite values with `INVALID_FRAME`, while corrupt user-config overlays on `LOG_INTERVAL`/`frame_limit` warn and fall back to safe defaults
- **AND** `ProcessWatcher` shares one validated `LOG_INTERVAL` snapshot with Python per session, resets FPS state between sessions, and computes accurate average FPS for non-default intervals and under dropped telemetry samples.

---

### Requirement: Unified Capture thread, atomic `FrameMailbox`, permit-aware `MainLoop`, and deterministic shutdown

Live backend capture (`BitBlt`, `WindowsCapture`, and future live `IFrameSource` implementations) SHALL decouple acquisition from recognition via `backend-capture` -> atomic 1-slot `FrameMailbox` -> permit-aware `MainLoop` -> atomic `SessionController.OnPacketArrived(packet)` paced at `frame_limit` via balanced `FramePacer` leases (`winmm.timeBeginPeriod(1)` / `timeEndPeriod(1)`). Every published `FramePacket(frame, width, height, generation)` SHALL bind geometry atomically to its frame, and final session admission under `session.lock` SHALL re-validate state, `packet.generation > step_min_generation`, and `(packet.width, packet.height) != _applied_size` with zero mutation when rejected (preventing `A -> rejected B -> A` geometry mismatch and post-`Pop` pre-step admission). `WindowsCapture.on_frame_arrived` SHALL deduplicate consecutive identical `Frame` objects from the pinned 1.2.0 wheel's padded-row branch, copy the cropped buffer into owned memory, capture callback exceptions, and publish without running CV or sleeping inside WGC callbacks. `MainLoop` SHALL suspend recognition at ~0% CPU while paused and SHALL wake immediately on a shared `stop_event` independent of producer termination. `SessionController` SHALL enforce single terminal-state ownership (failure-safe ordered control emission, mutating-command rejection during `_stopping`, queued concurrent `stop` requests, deterministic stop-reason precedence, and exactly-once fatal `lifecycle:error`) within one shared Python shutdown deadline (`1.2s`). `BitBlt` GDI handles SHALL be freed only on the owning thread or after confirmed thread join. `SyntheticFrameSource` and `replay` mode (gated on explicit `Pause`/`Resume`/`Step` source capabilities) SHALL preserve synchronous zero-drop semantics.

#### Scenario: Atomic packet admission, WGC dedupe, permit-aware pause/step, honest FPS, and race-free shutdown

- **WHEN** a live producer feeds `FrameMailbox` across `A -> rejected B -> A` resizes, post-`Pop` `pause+step` races, padded-row duplicate WGC callbacks, 24 FPS vs 60+ FPS WGC feeds, `BitBlt` visible/minimized polling, or competing `stop` / frame-error / source-closed triggers
- **THEN** rejected packets never mutate session geometry or consume new steps, duplicate WGC `Frame` instances are dropped before publish, mutating source buffers post-callback does not corrupt queued frames, and paused sessions suspend `MainLoop` recognition at ~0% CPU
- **AND** `LogFps` reports ~24 FPS for a 24 FPS WGC feed, caps at ~50 FPS for 60+ FPS feeds while incrementing `dropped_frames`, and emits zero `LogFps` ticks when minimized, static, or paused
- **AND** competing stop/error triggers emit at most one `lifecycle:error` and one `lifecycle:stopped` with the highest-precedence reason and accurate `last_frame`, and release every acquired `timeBeginPeriod(1)` lease cleanly.

---

### Requirement: Deadlock-free async `ProtocolWriter` mailer with 2-lane backpressure, contiguous `seq`, and causal `status`

`ProtocolWriter` SHALL support an asynchronous mailer mode (`async_writer=True` in `WindowWatcher.Run` / `main()`, retaining `async_writer=False` for synchronous unit tests) powered by a `daemon=True` `backend-event-writer` thread and bounded 2-lane queues:
- **Lane 1 (Reliable, priority, strict FIFO):** `event`, `ack`, `lifecycle` (pre-validated for JSON & `MAX_FRAME_BYTES` before enqueue; bounded admission timeout + reserved non-blocking shutdown control headroom; reliable writes in `CLOSING`/`CLOSED`/`FAILED` states always raise `ProtocolError`; never holding queue locks across stream I/O).
- **Lane 2 (Disposable, `DropOldest`):** `telemetry`, `diagnostic` (non-blocking; evicts oldest item and increments `dropped_telemetry` / `dropped_diagnostics`).

Monotonic `seq` (`1, 2, 3, ...`) and `last_event_seq` SHALL be assigned exclusively inside `backend-event-writer` at wire-write time (after Lane 2 eviction). `Handle("status")` SHALL run a brief non-locked `writer.Flush(timeout=0.1)` before snapshotting/caching writer counters so cached duplicate `status` replies match transmitted payloads. Stream write failures or Lane 1 stall timeouts SHALL transition the writer to `FAILED`, wake all waiters, and trigger session failure non-recursively. `Close(timeout)` SHALL drain queued Lane 1 messages within the shared `1.2s` Python shutdown deadline, suppress trailing post-`stopped` Lane 2 items, and cause `main()` to exit non-zero if drain fails (with C# `PythonBackend.StopAsync()` `2.0s` + `Kill()` as supervised fallback). On graceful child exit, C# `PythonBackend.StopAsync()` SHALL await stderr/channel worker drain before `Kill()`, and `PythonBackend` / `ProcessWatcher` / `MainMatchService` SHALL mark tracking incomplete (`TrackingIncomplete`) on post-ready fatal `lifecycle:error`.

#### Scenario: Stalled/broken pipe liveness, Lane 2 overflow with zero `SEQ_GAP`s, and end-to-end live subprocess drain

- **WHEN** `ProtocolWriter(..., async_writer=True)` faces Lane 2 bursts, a broken or permanently stalled `stderr` pipe with Lane 1 full, post-ready fatal `lifecycle:error`, or a live subprocess run controlled by C# `PythonBackend.StopAsync()`
- **THEN** Lane 2 eviction never blocks producers and emitted wire envelopes carry strictly contiguous `seq = 1..N` with zero `SEQ_GAP`s and cached-consistent `status` `last_event_seq`
- **AND** a broken or stalled pipe transitions the writer to `FAILED`, wakes blocked producers promptly, raises `ProtocolError` on non-open reliable writes, and terminates without deadlock
- **AND** graceful shutdown drains buffered `lifecycle:stopped` (or fatal `lifecycle:error` which sets `TrackingIncomplete` end-to-end on C#) before cancelling reader/consumer workers, within `StopAsync()` budget and with zero trailing diagnostics.

---

### Requirement: Typed internal event and telemetry API with full JSON-object v1 parity

`RuntimeContext` SHALL expose `EmitEvent(event_type, **payload)` and `EmitTelemetry(telemetry_type, **payload)` backed by `ProtocolWriter.EmitEvent`, `EmitTelemetry`, and `EmitDiagnostic` (preserving callable sink compatibility for Stage 1A and tests). Both methods SHALL validate `EGameEvent` membership (`EmitEvent` rejects `Invalid` and `LogFps`; `EmitTelemetry` accepts only `LogFps`) and SHALL reject caller-supplied `"type"` keys with `ValueError`. `ctx.LogDebug`/`LogInfo`/`LogWarning`/`LogError` SHALL route strictly as `"diagnostic"` on typed sinks without sniffing `"type"`. `RegionTable` SHALL separate diagnostic and event sinks, and both `frame_manager.py` and `tasks/characters.py` SHALL migrate off raw `sink=self.ctx.Emit`. All 13 internal event/telemetry call sites SHALL migrate to `EmitEvent`/`EmitTelemetry` while preserving full JSON-object equivalence (including auxiliary `info`, `name`, and `names` fields).

#### Scenario: Strict enum/key validation, diagnostic isolation, complete payload fixtures, and Stage 1A parity

- **WHEN** tasks, `FrameManager`, and `RegionTable` emit events, telemetry, and diagnostics through `RuntimeContext`
- **THEN** invalid enums or caller-supplied `type=` keys raise `ValueError`, `ctx.LogInfo(type="GameStart", info="note")` emits `kind="diagnostic"`, and `UnsupportedRatio` routes through `EmitEvent` from both `FrameManager.Resize()` and `tasks/characters.py`
- **AND** complete unstripped payload fixtures match pre-M5 JSON objects across all 13 sites, all 171 Stage 1A cases pass `cicd/compare_runs.py` with non-regressed benchmarks, new Python test files are registered in `cicd/verify.ps1`, and `Package-Python` / `Package-Assets` IDs remain unchanged.
