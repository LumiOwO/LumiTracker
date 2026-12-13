# Design: Triple-Buffer Capture Pipeline, Zero-Copy BitBlt, and Observability (Milestone A)

Status: Implemented on `develop` (`d34c283`), refined with unified `CaptureBase` triple-buffer hooks (`AllocateSlot`/`ReleaseSlot`/`BindPipeline`/`PaceFrame`/`Close`), lock-free steady-state `AcquireWriteSlot`, fused single-lock `CompleteAndPop`, and `SessionController.OnPacketArrived(..., on_completed=...)`.

## 1. End-to-End Pipeline Architecture

```text
[capture thread] (unified CaptureBase: AllocateSlot/ReleaseSlot/BindPipeline/PaceFrame/Close)
  BitBlt:     @override AllocateSlot/ReleaseSlot (3x CreateDIBSection) ->
              AcquireWriteSlot(0 locks) -> SelectObject/BitBlt/finally-deselect -> CommitWriteSlot(1 lock)
  WGC:        inherits CaptureBase AllocateSlot/ReleaseSlot (3x np.empty) ->
              on_frame_arrived -> _PublishFrameCopy() [AcquireWriteSlot(0 locks) + np.copyto + CommitWriteSlot(1 lock)] -> PaceFrame
                     |
                     v  (1 short mutex swap per side under FrameMailbox._cond; target < 1 us)
[FrameMailbox: 3-Slot SwapChain (write / ready / read)]
  - Zero new full-frame pixel buffer or mailbox slot/packet allocations at fixed (shape, dtype)
  - Lock-free steady-state AcquireWriteSlot; 1-lock CommitWriteSlot (notify); 1-lock CompleteAndPop (0 lambdas)
  - Level-triggered _has_new_frame flag (no lost wakeups, no missed boundary frames)
  - Atomic published / dropped counters (overwrite + resize unread discards)
  - Transactional 3-slot allocation + close-before-release deferred cleanup via CaptureBase.Close()
                     |
                     v  CompleteAndPop(active_slot, timeout=remaining_fps_window)  (event-driven, zero pacing sleep)
[logic thread] (caller thread scoped to "logic" while pipeline runs; restored on exit)
  - On FRAME:   session.OnPacketArrived(active_slot, on_completed=_OnPacketCompletedLocked)
  - On TIMEOUT: if state == "running", flush unified FPS window (true rate or "0.0") + stall check
  - On CLOSED:  exit cleanly (finally: Complete(active_slot))
                     |
                     v  (2-lane bounded async queue)
[message-out thread] (ProtocolWriter -> stderr NDJSON)
```

## 2. Thread Naming Utility (`watcher/threading_utils.py`)

Provide a dependency-free module with:
- `SetCurrentThreadName(name: str, require_native_restore: bool = False) -> tuple[str, Optional[str]]`:
  1. Capture `prev_py = threading.current_thread().name`.
  2. Set `threading.current_thread().name = name`.
  3. On Windows (`sys.platform == "win32"`):
     - If `require_native_restore` is `True` (used by `ScopedThreadName` on the caller thread), first call `GetThreadDescription(GetCurrentThread(), byref(pwstr))`, copy the string, and free `pwstr` via `LocalFree`. If retrieval succeeds, call `SetThreadDescription(..., name)` and return `(prev_py, prev_native)`. If retrieval fails, leave the native description untouched and return `(prev_py, None)` so the caller's native description is never permanently mutated.
     - If `require_native_restore` is `False` (used by dedicated worker threads `capture` and `message-out`), call `SetThreadDescription(..., name)` directly (ignoring errors on older Windows) and return `(prev_py, None)`.
- `RestoreCurrentThreadName(saved)`:
  1. Restore `threading.current_thread().name = prev_py`.
  2. On Windows, if `prev_native is not None`, restore `SetThreadDescription(..., prev_native)`.
- `ScopedThreadName(name)` context manager wrapping `SetCurrentThreadName(name, require_native_restore=True)` / `RestoreCurrentThreadName`.

Thread names updated in Milestone A:
- `CapturePipeline._RunCapture`: `capture`
- `CapturePipeline.Run` / `MainLoop`: `ScopedThreadName("logic")`
- `ProtocolWriter._Drain`: `message-out`
- Inbound command threads remain unchanged until Milestone B (`message-in`).

