# Proposal: Streamlined 4-Thread Messaging (`message-in` / `message-out`), Single-Client TCP Hardening, and `EBackend` Hosting Enum (Milestone B)

Status: Implemented on `develop` (Milestone B commit `dd00524`; architecture map and docs further polished post-A/B).

## Why

Following Milestone A (`backend-triple-buffer`, commit `d34c283`), the Python backend still allocates **three** threads to IPC messaging (`backend-command-reader`, `backend-commands`, and `message-out`) for a total of 5 threads:

1. **Over-engineered 2-thread inbound command path:** Real frontend-to-backend command traffic consists of ultra-low-frequency control envelopes (`CaptureTest`, `stop`, plus headless/test controls `start`, `pause`, `step`, `resume`, `status`), all of which execute microsecond-scale state transitions inside `SessionController.Handle()`. Splitting inbound TCP into a separate reader thread, `BoundedCommandQueue` (256 items / 1 MiB), and dispatcher thread adds a fifth thread and conceptual complexity with zero throughput or responsiveness benefit.
2. **Loose TCP ingress & lingering listener window:** `CommandServer` currently keeps `allow_legacy=True` on TCP ingress (allowing unauthenticated `{"input_type":"CaptureTest"}` to bypass the 128-bit `session_id` check even though C# `PythonBackend.Send()` already wraps commands into v1 envelopes) and keeps its listener open after the sole frontend connects.
3. **Unclear future C# backend hosting enum:** `LumiTracker.Watcher/Backend.cs` still defines `EBackend { Python, CSharp }`, which does not distinguish between `CSharpEmbedded` (in-process) and `CSharpDetached` (out-of-process, sharing this exact `stderr` + loopback TCP NDJSON protocol).
4. **Architecture map & working-guide sync:** `agent/architecture.html` (including interactive scenario descriptions), `agent/openspec/backend-optimization-roadmap.md`, and `agent/README.md` still describe pre-Milestone-A borrowed-frame blocking / MainLoop pacing and 5 threads, and must reflect the final 4-thread Triple-Buffer + Form I (`stderr` outbound + single-thread loopback TCP inbound) design.

## What Changes

This change (`backend-message-streamline`, Milestone B on `develop`, immediately stacked on Milestone A `d34c283`) completes the backend architecture cleanup:

1. **Collapse Inbound TCP Control from 2 Threads to 1 Thread (`message-in`) (`watcher/protocol/command_server.py`, `watcher/protocol/session.py`):**
   - Remove `BoundedCommandQueue` and the redundant `backend-commands` dispatcher thread.
   - Run a single `daemon=True` thread named **`message-in`** (with Windows `SetThreadDescription("message-in")`) that accepts a loopback TCP connection, decodes framed NDJSON envelopes via `FramedNdjsonReader` + strict `Envelope.Decode(..., allow_legacy=False)` (enforcing mandatory 128-bit UUID `session_id` on every TCP command while preserving `Envelope.Decode`'s `allow_legacy` helper for non-socket unit tests), and dispatches each valid command directly to `SessionController.Handle()`.
   - Preserve v1 `status` payload compatibility (`"command_queue_depth": 0`) and malformed-frame recovery (`INVALID_FRAME`, `INVALID_UTF8`, `FRAME_TOO_LARGE` without dropping the connection).
   - Guard accepted-socket setup (`settimeout`) and read loops together inside `try / except OSError / finally` so concurrent `Close()` can never trigger uncaught socket errors or leave `self.conn` uncleared.
   - Keep `socket.close()` / `shutdown()` clean cross-platform teardown (avoiding Windows blocking-`stdin` pipe cancellation hacks) and seamless Headless standalone execution (no `stdin` simulation needed; `stderr` emits events directly to terminal/file while `message-in` sleeps at 0% CPU until optionally contacted or closed).
2. **Single-Client Loopback Hardening & Unexpected-Disconnect Shutdown (`watcher/protocol/command_server.py`, `watcher/protocol/session.py`):**
   - Bind strictly to `127.0.0.1` with backlog `1`.
   - Default `single_client=True`: as soon as the first client is accepted, close the listening socket immediately so no second client is accepted after listener closure (combined with strict 128-bit UUID `session_id` enforcement on every TCP command; note the brief pre-accept first-arrival DoS window between `ready` and frontend connect is an accepted loopback-TCP boundary).
   - Wire `on_disconnect` outside `server.lock`: if the sole attached client disconnects unexpectedly (EOF/reset) **before** `stop` was requested, `SessionController.Start()` initiates bounded shutdown via `self.Stop("closed")` so the session cannot remain running without a control path. Disconnection after `stop` is an idempotent no-op (preserving `stop_reason="command"`), and Headless sessions where no client ever connected never fire `on_disconnect`.
   - Keep `single_client=False` available as an explicit constructor option if multi-attach debugging is ever desired.
3. **Clarify `EBackend` Hosting Enum (`src/LumiTracker.Watcher/Backend.cs`):**
   - Replace `EBackend { Python, CSharp }` with `EBackend { Python, CSharpEmbedded, CSharpDetached }`.
   - Keep `BackendFactory.Create(EBackend)` routing all variants to `new PythonBackend()` until the future native C# recognition backend is implemented (zero runtime behavior change).
4. **Update Tests, Architecture Map, and Docs:**
   - Update `watcher/test/test_protocol.py` and `watcher/test/test_m5_threading.py` for single-thread `message-in`, strict TCP UUID enforcement, single-client listener lock-down (synchronized on server closure/ack), unexpected disconnect vs post-stop disconnect vs headless standalone shutdown, and close-during-setup/recv teardown races.
   - Update `agent/architecture.html` (Tab 1 SVG, Tab 3 GIL Swimlanes & Thread Inventory table, Inspector node metadata, interactive scenario descriptions, and Milestones tab using actual `FrameMailbox` / configurable `fps_interval` / BitBlt DIBSection vs WGC copyto details), `agent/openspec/backend-optimization-roadmap.md`, and `agent/README.md` (including its runtime ownership/pacing summary).

## Explicit Non-Goals

- **No switch from TCP to `stdin`:** Form I (`stderr` outbound + single-thread loopback TCP inbound) is intentionally chosen over `stdin` to preserve clean `socket.close()` shutdown on Windows and effortless Headless operation.
- **No wire protocol v2 breaking changes:** C# `PythonBackend.cs` handshake (`ready(port)` -> loopback `TcpClient`), envelope schemas, `BoundedEventDispatcher`, and OB transport remain 100% v1 compatible.
- **No C# CV engine implementation yet:** `CSharpEmbedded` and `CSharpDetached` are enum/architecture placeholders for the future native C# backend track.
- **No recognition algorithm changes.**
