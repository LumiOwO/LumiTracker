# Logic Pipeline v2 implementation verification

Implemented the five phases: v2 text/HUD templates, guarded card-flow recognition,
live tuning, hand-state/event plumbing, and five semantic deck zones with shared
water-filling layout. No commits or pushes were made.

## Verification commands and results

Commands run from the assigned worktree:

```powershell
python\python.exe -E -B cicd/card_studio/build_database.py --cards-dir cards --assets-dir assets --repo-root .
python\python.exe -E -B cicd/card_studio/build_database.py --cards-dir cards --assets-dir agent/temp/logic-db-cold-a/assets --repo-root agent/temp/logic-db-cold-a/repo
python\python.exe -E -B cicd/card_studio/build_database.py --cards-dir cards --assets-dir agent/temp/logic-db-cold-b/assets --repo-root agent/temp/logic-db-cold-b/repo
powershell -NoProfile -ExecutionPolicy Bypass -File cicd\scripts\verify.ps1 -Suite fast
python\python.exe -E -B src/LumiTracker.Watcher/watcher/test/run_pipeline.py run --suite all --benchmark
python\python.exe -E -B src/LumiTracker.Watcher/watcher/test/test_logic_pipeline_v2.py --replay
python\python.exe -E -B agent/temp/replay_probe.py bvfull
python\python.exe -E -B agent/temp/verify_full_tuning.py
python\python.exe -E -B agent/temp/bench_idle.py
```

The database command reported `Database Updated.`. Both isolated cold builds and
the checked-in destinations have identical hashes:

| Artifact | SHA-256 |
| --- | --- |
| db.json | `07A6FC15C2B8F7575218ECE503F0781C4EDC83473863852B0A11997D5710A965` |
| templates.npz | `9DA5244DB11C6B1CFA60FDF9DC1AA8AB40FBCE9EB4B08D28D36257520C56E5C7` |

The fast gate reported `Milestone verification: PASS`: Debug/Release x64 MSBuild,
191 isolated xUnit tests (including enum parity and resource URI boundaries),
Main/OB resource smoke checks, Python suites, and CICD suites passed.
`validate --all` reported 172 PASS. Stage 1A fast reported 157 PASS, 5 OBSERVED,
0 FAIL/ERROR (exit 3 denotes observational cases and is accepted by verify.ps1).

The optional replay suite reported `Ran 20 tests in 400.045s`, `OK`. Its video
assertions cover !test0, !test1, !test2, !test3 and BV 0..80s at both 1x and 2x:
identical gameplay payload sequences, all four CardFlow classes, OpPlayed at
62..64s, NatureAndWisdom recovery, and zero tuning events in !test0..3.

The full BV assertion reported `Full BV tuning: PASS`: all 19,578 frames decoded,
natural EOF validated at 652.5667s, exactly one tuned discard at 68.5333s with
card ID 44 (神性之陨), and no extra tuned events.

Warm idle microbenchmarks (milliseconds/frame; 10,000 BoardGuard ticks and 1,800
tuning ticks at a 60 Hz virtual clock, with no recognition calls):

| Resolution | BoardGuard | Tuning, amortized |
| --- | ---: | ---: |
| 1920x1080 | 0.00442 | 0.01039 |
| 2560x1440 | 0.00417 | 0.01205 |
| 3840x2160 | 0.00429 | 0.01180 |

Final all-suite benchmark summary: **158 PASS, 14 OBSERVED, 0 FAIL/ERROR**,
exit 3. All three OpenCV frame-count mismatches now pass corroborated EOF
validation. Report: `agent/temp/backend-tests/runs/20261210T203143-local-0f8e48dfd2/report.json`.

Verification artifacts (all ignored and local to this worktree):

- `agent/temp/verify-fast-final.log`
- `agent/temp/logic-replays-final.log`
- `agent/temp/logic-pipeline-v2-replays/` (ten replay JSON results)
- `agent/temp/stage1-all-benchmark-final.log`
- `agent/temp/bv-full-final.log` and `agent/temp/full-tuning-check.log`
- `agent/temp/idle-benchmark-final.json` and `agent/temp/db-sha256.json`
- Stage 1A fast: `agent/temp/backend-tests/runs/20261210T202903-local-e6fdb7ab6c/report.json`


## Implementation details and limits

- The spec's 16:10 BoardLuminance width 0.070 overlaps the actual OpPlayed region
  (whose left edge is 0.7215). Width 0.060 preserves the required zero overlap;
  all five ratios are checked against actual region geometry.
- Center departure matching includes bounded scale/rotation variants for partial,
  sideways deck backs and shrinking down-glide animations. Digit matching also
  tolerates horizontal rasterization differences; acceptance thresholds remain
  unchanged. These changes are covered by static cases and real-video replays.
- Confirmed MyPlayed re-anchors the 0.10-second preview sampler without clearing
  its ring. This avoids sampling the play animation and preserves duplicate-card
  play/tune previews at 2x. Card recognition still occurs only after dice confirmation.
- Preview/dice resizing happens before removing BGRA alpha, avoiding implicit
  full-crop copies. Fixed-output bilinear resizing keeps idle work bounded.
