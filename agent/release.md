# Release Pipeline: Current State

This guide records the repository and maintainer-confirmed workflow, human checks, and automation boundaries. Start with [the working guide](README.md) and [the card-update guide](card-update.md).

The pipeline consists of separately invoked scripts, Card Studio actions, and build targets. Live dataset/Eagle/release writes remain explicitly maintainer-authorized checkpoints.

## Pipeline and Responsibilities

"Scripted" means implemented but still invoked and checked by an operator. Human judgment is distinct from execution work that is manual only because automation is absent.

| Stage | Already scripted | Human work / current boundary |
| --- | --- | --- |
| 1. Fetch new cards | Multi-source fetch via `cicd/card_studio/` (Yatta trilingual catalogs/details + effect summaries, Card Square avatars/cards, OBC art/token candidates, Miyoushe announcement excerpts) and existing-card cost/element/name diffs | Review completeness, source health, and non-CSV balance/text changes |
| 2. Complete inputs | Card Studio (`cicd/card_studio.bat`) three-stage UI (`temp/card_studio/updates/<version>/batch.json`), offline share-code decoder/encoder, token triage, visual drag-crop preview, and optional Agent `review_hints.json` | Confirm share IDs, translations, types/costs, talent ownership, token triage, crop positions, and artifact ordering; supply missing art if any source degrades |
| 3. Update private dataset | Dry-run preview, transactional apply, CSV/PNG/reference validation, ID assignment, QQ Docs TSV export, and pure-file rollback (`↩ 撤销本次写入` / `cli rollback`, zero Git calls) | Review the separate `cards/` changes and manage `cards/` Git history manually |
| 3a. Synchronize workbook | Scripted 5-sheet CSV-first Tencent Docs MCP sync (`cicd/card_studio/qq_docs.py`, `cli qq-sync`, Card Studio Stage 3) + isolated `verify-workbook` 6/6 zero-diff check that atomically replaces the local clean `.xlsx` copy; manual TSV + `.xlsx` upload remains available as fallback | Configure local QQ Docs credentials (Settings popover or env vars), review diff/conflicts, authorize live sync, and review `cards/` Git changes |
| 4. Generate runtime data | Template database (`db.json` with `game_version`, `templates.npz`, `DESCRIPTOR_VERSION = 3`), C#/Python enums and runtime images (`watcher.database` forwarding to `cicd/card_studio/build_database.py`) | Check generated results; generation success does not establish recognition accuracy |
| 5. Prepare app release | Version, beta and patch fields are supported by build properties | Choose version/channel, prepare release notes and any necessary behavior changes |
| 6. Build and test | No-IDE VS 2022 MSBuild (`cicd/build_release.bat`), `cicd/scripts/verify.ps1` (Debug/Release x64 build, isolated xUnit, resource smoke, Python suites, Stage 1A) | Check errors, card display, deck import and live recognition; live game capture remains a human check |
| 7. Publish locally | `cicd/scripts/build.ps1 -Action Publish` (and Card Studio Stage 3 packaging): clean staging with `.python-baselines/` preservation, `MSBuild /t:Publish` for Main + OB, protocol invariants (zero 3-package overlap, no test, font (`.ttf`/`.otf`), or legacy `assets/database/*.ann` leakage, single app dir), and live staged smoke probes (`LumiTracker*.exe --smoke-resources` + pruned `python.exe -B` to import `watcher.main` and `watcher.protocol.session`, create a `RuntimeContext`, call `CardDatabase.Load()` via `ctx.db.Load()`, and construct a `FrameManager`) | Check the intended version, staging contents and configuration |
| 8. Package | Update ZIPs and metadata; full mode also creates portable `.7z` and Inno Setup `Setup.exe` (auto-discovers `ISCC.exe` including Windows Uninstall registry) | Check staging selection and actual output artifacts |
| 9. Upload and announce | `cicd/scripts/publish.py` (`--dry-run` default; explicit `--execute` or Studio confirmation-gated button; `--sync-git` runs clean/ff/tag/leak preflight in dry-run and fast-forwards `master`, tags, and pushes GitHub/Gitee before uploading Packages -> HEAD verify -> GitHub stable release -> Gitee metadata -> post-cutover old ZIP prune; GitHub uses system proxy, Gitee connects directly) | Developer makes commits manually, reviews dry-run plan, confirms tag for live upload, and completes manual checklist items (Baidu Pan, Bilibili post) |
| 10. Verify distribution | The client implements update discovery, download checks and installation | Check a fresh install/portable launch and upgrade from the previous version |

