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


## Live-capture follow-up (2026-11-29)

This section supersedes the earlier copied latest-frame mailbox description for the
current implementation. Capture -> FrameMailbox -> CapturePipeline.MainLoop remains
the topology. One borrowed frame is in flight; publication waits for Complete(),
including during stop when recognition still reads the pixels. The 2026-11-30 scheduling
adjustment below moves pacing into MainLoop. There is no additional full-frame handoff copy.

### Requirement: Explicit Video capture selection

Video mode SHALL default to WindowsCapture when the optional user preference
`video_capture_type` is absent or invalid. An explicit BitBlt choice SHALL be
honored and persisted independently of `capture_type`, which retains the existing
game preference. Existing Video installations therefore retain their effective WGC
default. CloudPC and CloudWeb SHALL retain their WGC-only restriction. Selection,
startup logs and backend initialization SHALL agree on the effective adapter.

Video remains a configuration-selected extra client outside the normal client
list. Changing its capture selector SHALL preserve the active Video client even
when the client selector has no visible selection. Video-specific diagnostics SHALL
remain in the log, without adding UI hint text. New or changed UI wording requires
separate maintainer review and approval. Some players may produce blank BitBlt
images; the existing Capture Test can be used to verify captured content.
No automatic black-frame fallback is introduced.

#### Scenario: Video preference and client switching

- With no Video preference, start Video using WindowsCapture, even if the saved game preference is BitBlt.
- Select BitBlt for Video: restart the Video watcher using BitBlt and save only its capture preference.
- Restart: restore the Video preference. Switch to a game: restore the game preference.
- Select a cloud client: use WindowsCapture without overwriting either saved preference.
- Initialization and programmatic selector updates must not launch duplicate sessions or persist invalid indices.

### Deferred investigation: PotPlayer/WGC slowdown at 2560 x 1440

Status: **Resolved (2026-12-02, commit `b4edf81`)**. Root cause was established as a two-part bottleneck:
1. **Legacy `windows-capture 1.2.0` wheel defects (fixed in rebuilt release wheel `ffd93a4` + `b4edf81`):** the pre-refactor wheel had been compiled in Rust debug profile (no `--release`), held the Python GIL across blocking `start()` (`max_gap` 145-831 ms), allocated and destroyed a D3D11 staging texture per frame, lacked external `stop()`, and held a 1-buffer `Direct3D11CaptureFramePool` across `Pace()` sleep (aliasing 60 Hz 16.67 ms video frames down to ~25-30 FPS). Rebuilding with `--release`, `allow_threads` GIL release, 3 persistent D3D11 staging slots (`direct_slot=True`, 0 `np.copyto`), a 2-buffer pool with early `NativeFrame.close()`, and idempotent external `stop()` eliminated per-frame texture alloc/free and CPU copies (2K `copy_to_slot` p50 `1.43 ms`, capped `50.00 FPS` with `0.48 ms` jitter std, max GIL gap `<= 0.56 ms`, 0-FPS external stop `~17 ms`).
2. **Player renderer configuration:** PotPlayer had a legacy forced external filter override (`Override\madVR` + `LAV Video Decoder`) triggering heavy GPU upscaling shaders at 2560 x 1440 (while downscaling cheaply at 1344 x 756). Switching PotPlayer back to Built-in Direct3D 11 Video Renderer + D3D11 DXVA eliminated player-side presentation drops.

Historical evidence from the 2026-11-29 live logs (preserved for provenance):

- PotPlayer playing a 1920 x 1080, approximately 60 FPS local recording: about 48 FPS
  captured at 1344 x 756; about 24-28 FPS at 2560 x 1440.
- Slow WGC intervals: between_callbacks averaged about 26-36 ms; recognition about
  5.5-6.4 ms; producer handoff overhead beyond recognition about 0.15 ms. Two slow
  intervals requested zero pacing sleep. No duplicate/rejected-crop counters appeared.
- Real Genshin at 2560 x 1440 worked with both BitBlt and WindowsCapture. In active
  gameplay WGC delivered about 48.4 FPS, with callback gaps about 6.8 ms and recognition
  about 5-6.3 ms. This narrows the issue to the player/capture/display workload.
- The maintainer recalls similar behavior on develop. This is reported historical
  evidence, not a newly measured matched A/B comparison.
- Frame-count-based filtering can delay CardFlow signals beyond WAIT_TIME = 1.2 s
  at low delivery rates, losing draw associations. This is a separate robustness
  concern for the later recognition/event-aggregation work.

