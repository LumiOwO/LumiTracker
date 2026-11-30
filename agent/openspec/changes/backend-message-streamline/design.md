# Design: Streamlined 4-Thread Messaging (`message-in` / `message-out`), Single-Client TCP Hardening, and `EBackend` Hosting Enum (Milestone B)

Status: Implemented on `develop` (`dd00524`).

## 1. Final 4-Thread Backend Topology

After Milestones A (`d34c283`) and B (`dd00524`), the entire live Python backend consists of **exactly 4 threads** (all carrying matching Python `Thread.name` and Windows `SetThreadDescription` OS names):

```text
+--------------------+      3-Slot SwapChain       +--------------------+
|      capture       | =====(FrameMailbox)=======> |       logic        |
| CaptureBase unified|   0-lock Acquire, 1-lock    | Event-driven CV    |
| BitBlt: in-place   |   Commit / CompleteAndPop   | CompleteAndPop(    |
|   CreateDIBSection |   0 steady-state buffer     |   active, timeout) |
| WGC: hot-slot      |   & wrapper allocation      | Unified FPS / 0.0  |
|   np.copyto        |                             | Stall & PipelineFps|
| paces frame_limit  |                             | on_completed hook  |
+--------------------+                             +--------------------+
                                                             |
                                                             v (2-lane async queue)
+--------------------+                             +--------------------+
|     message-in     | --- SessionController ----> |    message-out     |
| 127.0.0.1 TCP recv |     Handle() inline         | stderr NDJSON out  |
| strict UUID check  |     on_disconnect -> Stop   | Reliable + DropOld |
| single-client lock |                             |                    |
+--------------------+                             +--------------------+
         ^                                                   |
         | (Commands: CaptureTest, stop, status, ...)        v (Events, Acks, FPS, Logs)
+-----------------------------------------------------------------------+
|  C# Frontend (PythonBackend / future DetachedCSharpBackend client)    |
|  OR Headless CLI (no TCP client needed; stderr prints directly)       |
+-----------------------------------------------------------------------+
```

## 2. Single-Thread `CommandServer` (`watcher/protocol/command_server.py`)

### 2.1 Removal of `BoundedCommandQueue` and `dispatch_thread`

- Delete `BoundedCommandQueue` and `self.dispatch_thread`.
- `CommandServer.__init__(self, session_id, writer, dispatch, port=0, reject=None, single_client=True, on_disconnect=None)`:
  - Binds `127.0.0.1:port` with `listen(1)` and `settimeout(0.1)`.
  - Stores `self.single_client = bool(single_client)`, `self.on_disconnect = on_disconnect`, and `self.listener_closed = threading.Event()` (set once the listening socket is closed so tests and callers can synchronize deterministically).
  - Spawns one daemon thread: `self.thread = threading.Thread(target=self._Run, name="message-in", daemon=True)`.