## 3. 3-Slot SwapChain `FrameMailbox` (`watcher/mailbox.py`)

### 3.1 Slot Representation (Zero Per-Frame Wrapper Allocation)

```python
class FrameSlot:
    __slots__ = ("frame", "width", "height", "generation", "resource", "_retired")
```

- `FrameSlot` exposes the exact attributes `SessionController.OnPacketArrived` reads: `.frame`, `.width`, `.height`, `.generation`.
- Keep `FramePacket` as a lightweight compatibility dataclass for direct unit-test construction, while `FrameMailbox` reuses its 3 `FrameSlot` instances in place across all frames of the same `(shape, dtype)`.

### 3.2 Slot Ownership and Lock Invariants

Protected by a single private `self._cond = threading.Condition(threading.Lock())`:

| Field | Owner / Semantics |
| --- | --- |
| `_write_slot` | Exclusively written by producer (`capture`) between `AcquireWriteSlot` and `CommitWriteSlot`. |
| `_ready_slot` | Holds either the newest unread frame (`_has_new_frame == True`) or an idle clean slot (`_has_new_frame == False`). |
| `_read_slot` | Exclusively read by consumer (`logic`) while `_in_flight == True`; idle consumer slot when `_in_flight == False`. |
| `_spare_read_slot` | Non-`None` only when a geometry/dtype change occurred while `_in_flight == True`; installed as `_read_slot` when `logic` completes the retired old slot. |
| `_retired_to_free` | Retired slots no longer read by `logic`, queued for deterministic release on the producer thread. |
| `_spec` | Active `(shape, dtype)` tuple, or `None` before the first frame. |
| `_has_new_frame` | Level-triggered `bool`: `True` iff `_ready_slot` contains a committed frame not yet popped by `logic`. |
| `_in_flight` | `bool`: `True` while `logic` holds `_read_slot` between `Pop()` and `Complete()`. |
| `_generation` | Monotonic `int` incremented on each `CommitWriteSlot`. |
| `_published_count` | Frames committed since last `ConsumeMetrics()`. |
| `_dropped_count` | Unread frames lost via overwrite OR resize discard since last `ConsumeMetrics()`. |
| `_closed` | `bool`: terminal shutdown flag. |

### 3.3 Core Operations, Transactional Allocation & Close-Before-Release

1. **Transactional 3-slot helper `_AllocateTriplet(shape, dtype)` (outside lock, producer thread only):**
   - Calls `slot_allocator(shape, dtype)` three times, accumulating created slots in `created = []`.
   - If any allocation or view wrapping raises, calls `slot_releaser(s)` on every slot already in `created` before re-raising (**zero leaked native handles on partial failure**).

2. **`AcquireWriteSlot(shape, dtype=_UINT8)` (producer thread only):**
   - **Lock-free steady-state fast path (0 locks, 0 allocs, 0 copies):** Because the producer exclusively owns `_write_slot` and `_spec`, when `not self._closed and not self._retired_to_free and self._spec == (shape, dtype)`, return `self._write_slot` directly without acquiring `self._cond`.
   - **Slow path (`_AcquireSlowPath(tuple(shape), np.dtype(dtype))`) — first frame, resize, retired drain, or close:**
     - Validate `len(shape) >= 2`, `shape[0] > 0`, `shape[1] > 0`.
     - Drain `_retired_to_free` outside the lock via `slot_releaser`.
     - Re-check `_closed` and `_spec == (shape, dtype)` under lock; if geometry still differs, call `s0, s1, s2 = self._AllocateTriplet(shape, dtype)` **outside the lock**.
     - Under lock:
       - If `self._closed`: collect `[s0, s1, s2]` to release outside the lock and return `None`.
       - If `self._has_new_frame`: increment `self._dropped_count += 1` (unread ready frame discarded by resize).
       - Collect immediate-release old slots: old `_write_slot`, old `_ready_slot`, and any old `_spare_read_slot` (all non-None).
       - If `self._in_flight`: mark old `_read_slot._retired = True` (keep alive while `logic` reads it) and set `self._spare_read_slot = s2`.
       - Else: append old `_read_slot` (if not None) to immediate-release list and set `self._read_slot = s2`, `self._spare_read_slot = None`.
       - Set `self._write_slot = s0`, `self._ready_slot = s1`, `self._spec = (shape, dtype)`, `self._has_new_frame = False`.
     - Outside the lock: call `slot_releaser` on every slot in the immediate-release list.
     - Return `s0`.

