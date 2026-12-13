# Spec: Streamlined 4-Thread Messaging (`message-in` / `message-out`), Single-Client TCP Hardening, and `EBackend` Hosting Enum (Milestone B)

## Requirements

### R1. Single-Thread `message-in` Command Server
- `CommandServer` SHALL operate on exactly one worker thread named `message-in` (both Python `Thread.name` and Windows `SetThreadDescription`, `daemon=True`), dispatching decoded commands inline without an intermediate `BoundedCommandQueue` or secondary dispatcher thread.
- TCP ingress SHALL decode with `allow_legacy=False`, rejecting bare legacy payloads or missing/mismatched 128-bit UUID `session_id` values (`INVALID_FRAME` / `STALE_SESSION`).
- Malformed JSON, invalid UTF-8, or oversized frames SHALL emit the corresponding diagnostic error and recover cleanly on subsequent newline-delimited frames on the same socket.
- Accepted-socket setup (`settimeout`) and read loops SHALL be protected by `try / except OSError / finally` with synchronized `self.conn` cleanup, and buffered lines returned by `reader.Feed()` SHALL check `self.stop.is_set()` before each dispatch so concurrent `Close()` exits cleanly without uncaught socket exceptions or stale post-close command execution.
- `SessionController` `status` acks SHALL preserve v1 schema compatibility by reporting `"command_queue_depth": 0`.

### R2. Single-Client Loopback Hardening, Disconnect Safety & Headless Compatibility
- `CommandServer` SHALL bind strictly to `127.0.0.1` (`listen(1)`).
- With `single_client=True` (default), accepting the first client SHALL immediately close the listening socket and signal `listener_closed`, refusing subsequent connection attempts once the listener closes (accepting the brief pre-accept first-arrival window between `ready` and frontend connect as a documented loopback-TCP boundary).
- In single-client sessions started by `SessionController`, an unexpected client disconnect (EOF/reset) before `stop` SHALL trigger bounded cooperative shutdown (`Stop("closed")`) outside `server.lock` following existing `STOP_PRIORITY` precedence (preserving the documented C# external-termination escape for hung recognition); a disconnect after `stop` SHALL preserve the existing `stop_reason` (e.g., `"command"`).
- Headless standalone execution (zero TCP clients ever connecting) SHALL operate normally with cooperative capture/recognition, emit events/logs directly to `stderr`, never trigger `on_disconnect`, and terminate cleanly when the capture source closes or process shutdown is triggered.

### R3. C# `EBackend` Hosting Enum
- `LumiTracker.Watcher.EBackend` SHALL define `Python`, `CSharpEmbedded`, and `CSharpDetached`.
- `BackendFactory.Create` SHALL handle all three enum values without changing current runtime behavior or introducing compiler warnings.

### R4. Architecture & Guide Documentation Sync
- `agent/architecture.html` (including diagrams, thread table, node inspector, interactive scenario descriptions, and milestones), `agent/README.md`, and `agent/openspec/backend-optimization-roadmap.md` SHALL accurately document the final 4-thread model (`capture`, `logic`, `message-in`, `message-out`), `FrameMailbox` 3-slot SwapChain (`BitBlt` `CreateDIBSection` zero-copy vs `WGC` hot-slot `np.copyto`), producer pacing, configurable `fps_interval` idle `LogFps("0.0")`, Form I messaging, and `CSharpEmbedded` / `CSharpDetached` future tracks.
