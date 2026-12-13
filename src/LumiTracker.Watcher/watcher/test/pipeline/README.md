# Offline backend test pipeline

Replay local fixtures against production Python recognition without a game window. The runner
uses canonical source imports, a cached `Database` per process and fresh case state. It does
not require the root `watcher/` junction. Recognition logic and thresholds are unchanged.

## Quick start

Run from the LumiTracker repository root using the bundled interpreter:

```powershell
.\python\python.exe -E -B .\src\LumiTracker.Watcher\watcher\test\pipeline\test_pipeline.py
$pipeline = '.\src\LumiTracker.Watcher\watcher\test\run_pipeline.py'
.\python\python.exe -E -B $pipeline doctor
.\python\python.exe -E -B $pipeline list
.\python\python.exe -E -B $pipeline validate --all
.\python\python.exe -E -B $pipeline run --suite smoke --visualization --open
.\python\python.exe -E -B $pipeline run --suite fast
.\python\python.exe -E -B $pipeline run --suite videos --benchmark --repeat 3
```

Synthetic unit tests need no private media. Fixture runs require their configured assets and
runtime database. `doctor` checks imports and reports runtime/default-pack availability;
`validate` checks selected manifests and resources without replaying recognition.

The default private pack is `cards/testcases/pack.json`. Use `--pack` to select another pack.

* L1 runs pure logic. Record enabled videos with `record-tapes --case video-bv-tuning-interval --offline`
  or select a suite, tag, or all videos. Replay with `replay-tapes` and optionally `--case`.
  Both commands accept `--jobs` and `--tape-dir` (default `agent/temp/backend-tests/tapes`).
  Recording replaces the manifest with the selected batch. Replay needs only that manifest and
  its adjacent JSONL files. It compares ordered event types and payloads without loading OpenCV.
* L2 runs `cicd/scripts/verify.ps1 -Suite fast`. It includes synthetic sensors and the
  `ci-fast` images and database audit. Use `-Jobs 1` for serial Python execution.
* L3 runs `test_logic_pipeline_v2.py --replay` for the five dual-speed videos. Use
  `--jobs`, `--pack`, and `--replay-out` to control parallelism, fixtures, and output.
  The pipeline command `run --suite multires --offline --jobs 4` covers resized images and
  videos. The `regression_14` suite selects 14 PC recordings and three resized variants.
  Cases without reviewed assertions retain the `OBSERVED` status and exit code 3.

Set `source.resize` to a positive integer pair such as `[2560, 1440]` or `[3840, 2160]`.
The runner crops the source ROI before resizing and reports the target in `media.resized_to`.
Omit the field or use `null` to keep the original crop size.

## Commands and options

Options follow their subcommand. `-h` / `--help` lists that command's arguments.

| Option | Commands | Meaning |
| --- | --- | --- |
| `--pack PATH` | `list`, `validate`, `fetch`, `run` | Select one pack file instead of the default |
| `--suite NAME` | `validate`, `fetch`, `run` | Select a file under `suites/`; defaults to the pack's default suite |
| `--case ID` | `validate`, `fetch`, `run` | Select one case |
| `--tag TAG` | `validate`, `fetch`, `run` | Select enabled cases carrying this tag |
| `--all` | `validate`, `fetch`, `run` | Select all enabled cases |
| `--media-config PATH` | `doctor`, `validate`, `fetch`, `run` | Select private local acquisition settings |
| `--offline` | `run` | Require existing local media; never download |
| `--refresh-media` | `fetch`, `run` | Re-download selected remote targets, replacing their recipe and media |
| `--observe` | `run` | Collect observations without claiming assertion passes |
| `--visualization` / `--no-visualization` | `run`, `compare` | Enable/disable HTML; runs also collect overlays when enabled |
| `--open` | `run`, `compare` | Open the generated HTML with the default app, if HTML is enabled |
| `--benchmark` | `run` | Detach the overlay observer; suppress implicit visualization |
| `--repeat N` | `run` | Positive iteration count, default 1; summarize repeated timings by median |
| `--jobs N` | `run` | Positive process count, default 1; use persistent workers above 1 |
| `--run PATH`, `--expectations PATH` | `compare` | Re-evaluate a saved run against one case's expectation file |
| `--base PATH`, `--target PATH` | `perf-compare` | Compare saved latency summaries |
| `--review PATH`, `--pack PATH`, `--dry-run` | `apply-review` | Apply a viewer-exported `review-draft.json` back into `cases/*.json` and `expected/*.json` |

