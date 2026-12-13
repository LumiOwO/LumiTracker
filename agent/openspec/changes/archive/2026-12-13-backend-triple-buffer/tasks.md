# Tasks: Triple-Buffer Capture Pipeline, Zero-Copy BitBlt, and Observability (Milestone A)

Status: Completed (`d34c283`, plus post-A/B `CaptureBase` unification and single-lock steady-state polish).

- [x] 1. Add `src/LumiTracker.Watcher/watcher/threading_utils.py` implementing `SetCurrentThreadName`, `RestoreCurrentThreadName`, and `ScopedThreadName` (Python thread name + Windows `GetThreadDescription` / `LocalFree` / `SetThreadDescription` with safe fallback).
- [x] 2. Upgrade `src/LumiTracker.Watcher/watcher/mailbox.py` to a 3-slot SwapChain `FrameMailbox`:
   - Implement reusable `FrameSlot`, transactional `_AllocateTriplet` (rollback on partial failure), lock-free steady-state `AcquireWriteSlot(shape, dtype)`, single-lock `CommitWriteSlot`, `PublishFrame`, fused single-lock `CompleteAndPop(previous_slot, timeout)` (0 per-frame lambdas), `Pop(timeout)`, `Complete`, `Close`, `CloseAndReleaseOwnedSlots(timeout)`, and `ConsumeMetrics`.
   - Count unread frames discarded on resize in `dropped` (excluding normal shutdown cancellation).
   - Guarantee zero new full-frame pixel buffer or mailbox slot/packet wrapper allocations at fixed `(shape, dtype)`.
- [x] 3. Unify `CaptureBase` (`watcher/capture/base.py`) and upgrade `BitBlt` (`watcher/capture/bit_blt.py`):
   - Define `AllocateSlot`, `ReleaseSlot`, `BindPipeline`, `PaceFrame`, `_PublishFrameCopy`, and unified `Close()` (enforcing close-before-release prior to `OnClosed()`) on `CaptureBase`.
   - Override `AllocateSlot` / `ReleaseSlot` in `BitBlt` with 3-slot top-down 32-bit BGRA `CreateDIBSection` (`biHeight = -height`, zero B/R swap, validated handles/pointers) and local 1-slot fallback for standalone `Start`.
   - Restore default stock `HBITMAP` into `memdc` inside `finally:` around `BitBlt` so errors never leak selected bitmaps; never commit failed captures.
   - Pace capture in `BitBlt.MainLoop` via `self.PaceFrame(started)`.
- [x] 4. Update `src/LumiTracker.Watcher/watcher/capture/windows_capture.py`:
   - Inherit `CaptureBase` slot management (`3x np.empty`), publish via `self._PublishFrameCopy(cropped.frame_buffer)` (hot-slot `np.copyto`, zero steady-state full-frame buffer allocation), and pace via `self.PaceFrame(started)`.
- [x] 5. Update `src/LumiTracker.Watcher/watcher/main_loop.py`, `src/LumiTracker.Watcher/watcher/engine/frame_manager.py`, `src/LumiTracker.Watcher/watcher/protocol/session.py`, `src/LumiTracker.Watcher/watcher/protocol/mailer.py`, and `src/LumiTracker.Watcher/watcher/tasks/card_played.py`:
   - Keep single balanced `FramePacer` lease owned by `CapturePipeline` (bound via `source.BindPipeline`, closed idempotently in `CapturePipeline.Close()` even on abandoned WGC).
   - Make `MainLoop` (`logic` thread) strictly event-driven via fused single-lock `CompleteAndPop(active_slot, timeout=remaining_fps_window)` using a unified `ctx.clock.PerfCounter()` window in `FrameManager.EmitFpsIfDue()`, passing `on_completed=self._OnPacketCompletedLocked` into `SessionController.OnPacketArrived` to eliminate extra per-frame `session.lock` acquires and lambdas.
   - In `TaskCardPlayed`, save `DEBUG_SAVE` crop only when `card_handler.Update()` ran on the current tick (clearing `region_buffer` on early turn-gated return) to eliminate recycled/retired DIBSection UAF.
   - Apply thread names `capture`, `logic` (`ScopedThreadName` restoring Python + native description only when retrieved), and `message-out`.
   - Keep Stage 1A offline `FrameManager` behavior 100% unchanged.
- [x] 6. Update and expand unit/integration tests in `src/LumiTracker.Watcher/watcher/test/test_triple_buffer.py` and `test_m5_threading.py` (including steady-state single-lock-per-side and unified `CaptureBase` contract assertions).
- [x] 7. Run fast verification, 2-round independent code review, full `cicd/verify.ps1 -Suite fast`, and commit Milestone A (`d34c283`) + consolidated post-A/B cleanup.
