# Proposal: Triple-Buffer Capture Pipeline, Zero-Copy BitBlt, and Observability (Milestone A)

Status: Implemented on `develop` (Milestone A commit `d34c283`; post-A/B `CaptureBase` unification in `4743926`, runtime unification in `8a5ed21`, and WGC zero-copy 3-slot D3D11 staging parity in `b4edf81`).

## Why

Milestone 5 (`backend-threading-config`) separated capture and recognition onto two threads, but the live-capture hotfix (`a8c5e78` / `1210021`) reverted `FrameMailbox` to a 1-slot synchronous rendezvous (`PublishFrame` blocks until `MainLoop` calls `Complete`) in order to avoid per-frame `frame.copy()` heap allocation storms. That pragmatic compromise left four concrete limitations:

1. **Serial lockstep between capture and CV:** Although capture and recognition run on different threads, `PublishFrame` blocks until `OnPacketArrived` finishes. Capture and CV cannot overlap in parallel, and a CV latency spike stalls the capture thread directly.
2. **Per-frame 14-32 MB allocation inside `BitBlt`:** `BitBlt.CaptureWindow()` still calls `self.bitmap.GetBitmapBits(True)`, which allocates a new 14.1 MB (2K) or 31.6 MB (4K) Python `bytes` object and performs an extra CPU copy on every captured frame.
3. **Blind silence on capture stall or minimize:** `MainLoop` blocks indefinitely in `mailbox.Pop()` and `FrameManager` only emits `LogFps` inside `OnFrameArrived()`. When the game minimizes, WGC stops producing frames, or the capture thread stalls, `logic` emits nothing and the UI freezes at the last non-zero FPS.
4. **Inconsistent thread identity for profiling and debugging:** The recognition loop runs under the generic Python `MainThread` name, worker names carry a redundant `backend-` prefix, and Windows OS thread descriptions (`SetThreadDescription`) are not populated for Visual Studio, WPA, or native profilers.

## What Changes

This change (`backend-triple-buffer`, Milestone A on `develop`) upgrades the live capture-to-logic data path while preserving 100% recognition parity, v1 wire compatibility, and zero C# runtime changes. It pairs with Milestone B (`backend-message-streamline`, which collapses inbound TCP handling from two threads to a single `message-in` thread and updates `EBackend`).

Together, Milestones A and B converge the Python backend onto a clean **4-thread model** with matching Python and Windows OS thread names: `capture`, `logic`, `message-in`, and `message-out`.

Milestone A delivers:

1. **Pre-Allocated 3-Slot SwapChain `FrameMailbox` (`watcher/mailbox.py`):**
   - Replace the 1-slot blocking rendezvous with a 3-slot triple-buffer SwapChain (`write`, `ready`, `read`) synchronized by a private `threading.Condition` mutex held strictly for slot-reference swaps and level-triggered `_has_new_frame` / counter metadata updates (never around capture, copy, or CV; target `< 1 us`).
   - **Zero steady-state buffer allocation invariant:** Once the 3 slots are allocated for the active `(shape, dtype)` geometry, steady-state frames perform **zero new full-frame pixel buffer allocations and zero `FrameMailbox` slot/packet wrapper allocations** (reusing the 3 `FrameSlot` objects in place; excluding upstream callback objects created inside third-party `windows-capture 1.2.0`).
   - Support two write modes behind one unified consumer interface:
     - **In-place write (`AcquireWriteSlot` / `CommitWriteSlot`)** for zero-copy capture sources (`BitBlt`).
     - **Hot-slot copy (`PublishFrame`)** via `np.copyto(slot.frame, src)` into pre-allocated contiguous buffers for callback-borrowed sources (`WindowsCapture` and synthetic/test arrays of arbitrary `(shape, dtype)`).
   - Handle geometry resize safely with transactional 3-slot allocation (rollback on partial failure) and deferred retirement: old slots that are currently read by `logic` remain valid until `logic` calls `Complete()` and are freed strictly on the producer/owner thread after close-before-release ordering.
   - Track atomic per-window `published` and `dropped` counters (counting both overwrite drops and unread frames discarded on resize; excluding normal shutdown cancellation).
