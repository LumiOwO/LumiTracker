# Protocol Contract v1: Python Backend IPC, Session Control, and OB Transport

Status: **FROZEN (M2.0)** for parallel execution of Track 2A (Python backend) and Track 2B (C# Core / Watcher / OB).
Golden byte fixtures: [`tests/fixtures/protocol_vectors.json`](../../../../tests/fixtures/protocol_vectors.json).

---

## 1. Transport Topology and Framing

All structured protocol streams use compact single-line NDJSON (`\n`-delimited, UTF-8 without BOM). Pretty-printed multiline JSON (`indent=2`) MUST NEVER be emitted on any protocol channel.

| Channel | Direction | Medium | Encoding & Framing |
| --- | --- | --- | --- |
| **A (Backend -> Host)** | Python -> C# `PythonBackend` | Subprocess `stderr` (`StandardError.BaseStream`) | Compact NDJSON v1 envelopes, max `65536` bytes per frame |
| **B (Host -> Backend)** | C# `PythonBackend` -> Python `SessionController` | Loopback TCP (`127.0.0.1:<port>`) | Compact NDJSON v1 command envelopes, max `65536` bytes per frame |
| **C (Main -> OB)** | C# `OBClientService` -> C# `OBServerService` | TCP (`<host>:<port>`) | Backward-compatible 36-byte GUID + 1-byte ack (`0x01`/`0x00`) + compact NDJSON `GameEventMessage`, max `65536` bytes per frame |

### 1.1 Hard Byte Bound and Incremental UTF-8 Rules (Channels A, B, C)

1. **Max frame length:** `MAX_FRAME_BYTES = 65536` (64 KiB) per newline-delimited record (excluding the trailing `\n`; optional trailing `\r` is stripped after framing).
2. **Pre-accumulation byte bound:** Implementations MUST read raw bytes in bounded chunks (e.g., `4096` bytes) directly from `BaseStream` / `NetworkStream` / `socket.recv` and NEVER use `Process.BeginErrorReadLine()` or unbounded string concatenation.
3. **Oversized frame handling:** If incoming bytes exceed `MAX_FRAME_BYTES` before seeing `0x0A` (`\n`), the reader MUST stop buffering, enter discard-until-`\n` mode, emit ONE structured `FRAME_TOO_LARGE` diagnostic/error for that record, and resume parsing cleanly on the next byte after `\n`.
4. **Incremental UTF-8 safety:** Because `0x0A` never appears inside multibyte UTF-8 continuation bytes (`0x80..0xBF`), readers split on byte `0x0A` (or use an incremental UTF-8 decoder reset on line error) so multibyte characters split across arbitrary chunk boundaries (including 1-byte reads) decode losslessly, and invalid UTF-8 bytes in line `N` reject ONLY line `N` (`INVALID_UTF8`) without corrupting line `N+1`.
5. **Malformed JSON isolation:** A non-JSON or malformed line MUST reject ONLY that line (`INVALID_FRAME` or diagnostic fallback on stderr) and MUST NEVER wipe remaining buffered lines in the same read chunk.

---

## 2. Startup `init.json` Schema and Deadlock-Free Handshake

### 2.1 `init.json` Schema (Written by C#, Read by Python)

```json
{
  "protocol_version": 1,
  "session_id": "11111111-2222-4333-8444-555555555555",
  "hwnd": 123456,
  "client_type": "YuanShen",
  "capture_type": "BitBlt",
  "can_hide_border": 1,
  "port": 0,
  "log_dir": "",
  "test_on_resize": 0,
  "user_config_path": "",
  "session_mode": "live"
}
```

- `protocol_version` (int, optional, default `1`): Wire contract version.
- `session_id` (string, optional on legacy launch; always supplied by C# v1): UUID identifying this backend session. If omitted in direct CLI invocation, Python generates a UUID v4.
- `hwnd` (int64): Target window handle (`0` permitted only in synthetic/replay mode).
- `client_type` (string): `EClientType` member name (e.g. `"YuanShen"`).
- `capture_type` (string): `ECaptureType` member name (`"BitBlt"` | `"WindowsCapture"` | `"Synthetic"` for test harnesses).
- `can_hide_border` (int `0|1`): Whether `GraphicsCaptureSession.IsBorderRequired` is available.
- `port` (int): `0` asks Python to bind an OS-assigned loopback port and announce it in `ready.payload.port`. Positive `port` binds that explicit port.
- `log_dir` (string): Directory for `CaptureTest` PNG output.
- `test_on_resize` (int `0|1`): Capture a test frame on resize when `1`.
- `user_config_path` (string, optional): Path to user override JSON (`config/config.json` under `UserDataRoot`). When non-empty and readable, Python overlays it over public `assets/config.json` (`UserOverride -> PublicDefault`). Stage 1A offline runner omits/ignores user config for determinism.
- `session_mode` (string, optional, default `"live"`): `"live"` or `"replay"`.

### 2.2 Deadlock-Free Startup Handshake Sequence

1. C# writes `init.json` into isolated `UserDataRoot` (`Path.Combine(UserDataRoot, "init.json")` or per-session temp path).
2. C# registers its bounded inbound channels, consumers, and a `ready` `TaskCompletionSource<ReadyInfo>` BEFORE launching the child process.
3. C# starts Python (`-E -B -m watcher.window_watcher "<init.json>"`) with `RedirectStandardError = true`, `UseShellExecute = false`, `CreateNoWindow = true`.
4. C# IMMEDIATELY starts ONE bounded chunk reader task over `process.StandardError.BaseStream` (never mixing with `BeginErrorReadLine`).
5. Python loads `RuntimeContext` + read-only `CardDatabase`, constructs `FrameManager` and `SessionController`, binds TCP on `127.0.0.1:<port>`, starts its command reader thread, and emits a single compact NDJSON `lifecycle` `ready` envelope on `stderr`:
   ```json
   {"protocol_version":1,"session_id":"<sid>","kind":"lifecycle","seq":1,"ts_ms":1000,"payload":{"event":"ready","port":54321,"mode":"live","capabilities":["CaptureTest","start","pause","step","resume","status","stop"]}}
   ```
6. C# awaits the validated `ready` envelope matching `protocol_version == 1` and `session_id` (with bounded timeout & `CancellationToken`; non-JSON stderr lines before `ready` are logged as diagnostics without crashing).
7. C# connects TCP to `127.0.0.1:<ready.payload.port>`, emits `WindowWatcherStart(hwnd)`, and processes session events.

---

## 3. Versioned Envelope Schema (`protocol_version = 1`)

```json
{
  "protocol_version": 1,
  "session_id": "<uuid>",
  "kind": "command | ack | event | telemetry | diagnostic | lifecycle",
  "seq": 1,
  "request_id": "<uuid>",
  "ts_ms": 123456,
  "payload": {},
  "error": null
}
```

### 3.1 Field Definitions

| Field | Type | Required On | Semantics |
| --- | --- | --- | --- |
| `protocol_version` | `int` | All | Must equal `1`. Unsupported versions produce `UNSUPPORTED_VERSION`. |
| `session_id` | `string` | All | Non-empty session UUID. Channel A messages with mismatched `session_id` are rejected as `STALE_SESSION` (counted and logged, never applied). |
| `kind` | `string` | All | One of `"command"`, `"ack"`, `"event"`, `"telemetry"`, `"diagnostic"`, `"lifecycle"`. |
| `seq` | `uint64` | Channel A (all emitted envelopes) | Strictly monotonic per session starting at `1` (`1, 2, 3, ...`), assigned at wire serialization time. Channel B commands may omit `seq` or set `0`. |
| `request_id` | `string` | `"command"`, `"ack"` | Non-empty correlation UUID generated by sender on `"command"` and echoed on all corresponding `"ack"` frames. Omitted or `null` on other kinds. |
| `ts_ms` | `int64` | All | Monotonic milliseconds (or source media ms in replay). Non-negative integer. |
| `payload` | `object` | All | Kind-specific JSON object (never `null`). |
| `error` | `object \| null` | Optional (present when failed) | `{"code": "<ERROR_CODE>", "message": "<human-readable ASCII/UTF-8 text>"}` or `null`. |

### 3.2 Standard Error Codes

- `INVALID_FRAME`: Malformed JSON or missing required envelope fields.
- `FRAME_TOO_LARGE`: Raw line exceeded `65536` bytes.
- `INVALID_UTF8`: Line contained invalid UTF-8 byte sequence.
- `UNSUPPORTED_VERSION`: `protocol_version != 1`.
- `STALE_SESSION`: Envelope `session_id` does not match active session.
- `SEQ_GAP`: Channel A received `seq != expected_seq` (or regression `seq < expected_seq`).
- `UNKNOWN_COMMAND`: Unrecognized command name.
- `INVALID_STATE`: Command not valid in current session state/mode.
- `QUEUE_OVERFLOW`: Bounded queue capacity exceeded.
- `INTERNAL_ERROR`: Unhandled exception during command/frame handling.

### 3.3 Sequence Gap & Stale Session Rules (Channel A)

1. Every Channel A envelope emitted by Python receives the next `seq` (`1, 2, 3, ...`) under a single writer lock right before flushing to `stderr`.
2. C# tracks `expected_seq = 1` per active `session_id`.
3. If `envelope.session_id != active_session_id`: increment `StaleSessionCount`, log warning, discard without changing `expected_seq` or state.
4. If `envelope.seq != expected_seq`: increment `SeqGapCount`, invoke explicit `SequenceGapDetected(expected_seq, envelope.seq)` notification, mark tracking session incomplete (never silently pretending state is complete), and resynchronize `expected_seq = envelope.seq + 1` if `envelope.seq > expected_seq` (ignore duplicate/regressed `seq < expected_seq`).

---

## 4. Payload Contracts by `kind`

### 4.1 `kind = "lifecycle"` (Python -> C#)

- `ready`: `{"event": "ready", "port": <int>, "mode": "live"|"replay", "capabilities": ["CaptureTest","start","pause","step","resume","status","stop"]}`
- `stopping`: `{"event": "stopping", "reason": "<string>", "last_frame": <int>}`
- `stopped`: `{"event": "stopped", "reason": "<string>", "last_frame": <int>}`
- `error`: `{"event": "error", "fatal": <bool>, "last_frame": <int>}` with top-level `error: {"code": ..., "message": ...}`

### 4.2 `kind = "event"` (Python -> C#)

`payload` carries the **exact** existing `GameEventMessage` JSON shape (`"type"` is an `EGameEvent` enum name plus its existing fields):
- `GameStart`: `{"type": "GameStart"}`
- `MyPlayed` / `OpPlayed`: `{"type": "MyPlayed", "card_id": <int>}`
- `GameOver`: `{"type": "GameOver", "win": <bool>, "duration": <float>, "rounds": <int>, "endtime": "<yyyy/MM/dd HH:mm:ss>", "op": [<int>,<int>,<int>], "starting_hand": [<int>...], "starts_first": <bool|null>}`
- `Round`: `{"type": "Round", "round": <int>}`
- `MyDrawn` / `MyCreateDeck` / `OpCreateDeck`: `{"type": "MyDrawn", "cards": [<int>...]}`
- `MyCharacters`: `{"type": "MyCharacters", "cards": [<int>,<int>,<int>]}`
- `OpCharacters`: `{"type": "OpCharacters", "cards": [<int> x 6]}` (preserving 6-ID payload)
- `ActiveIndices`: `{"type": "ActiveIndices", "my": <int>, "op": <int>}`
- `UnsupportedRatio`: `{"type": "UnsupportedRatio", "client_width": <int>, "client_height": <int>}`
- `CaptureTest`: `{"type": "CaptureTest", "filename": "<str>", "width": <int>, "height": <int>}`

### 4.3 `kind = "telemetry"` (Python -> C#)

Disposable high-frequency telemetry (may be coalesced/dropped under backpressure with counters reported):
- `LogFps`: `{"type": "LogFps", "fps": <float>}` (C# accepts numeric `float` or stringified float for backward compat).

### 4.4 `kind = "diagnostic"` (Python -> C#)

Single-line structured diagnostic log (never multiline `indent=2`):
- `{"level": "DEBUG"|"INFO"|"WARNING"|"ERROR", "info": "<str>", ...additional scalar/object fields...}`

### 4.5 `kind = "command"` (C# -> Python) and `kind = "ack"` (Python -> C#)

Command `payload`:
```json
{
  "name": "CaptureTest | start | pause | step | resume | status | stop",
  "args": {}
}
```
Legacy compatibility: If Python receives a JSON object lacking `protocol_version` with `"input_type": "CaptureTest"`, it MAY normalize it to a synthetic `CaptureTest` command internally; C# v1 ALWAYS sends full v1 command envelopes.

Ack `payload`:
```json
{
  "command": "pause",
  "stage": "accepted | applied | completed | rejected",
  "ok": true,
  "state": "idle | running | paused | stopped",
  "mode": "live | replay",
  "last_frame": 42,
  "duplicate": false
}
```
Optional extra fields on `status` `completed` ack:
- `status`: `{"state": "...", "mode": "...", "last_frame": <int>, "last_event_seq": <int>, "command_queue_depth": <int>, "dropped_telemetry": <int>, "dropped_diagnostics": <int>}`

Command semantics:
1. **`request_id` idempotency:** Python maintains a bounded LRU map (`capacity = 256`) of processed `request_id` -> terminal ack payload per session. Duplicate `request_id` returns ONE `completed` ack with `"duplicate": true` without re-executing side effects.
2. **Lifecycle states:** `idle` (or `running` once live capture starts) <-> `paused` -> `stopped`.
3. **Control responsiveness without frames:** The TCP command reader thread validates and enqueues/dispatches independently of capture callbacks. `status`, `pause`, `resume`, and `stop` MUST emit `accepted` and `applied`/`completed` within bounded real-time deadlines (e.g., `< 200 ms`) even while `paused` or when zero capture frames are arriving.
4. **Live vs Replay `step`:**
   - `args`: `{"count": 1}` (positive int, default `1`).
   - In `replay` mode while `paused`: advances deterministic replay by `count` frames, emitting `accepted` then `completed` once frames are processed (`"replay_equivalent": true`).
   - In `live` mode while `paused`: permits the next `count` arriving live frames to pass into `FrameManager`, explicitly marking `"replay_equivalent": false` (never claiming deterministic replay equivalence).
5. **`CaptureTest`:** Emits `accepted`, sets capture test flag on `FrameManager` (or triggers immediately if frame available), emits `applied`, and emits `event` `CaptureTest` when PNG is written.
6. **`stop`:** Emits `accepted`, signals capture source & loop to terminate cleanly (idempotent `timeEndPeriod(1)` cleanup), emits `completed` + `lifecycle` `stopped`.

---

## 5. Bounded Queue and Overflow Policy

- **Python inbound command queue:** Max `256` commands / `1 MiB`. When full, immediately reply with `ack` (`stage: "rejected"`, `ok: false`, `error.code: "QUEUE_OVERFLOW"`).
- **C# inbound dispatch queues:**
  - Gameplay/Control channel (`event`, `ack`, `lifecycle`): bounded capacity `512` (`BoundedChannelFullMode.Wait` with explicit overflow fault threshold if consumer stalls beyond timeout; NEVER silently drop gameplay events!).
  - Telemetry/Diagnostic channel (`telemetry`, `diagnostic`): bounded capacity `256` with `DropOldest` + atomic counters (`DroppedTelemetryCount`, `DroppedDiagnosticCount`).
- **C# outbound TCP write path (Channel B & Channel C):** Single serialized write lock / bounded outbound `Channel<T>` so concurrent senders can never interleave bytes and partial writes are impossible.

---

## 6. Backward-Compatible OB Channel C Contract (`OBClientService` <-> `OBServerService`)

1. **Handshake (unchanged on the wire, fixed for TCP fragmentation):**
   - Client sends exact 36 UTF-8 bytes of `Guid.ToString("D")`.
   - Server reads in a loop until all 36 bytes arrive (or timeout/EOF, rejecting partial/invalid GUIDs cleanly without crashing).
   - Server replies with 1 byte: `0x01` (accepted) or `0x00` (rejected).
   - Client reads exact 1 byte; anything other than `0x01` aborts and closes cleanly.
2. **Event stream:**
   - Compact single-line NDJSON `GameEventMessage` (`{"type":"...", ...}\n`).
   - Client routes ALL gameplay events AND `InitialDeck` through ONE ordered outbound channel/lock, fed by `MatchEventCoordinator` so `InitialDeck` NEVER races `GameStart` or `MyDrawn`.
   - Server uses the exact Section 1.1 bounded `65536`-byte frame reader + incremental UTF-8 decoder: a single malformed JSON line logs an error and skips ONLY that line, preserving all subsequent buffered messages in the same TCP read.
   - Server dispatches OBS disk exports (`token*.png`/`token*.txt`) to an ordered background snapshot writer so disk I/O never blocks socket reads.

---

## 7. Conditional Causal `InitialDeck` Ordering (`MatchEventCoordinator`)

- Single ordered semantic event sequencer in `LumiTracker.Core.State`.
- Sole producer of `InitialDeck` (no duplicate sending from `DeckWindowViewModel` or `GameWatcher`).
- Rules:
  1. Never blocks or delays `MyDrawn`, `MyPlayed`, `OpPlayed`, or any other gameplay event waiting for `MyCharacters` or a saved-deck match.
  2. When `MyCharacters` arrives, synchronously queries an immutable deck snapshot (`IDeckSummaryProvider`). If a saved deck matches, synchronously emits `InitialDeck` immediately after `MyCharacters` and BEFORE processing the next queued event.
  3. If `MyDrawn` arrives before `MyCharacters`, no deck matches, or characters are missing/unknown (`-1`), gameplay continues seamlessly using unknown `-1` placeholders.
  4. Duplicate or late `InitialDeck` arriving after deck state was already initialized or cards were already drawn/played MUST NOT wipe existing played/drawn state; late initialization reconciles remaining deck cards cleanly without duplicating or erasing played/drawn history.

## M5 Additive v1 Note

The M2.0 text and golden fixtures above remain frozen history. M5 adds optional
`init.json` `log_interval`: a finite, non-boolean number from 0.1 through 3600
seconds. The host forwards one validated session snapshot; omission preserves
legacy launches. Python now overlays explicit user configuration on internal
defaults, then applies non-null launch overrides, without reading frontend
`assets/config.json`. Wire envelopes and event payloads remain v1-compatible.

## Milestones A & B Additive v1 Note

- **Milestone A (`backend-triple-buffer`, `d34c283`):** Live `LogFps` telemetry preserves `fps` (stringified float) and adds backward-compatible fields `capture_fps` (stringified float) and `dropped` (int). Idle running sessions emit `LogFps` with `fps: "0.0"` at `fps_interval = LOG_INTERVAL / 10`.
- **Milestone B (`backend-message-streamline`, `dd00524`):** Inbound TCP `CommandServer` (`message-in`) decodes strictly with `allow_legacy=False` (requiring the session's 128-bit UUID `session_id`), closes the listening socket on first client accept by default (`single_client=True`), initiates cooperative `Stop("closed")` on unexpected disconnect before `stop`, and dispatches commands inline (reporting `"command_queue_depth": 0` in `status` acks for v1 compatibility). Wire envelopes and golden fixtures remain v1-compatible.
