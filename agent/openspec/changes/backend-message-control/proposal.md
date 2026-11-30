Status: Historical Stage 2a draft absorbed and delivered by [code-structure-refactor](../code-structure-refactor/proposal.md) (M1–M4) and later extended by [backend-threading-config](../backend-threading-config/proposal.md) (M5), [backend-triple-buffer](../backend-triple-buffer/proposal.md) (Milestone A), and [backend-message-streamline](../backend-message-streamline/proposal.md) (Milestone B).

# Stage 2a: Reliable backend messaging, unified control, and frontend/OB isolation

## Why

The current backend uses two ad-hoc channels: Python emits JSON through synchronous logging to stderr (including multiline `indent=2` warnings incompatible with line-by-line parsing), while C# sends unserialized newline-delimited commands over a loopback TCP socket without a readiness handshake. Python receives commands on a blocking reader thread using per-chunk UTF-8 decoding and processes at most one command per capture tick. Downstream C# subscribers block the stderr reader thread (including a modal `MessageBox.Show` in `StartViewModel`), mutate WPF UI from thread-pool threads, race `InitialDeck` against `GameStart` on OB sends, leak non-tracked cards into `TrackedCards`, and rely on `static readonly` user-data paths in `Configuration.cs` that prevent safe isolated consumer testing.

Hardening this layer immediately after Stage 1A — while recognition logic stays frozen — gives clean behavioral parity attribution and produces a single unified session-control protocol (avoiding a throwaway Stage 1 worker protocol).

## What Changes

- Measure live Python→C#→WPF/OB transport and consumer latency before deciding whether a threading rewrite is warranted.
- Define one unified, versioned contract for commands, acknowledgements, gameplay events, diagnostics, telemetry, and session lifecycle (`start`, `pause`, `step`, `resume`, `status`, `stop`) with request correlation and session IDs.
- Fix startup readiness, framing, incremental UTF-8 decoding, partial-send handling, bounded queues, and ordered state mutation across Python, C#, and OB.
- Refactor `Configuration.cs` storage paths to support an overridable/injectable user-data root so frontend and OB integration tests never touch real `Documents\LumiTracker` files.
- Fix verified C# UI/OB defects (`StartViewModel` blocking `MessageBox` & off-UI-thread calls, `DeckWindowViewModel.OnMyCardsCreateDeck` `TrackedCards` leak, `InitialDeck` send-order race, and `OBServerService` parse-error buffer wipe) through ordered consumers while preserving existing gameplay payloads.
- Add isolated protocol/consumer tests that cleanly separate visual recognition, lifecycle control, and synthetic event-consumer coverage.
- Expose a stable script/JSON control interface first; keep MCP strictly as an optional thin wrapper evaluated only after the CLI/JSON contract settles.

## Capabilities

### New Capabilities

- `backend-message-control`: measured messaging, unified lifecycle control, protocol compatibility, `Configuration.cs` test-root isolation, ordered UI/OB dispatch, and isolated consumer testing.

### Modified Capabilities

None yet. Existing C# gameplay event semantics must be preserved; sync deltas into main specs only after implementation and acceptance.

## Scope and dependencies

Stage 2a changes Python input/output, C# `Backend.cs`/`ProcessWatcher.cs`/`Configuration.cs`, WPF ViewModels, and OB client/server code — explicitly separate from Stage 1A's zero-production-edit guarantee. Stage 2a runs on top of **frozen current recognition logic** so Stage 1A's observed baseline directly validates end-to-end semantic parity.

No recognition-algorithm tuning, autonomous playing of the real game, generic game simulator, arbitrary state mutation, wholesale `asyncio` rewrite (unless measurements demand it), or mandatory MCP service is proposed. Synthetic semantic events test C#/OB consumers; only frame input tests visual recognition.

## Review and acceptance

First accept the measurement plan, `Configuration.cs` isolation seam, and wire contract. Then land small reviewable changes for lifecycle/framing, bounded queues/ordered dispatch, C#/OB defect fixes, and isolated consumer suites. Accept only with semantic parity against Stage 1A baselines, defined failure/recovery behavior, command-latency and event-order evidence, and full-path Python-to-C#/OB measurements. Numerical budgets must be grounded in target hardware/baseline measurements before judging optimization.

See [design and current-code findings](design.md), [tasks](tasks.md), and [requirements](specs/backend-message-control/spec.md). No runtime work is performed by these documents.
