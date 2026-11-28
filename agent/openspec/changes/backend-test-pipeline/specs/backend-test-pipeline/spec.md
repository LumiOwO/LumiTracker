## ADDED Requirements

### Requirement: Narrow inner testability seams

Stage 1A SHALL expose production-default clock functions, structured log-listener hooks,
resettable region overrides and optional FrameManager database injection. Database debug
initialization SHALL respect an empty debug directory and absent optional fixtures.
Recognition logic, thresholds, descriptors, default geometry and event contracts SHALL
remain unchanged. Legacy debugging scripts SHALL remain untouched.

#### Scenario: Restore after a case fails

- **WHEN** a case raises during recognition with media time, a profile and observers installed
- **THEN** cleanup resets clock, logging, configuration and regions and detaches observers
- **AND** the next case starts with independent state while reusing its process database.

#### Scenario: Run the application normally

- **WHEN** no test overrides are installed and FrameManager receives no database
- **THEN** normal clock, logging, regions and database construction remain available
- **AND** production modules do not depend on test-only tooling.

### Requirement: In-process execution with persistent workers

The runner SHALL execute serial cases in process by default and cache Database instances by
resolved directory. `--jobs N` SHALL use persistent worker processes with process-local caches.
Recognition within one process SHALL remain serial because backend state is process-global.

#### Scenario: Reuse a database across cases

- **WHEN** a process receives several cases using the same runtime database
- **THEN** it loads that database once and constructs fresh per-case manager state
- **AND** semantic results remain independent of preceding case/profile order.

### Requirement: Simple private pack contracts and explicit selection

Packs SHALL declare `schema_version: 1`, a pack ID and named asset roots. JSON case files
SHALL support individual cases, lists and grouped cases with shallow defaults. Cases SHALL
have unique IDs, descriptions, kinds and registered adapters. Validation SHALL reject
invalid contracts, unknown profiles/adapters and missing required inputs. Private metadata
SHALL remain separate from application code.

#### Scenario: Discover grouped fixtures

- **WHEN** a valid grouped file is added beneath a pack's cases directory
- **THEN** its cases are available without Python changes
- **AND** a duplicate ID or unsupported kind/adapter produces an error.

#### Scenario: Select a suite

- **WHEN** the CLI selects a suite, case, tag or all enabled cases
- **THEN** it follows that explicit selection, using the pack's default suite for bare run
- **AND** missing explicit case IDs are errors and disabled explicit cases are skipped.

#### Scenario: Relocate a pack

- **WHEN** relative asset-root paths are updated or an optional local root override is supplied
- **THEN** the runner resolves inputs from those roots
- **AND** the portable local corpus works without any machine-specific override file.

### Requirement: Stable identity and reviewed expectations

Dataset maintenance SHALL preserve append-only canonical IDs and stable source token IDs.
Test expectations (`identity`, `card_id`, `cards`, `starting_hand`) SHALL accept stable enum
member names (`EActionCard`, `ECharacterCard`, `ECtrlType`) alongside numeric IDs so token
expectations do not break when sharable-card counts change, while production IPC remains integer.
Inline `expect` and `perf_budget` SHALL support observations and latency assertions; separate
expected JSON files SHALL support video events and coverage; `apply-review` SHALL validate and
apply viewer-exported review drafts back into pack manifests without losing key ordering.
Reviewers SHALL verify identity meaning when assets/catalogs change; saving observed output
SHALL NOT automatically approve it.

#### Scenario: Record an unresolved observation

- **WHEN** a case has no assertions/coverage or its expectation is explicitly unreviewed
- **THEN** it remains `OBSERVED`
- **AND** its current output is not treated as correctness truth.

#### Scenario: Track a known defect

- **WHEN** reviewed assertions have a justified `xfail` reason
- **THEN** assertion failure is `XFAIL` and unexpected success is `XPASS`
- **AND** execution errors remain errors and the maintainer reviews unexpected passes.

### Requirement: Four explicit observation kinds and deterministic replay

The pipeline SHALL support database audits, card crops, single-frame observations and local
videos using current production handlers. Media-time clocks SHALL be independent of execution
speed. Video sampling SHALL use validated CFR/sidecar timestamps and natural initialization.

#### Scenario: Inspect a screenshot or crop

- **WHEN** an image case runs with valid geometry and declared input context
- **THEN** its selected detector or frame_all group runs once
- **AND** temporal events are not fabricated through implicit repeated frames.

#### Scenario: Process a full recording or warm-up interval

- **WHEN** a video starts from zero with optional end time and later evaluation coverage
- **THEN** warm-up advances naturally from GameNotStarted before the evaluated interval
- **AND** complete recordings validate EOF without injecting a tail or GameOver event.

### Requirement: Dynamic read-only database audit

Audits SHALL validate runtime structures and report family counts, minimum distances and
close pairs across actions, characters, controls, digits and inline controls. Optional
source_art_check SHALL discover relevant source assets and compare current production
descriptors in memory against their expected canonical templates. It SHALL report checked,
matched and mismatched counts, details and timing without rebuilding runtime resources.

