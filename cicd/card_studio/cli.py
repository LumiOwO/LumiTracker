"""Unified deterministic CLI for the LumiTracker card update pipeline."""

import argparse
import json
import shutil
import os
import subprocess
import sys
from pathlib import Path

from . import DEFAULT_UPDATES_ROOT, REPO_ROOT, studio_runtime_dir
from .apply import (
    PartialRecoveryError, ROLLBACK_DIR_NAME, apply_planned_writes, format_plan_report,
    plan_update, rollback_last_apply, save_rollback_snapshot, write_qq_sync_artifacts,
)
from .batch import (
    fetch_batch,
    load_batch,
    read_csv_rows,
    rescan_obc_batch,
    save_batch,
    set_workflow_flags,
)
from .eagle_sync import plan_and_sync_eagle
from .qq_docs import check_language_resx_drift, sync_qq_docs, sync_resx_to_language_csv
from .rules import check_write, normalize_batch_version
from .share_code import analyze_share_codes, apply_share_code_analysis, generate_test_deck_codes
from .verify_workbook import WORKBOOK_FILENAME, verify_workbook
from .web import ops as _ops


def _resolve_updates_dir(version, updates_dir):
    if updates_dir:
        return Path(updates_dir)
    return DEFAULT_UPDATES_ROOT / normalize_batch_version(version)


def _emit(payload, as_json=False, text_fallback=""):
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif text_fallback:
        print(text_fallback)


def cmd_fetch(args):
    norm_ver = normalize_batch_version(args.version)
    updates_dir = _resolve_updates_dir(norm_ver, args.updates_dir)
    batch = fetch_batch(
        version=norm_ver,
        cards_dir=args.cards_dir,
        updates_dir=updates_dir,
        announcement_input=args.announcement or "",
        allow_shared_write=args.allow_shared_write,
        use_cardsquare=not args.no_cardsquare,
        use_obc=not args.no_obc,
        use_announcement=not args.no_announcement,
        log_cb=None if args.json else print,
    )
    summary = {
        "ok": True,
        "version": batch["version"],
        "game_version": batch["game_version"],
        "updates_dir": str(updates_dir.resolve()),
        "characters": len(batch["characters"]),
        "actions": len(batch["actions"]),
        "token_candidates": len(batch["token_candidates"]),
        "patches": len(batch["patches"]),
        "sources_status": batch["sources_status"],
        "announcement_url": (batch.get("announcement") or {}).get("url", ""),
    }
    _emit(summary, args.json, f"Batch saved to {updates_dir / 'batch.json'}")
    return 0


def cmd_rescan_obc(args):
    norm_ver = normalize_batch_version(args.version)
    updates_dir = _resolve_updates_dir(norm_ver, args.updates_dir)
    res = rescan_obc_batch(
        version=norm_ver,
        cards_dir=args.cards_dir,
        updates_dir=updates_dir,
        allow_shared_write=args.allow_shared_write,
        log_cb=None if args.json else print,
    )
    summary = {
        "ok": True,
        "added": res["added"],
        "backfilled": res["backfilled"],
        "noise_filtered": res["noise_filtered"],
        "updates_dir": str(updates_dir.resolve()),
    }
    _emit(summary, args.json)
    return 0


def cmd_decode(args):
    updates_dir = _resolve_updates_dir(args.version, args.updates_dir)
    batch = load_batch(updates_dir)
    if batch is None:
        raise FileNotFoundError(f"batch.json not found in {updates_dir}")
    shares = read_csv_rows(Path(args.cards_dir) / "generated/share_code.csv")
    chars_csv = Path(args.cards_dir) / "generated/characters.csv"
    acts_csv = Path(args.cards_dir) / "generated/actions.csv"
    existing_chars = read_csv_rows(chars_csv) if chars_csv.is_file() else []
    existing_acts = read_csv_rows(acts_csv) if acts_csv.is_file() else []
    analysis = analyze_share_codes(
        args.codes,
        shares,
        batch.get("characters") or [],
        batch.get("actions") or [],
        existing_characters=existing_chars,
        existing_actions=existing_acts,
    )
    if args.apply_to_batch and not analysis["errors"]:
        res = apply_share_code_analysis(batch, args.codes, analysis)
        save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
        if not res["applied"]:
            analysis = {**analysis, "applied": False}
            _emit(analysis, args.json, json.dumps(analysis, ensure_ascii=False, indent=2))
            return 1
    _emit(analysis, args.json, json.dumps(analysis, ensure_ascii=False, indent=2))
    return 0 if not analysis["errors"] else 1


