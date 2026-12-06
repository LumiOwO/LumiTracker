"""Background job tracking, Release/DB build runners, smoke/fast verification, and build-prop helpers."""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import traceback
import uuid
from pathlib import Path

from ..batch import utc_now_iso


def read_build_props(repo_root):
    props_path = Path(repo_root) / "Directory.Build.props"
    result = {"version_number": "", "beta_number": "", "patch_number": "", "path": str(props_path)}
    if not props_path.is_file():
        return result
    text = props_path.read_text(encoding="utf-8")
    for tag, key in (
        ("VersionNumber", "version_number"),
        ("BetaNumber", "beta_number"),
        ("PatchNumber", "patch_number"),
    ):
        match = re.search(rf"<{tag}>(.*?)</{tag}>", text)
        if match:
            result[key] = match.group(1).strip()
    ver = result["version_number"]
    beta = result["beta_number"]
    result["informational_version"] = f"{ver}-beta{beta}" if beta else ver
    return result


def validate_trilingual_changelog(text):
    """Validate LumiTracker's 3-language changelog separator rule (exactly two '----------' lines)."""
    raw = str(text or "").replace("\r\n", "\n").strip()
    if not raw:
        return {"ok": False, "sections": 0, "errors": ["Changelog is empty."]}
    sep_count = len(re.findall(r"(?m)^----------\s*$", raw))
    parts = [p.strip() for p in re.split(r"(?m)^----------\s*$", raw)]
    errors = []
    if sep_count != 2:
        errors.append(f"Expected exactly 2 '----------' separator lines (en-US / zh-HANS / ja-JP), found {sep_count}.")
    if any(not p for p in parts):
        errors.append("One or more language sections are empty.")
    return {"ok": not errors, "sections": len(parts), "separator_count": sep_count, "errors": errors}


class JobManager:
    """Thread-safe background job tracker with incremental log streaming."""

    def __init__(self, logger=None):
        self._lock = threading.Lock()
        self._jobs = {}
        self._log = logger or (lambda line: None)

    def start(self, name, target):
        job_id = uuid.uuid4().hex[:10]
        record = {
            "id": job_id,
            "name": name,
            "status": "running",
            "started_at": utc_now_iso(),
            "finished_at": "",
            "logs": [],
            "progress": None,
            "result": None,
            "error": "",
        }
        with self._lock:
            self._jobs[job_id] = record
        self._log(f"Job {job_id} started: {name}")

        def log_fn(line):
            self._log(f"Job {job_id}: {line}")
            with self._lock:
                record["logs"].append(str(line))

        def set_progress(data):
            with self._lock:
                record["progress"] = data

        log_fn.set_progress = set_progress

        def runner():
            try:
                res = target(log_fn)
                self._log(f"Job {job_id} completed: {name}")
                with self._lock:
                    record["status"] = "done"
                    record["result"] = res
                    record["finished_at"] = utc_now_iso()
            except Exception as exc:
                self._log(f"Job {job_id} failed: {name}\n{traceback.format_exc()}")
                with self._lock:
                    record["status"] = "error"
                    record["error"] = str(exc)
                    record["logs"].append(f"[ERROR] {exc}")
                    record["finished_at"] = utc_now_iso()

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        return job_id

    def get(self, job_id):
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            return {
                "id": rec["id"],
                "name": rec["name"],
                "status": rec["status"],
                "started_at": rec["started_at"],
                "finished_at": rec["finished_at"],
                "logs": list(rec["logs"]),
                "progress": rec["progress"],
                "result": rec["result"],
                "error": rec["error"],
            }

    def list_recent(self, limit=20):
        with self._lock:
            items = list(self._jobs.values())[-limit:]
            return [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "status": r["status"],
                    "started_at": r["started_at"],
                    "finished_at": r["finished_at"],
                    "log_count": len(r["logs"]),
                    "error": r["error"],
                }
                for r in reversed(items)
            ]