3. **`CommitWriteSlot(slot)` (producer thread only — 1 lock/frame):**
   - Under `self._cond`:
     - If `self._closed`: return `False`.
     - If `slot is not self._write_slot`: raise `RuntimeError("Write slot does not match active producer slot")`.
     - `self._generation += 1`
     - `slot.generation = self._generation`
     - `self._published_count += 1`
     - If `self._has_new_frame`: `self._dropped_count += 1`
     - Swap `self._write_slot, self._ready_slot = self._ready_slot, self._write_slot`
     - `self._has_new_frame = True`
     - `self._cond.notify()` (single consumer `logic`)
     - Return `True`.

4. **`PublishFrame(frame, width=None, height=None)` (copy-in convenience for WGC & tests):**
   - Validate `getattr(frame, "ndim", 0) >= 2` and `(width, height)` matches `(frame.shape[1], frame.shape[0])`.
   - `slot = self.AcquireWriteSlot(frame.shape, frame.dtype)` (0 locks in steady state; returns `None` if closed -> return `False`).
   - `np.copyto(slot.frame, frame)` (same `shape` and `dtype` guaranteed -> zero casting error, zero heap allocation, makes strided WGC crops C-contiguous).
   - Return `self.CommitWriteSlot(slot)` (1 lock).

5. **`CompleteAndPop(previous_slot=None, timeout=None)` (consumer thread only — 1 lock/frame):**
   - Under `self._cond` (single critical section replacing separate `Complete()` + `Pop()` locks):
     - If `previous_slot is not None`: call `_CompleteLocked(previous_slot)` (sets `_in_flight = False`; queues retired slot on resize; calls `notify_all()` ONLY when `self._closed` is True).
     - Wait directly via explicit `while not (self._closed or self._has_new_frame):` loop (zero per-frame `lambda` closure allocation; `time.monotonic()` invoked only when actually waiting).
     - If `self._closed` or not `self._has_new_frame`: return `None`.
     - If `self._in_flight`: raise `RuntimeError("Concurrent Pop while frame is in flight")`.
     - Swap `self._read_slot, self._ready_slot = self._ready_slot, self._read_slot`
     - `self._has_new_frame = False`
     - `self._in_flight = True`
     - Return `self._read_slot`.
   - `Pop(timeout=None)` and `Complete(slot)` remain supported compatibility entry points delegating to `CompleteAndPop(None, timeout=timeout)` and `_CompleteLocked(slot)`.
   - Callers distinguish shutdown from timeout via `self.mailbox.closed` (monotonic once `Close()` runs).
   - **Boundary race safety:** re-checks `_has_new_frame` under `self._cond` before returning; if a commit occurs right after releasing the lock on timeout, `_has_new_frame` stays `True` so the next `CompleteAndPop` immediately returns that frame without waiting.

6. **`_CompleteLocked(slot)` / `Complete(slot)` (consumer thread only):**
   - Under `self._cond`:
     - If not `self._in_flight` or `slot is not self._read_slot`: raise `RuntimeError("Frame completion does not match active reader")`.
     - `self._in_flight = False`
     - If `self._closed`:
       - Queue `slot` (and any `_spare_read_slot`) into `_retired_to_free`, clear `_read_slot = _spare_read_slot = None`, and call `self._cond.notify_all()` to wake teardown waiting in `CloseAndReleaseOwnedSlots`.
     - Else if `slot._retired`:
       - `self._retired_to_free.append(slot)`
       - `self._read_slot = self._spare_read_slot`
       - `self._spare_read_slot = None`

7. **Drop accounting on `Close()`:**
   - `Close()` sets `self._closed = True`, clears `self._has_new_frame = False`, and calls `self._cond.notify_all()`. Normal shutdown cancellation does **not** increment `_dropped_count`.