### Human Review Points

- Card correctness and completeness: generated share IDs can pass structural validation while being wrong for the game. Check talent/token relationships, translations, art and crop positions. Review changes to existing cards and mechanics separately.
- Dataset synchronization: a human updates the collaborative workbook and supplies a fresh download. Compare all six re-exported tables against the reviewed CSV snapshot before proceeding; resolve concurrent edits and mismatches. An agent reports and waits at outstanding manual checkpoints.
- User-visible behavior: exercise recognition, new-card display and share-code import. Include OB when affected. Compilation and successful generation are not substitutes for these checks.
- Release decisions: the owner chooses the app version, stable/beta/hotfix channel, notes and readiness to distribute. The game version and app version are separate identifiers.
- Final acceptance: inspect distribution contents and test fresh installation and an upgrade under the current tooling.

Supplying files, editing artifact ordering, invoking commands and transferring uploads are manual execution tasks today. They are not inherently human-only decisions; further automation remains outside this documented workflow.

## Data and Version Preparation

The shared card-update engine is `cicd/card_studio/` with its browser interface in
`web/`; `python -B -m cicd.card_studio.cli` and `cicd/card_studio.bat` use the same
implementation. File-only rollback and draft reset are described in the card guide;
`git add` / `git commit` remain developer-managed, while controlled release Git sync (`cicd/card_studio/git_sync.py`, invoked via `publish.py --sync-git`) handles fast-forward `master` merge, lightweight tagging, and dual-remote push after clean working-tree preflight.

Follow [the card workflow](card-update.md) through runtime generation. The `cards/` source dataset is not public for now; it may be made public in the future. Contact the author for the source inputs needed to rebuild template databases or update/test feature-extraction algorithms. The maintainer's dataset is a nested Git repository with separate history, not a registered submodule; parent Git status does not cover it. Public guidance intentionally omits its remote address and access details. For frontend testing without the dataset, use [release resources](README.md#3-obtain-runtime-images).