- Inside `_Run()`:
  1. Call `SetCurrentThreadName("message-in")`.
  2. Accept loop (`while not self.stop.is_set()`):
     - Wait on `self.socket.accept()` (catching `socket.timeout` to re-check `self.stop`, and `OSError` to exit cleanly on `Close()`).
     - Enter protected connection handling immediately so concurrent `Close()` can never cause uncaught socket errors or leak `self.conn`:
       ```python
       client_disconnected = False
       try:
           with self.lock:
               if self.stop.is_set():
                   conn.close()
                   return
               self.conn = conn
               if self.single_client:
                   self._CloseListenerLocked()
           conn.settimeout(0.1)
           reader = FramedNdjsonReader(self._Error)
           while not self.stop.is_set():
               try:
                   chunk = conn.recv(4096)
               except socket.timeout:
                   continue
               if not chunk:
                   reader.Finish()
                   client_disconnected = True
                   break
               for line in reader.Feed(chunk):
                   if self.stop.is_set():
                       break
                   self._HandleLine(line)
       except OSError:
           if not self.stop.is_set():
               client_disconnected = True
       finally:
           with self.lock:
               if self.conn is conn:
                   self.conn = None
           try:
               conn.close()
           except OSError:
               pass
       if client_disconnected and not self.stop.is_set() and self.on_disconnect is not None:
           self.on_disconnect()
       if self.single_client:
           return
       ```
  3. Inside `_HandleLine(line)` (always called outside `self.lock`):
     - Parse JSON and decode strictly with **`allow_legacy=False`**:
       `envelope = Envelope.Decode(parse_json(line), self.session_id, allow_legacy=False)`
       (Enforces mandatory 128-bit UUID `session_id` on every TCP command; C# `PythonBackend.Send()` already wraps legacy-shaped `input_type` dicts into full v1 envelopes before writing to TCP.)
     - Verify `envelope.kind == "command"` (else raise `ProtocolError("INVALID_FRAME", "Expected command envelope")`).
     - Call `self.dispatch(envelope)` inline; catch `ProtocolError` -> `self._Error(exc)`, and unexpected `Exception` -> `self._Reject(envelope, ProtocolError("INTERNAL_ERROR", str(exc)))`.

### 2.2 Single-Client Hardening & Disconnect Semantics

- `_CloseListenerLocked()` closes `self.socket` (idempotently ignoring `OSError`) and sets `self.listener_closed.set()`.
- **Security boundary:** Once the first client is accepted and `_CloseListenerLocked()` runs, no further local process can connect or queue on the port, and every command on the active socket must carry the exact 128-bit UUID `session_id`. (The brief pre-accept window between emitting `ready(port)` and the frontend calling `connect()` remains an accepted loopback-TCP first-arrival limitation; even if a rogue local process connected first, it still cannot execute commands without the 128-bit UUID.)
- **Unexpected client disconnect vs post-stop disconnect vs headless:**
  - `SessionController.Start()` passes `on_disconnect=self._OnClientDisconnected`, which calls `self.Stop("closed")` outside `server.lock`.
  - **Unexpected disconnect before `stop`:** `self.Stop("closed")` transitions the session into bounded cooperative shutdown (waking `logic` and `capture`), preventing an uncontrollable orphaned session after listener closure. Under a live `CapturePipeline`, `capture` teardown subsequently calls `Stop("source_closed")` which outranks `"closed"` in `STOP_PRIORITY`, yielding `stopping: "closed"` followed by terminal `stopped: "source_closed"` (and bare sessions without a capture pipeline terminate with `"closed"`). Hung CV recognition remains bounded by the documented C# `StopAsync()` external-termination fallback.
  - **Disconnect after `stop`:** `SessionController` is already stopping/stopped with `stop_reason="command"` (priority `2 > 0`), so `self.Stop("closed")` is an idempotent no-op that preserves `stop_reason="command"`.
  - **Headless (no client ever connected):** `accept()` never returns a client, so `on_disconnect` never runs; the session runs until the capture source exits (`source_closed`) or process shutdown occurs.
  - **`single_client=False` (explicit opt-in):** Keeps the listener open across sequential clients; `on_disconnect` is not wired to stop the session unless caller explicitly supplies it.

### 2.3 Why Inline Dispatch Is Safe & Clean Teardown (`CommandServer.Close(timeout=0.3)`)

- Every command in `SessionController.Handle()` (`CaptureTest`, `start`, `resume`, `pause`, `step`, `stop`, `status`) performs short state mutations / bounded `writer.Flush(timeout=0.1)` and never waits on `frame_lock` or calls `server.Close()`.
- `SessionController._Dispatch` still gates on `self.ready.wait(timeout=2.0)`.
- `SessionController.Handle` keeps `"command_queue_depth": 0` in the `status` ack payload for full v1 wire compatibility.
- `CommandServer.Close(timeout=0.3)`:
  1. Set `self.stop.set()`.
  2. Under `self.lock`:
     - If `self.conn is not None`: call `shutdown(SHUT_RDWR)` (ignoring `OSError`) and `close()`.
     - Call `self._CloseListenerLocked()`.
  3. Outside `self.lock`: join `self.thread` (if `self.thread is not None and self.thread is not threading.current_thread()`) up to `timeout`.

## 3. C# `EBackend` Hosting Enum (`src/LumiTracker.Watcher/Backend.cs`)

Update `EBackend` and `BackendFactory`:

```csharp
public enum EBackend : int
{
    Python,
    CSharpEmbedded,
    CSharpDetached,
}

public class BackendFactory
{
    public static IBackend Create(EBackend type)
    {
        return type switch
        {
            EBackend.Python => new PythonBackend(),
            EBackend.CSharpEmbedded => new PythonBackend(),
            EBackend.CSharpDetached => new PythonBackend(),
            _ => new PythonBackend(),
        };
    }
}
```

- Zero callers outside `Backend.cs` reference `EBackend.CSharp`, and `EnumParityTests` does not inspect `Backend.cs`.
- Preserves clean compile with `TreatWarningsAsErrors=true` and zero runtime behavior change.

## 4. Test & Documentation Sync Checklist

- **`watcher/test/test_protocol.py` & `test_m5_threading.py`:**
  - Remove `BoundedCommandQueue` / `QUEUE_OVERFLOW` tests that tested the deleted intermediate queue; preserve `Envelope.Decode(..., allow_legacy=True)` unit coverage in `TestSchemaRejectionsAndLegacy`.
  - Verify single `message-in` thread (Python + native description, no `dispatch_thread`), clean join on `Close()`, `"command_queue_depth": 0`.
  - Verify strict TCP ingress UUID rejection (bare `{"input_type":"CaptureTest"}` and wrong/missing `session_id` are rejected with `INVALID_FRAME` / `STALE_SESSION` over TCP).
  - Verify single-client listener lock-down (`single_client=True`): synchronize on `server.listener_closed` (or first command ack), then verify a second connection attempt is refused.
  - Verify disconnect matrix (including through a live `CapturePipeline`): unexpected disconnect before `stop` triggers bounded cooperative shutdown (`stopping: "closed"`, terminal `"source_closed"` with live capture or `"closed"` on bare session), disconnect after `stop` preserves `reason="command"`, and Headless standalone subprocess with cooperative source and zero TCP clients runs and exits cleanly without hanging `message-in`.
  - Verify deterministic teardown races: `Close()` racing during accepted-socket setup (`settimeout`), during `recv()`, and mid-chunk across multiple buffered lines (both external `Close()` and closure during dispatch stop remaining buffered lines) exits cleanly with no uncaught `OSError` and `server.conn is None`.
- **`agent/architecture.html`:**
  - Tab 1 SVG: 4-thread topology (`capture`, `logic`, `message-in`, `message-out`), `FrameMailbox` 3-slot SwapChain, BitBlt `CreateDIBSection` zero-copy vs WGC hot-slot `np.copyto`, producer pacing, `Pop(timeout=fps_interval)` idle `LogFps("0.0")`.
  - Tab 3 GIL Swimlanes & Thread Inventory Table: exact 4 Python threads (`capture`, `logic`, `message-in`, `message-out`) + Windows `SetThreadDescription` + WGC Rust callback thread.
  - Inspector node metadata & **interactive scenario descriptions** (updating `architecture.html:1055+` to remove obsolete borrowed-frame blocking and logic-owned pacing claims).
  - Milestones tab: add Milestone A (`backend-triple-buffer`) & Milestone B (`backend-message-streamline`), and update the stale line-880 badge.
- **`agent/README.md` & `agent/openspec/backend-optimization-roadmap.md`:**
  - Update `agent/README.md:21+` runtime ownership/pacing paragraph (replace borrowed-frame blocking / MainLoop pacing / no idle `LogFps` with actual `FrameMailbox` 3-slot SwapChain, producer pacing, BitBlt `CreateDIBSection` vs WGC `np.copyto`, configurable `fps_interval` timeout idle `LogFps("0.0")`, and 4-thread `capture`/`logic`/`message-in`/`message-out` model).
  - Update `backend-optimization-roadmap.md` to record Milestones A & B and `CSharpEmbedded` / `CSharpDetached` tracks.