8. **Atomic Close-Before-Release (`CloseAndReleaseOwnedSlots(timeout=0.0)` on producer thread):**
   - Single idempotent producer-teardown entry point guaranteeing safe ordering on **both** `Stop()` and natural capture exit (`BitBlt.FAILED` / exception):
     1. Call `self.Close()` **first** so no consumer can start a new `Pop()` while waiting.
     2. Under `self._cond`: wait `self._cond.wait_for(lambda: not self._in_flight, timeout=max(0.0, timeout))`.
     3. Still under `self._cond`, **atomically detach** releasable slots: `_write_slot`, `_ready_slot`, `_spare_read_slot`, and `_retired_to_free`.
        - If `not self._in_flight`: also detach `_read_slot` for release.
        - If `self._in_flight` is STILL `True` after timeout: **retain `self._read_slot` in place** (do NOT detach or release it) so the hung reader never hits a freed native `DIBSection` and a late `Complete(slot)` still passes `slot is self._read_slot` cleanly (OS reclaims the retained handle on process exit).
        - Clear `_spec = None`.
     4. Outside the lock, call `slot_releaser(slot)` for every detached slot on the producer/owner thread. If `slot_releaser` fails on a handle, log/suppress without crashing teardown.

### 3.4 No Stale Native View Across Frames (`watcher/tasks/card_played.py`)

- `CardHandler.ExtractCardFeatures()` (`watcher/feature.py:442`) caches `self.region_buffer` as a zero-copy slice view of `frame_buffer`.
- In `TaskCardPlayed` (`watcher/tasks/card_played.py`), when turn gating returns early in `DetectCard()`, `card_handler.Update()` is skipped; if `DEBUG_SAVE=True`, reading `self.card_handler.region_buffer` would read a recycled or retired/deleted `CreateDIBSection` pointer (UAF!).
- Minimal fix (zero CV algorithm change): return/track whether `Update()` ran on the current `Tick()` (clearing `self.card_handler.region_buffer = None` on early turn-gated return) and save the debug crop only when freshly produced on the current frame.

## 4. Zero-Copy `BitBlt` with `CreateDIBSection` (`watcher/capture/bit_blt.py`)

- Replace `CreateCompatibleBitmap` + `GetBitmapBits(True)` with Win32 `gdi32.CreateDIBSection`:
  - `BITMAPINFOHEADER` (`ctypes.Structure`): `biSize = 40`, `biWidth = width`, `biHeight = -height` (top-down 32-bit BGRA, identical row order to `GetBitmapBits`, zero B/R swap), `biPlanes = 1`, `biBitCount = 32`, `biCompression = 0` (`BI_RGB`).
  - Validate both `hbitmap` (`!= 0`) and `bits_ptr.value` (`!= 0`); if `CreateDIBSection` fails or NumPy view wrapping raises, call `DeleteObject(hbitmap)` immediately before raising.
  - Zero-copy NumPy view over `bits_ptr`:
    `array = np.ctypeslib.as_array((ctypes.c_uint8 * (width * height * 4)).from_address(bits_ptr.value)).reshape((height, width, 4))`
- **GDI selection safety invariant (`try ... finally`):**
  - Save the default stock 1x1 `HBITMAP` on `self._default_bmp` (from the first `SelectObject(self.memdc, hbitmap)`).
  - On each frame capture:
    ```python
    old_bmp = win32gui.SelectObject(self.memdc, slot.resource)
    if self._default_bmp is None:
        self._default_bmp = old_bmp
    try:
        win32gui.BitBlt(self.memdc, 0, 0, w, h, self.hdc, offset[0], offset[1], win32con.SRCCOPY)
    finally:
        win32gui.SelectObject(self.memdc, self._default_bmp)
    ```
  - Because deselection runs in `finally:`, even if `BitBlt` raises `win32gui.error`, the slot `HBITMAP` is never left selected into `memdc`, and `CommitWriteSlot` is never called on a failed capture.
