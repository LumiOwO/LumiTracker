# Stage 1A: Offline backend test pipeline

Status: the offline backend test pipeline implementation, curated corpus and offline viewer are complete. Automated
infrastructure checks and local replay evidence are available. Human review of complete
video event ground truth and maintainer sign-off remain open; subsequent infrastructure
milestones (M1–M6 and Milestones A/B) have been implemented on frozen recognition logic.

## Why

Recognition changes need repeatable local inputs, honest expectations and scoped latency
measurements. The legacy interactive scripts have hardcoded paths and stale call sites.
The offline test runner provides a maintained entry point while leaving those scripts untouched.
It establishes a shared testability foundation for upcoming messaging work on frozen
recognition behavior, followed by separately reviewed correctness and algorithm changes.

## Delivered architecture

- Small inner Python seams provide an injectable clock, structured log listener, resettable
  region overrides and reusable database injection. Production defaults, recognition logic,
  thresholds, descriptors and event payloads are unchanged.
- Cases execute in process through a persistent `BackendSession`, with one cached `Database`
  per resolved directory per process. Optional `--jobs N` uses a persistent process pool.
- Standard-library validation accepts `schema_version: 1` packs, grouped `cases/*.json`
  with optional defaults, inline `expect` and `perf_budget`, shift-proof enum-name identities
  (`EActionCard`, `ECharacterCard`, `ECtrlType`) in test expectations while keeping production
  IPC integers unchanged, separate `expected/*.json` video timelines, and CLI `apply-review`.
- Four kinds cover `database_audit`, `card_crop`, `frame_observation` and local `video`.
  The dynamic `source_art_check` extracts production descriptors in memory from all relevant
  card/control/digit assets. The current corpus matches 737/737 source assets.
- Tier 1 is `--suite fast` (162 cases): audit, source-art verification and all curated
  frames/crops, zero videos. Tier 2 is `--suite videos --benchmark` or
  `--suite all --benchmark` on machines with the ignored media corpus available.
- Benchmark runs detach observers and expose aggregate and per-state latency distributions.
  `perf-compare` compares recorded runs without replaying media.
- One offline HTML report embeds results and card-name catalogs, links original media,
  and provides a 100vh workbench with unified clickable highlight controls, reusable per-box
  inspector, sample-and-hold video synchronization, synced state/event timeline and latency
  sparkline, filterable feed, multi-event HUD, C#-aligned 30/20 FPS performance dashboard,
  and offline Review/Export drafting.

## Scope and ownership

| Location | Responsibility |
| --- | --- |
| `src/LumiTracker.Watcher/watcher/test/run_pipeline.py`, `pipeline/` | Runner, validation, adapters, checks, reusable viewer and guide |
| `watcher/clock.py`, `config.py`, `regions.py`, `frame_manager.py`, `database.py` | Narrow inner testability seams and initialization guards |
| `cards/testcases/` | Private portable text manifests, profiles, suites and reviewed expectations |
| `cards/testcases/media/` | Curated original media moved from `temp/`; ignored by root `cards/.gitignore` |
| `agent/temp/backend-tests/runs/` | Unique JSON reports and optional single-file HTML reports |

The independent cards repository contains 171 registered cases in four grouped files and
169 flat media files (161 images and eight recordings). Only text metadata is eligible for
versioning under `testcases/`. Existing source artwork elsewhere in cards is unaffected.
The corpus migration is complete; ordinary execution treats all inputs as read-only.

The inner seams restore configuration, clock, logging and regions after each case, including
errors. They do not import test tooling into the production application. Legacy scripts,
the existing changelog change and the messaging OpenSpec change are preserved.

## Deferred work and acceptance gates

- Human-review at least one complete video timeline, including identities, event ordering,
  emission windows and negative coverage. Unreviewed recordings remain `OBSERVED`.
- Keep known defects visible using justified `xfail` reasons; `XPASS` requires review.
- Obtain maintainer acceptance of the offline test pipeline infrastructure and final benchmark evidence before
  authorizing [Stage 2a messaging and control](../backend-message-control/proposal.md).
- Keep remote video acquisition in optional Stage 1B. Live capture, IPC, WPF/OB integration
  and interactive backend session control belong to Stage 2a. Arbitrary mid-match state
  seeding and recognition fixes remain later work.
- Plan runtime database loading versus offline-update decoupling separately on the roadmap;
  Stage 1A adds guards but does not undertake that refactor.

## Review navigation

- [Design and implementation boundaries](design.md)
- [Requirements and scenarios](specs/backend-test-pipeline/spec.md)
- [Completed tasks and remaining human gates](tasks.md)
- [Optimization roadmap](../../backend-optimization-roadmap.md)
- [Practical CLI guide](../../../../src/LumiTracker.Watcher/watcher/test/pipeline/README.md)
