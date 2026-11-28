# Stage 1A design: offline backend test pipeline

Status: implementation and automated local verification complete. Complete-video event truth,
final maintainer benchmarking and acceptance are separate gates. See [tasks](tasks.md).

## 1. Inner Python seams and scope

The pipeline runs current production recognition with explicit test inputs. It does not
change detection logic, thresholds, descriptors, default regions or event payload contracts.
The installed bundled Python 3.9 environment and standard library are sufficient; there is
no added runtime dependency, live game, network service or database rebuild.

| Seam | Behavior and restoration |
| --- | --- |
| `watcher/clock.py` | `PerfCounter` and `Now` retain production defaults; `SetClock` supplies media time and a fixed epoch; `ResetClock` restores defaults |
| `watcher/config.py` | `SetLogListener` captures structured messages and can suppress normal logging; `ResetLogListener` removes the listener |
| `watcher/regions.py` | `ApplyOverride` starts from default geometry; `ResetOverrides` restores it; unknown keys are rejected |
| `FrameManager(db=None)` | The application may construct its own database; replay supplies the process-cached instance |
| `watcher/database.py` | A nonempty debug directory is required before debug directory creation; missing optional debug fixtures are guarded |

Existing timing users in frame management, card flow, Nature and Wisdom and game-over
handling use the shared clock. Replay enables structured diagnostics, disables debug saves
and sets `debug_dir` empty. Cleanup in `finally` resets the clock, listener, profile and
saved configuration, and detaches observer hooks even after execution errors.

These inner seams are shared foundations for upcoming Stage 2a messaging tests. They do
not implement messaging or import test modules into production. Legacy interactive scripts
remain untouched. Recognition fixes require their own changes and evidence.

## 2. Execution and module responsibilities

```text
run_pipeline.py -> discover / validate / select -> resolved plans
    -> BackendSession in the CLI process (jobs=1)
       or persistent ProcessPoolExecutor workers (jobs=N)
    -> process-cached Database + fresh per-case FrameManager
    -> source time / observation adapters / optional passive observer
    -> expectation evaluation -> JSON + optional offline HTML
```

The entry point normalizes the working directory before production imports and uses
canonical source paths, so the root watcher junction is unnecessary. A worker processes
its assigned cases serially: configuration and `GTasks` are process-global, so concurrent
recognition threads within one process are not supported. Database instances and extracted
catalog names are cached by resolved database directory; case-local state is recreated.

| Module | Responsibility |
| --- | --- |
| `config.py` | Standard-library JSON contracts, grouped discovery, selection and input resolution |
| `sources.py` | Image decoding, ROI/channel conversion, source timestamps and video sampling |
| `backend.py` | Production adapters, cached sessions, passive observers and read-only audits |
| `checks.py` | Assertions, sequence matching, statuses, timing aggregation and performance comparison |
| `runner.py` | CLI, persistent worker pool, repeated execution and report output |
| `templates/viewer.html` | Reusable single-file offline viewer |
| `test_pipeline.py` | Synthetic infrastructure regression tests |

## 3. Storage and contracts

The application and cards directories have independent Git histories. Code and reusable
templates belong to LumiTracker; private metadata belongs to the cards repository.
The only ignore file for this corpus is root `cards/.gitignore`, containing:

```gitignore
__pycache__/
*.pyc
testcases/media/
testcases/*.local.json
```

```text
cards/testcases/
  pack.json
  cases/{audits,crops,frames,videos}.json
  profiles/{current,pre52}.json
  expected/*.json                 # optional human-reviewed timelines
  suites/{smoke,fast,videos,all}.json
  media/{videos,frames,crops}/    # ignored originals
```

`pack.json` declares `schema_version: 1`, `pack_id`, `asset_roots`, and optional
`default_suite` and `visualization`. The local pack resolves media to `media` and source art
to `..`; it requires no machine-local override. An optional local root override is supported
for relocated inputs but does not replace case or expectation content.

Discovery recursively reads JSON under `cases/` in sorted order. A file may be a single
case, a list, or an object containing `defaults` and `cases`; defaults merge shallowly.
Case IDs must be unique within a pack. Each case declares an ID, description, kind and
registered adapter. Media references use a named root and path, with an optional pixel ROI.
Profile and expectation references resolve from the pack directory; short profile names
also resolve under `profiles/`. Configuration is trusted local data, not executable code.