- **Unified `CaptureBase` Triple-Buffer Ownership (`watcher/capture/base.py`):**
  - `CaptureBase` defines default `AllocateSlot(shape, dtype)` (`FrameSlot(np.empty(shape, dtype=dtype))`), `ReleaseSlot(slot)`, `BindPipeline(mailbox, pacer)`, `PaceFrame(started)`, `_PublishFrameCopy(frame_buffer)`, and unified `Close()` which runs `self._mailbox.CloseAndReleaseOwnedSlots(timeout=remaining)` **before** subclass `OnClosed()`.
  - `CapturePipeline` binds any `CaptureBase` subclass directly via `FrameMailbox(source.AllocateSlot, source.ReleaseSlot)` and `source.BindPipeline(self.mailbox, self.pacer)` without `hasattr` probes.
  - `BitBlt` overrides `@override AllocateSlot` / `@override ReleaseSlot` for its 3-slot `CreateDIBSection` handles and keeps `OnClosed()` focused solely on standalone `_local_slot` + `memdc`/`hdc` cleanup.
  - `WindowsCapture` inherits `CaptureBase.AllocateSlot` / `ReleaseSlot` / `BindPipeline` / `Close()` directly and calls `self._PublishFrameCopy(cropped.frame_buffer)` + `self.PaceFrame(started)` inside `on_frame_arrived`.

## 5. `WindowsCapture` (WGC) Producer Pacing (`watcher/capture/windows_capture.py`)

- Inside `on_frame_arrived(frame, capture_control)`:
  1. Early return on `self._stop.is_set()` or `frame is self._last_wgc_frame`.
  2. Compute client crop bounds; on transient invalid crop, reset `self.window_size = (0, 0)`, mark `rejected_crop = True`, and wait remaining `frame_interval`.
  3. Call `self.OnFrameArrived(cropped.frame_buffer)` -> `mailbox.PublishFrame(...)` copies into the pre-allocated hot slot and immediately wakes `logic` (non-blocking).
  4. Rate-cap WGC readback: after `PublishFrame` returns, wait until `started + self.frame_interval` via interruptible `self._stop.wait(remaining)` before returning to Rust WGC.
     - Prevents 120/144/240 Hz GPU-to-CPU staging readback storms.
     - Overlaps completely with `logic`'s CV execution.
     - Wakes in `< 1 ms` on `Stop()`.
- Keep `external_stop_supported = False` and `can_abandon` shutdown behavior intact.

## 6. Event-Driven `logic` Loop, Unified Live FPS Window, and Diagnostics (`watcher/main_loop.py`, `watcher/engine/frame_manager.py`)

- **Balanced timer lease ownership:**
  - `CapturePipeline` creates `self.pacer = FramePacer(self.frame_limit)` (acquiring one `winmm.timeBeginPeriod(1)` lease), passes `self.pacer` to `capture` for producer-side waits, and calls `self.pacer.Close()` idempotently in `CapturePipeline.Close()` (guaranteed balanced cleanup even when an idle WGC thread is abandoned on shutdown!).
  - `MainLoop` (`logic` thread) performs **zero pacing sleeps**.