def cmd_encode_test(args):
    updates_dir = _resolve_updates_dir(args.version, args.updates_dir)
    batch = load_batch(updates_dir)
    if batch is None:
        raise FileNotFoundError(f"batch.json not found in {updates_dir}")
    shares = read_csv_rows(Path(args.cards_dir) / "generated/share_code.csv")
    fb_chars = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 1]
    fb_actions = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 0]
    new_chars = [int(r["share_id"]) for r in (batch.get("characters") or []) if str(r.get("share_id") or "").strip()]
    new_actions = [int(r["share_id"]) for r in (batch.get("actions") or []) if str(r.get("share_id") or "").strip()]
    decks = generate_test_deck_codes(new_chars, new_actions, fb_chars, fb_actions, key=args.key)
    payload = {"ok": True, "decks": decks}
    _emit(payload, args.json, "\n".join(f"Deck #{d['deck_index']} (key={d['key']}): {d['code']}" for d in decks))
    return 0


def cmd_apply(args):
    updates_dir = _resolve_updates_dir(args.version, args.updates_dir)
    if not args.dry_run:
        check_write(args.cards_dir, args.allow_shared_write)
        existing_batch = load_batch(updates_dir)
        if (existing_batch is not None and existing_batch["workflow_state"].get("applied")) or (updates_dir / ROLLBACK_DIR_NAME).exists():
            raise RuntimeError(
                f"Batch is already applied or has an unconsumed {ROLLBACK_DIR_NAME}/ snapshot; "
                "rollback first before re-applying."
            )
    try:
        plan = plan_update(args.cards_dir, updates_dir)
    except Exception:
        if args.dry_run:
            batch = load_batch(updates_dir)
            if batch is not None and set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True):
                save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
        raise
    report_text = format_plan_report(plan, dry_run=args.dry_run, allow_shared_write=args.allow_shared_write)
    if not args.dry_run:
        save_rollback_snapshot(updates_dir, plan, allow_shared_write=args.allow_shared_write)
        try:
            apply_planned_writes(plan, allow_shared_write=args.allow_shared_write)
        except PartialRecoveryError:
            raise
        except BaseException:
            shutil.rmtree(check_write(updates_dir / ROLLBACK_DIR_NAME, args.allow_shared_write))
            raise
        # Persist applied=True immediately after dataset commit before derived QQ export.
        batch = load_batch(updates_dir)
        if batch is not None:
            set_workflow_flags(batch, {
                "dry_run_ok": True,
                "applied": True,
                "db_built": False,
                "built": False,
                "fast_verified": False,
                "workbook_verified": False,
                "eagle_synced": False,
                "packaged": False,
            })
            save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
        write_qq_sync_artifacts(updates_dir, plan, allow_shared_write=args.allow_shared_write)
    else:
        batch = load_batch(updates_dir)
        if batch is not None:
            batch["workflow_state"]["dry_run_ok"] = True
            save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)

    payload = {
        "ok": True,
        "dry_run": args.dry_run,
        "summary": plan.summary,
        "has_artifact": plan.has_artifact,
        "writes": [
            {
                "destination": str(w.destination),
                "kind": "PNG" if w.source is not None else w.destination.suffix.lstrip(".").upper(),
                "operation": "overwrite" if w.destination.exists() else "create",
            }
            for w in plan.writes
        ],
    }
    _emit(payload, args.json, report_text)
    return 0


def cmd_rollback(args):
    result = rollback_last_apply(
        _resolve_updates_dir(args.version, args.updates_dir),
        expected_cards_dir=args.cards_dir, allow_shared_write=args.allow_shared_write,
    )
    _emit(result, args.json, f"Rollback complete: {result['restored']} restored, {result['deleted']} deleted.")
    return 0