The four selection switches are mutually exclusive. Without a default suite or explicit
selector, enabled cases are selected. Explicitly selecting a disabled case yields `SKIP`.
Saved-run paths accept a run directory or its `report.json`. `compare` retains other cases
and writes a new report without decoding media. It cannot recover overlays not collected
in the original run. An explicit visualization request during benchmarking can produce HTML,
but the observer remains detached; use a separate visualization run to inspect boxes.

## Pack and grouped manifests

The private corpus is text metadata in the independent `cards` repository. Its root
`cards/.gitignore` excludes `testcases/media/` and local overrides. Run artifacts belong under
`agent/temp/backend-tests/runs/`, never in the corpus. No media is copied into reports.

```text
cards/testcases/
  pack.json
  cases/             grouped audits.json, frames.json, crops.json, videos.json
  profiles/          current.json, pre52.json
  expected/          optional human-reviewed video timeline files
  suites/            smoke.json, fast.json, videos.json, all.json
  media/             ignored frames/, crops/, videos/
```

`expected/` is an optional authoring location; the current corpus has no reviewed video
timelines yet. Pack paths and named roots resolve relative to the pack directory:

```json
{
  "schema_version": 1,
  "pack_id": "local",
  "asset_roots": {"media": "media", "cards": ".."},
  "default_suite": "smoke",
  "visualization": false
}
```

Machine-local root overrides are optional. Validation is implemented in Python. Each sorted
`cases/*.json` file accepts one case, a list, or a group with shallow top-level defaults:

```json
{
  "defaults": {"kind": "frame_observation", "adapter": "digit", "tags": ["digit", "ci-fast"]},
  "cases": [{
    "case_id": "digit-outlined-7",
    "description": "Outlined seven control crop",
    "source": {"root": "media", "path": "crops/digit_image_7.png"},
    "context": {"input_mode": "crop", "digit_style": "outlined"},
    "expect": {"present": true, "identity": 17}
  }]
}
```

Case IDs must be unique. Cases need `case_id`, `description`, `kind`, `adapter`, and a source
except for audits. The example illustrates the contract; use actual corpus paths when editing.
Outlined digit identities use the runtime template index (17 for outlined seven).

| Kind | Adapter and configuration |
| --- | --- |
| `database_audit` | `database`; `audit.families`, `cutoff`, `source_art_check` |
| `card_crop` | `action`, `character`; optional `context.side` (`my` / `op`) |
| `frame_observation` | `frame_all`, `center_cards`, `round`, `digit`, `game_start`, `game_over`, `game_phase`, `control`, `inline_control`, `characters`, `card_back`, `card_played` |
| `video` | `frame_manager`; replay full recordings or bounded intervals |

The dynamic source-art audit extracts descriptors in memory and compares them to runtime
data, replacing static per-card fixtures. The current dataset matches 737/737 assets in about
3-4 seconds. It also checks integrity and close pairs across five recognition families.
Canonical card IDs are append-only; expectations need no content digests or database bindings.
In test expectations (`expect` and video event `payload`), `identity`, `card_id`, `cards`, and
`starting_hand` accept stable enum member names (`EActionCard`, `ECharacterCard`) or semantic
control group names (such as `"CountdownToTheShow2"`, `"round"`, or `"game_start"`) so expectations never break when new
sharable cards shift numeric offsets; numeric IDs remain supported, and production IPC stays integer.

Use `context.input_mode: "crop"` for control/digit crops and `digit_style: "outlined"` for
outlined digits. Full frames require supported aspect ratios or an explicit pixel `source.roi`.
`profile: "pre52"` / `"current"` resolves under `profiles/`; a profile contains `profile_id`,
`provenance` and `regions` overrides, reset between cases. Profiles select geometry,
not historical database snapshots.