Suites select explicit case IDs, tags, or all enabled cases. A suite name resolves under
`suites/`; bare run uses `default_suite`, or all enabled cases if no default is declared.
Direct case selection can expose a disabled case as `SKIP`. An explicit missing case is
an error; optional missing media is `SKIP`; either makes coverage incomplete or erroneous.

Dataset IDs remain append-only: existing canonical action/character IDs and source token
IDs retain their meanings. Runtime token IDs use the current shareable-action offset. To
prevent token expectations from shifting when new sharable cards are added, test assertions
(`identity`) and video event payloads (`card_id`, `cards`, `starting_hand`) accept stable
enum member names (`EActionCard`, `ECharacterCard`, `ECtrlType`) while keeping production
IPC payloads integer and numeric test IDs backward-compatible. Integrity checks validate
current mappings and generated enum boundaries. Catalog names are display data, not identity keys.

## 4. Four observation kinds and replay

| Kind | Boundary |
| --- | --- |
| `database_audit` | Current runtime integrity, close pairs and optional source-art agreement |
| `card_crop` | One ActionCardHandler or CharacterCardHandler observation, including negative backgrounds |
| `frame_observation` | One detector call or `frame_all` group; no image repetition to manufacture temporal events |
| `video` | Natural FrameManager processing from GameNotStarted with source-time sampling |

Image adapters declare crop/full-frame mode, digit style and side/turn context when relevant.
Geometry is checked before recognition. Profiles override only in-memory regions before
resize and are reset between cases; the default region file is never rewritten.

Videos use decoder FPS unless explicitly declared and validated, `max_hz: 50` by default,
and either CFR timestamps or a validated monotonic timestamp sidecar. Gameplay time is
independent of wall-clock execution speed; latency uses a separate real monotonic timer.
Sampling starts at `replay.start`; `end` optionally bounds it. Start at zero and include the
natural warm-up prefix when later events are evaluated. A start offset does not reconstruct
earlier state. Complete recordings validate EOF; no synthetic tail or GameOver is injected.

## 5. Dynamic database and source-art audits

Audits inspect actions, characters, controls, digits and inline controls. They validate index
dimensions, canonical/template mappings and catalog structure, and report family counts,
minimum A/D and joint distances, and close pairs. Same-identity variants stay distinguishable
from competing identities; distance alone does not establish a gameplay defect.

`audit.source_art_check: true` discovers relevant canonical art through reviewed CSV inputs,
plus extra variants, controls and digit assets under cards. It decodes images and extracts
the current production descriptors in memory, requiring an exact matching template of the
expected canonical identity. It reports checked/matched/mismatched totals, mismatch details
and timing without invoking offline update methods or writing indexes, enums or images.
Four readers prefetch at most eight images; feature extraction remains serial.

The current audit covers 737 source assets with 737 matches. Tier-1 runs including this
dynamic audit have measured roughly 3-4 seconds locally; this is machine-dependent evidence,
not a universal timing guarantee. No static case per reference image is needed.

## 6. Expectations, comparison and honest status

Inline `expect` supports field equality or assertion lists (`eq`, `min`, `max`, `contains`).
Relative fields resolve under `audit` or `observation`; explicitly rooted paths are accepted.
`perf_budget` adds backend metric maxima. Video cases may reference an `expected/*.json`
file with a matching `case_id`, event windows, coverage, negative intervals and assertions.
Draft files must set `reviewed: false`; omission defaults to reviewed, so authors must not
turn observed output into truth by merely saving it.

Matching is one-to-one and order-aware. Character slots retain order; supported unordered
card lists retain multiplicity. Differences distinguish missing/extra events, wrong identity,
duplicates, order violations, early/late emissions and events inside negative intervals.
Only reviewed types and intervals are scored, and coverage must fit processed video time.

A justified `xfail` marks an assertion defect: failure becomes `XFAIL`, success `XPASS`.
Unreviewed cases stay `OBSERVED`; execution faults remain `ERROR`. Aggregate exit precedence
is error 2, failure 1, incomplete evidence 3, then success 0. `XPASS` is reported prominently
but currently does not itself make the exit code nonzero. Maintainers review it separately.

`compare` evaluates one selected recorded case against an expectation file, preserves the
other results and writes a new report. It does not replay media or edit the pack.
`apply-review` validates a viewer-exported `review-draft.json` batch, writes approved/xfail
inline `expect` entries into `cases/*.json` preserving key order, writes reviewed video
timelines to `expected/<case-id>.json`, and re-validates the pack (`--dry-run` previews without writing).