2. **Zero-Copy `BitBlt` via 3-Slot `CreateDIBSection` (`watcher/capture/bit_blt.py`):**
   - Replace `CreateCompatibleBitmap` + `GetBitmapBits(True)` with 3 pre-allocated top-down 32-bit BGRA `CreateDIBSection` (`biHeight = -height`, zero B/R channel swap) backing buffers managed through `FrameMailbox`'s allocator/releaser hooks.
   - `BitBlt` writes directly in-place into the acquired `HBITMAP` and always restores the default stock bitmap inside `finally:` (even on `win32gui.error`) so retired handles are always safely deletable on the GDI owner thread.
   - Eliminate per-frame 14-32 MB heap allocation and the extra CPU copy completely.
3. **Producer-Side Single-Point Frame Pacing & Event-Driven `logic` Loop (`watcher/main_loop.py`, `watcher/capture/bit_blt.py`, `watcher/capture/windows_capture.py`):**
   - Move `frame_limit` pacing sleeps exclusively to the `capture` producer thread (preventing BitBlt CPU spin and WGC 120/144/240 Hz GPU-to-CPU readback storms), while `CapturePipeline` retains ownership of the single balanced `FramePacer` (`winmm.timeBeginPeriod(1)`) lease so it closes idempotently even if an idle WGC thread is abandoned during shutdown.
   - `logic` (`CapturePipeline.MainLoop`) becomes strictly event-driven with zero pacing sleep: it blocks in `mailbox.Pop(timeout=...)` bounded by the remaining `fps_interval` reporting window (default `1.0 s`) and processes each newly committed frame immediately upon wakeup.
   - Because `_has_new_frame` is level-triggered under `self._cond`, timeout wakeup cannot miss a frame committed on the timeout boundary.
4. **Unified Live FPS Window, Idle `LogFps(0.0)`, and Per-Thread FPS Diagnostics (`watcher/main_loop.py`, `watcher/engine/frame_manager.py`):**
   - Maintain one unified live FPS window driven by `ctx.clock.PerfCounter()` so low-rate streams (e.g., `< 1 FPS`) report their true non-zero rate instead of being erased to zero, while genuinely empty windows emit `LogFps` with `fps="0.0"` within `fps_interval` (`1.0 s`) when `session.state == "running"`.
   - Include backward-compatible additive fields `capture_fps` and `dropped` on live `LogFps` telemetry (UI continues reading `fps` only).
   - Emit low-frequency diagnostic logs via `LogInfo` / `LogWarning`: one latched `LogWarning` when running with zero frames for `>= max(5.0, fps_interval)`, one `LogInfo` when frames resume, and one compact `LogInfo` (`PipelineFps`) summary every `LOG_INTERVAL` (`10 s`) showing `logic_fps`, `capture_fps`, and `dropped` (visible even with default `DEBUG=False`).
   - Stage 1A offline replay (`SyntheticFrameSource` / direct `FrameManager`) remains 100% untouched.
5. **Unified Thread Naming + Windows OS `SetThreadDescription` (`watcher/threading_utils.py`):**
   - Rename `MainThread` (scoped during `CapturePipeline.Run`, restoring both Python thread name and prior Windows native thread description via `GetThreadDescription` + `LocalFree`) -> `logic`, `backend-capture` -> `capture`, and `backend-event-writer` -> `message-out`.

## Explicit Non-Goals

- **No recognition/CV algorithm changes:** All OpenCV logic, crop boxes, thresholds, Annoy lookup, and state transitions remain frozen (verified by Stage 1A `validate --all` and `fast` parity).
- **No inbound IPC changes in Milestone A:** `CommandServer` and C# `Backend.cs` / `PythonBackend.cs` are untouched here and handled cleanly in Milestone B (`backend-message-streamline`).
- **No replacement of `windows-capture 1.2.0`:** WGC keeps its single hot-slot `np.copyto` (~0.9-1.6 ms at 2K, ~2.1-3.9 ms at 4K) with zero new full-frame pixel buffer allocation until the future native C# WGC backend.
- **No new pip packages or `Package-Python` churn.**
