## ADDED Requirements

### Requirement: Measured messaging decisions

Messaging changes SHALL be evaluated with full-path traces across Python, C#, WPF UI, and OB alongside slow-consumer and lifecycle scenarios. Static code concerns and Stage 1A offline replay timings SHALL NOT be represented as measured production IPC bottlenecks. Recognition logic SHALL remain frozen during Stage 2a so behavioral parity can be verified directly against Stage 1A baselines.

#### Scenario: A transport or threading change is evaluated

- **WHEN** bounded queues, framing, or threading changes are compared against baseline
- **THEN** the evaluation records workload, per-stage latency boundaries, queue high-water marks, event ordering, and overflow behavior
- **AND** does not claim throughput gains by silently dropping gameplay events.

### Requirement: Ordered, correlated, and unified control

The protocol SHALL use one unified versioned contract distinguishing commands, acknowledgements, gameplay events, diagnostics, telemetry, and lifecycle notifications. It SHALL enforce single-record framing with bounded payload size, incremental UTF-8 decoding, explicit startup readiness before socket connection, request correlation, session IDs, serialized sends and state mutation, and bounded overflow policies. Unified control commands (`CaptureTest`, `start`, `pause`, `step`, `resume`, `status`, `stop`) SHALL report accepted and applied/completed boundaries and SHALL clearly separate deterministic replay control from live-capture semantics.

#### Scenario: Startup occurs on a cold system

- **WHEN** C# launches the Python backend subprocess
- **THEN** C# attaches output readers before process start and waits for an explicit readiness handshake (or bounded retry) before sending commands
- **AND** slow Python/Annoy initialization does not fail startup or drop early messages.

#### Scenario: Pause is followed by status or stop with no incoming frames

- **WHEN** a session is paused or no new capture frames arrive
- **THEN** `status` and `stop` complete within bounded real-time deadlines without waiting for another frame
- **AND** pause acknowledgements identify the last completed frame/event, and cancelled runs never report unexecuted assertions as `PASS`.

#### Scenario: A message is fragmented, malformed, or repeated

- **WHEN** TCP chunks split multibyte UTF-8 characters, a multiline log/malformed frame arrives, or a supported retry reuses a `request_id`
- **THEN** incremental decoding preserves valid UTF-8, malformed frames do not wipe subsequent valid buffered messages, and idempotent retries apply at most once per session
- **AND** socket send completion is never mistaken for command application completion.

### Requirement: Frontend/OB compatibility, defect fixes, and storage isolation

Migration SHALL preserve gameplay payload semantics, enforce ordered UI/OB state dispatch, handle stale sessions and sequence gaps explicitly, and isolate synthetic consumer tests from live user files (`MyDocuments\LumiTracker`) via an opt-in `Configuration.cs` storage-root override. Consumer handlers SHALL NOT block the transport reader thread or mutate WPF UI objects from background threads, and OB forwarding SHALL preserve event ordering across gameplay events and `InitialDeck`.

#### Scenario: Synthetic events are replayed to a frontend or OB consumer

- **WHEN** a consumer integration test executes
- **THEN** it initializes `Configuration` with an isolated temporary user-data root and disables live external forwarding unless explicitly under test
- **AND** `MyDocuments\LumiTracker` files remain untouched, and results are reported as consumer coverage rather than visual recognition accuracy.

#### Scenario: Unsupported ratio or non-tracked deck creation occurs

- **WHEN** `UnsupportedRatio` or `MyCreateDeck` events arrive during a session
- **THEN** UI notifications are marshalled asynchronously to the WPF Dispatcher without blocking stderr reading
- **AND** only cards in `CardsToTrack` are added to `TrackedCards` for OBS export.

#### Scenario: InitialDeck and gameplay events are forwarded to OB

- **WHEN** `GameStart`, `MyCharacters` (triggering `InitialDeck`), and `MyDrawn` occur in quick succession
- **THEN** outbound OB writes are serialized in deterministic order through a single bounded queue
- **AND** OB disk exports (`token*.png`/`token*.txt`) do not block TCP reading, and a single malformed JSON line on `OBServerService` does not discard subsequent valid buffered messages.

### Requirement: Script-first agent interface

Deterministic commands, scheduling, assertions, and reports SHALL be implemented in reusable scripts/services exposing stable JSON output. Interactive control sessions SHALL record an ordered trace exportable as an unattended regression script. Agent clients and any optional MCP wrapper SHALL call the same implementation, and no agent/MCP round trip SHALL sit inside the frame processing loop.

#### Scenario: An interactive control trace becomes a regression test

- **WHEN** an interactive session's action trace is exported and reviewed
- **THEN** it runs unattended with explicit timing/assertions and deterministic control acknowledgements
- **AND** no agent interpretation of log text determines pass/fail.