- OpenCV overestimates three fixture frame counts using the longer audio track.
  Only on an EOF mismatch, Stage 1A consults ffprobe video-stream nb_frames.
  Without corroborating metadata it retains the original failure; malformed or
  truncated streams are not silently accepted. ffprobe is optional for other cases.
- Four existing Card Studio tests expected obsolete English diagnostics or allowed
  pending token candidates. Their fixtures/assertions now match the current
  localized validation and explicit defer policy; production Studio behavior is unchanged.
- OBSERVED means no reviewed complete expectation exists, not an assertion pass.
  Concurrent replay workloads make benchmark timings unsuitable for a performance
  regression claim against another worktree. No live-game or installer acceptance
  is claimed.
- The existing staged cards crops.json/frames.json edits and untracked chevron
  source were preserved. Runtime images are junctioned outside this worktree and
  were only read; database builds omitted --images. Launcher and enum members were
  not edited. Core/tests retain their non-WPF reference boundaries.

## Modified and created files

- `assets/database/db.json`
- `assets/database/templates.npz`
- `cicd/card_studio/build_database.py`
- `cicd/scripts/verify.ps1`
- `src/LumiTracker.Config/Lang.Designer.cs`
- `src/LumiTracker.Config/Lang.ja-JP.resx`
- `src/LumiTracker.Config/Lang.resx`
- `src/LumiTracker.Config/Lang.zh-HANS.resx`
- `src/LumiTracker.Core/State/MatchSessionState.cs`
- `src/LumiTracker.UI/Controls/DeckWindowCardListTab.xaml`
- `src/LumiTracker.UI/Controls/DeckWindowCardListTab.xaml.cs`
- `src/LumiTracker.UI/Controls/DeckWindowExpandableHeader.xaml`
- `src/LumiTracker.UI/Controls/DeckWindowExpandableHeader.xaml.cs`
- `src/LumiTracker.UI/Helpers/Converters/SizeConverters.cs`
- `src/LumiTracker.UI/Models/CardList.cs`
- `src/LumiTracker.UI/ResourceSmoke.cs`
- `src/LumiTracker.UI/ViewModels/Windows/DeckWindowViewModel.cs`
- `src/LumiTracker.Watcher/GameEventHook.cs`
- `src/LumiTracker.Watcher/watcher/cv_recognition.py`
- `src/LumiTracker.Watcher/watcher/db/runtime.py`
- `src/LumiTracker.Watcher/watcher/engine/frame_manager.py`
- `src/LumiTracker.Watcher/watcher/engine/task_registry.py`
- `src/LumiTracker.Watcher/watcher/regions.py`
- `src/LumiTracker.Watcher/watcher/states/action_phase.py`
- `src/LumiTracker.Watcher/watcher/states/nature_and_wisdom.py`
- `src/LumiTracker.Watcher/watcher/stream_filter.py`
- `src/LumiTracker.Watcher/watcher/tasks/card_back.py`
- `src/LumiTracker.Watcher/watcher/tasks/card_flow.py`
- `src/LumiTracker.Watcher/watcher/tasks/card_select.py`
- `src/LumiTracker.Watcher/watcher/tasks/game_over.py`
- `src/LumiTracker.Watcher/watcher/tasks/game_phase.py`
- `src/LumiTracker.Watcher/watcher/tasks/game_start.py`
- `src/LumiTracker.Watcher/watcher/tasks/round.py`
- `src/LumiTracker.Watcher/watcher/test/fixtures/m5_event_payloads.json`
- `src/LumiTracker.Watcher/watcher/test/pipeline/backend.py`
- `src/LumiTracker.Watcher/watcher/test/pipeline/sources.py`
- `src/LumiTracker.Watcher/watcher/test/pipeline/test_pipeline.py`
- `src/LumiTracker.Watcher/watcher/test/test_card_scripts.py`
- `src/LumiTracker.Watcher/watcher/test/test_center_layout.py`
- `src/LumiTracker.Watcher/watcher/test/test_cv_tasks.py`
- `src/LumiTracker.Watcher/watcher/test/test_database_builder.py`
- `src/LumiTracker.Watcher/watcher/test/test_m5_config_events.py`
- `src/LumiTracker.Watcher/watcher/test/test_runtime.py`
- `src/LumiTracker.Watcher/watcher/test/test_stage2_correctness.py`
- `src/LumiTracker.Watcher/watcher/test/test_stream_filter.py`
- `src/LumiTracker.Core/Layout/ExpandableListLayout.cs`
- `src/LumiTracker.Watcher/watcher/engine/board_guard.py`
- `src/LumiTracker.Watcher/watcher/tasks/elemental_tuning.py`
- `src/LumiTracker.Watcher/watcher/test/test_logic_pipeline_v2.py`
- `src/LumiTracker.Watcher/watcher/text_cv.py`
- `tests/LumiTracker.Tests/LogicPipelineV2Tests.cs`
- `agent/openspec/changes/logic-pipeline-v2/tasks.md`
- `agent/openspec/changes/logic-pipeline-v2/verification.md`

The independent, ignored cards repository also contains these task changes:

- `cards/testcases/cases/videos.json`
- `cards/testcases/expected/video-bv-tuning-interval.json`

The pre-existing proposal.md, design.md and spec.md remain unchanged. Disposable
scripts, logs, replay JSON and benchmark reports are under agent/temp/.