Video `replay` configuration uses decoder FPS by default, source-time CFR timestamps and
`max_hz: 50`. `start` defaults to zero; optional `end` bounds processing. An offset does not reconstruct
earlier state: start at zero to warm up. Full recordings validate decoder EOF without
inventing final events. A timestamp sidecar supports explicit source-frame timing.

Suites contain `suite_id` and `cases: ["case-id", ...]`, `tags: ["ci-fast"]`, or `all: true`.
Cases and suites can be maintained without changing Python.

## Expectations, statuses and exit codes

Inline `expect` maps observation/audit fields to equality assertions. Dotted relative fields
such as `source_art.mismatched` resolve within that case kind. Explicit `audit.`, `observation.`,
`media.` and `timing.` prefixes are supported. Assertion lists support `eq`, `min`, `max` and
`contains`. `perf_budget` supports backend `mean_ms`, `p50_ms`, `p95_ms`, `p99_ms`, `max_ms` limits.

For video ground truth, set `expectation: "expected/video-test1.json"` and author that file
with matching `case_id`, `events` (type, payload and time `window`) and `coverage` (start, end,
nonempty `types`, optional `negative`). Keep drafts explicitly `reviewed: false`: omission defaults to reviewed.
Coverage must lie within processed time. Review actual media before declaring truth; an
observed event stream is not an oracle. `xfail` records a known defect against honest expectations.

```powershell
.\python\python.exe -E -B $pipeline compare --run agent/temp/backend-tests/runs/BASE --expectations cards/testcases/expected/video-test1.json --visualization --open
```

Replace `BASE` and the expectation path with an existing report and your reviewed file.

| Status | Meaning |
| --- | --- |
| `PASS` | Reviewed checks pass |
| `FAIL` | Reviewed checks fail |
| `XFAIL` | A documented known failure persists |
| `XPASS` | A known failure unexpectedly passes; review its marker |
| `ERROR` | Configuration, input, geometry, decoder or execution error |
| `SKIP` | Disabled case or optional missing source |
| `OBSERVED` | Unreviewed output, no assertions, or explicit observation mode |

| Exit | Aggregate meaning (higher rows take precedence) |
| --- | --- |
| `2` | At least one error; also invalid CLI/configuration |
| `1` | At least one failure |
| `3` | Incomplete evidence: observed/skipped cases or empty selection |
| `0` | All results pass or are expected failures/unexpected passes |

`XPASS` currently prints a review notice and does not fail CI. Production warning/error
diagnostics are retained independently of execution status. Successful execution alone does
not certify gameplay event correctness.

## Remote video acquisition

Normal `video` cases can add an acquisition recipe while retaining their local source:

```json
{
  "case_id": "video-bv-72-match",
  "description": "7.2 match; events not reviewed",
  "kind": "video",
  "adapter": "frame_manager",
  "profile": "current",
  "tags": ["video", "remote"],
  "source": {"root": "remote_media", "path": "BV19bCgzLEbo_1080p.mp4"},
  "remote": {"url": "https://www.bilibili.com/video/BV19bCgzLEbo", "quality": "1080p"}
}
```

Declare `"remote_media": "media/remote"` in the pack's `asset_roots`. Remote destinations
must remain inside their asset root. Override only this root in ignored `pack.local.json`
if needed. Cases sharing a destination must use identical normalized recipes.

URLs must use HTTPS without embedded credentials on Bilibili (`bilibili.com`, `b23.tv`)
or YouTube (`youtube.com`, `youtu.be`), including subdomains. Standalone YouTube playlists
are rejected. `quality` accepts `720p`, `1080p` (default), `1440p`, or `best`; acquisition
prefers H.264 MP4 for the bundled OpenCV decoder. Optional `clip: {"start": 10, "end": 30}`
downloads only that interval and requires ffmpeg. Replay times then start at zero within
the clip. Without `clip`, replay times address the full video. Clipped downloads cannot
use SOCKS proxies; use an HTTP proxy or fetch the full recording.

Copy `local_config.example.json` from this directory to the ignored
`temp/backend_tests/local_config.json` and fill in settings locally. Keep the tracked
example empty. Acquisition needs yt-dlp; ffmpeg is also needed for clips and selected
formats requiring merge/remux. No extra Python package is installed by this extension.