## 7. Two-tier automation and benchmarking

| Tier | Invocation | Intended use |
| --- | --- | --- |
| 1 | `run --suite fast` | 162 audit/image cases, source art included, zero videos |
| 2 | `run --suite videos --benchmark` or `run --suite all --benchmark` | Full regression and latency runs where private media is available |

This is a CLI integration model for future CI/CD, not an installed hosted workflow. Current
observational cases cause exit 3; automation must distinguish incomplete truth from execution
errors and must not describe the corpus as fully correctness-approved.

`--benchmark [--repeat N]` detaches observers. Each repeat starts fresh case state while
reusing the process database. Reported metrics are medians of iteration summaries, with
iteration statuses/timings included only for repeated runs. Decode, conversion and backend
timing are separate; backend state buckets use the state before processing the frame:
GameNotStarted, StartingHand, ActionPhase and NatureAndWisdom.

Metrics include samples, total, mean, p50, p95, p99 and maximum milliseconds, estimated
`max_fps = 1000 / mean_ms`, and percentages above 16.67ms, 20ms, 33.33ms (30 FPS) and 50ms (20 FPS). They exclude capture,
IPC and WPF. `perf-compare --base DIR --target DIR` reports matching-case aggregate and
per-state latency deltas. Hold inputs, profiles, sampling, jobs and machine conditions fixed;
the command reports differences rather than automatically applying regression limits.

## 8. Compact reports and offline viewer

Each execution writes a unique `report.json` under `agent/temp/backend-tests/runs/`.
Visualization adds one HTML file from the tracked template, collects passive overlays,
and embeds catalogs once per database. Search regions are deduplicated; frames reference
them by index and contain dynamic boxes and rounded backend `ms`. Reports retain timing
summaries without a redundant top-level per-frame timing array. Single runs omit repeated
timing/status copies. File URIs escape spaces and non-ASCII filenames; JSON embedding
escapes HTML-sensitive characters. Only `--open` requests the default browser.

The viewer's strict CSP permits only local/blob media and inline script/style; network,
external fonts, servers and media copying are unnecessary. Missing files or unsupported
codecs expose a local reconnect picker. Database views include integrity, family summaries,
paginated named close pairs and source-art results. Images show named observations and
overlays; raw JSON and box details are lazy/collapsible.

Global preferences survive case switches and use guarded local storage. The viewer uses a
full-viewport (`100vh`) three-pane workbench with draggable splitters and unified clickable
highlight toggles: Target Regions start OFF (dashed yellow), Detections start ON (solid blue),
Rejected start OFF (solid red), and Event HUD starts ON. Media auto-fits with contain scaling,
matched by centered SVG aspect-ratio preservation and constant screen-pixel labels. A reusable
per-box inspector (shared by single-image `Observation` and video `Boxes` tabs) offers full-row
highlight toggles, hover spotlight/peek, and `Solo` isolation.

Video synchronization binary-searches processed frames, uses effective sampling rate and
sample-and-hold tolerance across skipped source frames, and clears genuinely missing/outside
coverage. Rendering is memoized by selected case, frame index and preferences. The HUD shows
up to four events in the last 1.5 seconds, with a 2ms forward tolerance, on separate lines.
An interactive ribbon combines state bands, reviewed/negative coverage, clickable event pins,
and a toggleable latency sparkline sharing one continuous playhead. A unified chronological feed
filters Events, Transitions, Diffs and Warnings and highlights the latest visible entry. Card
names default to `zh` (toggleable to `en`) behind an inline UI `I18N` scaffold. The Performance
view uses C#-aligned 30/20 FPS thresholds (excluding offline `database_audit` from frame budgets),
a horizontal bar chart, and a sortable/groupable table. A `Review` tab and top-bar export modal
let maintainers stage expectations offline and download `review-draft.json` for `apply-review`.

Space toggles playback, comma/period step processed frames, and brackets jump events.
Shortcuts do not intercept editable controls. Browser navigation reviews completed results;
it does not control a live backend session or establish frame-exact decoder seeking.

## 9. Remaining gates and later work

Human-review complete video truth, inspect the final full benchmark evidence and obtain
maintainer sign-off. Current execution and browser checks establish infrastructure behavior,
not semantic correctness for all recordings. URL acquisition remains optional Stage 1B;
transport/control remains [Stage 2a](../backend-message-control/design.md). Runtime database
loading versus offline building is a planned [roadmap refactor](../../backend-optimization-roadmap.md).
