# Spec: Triple-Buffer Capture Pipeline, Zero-Copy BitBlt, and Observability (Milestone A)

## Requirements

### R1. Triple-Buffer SwapChain & Zero Steady-State Allocation
- `FrameMailbox` SHALL pre-allocate 3 slots (`write`, `ready`, `read`) per active `(shape, dtype)` and reuse both backing pixel buffers and `FrameSlot` wrapper objects in place with zero new full-frame pixel buffer or mailbox wrapper allocations in steady state (excluding upstream wrappers inside third-party `windows-capture 1.2.0`).
- 3-slot allocation SHALL be transactional: if any slot allocation or view construction fails, previously created slots in the batch SHALL be released immediately via `slot_releaser`.
- `CommitWriteSlot` / `PublishFrame` SHALL NOT block waiting for `logic` to finish processing a previous frame; if an unread frame already occupies `ready`, the producer SHALL atomically swap and increment `dropped`. Unread frames discarded by geometry/dtype resize SHALL also increment `dropped`; normal shutdown cancellation SHALL NOT increment `dropped`.
- `FrameMailbox` synchronization SHALL use an instance-private `threading.Condition` mutex held strictly for slot-reference swaps and counter/flag metadata updates (never during capture, pixel copy, or CV; `< 1 us` target). Steady-state `AcquireWriteSlot` SHALL avoid locking when geometry is unchanged and no retired slots are pending, yielding 1 mailbox lock per frame on `capture` (`CommitWriteSlot`) and 1 mailbox lock per frame on `logic` (`CompleteAndPop`).
- `CaptureBase` SHALL provide the unified triple-buffer producer contract (`AllocateSlot`, `ReleaseSlot`, `BindPipeline`, `PaceFrame`, `_PublishFrameCopy`, and `Close()` running close-before-release prior to subclass `OnClosed()`), shared by both `BitBlt` and `WindowsCapture`.
- On geometry/dtype change while a consumer read is in flight, the in-flight slot SHALL remain valid until `Complete(slot)` is called, and its backing resource SHALL be freed only on the producer/owner thread via `slot_releaser`.
- Every producer teardown path (command stop, natural capture exit, or capture exception) SHALL enforce close-before-release (`CloseAndReleaseOwnedSlots`): close the mailbox first, wait for any in-flight read up to the remaining shutdown deadline, atomically detach releasable slots, and release them on the producer thread. If a reader remains in flight past timeout, `self._read_slot` SHALL be retained (not freed) so late `Complete(slot)` succeeds cleanly without raising or causing UAF.
- `TaskCardPlayed` SHALL NOT read a stale cached `region_buffer` view across frames when turn gating skips `card_handler.Update()`.

### R2. Zero-Copy `BitBlt` & Zero-Allocation `WindowsCapture`
- `BitBlt` SHALL capture directly in-place into pre-allocated top-down 32-bit BGRA `CreateDIBSection` buffers (`biHeight = -height`, zero B/R swap, validated native handles/pointers, zero `GetBitmapBits` allocation).
- `BitBlt` SHALL restore the default `memdc` bitmap in a `finally:` block around every `BitBlt` call (including error paths) and SHALL never commit a failed capture.
- `WindowsCapture` SHALL write cropped frames into pre-allocated `FrameMailbox` slots via `np.copyto` without new full-frame pixel buffer allocation or whole-frame color channel swaps.

### R3. Producer-Only Pacing & Event-Driven `logic` Thread
- `frame_limit` pacing waits SHALL execute solely on the `capture` producer thread; `MainLoop` (`logic`) SHALL NOT perform pacing sleeps.
- `CapturePipeline` SHALL own the single balanced `FramePacer` (`winmm.timeBeginPeriod(1)`) lease and close it idempotently during `CapturePipeline.Close()`, guaranteeing `timeEndPeriod(1)` even if an idle WGC thread is abandoned.
- `MainLoop` SHALL wait via fused single-lock `mailbox.CompleteAndPop(active_slot, timeout=remaining_fps_window)` (releasing the previous slot and popping the next frame in one critical section with zero per-frame lambdas) and process each arrived frame immediately; level-triggered `_has_new_frame` under `self._cond` SHALL prevent missing frames committed on timeout boundaries.

### R4. Unified Live FPS Window & Low-Frequency Diagnostics
- `LogFps` SHALL preserve v1 compatibility (`fps` stringified float for UI) and include additive fields `capture_fps` (stringified float) and `dropped` (int) during live pipeline runs.
- Live frame-arrival reporting and idle-timeout reporting SHALL share one unified `ctx.clock.PerfCounter()` window on `FrameManager` so low-rate streams (`< 1 FPS`) report their true non-zero rate rather than being erased to zero, while empty running windows emit `LogFps` with `fps="0.0"` within `fps_interval` (`LOG_INTERVAL / 10`, default `1.0 s`).
- Continuous zero-frame silence (`>= max(5.0, fps_interval)`) while `session.state == "running"` SHALL emit one latched `LogWarning`, followed by one `LogInfo` on the next arrived packet while running; idle reporting SHALL be serialized with `pause`/`stop` under `session.lock`, and `paused` state SHALL reset stall tracking and emit neither stall warnings nor synthetic idle FPS.
- Every `LOG_INTERVAL` during live `running` sessions (whether triggered by frame arrival under sustained load or by idle timeout), `logic` SHALL emit one compact `LogInfo` (`PipelineFps`) summarizing `logic_fps`, `capture_fps`, and `dropped` (visible under default `DEBUG=False`).
- Offline Stage 1A replay (`SyntheticFrameSource` / direct `FrameManager`) SHALL remain 100% semantically unchanged.

### R5. Thread Naming & OS Thread Descriptions
- Milestone A SHALL name threads `capture`, `logic`, and `message-out` in both Python (`threading.Thread.name`) and Windows native OS metadata (`SetThreadDescription`).
- `logic` naming on the caller thread (`ScopedThreadName`) SHALL save and restore both the previous Python name and the previous Windows native description (freeing retrieved strings with `LocalFree`); if `GetThreadDescription` fails, the caller's native description SHALL be left untouched.