Config selection is `--media-config` > `LUMITRACKER_TEST_CONFIG` > the default file.
Each nonempty tool/provider field overrides its environment fallback:

| Field | Environment fallback |
| --- | --- |
| `tools.yt_dlp`, `tools.ffmpeg` | `LUMITRACKER_YT_DLP`, `LUMITRACKER_FFMPEG`, then tools on `PATH` |
| Bilibili `cookies_file`, `cookies_from_browser`, `proxy` | `LUMITRACKER_BILI_COOKIES`, `LUMITRACKER_BILI_COOKIES_BROWSER`, `LUMITRACKER_BILI_PROXY` |
| YouTube `cookies_file`, `cookies_from_browser`, `proxy` | `LUMITRACKER_YT_COOKIES`, `LUMITRACKER_YT_COOKIES_BROWSER`, `LUMITRACKER_YT_PROXY` |

Relative config cookie paths resolve against the config's parent directory; relative
environment cookie paths resolve against the repository. A cookie file takes precedence
over browser extraction. The downloader receives a disposable copy so it cannot resave
the original cookie jar. Keep config, cookies, browser profiles, proxies and custom tool
paths out of tracked manifests. `doctor` exposes only availability/configured booleans
and cookie-source labels. Downloader output is captured and never forwarded to reports;
acquisition errors do not disclose private settings.

```powershell
.\python\python.exe -E -B $pipeline doctor --media-config temp/backend_tests/local_config.json
.\python\python.exe -E -B $pipeline validate --all
.\python\python.exe -E -B $pipeline fetch --case video-bv-72-match
.\python\python.exe -E -B $pipeline run --case video-bv-72-match --offline --visualization
.\python\python.exe -E -B $pipeline fetch --tag remote --refresh-media
.\python\python.exe -E -B .\src\LumiTracker.Watcher\watcher\test\pipeline\test_remote_media.py
```

`fetch` validates selected plans and acquires each unique remote destination once, returning
per-case `PASS` with `remote_media.status` (`downloaded`, `cached`, or `local`); non-remote
and disabled cases are `SKIP`. `run` performs the same main-process acquisition before
worker execution and timing. `validate` never downloads and reports `remote_cached` for
remote cases, even when files are missing. The `fast` suite remains offline with zero videos.

Existing files without a `.remote.json` sidecar are manual local drop-ins and need no
downloader or cookies. Completed sidecars must match the recipe; use `--refresh-media`
or a distinct destination after changing it. Downloads are decoded before publication,
then bracketed by atomic `complete: false` and `complete: true` sidecar writes. An interrupted
publication is re-fetched online and unavailable offline. `--offline` never downloads;
missing/incomplete media (including `--refresh-media`) becomes `ERROR` for required cases
or `SKIP` for optional suite cases. Other cases continue normally.

## Benchmarking and comparison

```powershell
.\python\python.exe -E -B $pipeline run --suite videos --benchmark --repeat 3
# After a change, run the same command and compare the two saved directories.
.\python\python.exe -E -B $pipeline perf-compare --base agent/temp/backend-tests/runs/BASE --target agent/temp/backend-tests/runs/TARGET
```

Use identical media, database, profiles, interpreter and worker count. Default `--jobs 1`
avoids inter-worker contention. Workers cache a database but reset case state; repeated runs
summarize each metric by the median of iteration summaries, not pooled frame samples.
`repeat_timings` and `repeat_statuses` are emitted only for multiple iterations.

Timing separates decode, conversion and backend work. Backend samples are also grouped by
the state before processing: `GameNotStarted`, `StartingHand`, `ActionPhase`, `NatureAndWisdom`.
Metrics include sample count, mean, p50, p95, p99, maximum, `max_fps` (1000 / mean ms),
`low_1pct_ms` (mean of the slowest 1% of samples), `low_1pct_fps` (1000 / that mean), and
percentages above 16.67 ms and 20 ms. The case table in `viewer.html` shows `1% Low FPS` and
`<60fps %` (samples over 16.67 ms). Capture, IPC and WPF latency are excluded. The comparison
prints absolute/percentage deltas for matching cases and states; it does not impose a
regression gate. Use reviewed `perf_budget` limits when a gate is required.