The gap metric includes native capture/readback, presentation waiting, wrapper work,
callback-tail work and scheduling. It does not isolate GPU readback duration.
The logs do not establish the active player renderer/decoder, presentation mode,
GPU assignment or compositor timestamp. No one of these is a proven root cause.

Resume investigation with the same clip segment, monitor and window geometry:
1. Compare PotPlayer ordinary large-window and display-filling modes.
2. Change renderer and hardware decoding individually; record player playback statistics.
3. Compare another player through WGC; optionally test the now-selectable BitBlt path
   and verify pixel content rather than relying on FPS alone.
4. If unresolved, compare capture-only, inline recognition and mailbox recognition
   in isolated probes. Inspect native frame timestamps and readback timing if needed.

Acceptance requires useful frames and expected events during moving playback, not
repeated recognition of stale pixels to inflate FPS. Preserve borrowed-buffer lifetime,
pause/step/stop semantics and the single MainLoop pacing owner. Keep raw local logs and
probe output under agent/temp; do not put machine-local paths in this spec.

The successful game sessions and cleared UI binding errors are accepted manual
evidence for those scenarios, not blanket acceptance of every capture lifecycle.
Video preference/client switching and the final review fixes still require a
maintainer build and runtime verification.

### Final review corrections (2026-11-30)

Successful production startup SHALL serialize ready before nonfatal diagnostics.
The existing bounded disposable lane holds startup diagnostics without busy waiting;
fatal initialization errors remain deliverable without ready. Close and writer failure
SHALL release or discard deferred diagnostics within the existing shutdown deadline.
Generic protocol writer behavior remains unchanged unless startup deferral is enabled.

Update staging and activation SHALL use the same verified committed installation
version under the install lock. The running directory remains separately protected.
Same-base hotfix activation SHALL preserve the committed predecessor and backup INI.
Legacy cross-base directory naming remains unchanged. Validated requested package
identities may establish idempotence when a legacy INI omits a hotfix suffix; a base
version match alone is insufficient. Incomplete committed layouts SHALL fail safely.

Application exit SHALL retain event and integrity forwarding through active backend
drain, then detach, drain outbound OB messages within the remaining watcher deadline,
and flush pending persistence before disposing services/logging. Forced stops SHALL
report incomplete tracking before teardown. Client switching retains immediate
retired-session isolation. OB transport drain is not a remote-processing acknowledgement.

Regression sources cover startup diagnostics/failure, hotfix predecessor preservation,
idempotence/rollback, real Main watcher-to-record-sink shutdown, and loopback OB receipt.
Focused Python threading/protocol checks passed during the scheduling follow-up;
the C# corrections have not been compiled or executed in the implementation session.
Require a completed full verification invocation with an explicit comparable develop
baseline. Report PASS/XFAIL/OBSERVED separately and retain measured performance deltas.
Package/installer and human upgrade acceptance are separate release gates.

### MainLoop scheduling adjustment (2026-11-30)

MainLoop SHALL own the sole normal-frame pacer and its balanced timer lease. Packet
admission starts are spaced by at least 1 / frame_limit, including paused/skipped
packets; slow recognition does not create catch-up ticks. When idle, MainLoop blocks
cleanly in `FrameMailbox.Pop()` without periodic polling, running detectors, or emitting
synthetic `LogFps` events. Commands and outbound delivery retain their independent workers.

MainLoop SHALL release each borrowed packet in finally after its final pixel read,
before waiting for the next admission. Capture may then publish one early packet and
wait for its completion; pending packets remain cancellable on stop. No pixel copy,
frame overwrite, retained old-frame recognition or new worker is introduced. This is
independent scheduling, not nonblocking native-buffer ownership. Recognition hangs can
still block MainLoop; the external process timeout remains necessary.

WGC SHALL back off only after rejected crops, and BitBlt only while minimized. These
paths cannot rely on consumer pacing because they publish no packet. Successful capture
delivery is paced by MainLoop backpressure; replay/synthetic clock behavior is unchanged.

Focused coverage includes 24/144 Hz sources, slow recognition, idle socket commands,
cancellation during low-FPS pacing, pause/step geometry, borrowed-buffer lifetime,
adapter backoff and balanced leases. Live acceptance must compare frame age, callback
gaps, useful FPS and event correctness on real Genshin and video sources; these unit
checks do not establish a PotPlayer fix or performance parity.