The agreed version-update workflow is CSV-first: update and review CSVs, manually synchronize changes to the collaborative online Excel workbook, download it again, then export in isolation and require zero CSV differences against the reviewed pre-export snapshot. This checks synchronization, not game-data correctness, and does not require the intended version changes to disappear from Git diff. Follow [the card-update guide](card-update.md) (`verify-workbook` or Card Studio's `.xlsx` verifier).

`cards/generate.py` exports the local workbook; it does not synchronize online. The legacy `[2] update_database.bat` has been removed; it combined spreadsheet export with runtime generation and could overwrite unreconciled CSV changes. Use the explicit steps and human checkpoints in the card guide. Spreadsheet-first updating is the historical workflow; online synchronization and round-trip verification are currently supervised manual steps.

[Directory.Build.props](../Directory.Build.props) defines `VersionNumber`, `BetaNumber` and `PatchNumber`. The informational version and output directory include the base version and optional beta suffix; `PatchNumber` is assembly metadata rather than part of the output directory name. [AppVersion](../src/LumiTracker.Config/Version.cs) and [Configuration](../src/LumiTracker.Config/Configuration.cs) determine the running version.

`CHANGELOG.md` records app changes, and `cicd/scripts/publish.py` validates the trilingual `----------` release-note format during dry-run and upload. Release-note authoring and review remain manual.

## Build and Publish Without Opening Visual Studio

Use Visual Studio 2022 MSBuild after the relevant [fresh-clone setup](README.md#fresh-clone-setup). The IDE window is not required. The solution includes a C++ project, so the .NET SDK alone is not the full build toolchain. A public clone lacks installed Python packages, runtime images and card source inputs; provision the requirements for your chosen workflow and run the setup guide's checks on your own machine.

The existing solution build command, using Release for distribution, is:

```powershell
msbuild .\LumiTracker.sln /restore /m /p:Configuration=Release /p:Platform=x64
```

From a shell where `msbuild` is not on PATH, run `cicd\build_release.bat` (which invokes `cicd/scripts/build.ps1` via `vswhere` to locate VS 2022 MSBuild) or use Visual Studio Developer PowerShell directly. Launch the latest built app via `cicd\run_app.bat`. Run `cicd/scripts/verify.ps1` (or `cicd\verify_fast.bat`) for automated build, isolated xUnit, WPF resource, and Stage 1A checks; run `python -B -m cicd.scripts.publish --channel stable --dry-run` to validate package checksums, trilingual `----------` changelog, and ordered GitHub/Gitee release plan before any live upload.

For command-line publishing, the existing main project target is `Publish`, with `Configuration=Release`, `Platform=x64` and `PublishProfile=publish-x64`. The [publish profile](../src/LumiTracker/Properties/PublishProfiles/publish-x64.pubxml) is framework-dependent (`SelfContained=false`). [The main project](../src/LumiTracker/LumiTracker.csproj) then invokes `PublishOB` and `CopyFiles` to:

1. Publish OB alongside the main application in `publish/LumiTracker/LumiTrackerApp-<InformationalVersion>/`.
2. Replace staged watcher/Python/assets directories with copies from the build output.
3. Copy the shipped main/OB configs, which already contain published defaults. `publish_reset_config.py` is removed; Publish does not rewrite source or staged settings.
4. Copy launcher, INI, utility scripts and README files into the distribution layout.

For isolated staging, pass a trailing-separator `PublishDir` under `agent/temp/`; the main target forwards `PublishDir`, `Configuration`, `Platform`, `VersionNumber`, `BetaNumber`, and `PatchNumber` into OB Publish. For example:

```powershell
$staging = Join-Path $PWD 'agent/temp/publish-smoke/LumiTracker/LumiTrackerApp-1.3.15/'
msbuild LumiTracker.sln /restore /p:Configuration=Release /p:Platform=x64
msbuild src/LumiTracker/LumiTracker.csproj /t:Publish /p:Configuration=Release /p:Platform=x64 /p:VersionNumber=1.3.15 "/p:PublishDir=$staging"
```

Keep the existing native launcher toolchain available; keep the native launcher unchanged. Never stage into another worktree or modify `_shared`.

Publishing here means preparing local files, not uploading. It changes staging contents. The build output has junctions to source/runtime directories; those are not independent copies.

### Internet and Verification Limits

Offline builds/publishing require installed SDKs/toolchains, restored packages valid for the chosen configuration, and local runtime/assets. With a valid restore, omit `/restore` to avoid invoking it. Local card generation and packaging can also run without network access. Fetching API data, obtaining missing dependencies and uploading require a network connection.

The documented commands and build targets were reviewed against the project configuration. A complete fresh-environment setup, build, publish and packaging run has not yet been verified, including operation without internet access. Follow the setup guide's requirements; do not assume that dependencies or restored packages are already available on a new machine. Successful prerequisite checks establish readiness for the next step, not that the full pipeline has passed.

## Packaging Contract

[package.py](../cicd/packaging/package.py) uses tooling Python with `py7zr`, `sortedcontainers` and `tqdm`; see [tooling initialization](README.md#optional-maintenance-and-test-tools). Full packaging needs Inno Setup: discovery uses `--iscc`, then `INNO_SETUP_COMPILER`, PATH, Windows Uninstall registry (`Inno Setup 6_is1`), and standard Program Files locations, in that order. Before emitting any archive, `package.py` enforces packaging protocol invariants without hardcoding business/dependency filenames (launchable top-level executable, non-empty archives, no `watcher/test/` or `*.Tests.dll`/`xunit*.dll` leakage, pairwise disjoint `Patch`/`Assets`/`Python` paths for legacy `v1.3.14` non-overwrite extraction, and single `LumiTrackerApp-<version>` with `LumiTracker.exe` and no `Utils.bat` in full mode). When `--smoke-staged` is enabled (default in `build.ps1 -Action Publish` and the packaging `.bat` wrappers), `package.py` verifies real runtime completeness after pruning by dynamically executing every staged `LumiTracker*.exe --smoke-resources` (under an isolated temp `LUMITRACKER_DATA_ROOT`) and—when bundled Python + `watcher/` exist—running `python.exe -B` to import `watcher.main` and `watcher.protocol.session`, create a `RuntimeContext`, call `CardDatabase.Load()` via `ctx.db.Load()`, and construct a `FrameManager`. Packaging rejects leaked `.ttf` or `.otf` fonts and legacy `assets/database/*.ann` files. Missing scripts/compiler, gate/smoke failures, or compiler errors stop packaging; compiler exit codes propagate. `build.ps1 -Action Publish` runs `--prepare-staging` first, preserving valid `Package-Python-*.zip/.txt` baselines inside `publish/.python-baselines/` while removing stale artifacts. The full batch wrapper invokes normal mode; `cicd/packaging/package_patch_only.bat` passes `skip_full`.

| Artifact | Contents or purpose |
| --- | --- |
| `Package-Assets-<id>.zip` | Runtime `assets/images/`, stored relative to `assets/` |
| `Package-Python-<id>.zip` | Bundled interpreter and installed dependencies, relative to `python/` |
| `Package-Patch-<id>.zip` | Remaining versioned app files, including database/templates, watcher, configs and app binaries |
| `Package-<type>-<id>-<size>-<checksum>.txt` | Empty attachment whose filename carries package identity, ZIP byte size and ZIP MD5 checksum |
| `LumiTracker_v<version>.7z` | Full portable distribution |
| `LumiTracker_v<version>_Setup.exe` | Installer produced with [setup.iss](../cicd/packaging/setup.iss) |

Assets and Patch IDs are MD5s derived from the ordered file-content hashes; they are distinct from the ZIP checksum. New Python packages use an MD5 fingerprint of sorted relative paths and content hashes, excluding regenerable bytecode. Reusing an existing Python package preserves its original ID, including legacy IDs that counted caches. Full mode writes all three IDs into the staged `LumiTracker.ini` before making the portable archive and invoking Inno Setup. `skip_full` still processes all three update package types and metadata; it skips that INI update, the portable archive and the installer.

### Python Package Reuse

Re-run `cicd/setup_python.bat` on a clean release runtime to drop legacy `annoy` from `Package-Python`. For the first release after the backend refactor, **bump `VersionNumber` in `Directory.Build.props`** so old clients upgrade into a distinct `LumiTrackerApp-<InfoName>` directory.

The packager discovers `Package-Python-*.zip` baselines in the publish directory. Each must have exactly one matching metadata `.txt`; its recorded ZIP size and checksum are verified. Missing or invalid metadata and damaged archives stop packaging before other packages are written. With no baseline ZIPs present, an initial Python package is created.

The comparison reads the published Python files and streams meaningful ZIP entries in memory; it does not extract the baseline. Standard `__pycache__` bytecode and legacy `.pyc`/`.pyo` files are ignored only when their source exists in that same inventory. Bytecode-only modules and other runtime files remain significant. Added, removed, renamed, or changed meaningful files require a new package; only cache differences reuse the existing ZIP and metadata without recompression. The complete Python directory, including caches, remains excluded from Package-Patch. Full distributions retain the staged runtime files.

If multiple baselines have matching contents but different IDs, select the previously released package explicitly. The explicit option also supports a baseline outside the publish directory; a reused ZIP and its metadata are copied into publish without changing their bytes:

```powershell
python -B cicd/packaging/package.py publish --python-baseline 'agent/temp/baseline/Package-Python-<id>.zip'
python -B cicd/packaging/package.py publish skip_full --python-baseline 'agent/temp/baseline/Package-Python-<id>.zip'
```

Both batch wrappers forward these optional arguments and propagate failure exit codes. An explicitly selected baseline must exist and validate. If it differs meaningfully from the staged runtime, a new package is generated and the differences are reported. New Python ZIPs omit regenerable caches. Keep the baseline ZIP and matching metadata available for subsequent builds; no persistent fingerprint cache is used.

Current limitations to check:

- The packager rejects zero or ambiguous `LumiTrackerApp*` directories. Use `--version <version>` to select exactly `LumiTrackerApp-<version>`. Version parsing uses the basename, so hyphenated worktree paths are supported.
- Old artifacts can remain in `publish/`. Their presence alone does not show that the current run succeeded.
- `--repo-root` defaults to the packager's repository root and locates `cicd/packaging/setup.iss`; it is independent of the staging directory. `--python-baseline` accepts any concrete file path.
- Card-data updates restore CSV/art changes after reported Python failures; this is not recovery from process termination or power loss. Application updates restore pre-commit installation state after handled failures. Packaging checks do not replace actual installer and human upgrade/rollback acceptance.
- Offline database generation is driven by `cicd/card_studio/build_database.py` (via `watcher.database`); treat generation as a write operation affecting `assets/database/`, `assets/images/`, and generated enum files rather than a read-only test.

## Automated Release Upload and Client Expectations

`cicd/scripts/publish.py` (also wired into Card Studio Stage 3 with exact tag confirmation) enforces the client-required release order (`optional Step 0 --sync-git: clean check -> cards push -> fast-forward master -> tag -> dual GitHub/Gitee push` -> `GitHub Packages(-Beta)` ZIP upload -> `HEAD` verification + `DownloadTest` reachability check -> `GitHub` version release on stable only -> `Gitee` metadata (`prerelease=False`) + `PatchN.md` release -> post-cutover prune of superseded `Package-*.zip`). Credential lookup follows `temp/card_studio/local_credentials.json` (Settings override) > environment variables (`GITHUB_TOKEN` / `GITEE_TOKEN`) > legacy `agent/temp/release_tokens.json` > in-memory `git credential fill`. Network routing is explicit: **GitHub prioritizes the Windows system proxy**, while **Gitee forces a direct connection (`ProxyHandler({})` / `-c http.proxy= -c https.proxy=`)**. Both GitHub and Gitee stages are resumable/idempotent (cleaning failed `starter` GitHub assets and skipping already-uploaded files on rerun). The following mapping matches [UpdateService.cs](../src/LumiTracker.UI/Services/UpdateService.cs) (`Timeout.InfiniteTimeSpan` total timeout with 30 s per-read stall failover) and Core's update feed provider:

Update activation uses the verified committed INI version under the installation
lock, while separately protecting the actual running directory. A stale running
process applying a same-base hotfix must preserve the committed predecessor and
its backup INI. Legacy cross-base directory naming remains compatible; validated
package identities prevent reinstalling an identical hotfix whose INI omits the
patch suffix. Exercise these cases with packaged updates before release.

| Channel | Latest release metadata | Update ZIP location |
| --- | --- | --- |
| Stable | Gitee repository `LumiOwO/LumiTracker`, latest release API | GitHub repository `LumiOwO/LumiTracker`, release tag `Packages` |
| Beta | Gitee repository `LumiOwO/LumiTracker-Beta`, latest release API | GitHub repository `LumiOwO/LumiTracker`, release tag `Packages-Beta` |

The client reads the Gitee tag, body and metadata attachment filenames, then constructs GitHub ZIP download URLs. It always downloads Patch when performing an update; Assets and Python are downloaded when their IDs differ, otherwise their existing files are copied. Keep the metadata and corresponding ZIPs consistent. The ZIPs must be available when the metadata becomes visible to clients; the current manual upload sequence has not been independently verified.

For hotfixes, the client takes the highest `PatchN.md` attachment number on Gitee as the remote patch number, and reads its contents as patch notes. It must correspond to the build's `PatchNumber`. The packager does not generate this file. The client also uses a `DownloadTest` asset in the package release for download-route probing.

The exact hosting destinations for the full portable archive/installer and the complete manual upload procedure are not yet documented. Final verification remains manual: check release discovery/version, package downloads, fresh launch/install, previous-version upgrade and the new card behavior.

## TODO: Further Discussion Only

- Document the full-download destinations and current manual upload procedure; discuss upload automation separately.
- Discuss automating workbook synchronization and round-trip comparison while preserving human review and collaborative conflict resolution; the current CSV-first policy is documented above.
- Decide how a release records matching main-repository and private-card-repository revisions.
- Discuss end-to-end orchestration and automated release verification while retaining the human review points above.

These are unresolved topics, not implemented capabilities or commitments to change the pipeline.