def run_subprocess_logged(cmd, log_fn, cwd, env=None, timeout=None):
    log_fn("$ " + " ".join(str(c) for c in cmd))
    proc = subprocess.Popen(
        [str(c) for c in cmd],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    lines = []
    assert proc.stdout is not None

    def _drain():
        try:
            for line in proc.stdout:
                text = line.rstrip("\r\n")
                lines.append(text)
                log_fn(text)
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    try:
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Terminate the full process tree so grandchildren do not keep stdout open.
            if os.name == "nt":
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                        timeout=5,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.stdout.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            reader.join(timeout=2)
            log_fn(f"[timeout after {timeout}s]")
            raise RuntimeError(f"Command timed out after {timeout}s: {cmd[0]}")
        reader.join(timeout=5)
    finally:
        try:
            proc.stdout.close()
        except OSError:
            pass
    log_fn(f"[exit {rc}]")
    return rc, "\n".join(lines)


def find_app_dir(repo_root, configuration="Auto"):
    cfg_norm = str(configuration or "Auto").lower()
    configs = ["Debug"] if cfg_norm == "debug" else (["Release"] if cfg_norm == "release" else ["Release", "Debug"])
    for cfg in configs:
        cfg_root = Path(repo_root) / "bin" / "x64" / cfg
        if not cfg_root.is_dir():
            continue
        app_dirs = sorted(
            (p for p in cfg_root.glob("LumiTrackerApp-*") if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for app_dir in app_dirs:
            if (app_dir / "LumiTrackerApp.exe").is_file():
                return app_dir
    return None


def find_default_workbook_path(cards_dir):
    cards_path = Path(cards_dir)
    if not cards_path.is_dir():
        return ""
    preferred = cards_path / "【七圣】多语言文本&卡牌数据.xlsx"
    if preferred.is_file():
        return str(preferred)
    candidates = sorted(p for p in cards_path.glob("*.xlsx") if not p.name.startswith("~$"))
    return str(candidates[0]) if len(candidates) == 1 else ""


def run_db_build(ctx, log_fn, build_images=True):
    bundled = ctx.repo_root / "python/python.exe"
    exe = str(bundled if bundled.is_file() else sys.executable)
    cmd = [
        exe, "-E", "-B", str(ctx.repo_root / "cicd/card_studio/build_database.py"),
        "--cards-dir", str(ctx.cards_dir),
        "--assets-dir", str(ctx.assets_dir),
        "--repo-root", str(ctx.repo_root),
    ]
    if build_images:
        cmd.append("--images")
    if ctx.allow_shared_write:
        cmd.append("--allow-shared-write")
    rc, _ = ctx.run_subprocess_logged(cmd, log_fn)
    if rc != 0:
        raise RuntimeError(f"build_database.py failed with exit code {rc}")


def run_msbuild(ctx, log_fn, configuration="Release"):
    cmd = [
        "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(ctx.repo_root / "cicd/scripts/build.ps1"),
        "-Action", "Build", "-Configuration", configuration,
    ]
    rc, _ = ctx.run_subprocess_logged(cmd, log_fn)
    if rc != 0:
        raise RuntimeError(f"MSBuild {configuration} x64 failed with exit code {rc}")


def run_release_smoke(ctx, log_fn):
    log_fn("=== [1/2 客户端资源冒烟 (Release x64)] ===")
    app_dir = ctx.find_app_dir("Release")
    if app_dir is None:
        raise RuntimeError("未在 bin/x64/Release/ 下找到已编译程序，请先执行「编译 Release x64」。")

    smoke_base = ctx.repo_root / "agent/temp/smoke-resources"
    smoke_root = smoke_base / uuid.uuid4().hex
    smoke_root.mkdir(parents=True, exist_ok=True)
    try:
        for exe_name in ("LumiTrackerApp.exe", "LumiTrackerOB.exe"):
            exe_path = app_dir / exe_name
            if not exe_path.is_file():
                raise RuntimeError(f"Missing Release executable: {exe_path}")
            env = dict(os.environ)
            env["LUMITRACKER_DATA_ROOT"] = str(smoke_root / exe_name)
            env["LUMITRACKER_INSTANCE_ID"] = uuid.uuid4().hex
            rc, _ = ctx.run_subprocess_logged(
                [str(exe_path), "--smoke-resources"],
                log_fn,
                cwd=app_dir,
                env=env,
                timeout=60,
            )
            if rc != 0:
                raise RuntimeError(f"Release {exe_name} --smoke-resources exited {rc}")
            log_fn(f"Release {exe_name} --smoke-resources: PASS")
    finally:
        shutil.rmtree(smoke_root, ignore_errors=True)


def run_fast_verify(ctx, log_fn):
    log_fn("=== [2/2 离线识别快速回归 (fast)] ===")
    bundled = ctx.repo_root / "python/python.exe"
    exe = str(bundled if bundled.is_file() else sys.executable)
    pipeline_script = ctx.repo_root / "src/LumiTracker.Watcher/watcher/test/run_pipeline.py"
    if not pipeline_script.is_file():
        raise RuntimeError(f"Missing pipeline runner: {pipeline_script}")
    pack_path = ctx.cards_dir / "testcases/pack.json"
    if not pack_path.is_file():
        raise RuntimeError(f"未找到离线识别测试集: {pack_path}")

    base_cmd = [exe, "-E", "-B", str(pipeline_script)]
    pack_args = ["--pack", str(pack_path)] if ctx.cards_dir != (ctx.repo_root / "cards").resolve() else []
    rc, _ = ctx.run_subprocess_logged(base_cmd + ["validate", "--all"] + pack_args, log_fn)
    if rc != 0:
        raise RuntimeError(f"run_pipeline.py validate --all failed with exit code {rc}")

    run_cmd = base_cmd + ["run", "--suite", "fast"] + pack_args
    log_fn("$ " + " ".join(str(c) for c in run_cmd))
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        run_cmd,
        cwd=str(ctx.repo_root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None and proc.stderr is not None
    stdout_chunks = []

    def _drain_stdout():
        stdout_chunks.append(proc.stdout.read())

    reader = threading.Thread(target=_drain_stdout, daemon=True)
    reader.start()
    for line in proc.stderr:
        log_fn(line.rstrip("\r\n"))
    reader.join()
    rc = proc.wait()
    log_fn(f"[exit {rc}]")
    if rc not in (0, 3):
        raise RuntimeError(f"Fast regression suite exited with code {rc}")
    raw_json = "".join(stdout_chunks).strip()
    try:
        report = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Fast regression returned invalid JSON report: {exc}") from exc
    results = report.get("results") or []
    if not results:
        raise RuntimeError("Fast regression suite produced zero results.")
    disallowed = [r for r in results if r.get("status") not in ("PASS", "XFAIL", "OBSERVED")]
    if disallowed:
        summary = ", ".join(f"{r.get('id')}={r.get('status')}" for r in disallowed)
        raise RuntimeError(f"Fast regression reported disallowed statuses: {summary}")
    log_fn(f"Fast regression PASS ({len(results)} cases, report={report.get('run_dir', '')})")
    return {"fast_cases": len(results), "summary": report.get("summary", {})}


def run_release_smoke_and_fast_verify(ctx, log_fn):
    run_release_smoke(ctx, log_fn)
    fast_res = run_fast_verify(ctx, log_fn)
    return {"smoke": "PASS", **fast_res}
