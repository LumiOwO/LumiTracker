# Stage 2a design: Messaging, unified control, and frontend/OB isolation

Status: design only (code-audited). Findings below are verified static code inspections unless explicitly identified as runtime measurements; no live IPC benchmark has been performed yet.

## 1. Current path and verified code findings

| Path | Current implementation | Consequence |
| --- | --- | --- |
| Startup handshake | `Backend.cs:140-154` spawns Python and immediately calls `await socket.ConnectAsync(...)`; `ProcessWatcher.cs:239` subscribes `MessageReceived` *after* `StartAsync()` returns | Tight startup race: Python's `CaptureBase.Start` (`capture/base.py:32-33`) loads OpenCV/NumPy/Annoy and all 6 `.ann` files + `db.json` in `FrameManager()` *before* `InputManager` binds the TCP socket; only survives while Windows SYN retries last (~1–2 s), and early messages can be lost |
| C# -> Python | `PythonBackend.Send` (`Backend.cs:174-195`) uses unserialized `BeginSend`/`EndSend`, ignoring sent byte count; `AsyncInput` blocks in `accept/recv` on a daemon thread | Concurrent sends can interleave or partially transmit; per-chunk `data.decode('utf-8')` (`input_manager.py:38`) corrupts split multibyte UTF-8; unbounded queue/line buffer; missing `input_type` (`input_manager.py:79`) crashes outside JSON try/except; shutdown `thread.join()` (`input_manager.py:25`) has no timeout |
| Python command execution | `InputManager.Tick` dequeues one message per capture tick; only `CaptureTest` is supported | Command rate/latency depends on capture callbacks (stalls on absent `WindowsCapture` frames); no unified start/pause/step/status/stop protocol |
| Python -> C# | Synchronous `logging` writes JSON to stderr; `BeginErrorReadLine` parses one line at a time (`Backend.cs:127`) | Blocked pipe can stall Python; multiline `LogWarning(indent=2, ...)` (`config.py:32`) breaks line-by-line `JObject.Parse` |
| C# event dispatch & WPF UI | `GameEventHook` invokes subscribers inline on the stderr reader callback; `CardList` / `DeckWindowViewModel` use synchronous `Dispatcher.Invoke`; `StartViewModel.cs:317` calls modal `MessageBox.Show` directly; `StartViewModel.cs:224-240` mutates bindings & window visibility from thread-pool continuations | Modal `MessageBox.Show` on `UnsupportedRatio` halts **all** stderr event consumption until dismissed; off-UI-thread `BindingOperations.SetBinding` / `_deckWindow.Show()` risks WPF thread-affinity crashes; slow UI handlers stall the reader chain |
| DeckWindow / OB consumer bugs | `DeckWindowViewModel.cs:213-217` checks `tracked != null` (always true on `.ToArray()`) and calls `TrackedCards.Add(card_ids)` instead of `tracked` | Non-tracked and sharable created cards leak permanently into `TrackedCards` and corrupt OBS `token*.png`/`token*.txt` exports (`OBGameWatcherProxy.cs:84-96`) |
| OB client & server transport | `GameWatcher.cs:31` sends gameplay events via `async void`, while `DeckWindowViewModel.cs:243` sends `InitialDeck` via `Task.Run`; `OBServerService.cs:168` decodes UTF-8 per chunk and `OBServerService.cs:190` sets `messageBuffer = ""` on any parse error; `OBGameWatcherProxy.cs:112-126` performs synchronous `File.Copy` / `StreamWriter` inline | `InitialDeck` races `GameStart` / `MyDrawn` for `OBClientService._lock` (risking reset wipe or missed deck init); one bad JSON line discards valid buffered messages in the same TCP read; synchronous disk I/O delays socket reading |
| Isolated testability blocker | `Configuration.cs:31-160` declares `DocumentsDir`, `ConfigDir`, `LogDir`, `OBWorkingDir`, `DeckBuildsDir`, `GuidFilePath`, `AppDir`, `IniFilePath`, `DbFilePath` as `public static readonly` and opens `error.log` / `LumiTracker.ini` in its singleton constructor | Frontend and OB integration tests **cannot** use an isolated temporary user-data root without touching `MyDocuments\LumiTracker` until `Configuration.cs` supports an overridable/injectable root |

At the configured 50 FPS maximum, one command per tick yields an idealized ceiling of ~50 commands/s (~2 s to drain 100 queued commands before stalls). Normal command traffic is sparse today, so these findings represent real architectural/reliability defects and risks, not a claim that every race has been benchmarked under live load.

## 2. Measurement before optimization