- **Unified Live FPS Window (fixing low-rate zero-erasure & sustained-load diagnostics):**
  - Both frame-arrival FPS emission (`FrameManager.OnFrameArrived`) and idle-timeout FPS emission (`CapturePipeline.MainLoop`) use `ctx.clock.PerfCounter()` and the **same** `FrameManager` counters (`frame_count`, `prev_log_time`, `fps_interval`):
    - Add `FrameManager.SetLiveFpsHooks(metrics_provider, on_window_emitted=None)` (both `None` by default for Stage 1A / offline replay, where behavior is 100% unchanged).
    - Add `FrameManager.EmitFpsIfDue()` called both at the end of `OnFrameArrived` and from `MainLoop` on idle timeout:
      - `cur_time = self.ctx.clock.PerfCounter()`, `elapsed = cur_time - self.prev_log_time`.
      - If `elapsed < self.fps_interval`: return `None`.
      - `logic_fps = self.frame_count / elapsed` (exact rate: `> 0` if any frame arrived in the window even at `< 1 FPS`, and `0.0` only when truly zero frames arrived).
      - **Offline path (`self._live_metrics_provider is None`):** emit exact unchanged `EmitTelemetry(EGameEvent.LogFps, fps=f"{logic_fps}")`, reset `self.frame_count = 0`, `self.prev_log_time = cur_time`, and return `None`.
      - **Live path:** compute `processed_frames = self.frame_count`, pull `(published, dropped) = self._live_metrics_provider()`, compute `capture_fps = published / elapsed`, emit `EmitTelemetry(EGameEvent.LogFps, fps=f"{logic_fps}", capture_fps=f"{capture_fps}", dropped=dropped)`, reset `self.frame_count = 0`, `self.prev_log_time = cur_time`, and invoke `self._on_live_fps_window(elapsed, processed_frames, published, dropped)` so periodic summary bookkeeping runs on **every** live FPS window regardless of whether a frame or timeout triggered it!
    - **Pause-synchronized idle reporting & stall tracking (`CapturePipeline` + `SessionController`):**
      - Add `SessionController.RunIfRunning(action)` holding `self.lock`: runs `action()` only if `self.state == "running" and not self._stopping` (eliminating any race where `pause` is acknowledged right before an idle `LogFps("0.0")` emits; `action()` only writes to non-blocking Lane 2 telemetry/diagnostic so it cannot block under `session.lock`).
      - In `MainLoop`:
        - Compute `wait_timeout = max(0.001, min(fm.fps_interval, fm.fps_interval - (clock.PerfCounter() - fm.prev_log_time)))` when running, or `fm.fps_interval` otherwise; call `packet = self.mailbox.Pop(timeout=wait_timeout)`.
        - **On packet arrival (`packet is not None`):**
          - Run `processed = self.session.OnPacketArrived(packet)` and `finally: self.mailbox.Complete(packet)`.
          - If `processed`: record real packet arrival time (`_OnPacketArrived(clock.PerfCounter())`), immediately emitting ONE `ctx.LogInfo(info="Capture stream resumed", idle_seconds=...)` if a stall was latched, and clearing the stall timer (even if `FrameManager` returned early before incrementing `frame_count`, e.g., WeMeet missing content box!).
          - Else (skipped while paused/stopping): reset the continuous stall timer so paused traffic never leaves a stale stall timer or triggers false stall warnings upon resume.
        - **On timeout (`packet is None`):**
          - If `self.mailbox.closed or self.stop_event.is_set()`: return.
          - Call `self.session.RunIfRunning(...)`: invoke `fm.EmitFpsIfDue()` and check continuous time since last arrival (`clock.PerfCounter() - last_arrival_time >= max(5.0, fm.fps_interval)` -> emit ONE latched `ctx.LogWarning(info="Capture stream idle: no frames received", idle_seconds=...)`).
          - If `RunIfRunning` returned `False` (paused/idle/stopping): reset continuous stall timer and emit nothing.
  - **Periodic `PipelineFps` log summary (visible under default `DEBUG=False`):**
    - Driven inside `_on_live_fps_window(elapsed, processed_frames, published, dropped)` (so it runs under sustained 50 FPS load AND during idle windows!): accumulate `(sum_elapsed, sum_processed, sum_published, sum_dropped)` and whenever `sum_elapsed >= LOG_INTERVAL`, emit ONE compact `ctx.LogInfo(info="PipelineFps", logic_fps=round(sum_processed / sum_elapsed, 2), capture_fps=round(sum_published / sum_elapsed, 2), dropped=sum_dropped)` and reset accumulators.

## 7. Shutdown Sequence & Deadline Compatibility

Preserves the single shared `1.2 s` Python shutdown deadline inside C# `PythonBackend.StopAsync()`'s `2.0 s` budget:
1. **Command / external stop path:** `SessionController.Stop()` sets `shutdown_deadline = monotonic() + 1.2`, sets `stop_event`, calls `mailbox.Close()`, forwards `shutdown_deadline` and calls `source.RequestStop()`.
2. **Natural capture exit path (`BitBlt.FAILED` / WGC `on_closed` / exception):** `BitBlt.OnClosed()` calls `mailbox.CloseAndReleaseOwnedSlots(timeout=remaining)` (which calls `mailbox.Close()` FIRST, wakes `logic` if idle, waits for in-flight CV to call `Complete()`, detaches and deletes GDI `HBITMAP`s safely on `capture` thread, then deletes `memdc`/`hdc`). `_RunCapture`'s `finally:` then calls `session.Stop("source_closed")`.
3. `CapturePipeline.Close()` joins `capture` (still supporting `can_abandon` for idle WGC), calls `self.pacer.Close()` idempotently (guaranteed balanced `timeEndPeriod(1)` even if WGC was abandoned), and calls `session._CompleteStop()`.
4. `SessionController.Close()` -> `ctx.db.Close()` -> `ResetLogListener()` -> `writer.Close(timeout=Remaining())`.
