# Tasks: Streamlined 4-Thread Messaging (`message-in` / `message-out`), Single-Client TCP Hardening, and `EBackend` Hosting Enum (Milestone B)

Status: Completed (`dd00524`).

- [x] 1. Simplify `src/LumiTracker.Watcher/watcher/protocol/command_server.py`:
   - Remove `BoundedCommandQueue` and `dispatch_thread`.
   - Run a single `daemon=True` thread named `message-in` (via `SetCurrentThreadName("message-in")`) reading framed NDJSON over `127.0.0.1` TCP and dispatching inline to `SessionController.Handle`.
   - Enforce strict TCP ingress decoding (`allow_legacy=False`) so every TCP command requires a valid 128-bit UUID `session_id`.
   - Add `single_client=True` listener lock-down (`_CloseListenerLocked()` + `listener_closed` event immediately after accepting client #1) and `on_disconnect` callback fired outside `self.lock` on unexpected EOF/reset.
   - Wrap accepted-socket setup (`settimeout`) and read loop inside `try / except OSError / finally` with synchronized `self.conn` cleanup, and check `self.stop.is_set()` before dispatching each buffered line from `reader.Feed(chunk)` to stop remaining queued lines immediately on `Close()`.
- [x] 2. Update `src/LumiTracker.Watcher/watcher/protocol/session.py`:
   - Report `"command_queue_depth": 0` in `status` acks.
   - Wire `CommandServer(..., on_disconnect=self._OnClientDisconnected)` in `SessionController.Start()` so unexpected client disconnect before `stop` triggers bounded `self.Stop("closed")` while post-stop disconnect remains an idempotent no-op preserving `stop_reason="command"`.
- [x] 3. Update `src/LumiTracker.Watcher/Backend.cs`:
   - Replace `EBackend { Python, CSharp }` with `EBackend { Python, CSharpEmbedded, CSharpDetached }` and update `BackendFactory.Create`.
- [x] 4. Update Python and C# tests:
   - Update `src/LumiTracker.Watcher/watcher/test/test_protocol.py` and `test_m5_threading.py`: single `message-in` thread (Python + native description), strict TCP UUID rejection of bare legacy `CaptureTest` / wrong UUID, synchronized single-client refusal after `listener_closed`, unexpected disconnect vs post-stop disconnect vs headless standalone shutdown, malformed-line recovery, and deterministic close-during-setup / close-during-recv teardown tests.
   - Verify all existing C# xUnit tests (`PythonBackendTransportTests`, `LivePythonBackendIntegrationTests`, `BackendThreadingConfigTests`, `EnumParityTests`) remain 100% green.
- [x] 5. Synchronize living documentation:
   - Update `agent/architecture.html` (Tab 1 SVG + Triple-Buffer diagram, Tab 3 Python 4-thread GIL swimlanes & separate C# .NET 8 concurrency model + thread inventory table, Inspector node metadata, interactive scenario descriptions, and Milestones tab).
   - Update `agent/README.md` (runtime ownership/pacing/FPS summary) and `agent/openspec/backend-optimization-roadmap.md` (Milestones A & B and `CSharpEmbedded` / `CSharpDetached` tracks).
- [x] 6. Run fast verification, 2-round independent code review, full `cicd/verify.ps1 -Suite fast` + explicit Headless standalone smoke check, and commit Milestone B (`dd00524`).