Trace frame receipt, recognition completion, event enqueue/write, C# receive/decode, state application, and UI/OB render scheduling. Record queue depth/high-water mark, serialized bytes, handler duration, event age, dropped/coalesced telemetry, command ack/apply latency, and shutdown duration. Same-process timings use local monotonic clocks; cross-process timing uses correlated round-trip probes rather than subtracting unrelated stopwatch origins.

Workload scenarios: normal match traffic, event bursts, verbose diagnostics, slow UI/disk/OB consumers, no-frame/paused periods, reconnects, fragmented/coalesced TCP chunks, multibyte Unicode, malformed/oversized messages, concurrent sends, and peak 10-card recognition. Compare p50/p95/p99 and deadline misses at equal workloads. Never inflate throughput by dropping gameplay events.

Likely first wins are correctness and isolation (dedicated bounded reader/writer queues + ordered dispatch) rather than rewriting Python into `asyncio`. Choose threading vs `asyncio` only after baseline measurements.

## 3. Unified message and session-control contract

Stage 2a defines **one** unified control/event protocol (consolidating the session controls previously drafted separately for Stage 1 so only one control protocol exists):

- **Framing:** Compact single-line (NDJSON) or length-prefixed framing with strict max record size and incremental UTF-8 decoding (`codecs.getincrementaldecoder("utf-8")` in Python; `Decoder` in C#). Never emit pretty-printed multiline JSON on the protocol stream.
- **Versioned envelope:** `protocol_version`, `session_id`, `kind` (`command` | `ack` | `event` | `telemetry` | `diagnostic` | `lifecycle`), monotonic `seq` for emitted events, `request_id` for command correlation, optional source frame/media timestamp, and `payload` or structured `error`.
- **Readiness negotiation:** Subscribe readers before process spawn; wait for explicit `ready` lifecycle notification carrying capabilities and supported command names with timeout and cancellation before connecting/sending commands.
- **Unified control commands:** `CaptureTest` (preserved) plus `start`, `pause`, `step`/`advance`, `resume`, `status`, and `stop` with distinct `accepted` and `applied`/`completed` acknowledgements carrying session ID and last-processed frame. Reset creates a clean new `session_id`/epoch.
- **Responsive control while paused / no frames:** Transport reading validates and enqueues independently of capture callbacks; `status` and `stop` must complete within bounded real-time deadlines even when paused or when no new game frames arrive.
- **Single state owner & bounded queues:** One ordered state owner applies commands and recognition observations at explicit boundaries. Bound queues by count and bytes. Only explicitly disposable telemetry (`LogFps` / debug snapshots) may be coalesced/dropped (with counters reported). Gameplay queue overflow produces an explicit controlled failure or backpressure signal, never silent event loss or unbounded memory growth.
- **Live vs replay semantics:** Explicitly distinguish replay sessions (deterministic `pause`/`step` freezing media time) from live capture sessions (pausing does not rewind the live game; live `step` must never claim replay equivalence).
- **Transport evolution:** Retain the existing transport initially behind an adapter if it satisfies the contract; consider unifying into a single bidirectional channel only as a separate measured step so regressions remain attributable.

## 4. Configuration isolation, frontend, and OB migration

1. **`Configuration.cs` test-root prerequisite:** Introduce a clean, opt-in storage-root override (e.g., environment variable or explicit pre-init bootstrap hook) for user-data paths (`DocumentsDir`, `ConfigDir`, `LogDir`, `OBWorkingDir`, `DeckBuildsDir`, `GuidFilePath`) and optional in-memory/temp logger setup before `Configuration` singleton initialization. Keep default production paths unchanged when no override is set.
2. **Startup & reader safety:** Attach `MessageReceived` before `process.Start()`; replace the racy single `ConnectAsync` with explicit readiness + bounded retry/cancellation; handle clean shutdown with bounded join timeouts.
3. **Compatibility adapter:** Decode/validate the envelope in `LumiTracker.Watcher` and map gameplay payloads into the existing `GameEventMessage`/`GameEventHook` contract, preserving card IDs, field names, and the 6-ID `OpCharacters` payload.
4. **Ordered UI dispatch & verified bug fixes:**
   - Process gameplay state mutations through one ordered consumer and marshal UI updates onto WPF's `Dispatcher` asynchronously in order (eliminating synchronous `Dispatcher.Invoke` stalls and off-UI-thread `StartViewModel` mutations).
   - Remove the blocking modal `MessageBox.Show` from `StartViewModel.OnUnsupportedRatio` on the stderr thread (marshal a non-blocking notification/dialog on the UI thread).
   - Fix `DeckWindowViewModel.OnMyCardsCreateDeck` (`DeckWindowViewModel.cs:213-217`) to check `tracked.Length > 0` and pass `tracked` (not `card_ids`) to `TrackedCards.Add`, matching `OnMyCardsDrawn`.
5. **Ordered OB client/server & disk decoupling:**
   - Route both gameplay events (`GameWatcher.cs:31`) and `InitialDeck` (`DeckWindowViewModel.cs:243`) through one bounded, serialized, ordered outbound queue in `OBClientService` so `InitialDeck` can never overtake `GameStart` or lag behind `MyDrawn`.
   - Fix `OBServerService.cs:168-192` to use incremental UTF-8 decoding and skip only the malformed line on JSON error rather than wiping `messageBuffer`.
   - Decouple `OBGameWatcherProxy`'s synchronous `File.Copy` / `StreamWriter` disk writes (`token*.png`/`token*.txt`) onto an ordered background snapshot writer so disk latency never blocks socket reads.
   - Maintain protocol compatibility across `OBClientService` and `OBServerService` via explicit versioning/handshake.
6. **Stale/duplicate/gap handling:** Reject events from stale `session_id`s, apply idempotent command retries once per session, and detect event `seq` gaps (marking tracking incomplete or restarting cleanly rather than silently displaying corrupted state).

## 5. Control and test boundaries

Maintain three strictly distinct coverage labels:
- **Frames → recognizer → events (Stage 1A / live replay):** Visual recognition and backend sequencing.
- **Commands → session → acks/state (Stage 2a):** Lifecycle and control responsiveness.
- **Synthetic gameplay events → isolated C#/OB consumer (Stage 2a):** Protocol, ViewModel, Deck/CardList, and OB behavior (explicitly bypassing visual recognition; never counted as recognition accuracy).

Build the script/JSON CLI interface first; any interactive control exploration records an ordered trace exportable as an unattended regression script. Evaluate MCP only as an optional thin wrapper over that same control service *after* the JSON contract is stable; never place an LLM/MCP round trip inside the frame loop.

## 6. Verification gates

- **Gate 1 (Baseline & Reproduction):** Full-path Python→C#→WPF/OB baseline timings plus standalone reproductions of the verified framing, startup, `MessageBox`, `TrackedCards`, and OB races.
- **Gate 2 (Protocol & Isolation Fixtures):** Deterministic fixtures covering arbitrary byte fragmentation, split multibyte UTF-8, malformed/oversized frames, multiline logs, duplicate `request_id`s, queue saturation, pause/no-frame cancellation, startup/shutdown races, and `Configuration.cs` isolated temp-root verification (zero writes to `MyDocuments\LumiTracker`).
- **Gate 3 (Frozen-Recognition Parity):** Replay Stage 1A baseline sequences through the new transport and C# compatibility adapter, proving 100% semantic parity on unchanged recognition logic.
- **Gate 4 (Frontend/OB Resilience & Budgets):** Ordered UI/OB state under burst & slow-disk consumers, gap/stale-session handling, and end-to-end latency within hardware-grounded budgets agreed after Gate 1.

## 7. Verified source references

- `src/LumiTracker.Watcher/watcher/input_manager.py:10,25,27,38,67,79`
- `src/LumiTracker.Watcher/watcher/config.py:21,32`
- `src/LumiTracker.Watcher/watcher/capture/base.py:30-35`
- `src/LumiTracker.Watcher/Backend.cs:104,122,140-162,174-195`
- `src/LumiTracker.Watcher/ProcessWatcher.cs:229,237-240,267`
- `src/LumiTracker.Watcher/GameEventHook.cs:221-324`
- `src/LumiTracker.Config/Configuration.cs:31-160`
- `src/LumiTracker/Models/GameWatcher.cs:29-35`
- `src/LumiTracker/ViewModels/Pages/StartViewModel.cs:107-134,224-240,311-322`
- `src/LumiTracker/Views/Windows/DeckWindow.xaml.cs:87-105`
- `src/LumiTracker/ViewModels/Windows/DeckWindowViewModel.cs:142-152,200-218,240-249,277`
- `src/LumiTracker/Models/CardList.cs:51,245,354`
- `src/LumiTracker/Services/OBClientService.cs:112-138`
- `src/LumiTracker.OB/Services/OBServerService.cs:158-193`
- `src/LumiTracker.OB/Models/OBGameWatcherProxy.cs:42,82-128`

Primary documentation consulted: [Python socket semantics](https://docs.python.org/3.9/library/socket.html) and [MCP architecture](https://modelcontextprotocol.io/docs/learn/architecture).