def cmd_build_db(args):
    bundled = REPO_ROOT / "python/python.exe"
    exe = str(bundled if bundled.is_file() else sys.executable)
    cmd = [
        exe, "-E", "-B", str(REPO_ROOT / "cicd/card_studio/build_database.py"),
        "--cards-dir", str(args.cards_dir),
        "--assets-dir", str(args.assets_dir),
        "--repo-root", str(args.repo_root),
    ]
    if args.images:
        cmd.append("--images")
    if args.allow_shared_write:
        cmd.append("--allow-shared-write")
    if args.font_path:
        cmd.extend(["--font-path", str(args.font_path)])
    env = os.environ.copy()
    env.setdefault("LUMITRACKER_TOOLING_PYTHON", sys.executable)
    proc = subprocess.run(cmd, env=env, capture_output=args.json, text=True, encoding="utf-8", errors="replace")
    payload = {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout if args.json else "",
        "stderr": proc.stderr if args.json else "",
    }
    _emit(payload, args.json)
    return proc.returncode


def cmd_verify_workbook(args):
    save_target = (args.cards_dir / WORKBOOK_FILENAME) if getattr(args, "save_verified", False) else None
    result = verify_workbook(
        args.workbook,
        args.cards_dir,
        save_verified_to=save_target,
        allow_shared_write=getattr(args, "allow_shared_write", False),
    )
    if not args.json:
        print(f"Workbook verification: {'PASS (0 diff)' if result['ok'] else 'FAIL'}")
        for tbl in result.get("tables", []):
            print(f"  {tbl['table']:12s}: {tbl['status']}")
            for line in tbl.get("diff", [])[:15]:
                print("    " + line)
        if result.get("saved_local_copy"):
            print(f"Saved clean verified workbook copy to: {result.get('saved_path')}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


def cmd_qq_sync(args):
    if args.sync_resx_to_csv:
        res = sync_resx_to_language_csv(args.repo_root, args.cards_dir, allow_shared_write=args.allow_shared_write)
        _emit(res, args.json, f"Synced Lang*.resx -> language.csv (added={res['added']}, updated={res['updated']})")
        return 0
    if args.check_resx_drift:
        res = check_language_resx_drift(args.repo_root, args.cards_dir)
        text = (
            f"Lang*.resx vs language.csv: {'in sync' if res.get('in_sync') else 'drift'} "
            f"(missing={len(res.get('missing_in_csv') or [])}, diffs={len(res.get('value_diffs') or [])})"
        )
        _emit(res, args.json, text)
        return 0 if res.get("in_sync") else 1
    res = sync_qq_docs(
        cards_dir=args.cards_dir,
        repo_root=args.repo_root,
        execute=args.execute,
        update_local_xlsx=not args.no_update_local_xlsx,
        credentials_file=args.credentials_file,
        allow_shared_write=args.allow_shared_write,
        log_cb=None if args.json else print,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif not res.get("configured", True):
        print(res.get("error", "Tencent Docs credentials not configured."))
    else:
        print(
            f"QQ Docs {'SYNC' if args.execute else 'DIFF'}: ok={res.get('ok')} "
            f"appends={res.get('total_appends', 0)} updates={res.get('total_cell_updates', 0)} "
            f"insertions={res.get('total_insertions', 0)} conflicts={res.get('total_conflicts', 0)}"
        )
        if res.get("saved_local_copy"):
            print("Local workbook copy updated after 6/6 zero-diff verification.")
        if res.get("error"):
            print(f"Error: {res['error']}")
    return 0 if res.get("ok") else 1


def cmd_eagle_sync(args):
    result = plan_and_sync_eagle(args.cards_dir, execute=args.execute)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result.get("skipped"):
        print(f"Eagle sync skipped: {result['reason']}")
    else:
        mode = "EXECUTE" if args.execute else "DRY-RUN"
        print(f"Eagle sync ({mode}): total_to_add={result.get('total_to_add', 0)}, added={result.get('added', 0)}")
        for folder, info in (result.get("planned") or {}).items():
            print(f"  {folder:12s}: local={info['local_count']} eagle={info['eagle_count']} missing={len(info['to_add'])}")
    return 0 if result.get("ok") else 1


class _CliOpsCtx:
    """Minimal ops context allowing CLI run-local to reuse web/ops.py runners directly."""

    def __init__(self, repo_root, cards_dir, assets_dir, allow_shared_write=False):
        self.repo_root = Path(repo_root).resolve()
        self.cards_dir = Path(cards_dir).resolve()
        self.assets_dir = Path(assets_dir).resolve()
        self.allow_shared_write = bool(allow_shared_write)

    def find_app_dir(self, configuration="Auto"):
        return _ops.find_app_dir(self.repo_root, configuration=configuration)

    def run_subprocess_logged(self, cmd, log_fn, cwd=None, env=None, timeout=None):
        return _ops.run_subprocess_logged(cmd, log_fn, cwd=cwd or self.repo_root, env=env, timeout=timeout)


def cmd_run_local(args):
    """Run fail-fast, resumable local Stage 3 closure matching Web UI one-click pipeline."""
    norm_ver = normalize_batch_version(args.version)
    updates_dir = _resolve_updates_dir(norm_ver, args.updates_dir)
    batch = load_batch(updates_dir)
    if batch is None:
        raise FileNotFoundError(f"batch.json not found in {updates_dir}")

    check_write(args.cards_dir, args.allow_shared_write)
    ctx = _CliOpsCtx(args.repo_root, args.cards_dir, args.assets_dir, allow_shared_write=args.allow_shared_write)
    log_path = None
    if args.log_file:
        log_path = check_write(args.log_file, args.allow_shared_write)
    elif args.json:
        log_path = check_write(updates_dir / "run_local.log", args.allow_shared_write)
    log_fp = None
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fp = log_path.open("w", encoding="utf-8")

    def log_fn(line):
        text = str(line)
        if log_fp is not None:
            log_fp.write(text + "\n")
            log_fp.flush()
        if not args.json:
            print(text, flush=True)

    steps = []
    if args.build:
        step_ids = ("dry_run", "apply", "build_db", "build", "verify", "encode_test")
    else:
        step_ids = ("dry_run", "apply", "build_db", "verify", "encode_test")
    for sid in step_ids:
        steps.append({"id": sid, "status": "pending"})

    def mark(step_id, status):
        for s in steps:
            if s["id"] == step_id:
                s["status"] = status

    wf = dict(batch.get("workflow_state") or {})
    plan = None
    apply_summary = None
    verify_res = None
    decks = []
    current_step = ""

    try:
        # Step 1: Dry-run validation
        current_step = "dry_run"
        if wf.get("applied"):
            mark("dry_run", "skipped")
        else:
            mark("dry_run", "running")
            try:
                plan = plan_update(ctx.cards_dir, updates_dir)
                set_workflow_flags(batch, {"dry_run_ok": True})
                save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
                wf = dict(batch["workflow_state"])
                mark("dry_run", "done")
            except Exception:
                if set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True):
                    save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
                raise

        # Step 2: Transactional apply to cards/
        current_step = "apply"
        if wf.get("applied"):
            mark("apply", "skipped")
        else:
            mark("apply", "running")
            if (updates_dir / ROLLBACK_DIR_NAME).exists():
                raise RuntimeError(
                    f"Unconsumed {ROLLBACK_DIR_NAME}/ snapshot exists in {updates_dir}; "
                    "rollback first before re-applying."
                )
            if plan is None:
                plan = plan_update(ctx.cards_dir, updates_dir)
            save_rollback_snapshot(updates_dir, plan, allow_shared_write=args.allow_shared_write)
            try:
                apply_planned_writes(plan, allow_shared_write=args.allow_shared_write)
            except PartialRecoveryError:
                raise
            except BaseException:
                shutil.rmtree(check_write(updates_dir / ROLLBACK_DIR_NAME, args.allow_shared_write))
                raise
            set_workflow_flags(batch, {
                "dry_run_ok": True,
                "applied": True,
                "db_built": False,
                "built": False,
                "fast_verified": False,
                "workbook_verified": False,
                "eagle_synced": False,
                "packaged": False,
            })
            save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
            wf = dict(batch["workflow_state"])
            write_qq_sync_artifacts(updates_dir, plan, allow_shared_write=args.allow_shared_write)
            apply_summary = plan.summary
            mark("apply", "done")

        # Step 3: Rebuild runtime DB, templates.npz, enums, and images
        current_step = "build_db"
        if wf.get("db_built"):
            mark("build_db", "skipped")
        else:
            mark("build_db", "running")
            _ops.run_db_build(ctx, log_fn, build_images=True)
            set_workflow_flags(batch, {
                "db_built": True,
                "built": False,
                "fast_verified": False,
                "packaged": False,
            })
            save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
            wf = dict(batch["workflow_state"])
            mark("build_db", "done")

        # Step 4 (optional): Build Release x64 via VS 2022 MSBuild
        if args.build:
            current_step = "build"
            if wf.get("built"):
                mark("build", "skipped")
            else:
                mark("build", "running")
                _ops.run_msbuild(ctx, log_fn, configuration="Release")
                set_workflow_flags(batch, {"built": True})
                save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
                wf = dict(batch["workflow_state"])
                mark("build", "done")

        # Step 5: Release resource smoke (with --build) + Stage 1A fast verification
        current_step = "verify"
        if args.no_fast_verify:
            mark("verify", "skipped")
        elif args.build:
            if wf.get("fast_verified"):
                mark("verify", "skipped")
            else:
                mark("verify", "running")
                verify_res = _ops.run_release_smoke_and_fast_verify(ctx, log_fn)
                set_workflow_flags(batch, {"fast_verified": True})
                save_batch(updates_dir, batch, allow_shared_write=args.allow_shared_write)
                wf = dict(batch["workflow_state"])
                mark("verify", "done")
        else:
            mark("verify", "running")
            verify_res = _ops.run_fast_verify(ctx, log_fn)
            mark("verify", "done")

        # Step 6: Generate test deck share codes
        current_step = "encode_test"
        mark("encode_test", "running")
        shares = read_csv_rows(ctx.cards_dir / "generated/share_code.csv")
        fb_chars = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 1]
        fb_actions = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 0]
        new_chars = [int(r["share_id"]) for r in (batch.get("characters") or []) if str(r.get("share_id") or "").strip()]
        new_actions = [int(r["share_id"]) for r in (batch.get("actions") or []) if str(r.get("share_id") or "").strip()]
        if new_chars or new_actions:
            decks = generate_test_deck_codes(new_chars, new_actions, fb_chars, fb_actions, key=None)
        mark("encode_test", "done")
    except Exception as exc:
        if current_step:
            mark(current_step, "error")
        log_fn(f"[ERROR:{current_step}] {exc}")
        err_payload = {
            "ok": False,
            "version": batch.get("version") or norm_ver,
            "failed_step": current_step,
            "error": str(exc),
            "steps": steps,
            "log_file": str(log_path) if log_path is not None else "",
            "workflow_state": wf,
        }
        if args.json:
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(f"Error in step '{current_step}': {exc}", file=sys.stderr)
        return 1
    finally:
        if log_fp is not None:
            log_fp.close()

    qq_md = updates_dir / "qq_doc_sync.md"
    payload = {
        "ok": True,
        "version": batch.get("version") or norm_ver,
        "steps": steps,
        "summary": apply_summary or {"resumed": True},
        "qq_doc_sync_path": str(qq_md.resolve()) if qq_md.is_file() else "",
        "log_file": str(log_path) if log_path is not None else "",
        "decks": decks,
        "verify": verify_res,
        "workflow_state": wf,
    }
    text_lines = [
        f"run-local {payload['version']}: PASS",
        "Steps: " + ", ".join(f"{s['id']}={s['status']}" for s in steps),
    ]
    if payload["qq_doc_sync_path"]:
        text_lines.append(f"QQ sync guide: {payload['qq_doc_sync_path']}")
    for d in decks:
        text_lines.append(f"Test deck #{d['deck_index']} (key={d['key']}): {d['code']}")
    _emit(payload, args.json, "\n".join(text_lines))
    return 0