#### Scenario: Audit the current source corpus

- **WHEN** the local audit checks all five families with source_art_check enabled
- **THEN** it checks the current relevant source set dynamically, presently 737 assets
- **AND** an integrity/zero-mismatch expectation passes only when those conditions hold.

#### Scenario: Source art differs or is missing

- **WHEN** an expected source asset cannot be read or no expected template matches its descriptors
- **THEN** the audit records the mismatch and fails any zero-mismatch assertion
- **AND** it never rewrites the source asset or database to make the check pass.

### Requirement: Semantic comparison with explicit coverage

The comparator SHALL use deterministic one-to-one ordered matching, preserve ordered slots
and relevant multiset counts, and report missing, extra, identity, duplicate, order and timing
differences. Positive and negative coverage SHALL fit within processed time. `compare` SHALL
re-evaluate a selected recorded case and write a new report without replay or input edits.

#### Scenario: Partial video review

- **WHEN** expectations cover only declared types and intervals
- **THEN** only that coverage contributes to event correctness
- **AND** events in negative intervals are reported and the rest remains unreviewed.

### Requirement: Honest statuses and two-tier automation

Results SHALL support PASS, FAIL, XFAIL, XPASS, ERROR, SKIP and OBSERVED. Exit precedence
SHALL be 2 for errors, 1 for failures, 3 for empty/skipped/observational coverage, otherwise 0.
XPASS SHALL be highlighted for review. Tier 1 SHALL select audit/source art and curated
images without videos; Tier 2 SHALL run videos or the full suite wherever local media exists.

#### Scenario: Use the CLI from CI/CD

- **WHEN** an external job invokes fast or a Tier-2 benchmark suite
- **THEN** it receives structured results and documented exit codes without agent interpretation
- **AND** incomplete human review is not silently converted into a successful correctness gate.

### Requirement: Scoped performance evidence

Benchmark mode SHALL detach observers. Reports SHALL separate decode, conversion and backend
timing, including backend buckets for GameNotStarted, StartingHand, ActionPhase and
NatureAndWisdom. Metrics SHALL include mean/p50/p95/p99/max milliseconds, samples, max_fps
and percentages over 16.67ms and 20ms. Repeated runs SHALL report median iteration metrics.

#### Scenario: Compare optimization runs

- **WHEN** perf-compare receives base and target reports
- **THEN** it reports matching-case aggregate and per-state latency deltas
- **AND** these measurements are not presented as live capture-to-WPF latency.

### Requirement: Curated media and non-destructive outputs

Curated originals SHALL live in cards/testcases/media and be ignored by root cards/.gitignore.
Every retained media file SHALL be registered. Only portable text metadata under testcases
SHALL be eligible for cards versioning. Execution SHALL read inputs without modifying them
and write new reports under agent/temp/backend-tests/runs without staging or committing.

#### Scenario: Run the migrated corpus

- **WHEN** the current 171-case pack is selected
- **THEN** it references 169 flat media files with no orphans
- **AND** uncurated duplicates, debug derivatives and legacy scripts remain untouched.

### Requirement: Single-file offline viewer

Visualization SHALL add one HTML report with embedded results/catalogs and linked original
media. Only --open SHALL launch the default app. Strict offline CSP SHALL disallow network
resources. Audits SHALL include source-art results and paginated named close pairs; images
SHALL include observations/overlays; videos SHALL include timeline, feed and event HUD.

#### Scenario: Fit and distinguish overlays

- **WHEN** an image or video is constrained by the 74vh media height limit
- **THEN** contain scaling and centered SVG aspect-ratio preservation align the overlays
- **AND** search rectangles are dashed yellow, detections solid blue and rejections solid red.

#### Scenario: Persist global controls

- **WHEN** the user toggles overlays or switches cases
- **THEN** global preferences persist, with guarded local storage when available
- **AND** Target Regions/Rejected initially default off and Detections/Event HUD on
- **AND** a toggle redraws immediately without replacing media or resetting playback.

#### Scenario: Synchronize skipped video samples

- **WHEN** playback crosses a skipped source frame within processed coverage
- **THEN** binary-search sample-and-hold synchronization keeps the appropriate overlay visible
- **AND** genuine gaps/outside time clear it, identical render keys preserve SVG nodes,
  and box JSON is serialized only when its details panel is open.

#### Scenario: Show simultaneous events

- **WHEN** multiple events fall within playback time minus 1.5 seconds through time plus 0.002 seconds
- **THEN** the HUD shows up to the four most recent events as separate named lines
- **AND** its memoization key covers the active range and expired events disappear.

#### Scenario: Navigate recorded evidence

- **WHEN** the user clicks state/event timeline positions or feed items, or uses playback shortcuts
- **THEN** the viewer seeks the local video, updates its live needle and highlights the latest visible feed row
- **AND** state/coverage bands, event pins, filters and latency tables remain available offline.

#### Scenario: Missing local media

- **WHEN** the original path is unavailable or the browser cannot decode it
- **THEN** the viewer retains structured results and offers a local reconnect picker
- **AND** no download, copy or transcode occurs automatically.
