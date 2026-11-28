# Backend optimization roadmap

Status: Stage 1A offline backend test pipeline, curated corpus and offline viewer are implemented, including automated browser checks. Human video ground-truth review, final full-corpus benchmark review and maintainer acceptance remain separate pending gates. Stage 2a is next on frozen recognition logic and has not started.

## Goal

Improve recognition of brief card appearances and visually similar cards while preserving low runtime cost, reliable background rejection, and reference-based card updates without model training.

## Stages and acceptance

Execute infrastructure and transport hardening on top of **current, unchanged recognition logic** first so behavioral parity can be verified cleanly before modifying recognition behavior or adding features.

| Order | Change | Goal | Exit evidence |
| --- | --- | --- | --- |
| 1A | [Core backend test pipeline](changes/backend-test-pipeline/proposal.md) | Make existing behavior reproducible and improvements measurable on local inputs | Four core case kinds (`database_audit`, `card_crop`, `frame_observation`, local `video`), grouped private packs, cached in-process execution with optional persistent workers, deterministic replay, explicit review status, two-tier CI and unchanged recognition logic |
| 2a | [Messaging, lifecycle & frontend control](changes/backend-message-control/proposal.md) | Establish reliable Python/C#/WPF/OB transport, unified session control, and isolated consumer tests on frozen recognition logic | Measured full-path latency, readiness/framing/UTF-8 fixes, bounded queues, `Configuration.cs` test-root isolation, fixed C# UI/OB defects, compatible consumers, and verified behavioral parity |
| 2 | Backend correctness fixes | Remove reproduced Python state/filter/event defects before broader algorithm changes | Focused regression checks (including `CardBack` skip in `StartingHand`, `OpCharacters` completion-order drop, sticky `is_strict`, WeMeet `OnResize`, and `CardFlow` weak votes) and preserved reviewed behavior; separate small changes |
| 3 | Localization | Reduce crop and pixel-shift errors | Better alignment and downstream recognition across held-out layouts within the runtime budget (preserving C# `RegionUtils` compatibility) |
| 4 | Recognition | Distinguish similar cards without accepting backgrounds | Better identity/event results (validated on current-version Transfiguration & circular talent captures), maintained short-burst recall, and acceptable latency |
| 5 | Event aggregation and update maintenance | Handle brief evidence and future card additions reliably | Time/quality-aware aggregation, turn-transition buffering, VS-window decoupling, sequence/duplicate/peak-load checks, and automated update regression reports |
| 1B *(optional)* | Cached URL video preparation (deferred add-on) | Acquire remote URL video intervals through a validated cache when local recordings are insufficient | Cache-first offline replay, source/clip timestamp validation, and mocked acquisition checks |

Runtime cost and negative/background cases are acceptance dimensions at every stage. Heavy local features, learned models, a wholesale Python `asyncio` rewrite, and an MCP wrapper are optional later research, not dependencies of this roadmap.

## Why this stage order

- **Stage 1A first:** Eight curated raw recordings and 161 curated images have moved from `temp/` into flat ignored `cards/testcases/media/`, registered by 171 cases in four grouped manifests. Deferring remote URL downloading (`yt-dlp`/`ffmpeg` cache) to optional Stage 1B and removing a throwaway Stage 1 worker-control protocol unlocks Stage 2a and Stage 2 much sooner.
- **Stage 2a right after Stage 1A (on frozen recognition logic):** Hardening IPC, lifecycle, and C#/OB consumers while recognition behavior is unchanged provides clean parity attribution and yields a single unified control protocol instead of maintaining two separate protocols across Stage 1 and Stage 2a.
- **Stages 3–5 remain decoupled from optional Stage 2a extensions:** Localization and recognition experiments run through Stage 1A's offline replay pipeline and never wait for optional MCP or `asyncio` work.

## Scope boundary: release and CI/CD automation

Agent-controlled build, card-update, packaging, and publish CI/CD workflows (see [release.md](../release.md)) are a **separate track** outside this backend optimization roadmap. Keeping release automation independent prevents version-update releases from blocking recognition work and vice versa.

The single integration point between the two tracks is Stage 1A's CLI (`run_pipeline.py`): future release/update automation can consume structured JSON and documented exit codes. Tier 1 uses `run --suite fast` (audit, dynamic source-art checks and curated frames/crops, zero videos; under-five-second target). Tier 2 uses `run --suite videos` or `run --suite all`, plus `--benchmark [--repeat N]`, wherever private media is available. Unreviewed cases remain `OBSERVED` (exit 3), so corpus execution is not yet a blanket correctness gate. These are integration contracts, not an installed hosted CI workflow.

## Replay versus live integration

Stage 1A has one `video` case kind for finite local recorded media. Full recordings and selected intervals are configurations of that type, with independent initialization, processing/warm-up range, and evaluation coverage. A natural full-recording configuration starts from `GameNotStarted` and exercises state transitions through the supplied recording. Neither configuration attaches to a live game window or includes capture, production IPC, or the C# UI. Processing a whole file does not imply fully reviewed coverage, and a recording ending early does not imply a `GameOver` event.

Stage 2a owns production messaging, unified session control (`start/pause/step/resume/status/stop`), frontend/OB synchronization, and isolated consumer integration tests of the actual C# app. Live-window checks use the real capture path and complement deterministic replays; a full autonomous game-playing agent is not a committed deliverable.

## Progressive detail and change structure

- This document records direction, stage order, dependencies, and shared constraints; it is not one large implementation change.
- Each stage uses independently reviewable OpenSpec changes with its own scope, tasks, and acceptance evidence. Split a stage further when its parts can be validated and delivered independently.
- **Current detail status:** Stage 1A (`backend-test-pipeline`) is implemented and awaits human review/acceptance; Stage 2a (`backend-message-control`) has a detailed OpenSpec draft. Stages 2, 3, 4, and 5 remain directional until the preceding gates produce baseline measurements (and current-version gameplay clips for Stage 4); do not freeze untested algorithms in requirements.
- Use proposed capability deltas under each change. Sync them into the main specifications under `agent/openspec/specs/` only after implementation and acceptance.
- Update this roadmap only at milestone/gate transitions or scope changes, not on routine code commits.

## Review gates

1. Agree on scope and acceptance criteria before implementation.
2. Establish the baseline and review the evidence used to judge the change.
3. Implement only the approved scope and compare against that baseline.
4. Accept, revise, or stop the change before proceeding to dependent work.

Stage 1A establishes test infrastructure; it does not require the current algorithm to become correct on every fixture. Known failures must remain visible, with their observed baseline separated from the reviewed expected behavior.

## Constraints

- Preserve recognition logic, thresholds, default regions, database contents, event contracts and legacy debugging scripts during Stage 1A. Small inner Python testability seams are allowed: `watcher/clock.py`, `SetLogListener`, `ApplyOverride`/`ResetOverrides`, `FrameManager(db=None)` and guarded database debug output/optional fixtures. These seams also support upcoming Stage 2a messaging tests.
- Track pipeline code, executable contract validation, templates, and examples under `src/LumiTracker.Watcher/watcher/test/` in the LumiTracker repository. Keep real cases/configuration out of that repository. Prefer `cards/testcases/` for private packs: version portable text metadata in the independent `cards` repository, ignore new test media and machine-local overrides via the single root `cards/.gitignore`, and keep generated runs under `agent/temp/`. No fixed case filenames or machine paths in the runner.
- Keep case management independent from code changes. Adding or removing private cases must not require editing Python.
- Script all deterministic pipeline rules. Agent judgement is not a runtime dependency or an acceptance oracle.
- Keep only Markdown specs, designs, and documentation in Git under `agent/openspec/`; keep generated HTML reports, run results, and temporary scratch files under `agent/temp/`.

## Evidence informing Stage 1A and later stages

Local exploration demonstrated video-to-Python-event replay without editing production code. Historical VS geometry comes from commit `732d250`; the final corpus uses pre-5.2 geometry for seven recordings and current geometry for `!test3.mp4`. Therefore, layout is fixture metadata, not a global rollback. Repeated replay produced identical event timestamps and state transitions. These findings establish feasibility, not approved event ground truth.

Code audit additionally confirmed production defects relevant to Stage 2 and Stage 2a (including early Round 1 skipping `CardBack` capture in `states/starting_hand.py:31`, `TrackedCards.Add(card_ids)` leaking untracked cards into OB in `DeckWindowViewModel.cs:216`, blocking `MessageBox.Show` on the stderr reader thread in `StartViewModel.cs:317`, `InitialDeck` send-order racing in `GameWatcher.cs` / `DeckWindowViewModel.cs`, and `static readonly` user-data paths in `Configuration.cs`). Existing full recordings are historical 2024 captures containing no Transfiguration cards; collecting 2–3 short current-version clips is a prerequisite before Stage 4 calibration.

The exploratory scripts and reports under `agent/temp/` are not permanent dependencies of the runner. Stage 1A must remain usable when those files are removed.


## Stage 1A implementation baseline

Execution is in-process by default, reusing a cached `Database` with fresh case state;
`--jobs N` adds a persistent process pool. Packs (`schema_version: 1`) use grouped `cases/*.json` with
optional defaults, inline `expect`/`perf_budget`, shift-proof enum-name identities (`EActionCard`,
`ECharacterCard`, `ECtrlType`), optional reviewed `expected/*.json` video timelines, CLI
`apply-review`, and honest `xfail`/`XPASS` handling. Canonical card IDs remain append-only without
content-digest bindings. Dynamic `source_art_check` scans relevant source assets in memory:
the local audit matched 737/737 source assets, and the 162-case fast suite (149 PASS, 8 XFAIL,
5 OBSERVED) runs in seconds.

Benchmarking detaches the observer and reports mean/p50/p95/p99/max, maximum estimated FPS,
16.67/20/33.33/50 ms over-budget percentages and per-state backend latency. `perf-compare --base DIR
--target DIR` compares saved runs. Measurements exclude capture, IPC and UI latency.

The single-file offline viewer embeds catalogs and deduplicated search regions. It provides
a 100vh three-pane workbench, sample-and-hold video overlays, unified clickable highlight
controls (Target Regions OFF by default) and per-box inspector, synced state/event timeline and
latency sparkline, filterable chronological feed, multi-event HUD, C#-aligned 30/20 FPS
performance dashboard, and offline Review/Export drafting. Media remains local and ignored;
only clean text manifests are tracked in the private corpus.

## Planned maintenance: database runtime / offline-update decoupling

Alongside Stage 2 maintenance, separate read-only runtime `.ann` / `db.json` loading from
offline database generation. `watcher/database.py` currently mixes both responsibilities,
including `_UpdateControls`, `_UpdateActionCards` and legacy hardcoded `temp/` debug snippets.
Move building and diagnostic export into explicit offline tooling and remove hardcoded debug
paths. Preserve runtime loading APIs, generated data formats and recognition behavior; verify
loading parity and the card-update workflow independently. Stage 1A only guards optional
debug output/fixtures: this architectural separation is planned, not already implemented.