def cmd_studio(args):
    from .web.server import run_studio_server
    run_studio_server(
        cards_dir=args.cards_dir,
        assets_dir=args.assets_dir,
        updates_root=args.updates_root,
        host="127.0.0.1",
        port=args.port,
        open_browser=not args.no_browser,
        initial_version=normalize_batch_version(args.version) if args.version else "",
        logs_dir=args.logs_dir,
        instance_file=args.instance_file,
    )
    return 0


def cmd_studio_stop(args):
    from .web.instance import stop_running_instance
    repo_root = Path(args.repo_root).resolve()
    instance_file = Path(args.instance_file or studio_runtime_dir(repo_root) / "instance.json").resolve()
    res = stop_running_instance(instance_file, repo_root)
    text = res.get("message") or res.get("error") or ""
    _emit(res, args.json, text)
    return 0 if res.get("ok") else 1


def build_parser():
    parser = argparse.ArgumentParser(description="LumiTracker TCG card update pipeline CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch new cards, art, old-card diffs, and announcement.")
    p_fetch.add_argument("version", help="Batch version label (e.g. v7.3)")
    p_fetch.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_fetch.add_argument("--updates-dir", type=Path)
    p_fetch.add_argument("--announcement", default="", help="Optional Miyoushe article URL or post_id")
    p_fetch.add_argument("--no-cardsquare", action="store_true")
    p_fetch.add_argument("--no-obc", action="store_true")
    p_fetch.add_argument("--no-announcement", action="store_true")
    p_fetch.add_argument("--allow-shared-write", action="store_true")
    p_fetch.add_argument("--json", action="store_true")
    p_fetch.set_defaults(func=cmd_fetch)

    p_rescan = sub.add_parser("rescan-obc", help="Incrementally scan OBC ch234 for late-uploaded tokens.")
    p_rescan.add_argument("version", help="Batch version label")
    p_rescan.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_rescan.add_argument("--updates-dir", type=Path)
    p_rescan.add_argument("--allow-shared-write", action="store_true")
    p_rescan.add_argument("--json", action="store_true")
    p_rescan.set_defaults(func=cmd_rescan_obc)

    p_dec = sub.add_parser("decode", help="Decode in-game share code(s) and check new share_ids.")
    p_dec.add_argument("version")
    p_dec.add_argument("codes", nargs="+")
    p_dec.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_dec.add_argument("--updates-dir", type=Path)
    p_dec.add_argument("--apply-to-batch", action="store_true")
    p_dec.add_argument("--allow-shared-write", action="store_true")
    p_dec.add_argument("--json", action="store_true")
    p_dec.set_defaults(func=cmd_decode)

    p_enc = sub.add_parser("encode-test", help="Generate test share codes containing all new batch cards.")
    p_enc.add_argument("version")
    p_enc.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_enc.add_argument("--updates-dir", type=Path)
    p_enc.add_argument("--key", type=int, default=None, help="Optional fixed key 0..255 (default random)")
    p_enc.add_argument("--json", action="store_true")
    p_enc.set_defaults(func=cmd_encode_test)

    for cmd_name, force_dry in (("dry-run", True), ("apply", False)):
        p_app = sub.add_parser(cmd_name, help="Validate and dry-run/apply batch into cards directory.")
        p_app.add_argument("version")
        p_app.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
        p_app.add_argument("--updates-dir", type=Path)
        p_app.add_argument("--dry-run", action="store_true", default=force_dry)
        p_app.add_argument("--allow-shared-write", action="store_true")
        p_app.add_argument("--json", action="store_true")
        p_app.set_defaults(func=cmd_apply)

    p_rb = sub.add_parser("rollback", help="Restore files from the last apply snapshot without Git.")
    p_rb.add_argument("version")
    p_rb.add_argument("--cards-dir", type=Path)
    p_rb.add_argument("--updates-dir", type=Path)
    p_rb.add_argument("--allow-shared-write", action="store_true")
    p_rb.add_argument("--json", action="store_true")
    p_rb.set_defaults(func=cmd_rollback)

    p_db = sub.add_parser("build-db", help="Rebuild db.json, templates.npz, enums, and optional runtime images.")
    p_db.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_db.add_argument("--assets-dir", type=Path, default=REPO_ROOT / "assets")
    p_db.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    p_db.add_argument("--images", action="store_true")
    p_db.add_argument("--allow-shared-write", action="store_true")
    p_db.add_argument("--font-path", type=Path)
    p_db.add_argument("--json", action="store_true")
    p_db.set_defaults(func=cmd_build_db)

    p_wb = sub.add_parser("verify-workbook", help="Export downloaded xlsx in isolation and verify 6-CSV zero-diff.")
    p_wb.add_argument("workbook", type=Path)
    p_wb.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_wb.add_argument("--save-verified", action="store_true", help="Overwrite cards/ workbook copy on 6/6 zero-diff pass.")
    p_wb.add_argument("--allow-shared-write", action="store_true")
    p_wb.add_argument("--json", action="store_true")
    p_wb.set_defaults(func=cmd_verify_workbook)

    p_qq = sub.add_parser("qq-sync", help="Deterministic 5-sheet CSV-first QQ Docs diff/sync and verification.")
    p_qq.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_qq.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    p_qq.add_argument("--credentials-file", type=Path)
    p_qq.add_argument("--execute", action="store_true", help="Write changes to online QQ Docs and verify exported .xlsx.")
    p_qq.add_argument("--no-update-local-xlsx", action="store_true", help="Do not overwrite local cards/ workbook after pass.")
    p_qq.add_argument("--check-resx-drift", action="store_true", help="Only compare Lang*.resx against cards/generated/language.csv.")
    p_qq.add_argument("--sync-resx-to-csv", action="store_true", help="Sync missing/changed Lang*.resx keys into language.csv.")
    p_qq.add_argument("--allow-shared-write", action="store_true")
    p_qq.add_argument("--json", action="store_true")
    p_qq.set_defaults(func=cmd_qq_sync)

    p_eagle = sub.add_parser("eagle-sync", help="Preview or sync missing cards/ PNGs to local Eagle library.")
    p_eagle.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_eagle.add_argument("--execute", action="store_true", help="Actually import missing items into Eagle (default dry-run)")
    p_eagle.add_argument("--json", action="store_true")
    p_eagle.set_defaults(func=cmd_eagle_sync)

    p_rl = sub.add_parser("run-local", help="Run fail-fast resumable local Stage 3 closure (dry-run..fast + encode-test).")
    p_rl.add_argument("version", help="Batch version label (e.g. v7.3)")
    p_rl.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_rl.add_argument("--updates-dir", type=Path)
    p_rl.add_argument("--assets-dir", type=Path, default=REPO_ROOT / "assets")
    p_rl.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    p_rl.add_argument("--build", action="store_true", help="Also build Release x64 and run App/OB --smoke-resources")
    p_rl.add_argument("--no-fast-verify", action="store_true", help="Skip Stage 1A fast verification")
    p_rl.add_argument("--log-file", type=Path, help="Optional log file path (default: updates_dir/run_local.log in --json mode)")
    p_rl.add_argument("--allow-shared-write", action="store_true")
    p_rl.add_argument("--json", action="store_true")
    p_rl.set_defaults(func=cmd_run_local)

    p_st = sub.add_parser("studio", help="Launch local LumiTracker Card Studio web app.")
    p_st.add_argument("--cards-dir", type=Path, default=REPO_ROOT / "cards")
    p_st.add_argument("--assets-dir", type=Path, default=None)
    p_st.add_argument("--updates-root", type=Path, default=None)
    p_st.add_argument("--version", default="")
    p_st.add_argument("--port", type=int, default=None)
    p_st.add_argument("--logs-dir", type=Path)
    p_st.add_argument("--instance-file", type=Path)
    p_st.add_argument("--no-browser", action="store_true")
    p_st.set_defaults(func=cmd_studio)

    p_stop = sub.add_parser("studio-stop", help="Gracefully shut down a running Card Studio instance for this worktree.")
    p_stop.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    p_stop.add_argument("--instance-file", type=Path)
    p_stop.add_argument("--json", action="store_true")
    p_stop.set_defaults(func=cmd_studio_stop)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