## Offline HTML viewer

`report.json` always contains structured results. Visualization adds one readable, self-contained
`report.html`, embedded catalogs for card names, deduplicated search regions and per-frame
`ms`. Original media uses escaped file URIs; a hidden reconnect picker appears only if a media
path fails to load (and remains available in the `Info` tab). There are no external fonts,
servers or copied media, and CSP blocks network access.

The viewer uses a full-viewport (`100vh`) three-pane desktop workbench with zero outer page
scrolling and two draggable vertical splitters (double-click to reset):
- **Top bar:** `Cases` / `Performance` view toggle, summary badges, global persistent highlight
  toggle pills (**Target Regions** dashed yellow **OFF** by default, blue **Detections ON**, red
  **Rejected OFF**, **Event HUD ON**), card-name language toggle (**中文** default / **EN**,
  backed by a lightweight English-only UI `I18N` scaffold ready for future translations), and
  **`Review (N)`** export button for staging/exporting human-reviewed expectations offline.
- **Left pane:** Search box plus `Kind`, `Status`, and `Adapter` dropdown filters, live counts,
  and an independently scrollable case list that preserves scroll position on selection.
- **Center stage:** Auto-fitting video/image stage with aligned SVG overlays (`object-fit: contain`
  + `preserveAspectRatio="xMidYMid meet"` + constant 13px screen labels), sample-and-hold sync
  (no skipped-frame flicker), stacked multi-event HUD, clean external playback controls
  (play/pause, frame/event stepping, `0.25x–2x` speed, mute, Theater mode, and true Fullscreen
  keeping overlays/HUD visible), a three-lane state/event timeline (`Match/Round`, `My`,
  `Op/Diff/Warn`), and a toggleable per-frame latency sparkline sharing one continuous playhead.
- **Right inspector:** Reusable interactive **Boxes** inspector (full-row clickable highlight
  toggles, `All`/`None`, hover-to-spotlight/peek, and right-side `Solo` isolation) shared by both
  single-image `Observation` and video `Boxes` tabs, alongside video `Events` (auto-scrolling
  chronological feed), audit `Close Pairs` (searchable paginated table), `Timing` (per-frame
  latency diagram with a `16.67 ms (60 FPS)` reference line and `33.3ms` / 30 FPS and `50.0ms` / 20 FPS thresholds, clickable
  Top 10 latency peaks, and per-state tables), **`Review`** (stage `Approve` / `Approve & Next` /
  `Mark XFail` drafts with editable inline `expect` or video event/coverage builders), and `Info`
  (metadata, manual file reconnect, lazy box/raw JSON).
- **Applying reviewed expectations:** Click **`Review (N)`** in the top bar to download
  `review-draft.json`, then apply it cleanly to `cards/testcases/` (preserving JSON key order for
  minimal diffs):
  ```powershell
  .\python\python.exe -E -B $pipeline apply-review --review review-draft.json --dry-run
  .\python\python.exe -E -B $pipeline apply-review --review review-draft.json
  ```
- **Performance view:** Measurement-mode banner, KPI cards, horizontal bar comparison chart
  (zero overlapping labels, explicit legend, defaulting to `Videos`), and a clickable-column
  sortable table grouped by `Kind` / `Adapter` / `Flat` (offline `database_audit` excluded from
  real-time frame-budget warnings).

| Key | Action |
| --- | --- |
| `Space` | Play/pause video |
| `,` / `.` | Previous/next processed frame |
| `[` / `]` | Previous/next event |
| `T` | Toggle Theater mode (hide sidebars) |
| `F` | Toggle Fullscreen stage (with overlays & HUD) |
| `Alt+↑` / `Alt+↓` | Previous/next visible case |

Shortcuts are disabled while typing in inputs/selects. Human event review and maintainer
acceptance remain separate gates; see the [OpenSpec tasks](../../../../../agent/openspec/changes/archive/2026-12-13-backend-test-pipeline/tasks.md).
