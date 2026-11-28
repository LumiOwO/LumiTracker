# Stage 1A tasks and evidence

Status: implementation and documentation are complete. The remaining unchecked items are
human acceptance work, not automatically approved by successful execution or browser tests.

## 1. Inner seams and execution

- [x] Add production-default clock injection/reset and structured log-listener hooks.
- [x] Add region ApplyOverride/ResetOverrides and FrameManager(db=None) reuse.
- [x] Guard empty database debug_dir and absent optional debug fixtures.
- [x] Keep recognition logic, thresholds, descriptors, default regions and event contracts unchanged.
- [x] Run serial cases in process with cached Database instances and fresh case state.
- [x] Support optional persistent --jobs workers; isolate global backend state per process.
- [x] Restore clocks, listeners, configuration, regions and observer hooks on success and error.
- [x] Preserve legacy watcher/test scripts and the separate messaging change.

## 2. Contracts, evaluation and reporting

- [x] Validate schema_version 1 packs and grouped case files with optional shallow defaults.
- [x] Support inline expect, perf_budget, optional video expectation files and layout profiles.
- [x] Implement explicit suite/case/tag/all selection and optional missing-input handling.
- [x] Expose all four case kinds with clear observation boundaries and source-time replay.
- [x] Audit integrity, family distances, canonical/template mappings and dynamic source-art agreement.
- [x] Compare reviewed event windows, ordered slots, multisets and positive/negative coverage.
- [x] Report PASS, FAIL, XFAIL, XPASS, ERROR, SKIP and OBSERVED with documented exit precedence.
- [x] Implement compare, benchmark/repeat summaries, per-state timing and perf-compare.
- [x] Emit compact unique reports with escaped media URIs, catalogs and optional per-frame ms.
- [x] Open reports only when --open is requested; preserve reports if browser launch fails.

## 3. Corpus and automation model

- [x] Move eight raw videos and 161 curated images flat into ignored cards/testcases/media.
- [x] Register all 169 files with zero orphan media and preserve uncurated/debug inputs.
- [x] Author four grouped manifests: one audit, 138 frame/control cases, 23 crops and nine video cases.
- [x] Preserve current/pre52 profiles and verified video/frame profile mapping; auto-detect FPS.
- [x] Support shift-proof enum-name identities (`EActionCard`, `ECharacterCard`, `ECtrlType`) in test expectations and video payloads while keeping production IPC integers unchanged.
- [x] Use one root cards/.gitignore and suites smoke, fast, videos and all.
- [x] Define Tier 1 as 162 audit/image cases with source-art checking and zero videos.
- [x] Define Tier 2 as full/video benchmark runs wherever private media is available.
- [x] Visually verify 157 static image/audit cases (149 PASS, 8 XFAIL), leaving 5 ambiguous images and 9 video timelines OBSERVED.

## 4. Offline viewer

- [x] Render all four case kinds in a 100vh three-pane workbench with resolved card names (`zh` default / `en`), source-art details and status badges.
- [x] Provide unified clickable highlight toggles with Target Regions/Rejected off by default and a shared per-box inspector (hover spotlight + Solo) for both images and videos.
- [x] Deduplicate search regions and memoize sample-and-hold video overlays with constant screen-pixel labels; serialize box details lazily.
- [x] Provide synced state/event timeline and latency sparkline sharing one playhead, filterable feed, Theater/Fullscreen modes and keyboard navigation.
- [x] Show C#-aligned 30/20 FPS Performance view (banner, KPIs, horizontal bar chart, sortable/groupable table, offline audit separated) and per-case state latency tables.
- [x] Add offline `Review` tab and `Export Review` modal generating `review-draft.json` for CLI `apply-review`.
- [x] Display up to four simultaneous/recent HUD events as separate named lines.
- [x] Retain strict offline CSP, original-media links and a hidden-until-needed local reconnect picker.

## 5. Verification and documentation

- [x] Pass all 11 synthetic Python unit tests, including cleanup, repeated sessions, enum-name resolution, `apply-review`, and report safety.
- [x] Validate all 171 configured cases and execute the local corpus with zero execution ERRORs.
- [x] Verify 737/737 source assets match and all 169 flat media files are referenced and ignored.
- [x] Exercise actual offline headless Edge rendering, box spotlight/toggles, 0px playhead sync, performance dashboard, and Review/Export round-trip.
- [x] Sync proposal, design, requirement delta, roadmap, card-update workflow and practical/private working guides to the current design.
- [x] Check updated Markdown links, whitespace, both Git statuses and protected file contents.

Latest verified local evidence: 11/11 synthetic unit tests pass (`0.73s`), `validate --all`
passes `171/171`, `--suite fast --visualization` produces `149 PASS, 8 XFAIL, 5 OBSERVED`
with `737/737` source-art matches and zero `FAIL`/`ERROR`. The 9 local video recordings remain
`OBSERVED` awaiting human event timeline review in the viewer's `Review` tab. No clean-machine
build, live capture, IPC or WPF/OB integration validation is claimed here.

## Remaining human gates

- [ ] Review at least one complete recording for event identities, slot order, emission windows,
  duplicate handling and positive/negative coverage; author the reviewed expected timeline.
- [ ] Review the current phase-detection XFAIL and any future XPASS before changing expectations.
- [ ] Have the Lead Architect run and review final full-corpus and benchmark comparisons.
- [ ] Obtain maintainer sign-off on Stage 1A and separate authorization for Stage 2a or Stage 2.

Remote acquisition, live transport/control, arbitrary state seeding, recognition fixes and
runtime/offline database decoupling remain outside this completed implementation scope.
