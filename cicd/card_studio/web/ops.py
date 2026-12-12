"""Background job tracking, Release/DB build runners, smoke/fast verification, and build-prop helpers."""

import ctypes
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

from ..batch import load_json_file, utc_now_iso
from ..rules import check_write

VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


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
    result["tag"] = f"v{result['informational_version']}" if result["informational_version"] else ""
    return result


def write_build_props(repo_root, version_number, beta_number="", patch_number="0", allow_shared_write=False):
    """Validate AppVersion bit ranges and update VersionNumber/BetaNumber/PatchNumber in-place."""
    ver = str(version_number or "").strip()
    beta = str(beta_number if beta_number is not None else "").strip()
    patch = str(patch_number if patch_number is not None else "0").strip() or "0"

    m = VERSION_RE.fullmatch(ver)
    if not m:
        raise ValueError("版本号格式无效，应为 Major.Minor.Build（如 1.4.0）。")
    major, minor, build = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (0 <= major <= 7 and 0 <= minor <= 31 and 0 <= build <= 255):
        raise ValueError("版本号超出 AppVersion 位宽限制（Major 0..7, Minor 0..31, Build 0..255）。")
    if beta != "":
        if not beta.isdigit():
            raise ValueError("Beta 版本号须留空、为 0（正式版）或 1..255 的整数。")
        beta_int = int(beta)
        if beta_int == 0:
            beta = ""
        elif not (1 <= beta_int <= 255):
            raise ValueError("Beta 版本号须留空、为 0（正式版）或 1..255 的整数。")
        else:
            beta = str(beta_int)
    if not patch.isdigit() or not (0 <= int(patch) <= 255):
        raise ValueError("Patch 版本号须为 0..255 的整数。")
    patch = str(int(patch))

    props_path = check_write(Path(repo_root) / "Directory.Build.props", allow_shared_write=allow_shared_write)
    if not props_path.is_file():
        raise FileNotFoundError(f"未找到版本配置文件 Directory.Build.props：{props_path}")
    raw = props_path.read_bytes().decode("utf-8")
    updated = raw
    for tag, value in (("VersionNumber", ver), ("BetaNumber", beta), ("PatchNumber", patch)):
        pattern = rf"(<{tag}>)(.*?)(</{tag}>)"
        if not re.search(pattern, updated):
            raise ValueError(f"Directory.Build.props 缺少 <{tag}> 字段。")
        updated = re.sub(pattern, rf"\g<1>{value}\g<3>", updated, count=1)

    changed = updated != raw
    if changed:
        tmp = props_path.with_name(f".{props_path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(updated.encode("utf-8"))
            os.replace(tmp, props_path)
        finally:
            tmp.unlink(missing_ok=True)
    return read_build_props(repo_root), changed


def read_runtime_db_version(assets_dir):
    db_path = Path(assets_dir) / "database/db.json"
    if not db_path.is_file():
        return ""
    try:
        data = load_json_file(db_path, default={})
        return str(data.get("game_version") or "").strip() if isinstance(data, dict) else ""
    except (OSError, ValueError):
        return ""


def validate_trilingual_changelog(text):
    """Validate LumiTracker's 3-language changelog separator rule (exactly two '----------' lines)."""
    raw = str(text or "").replace("\r\n", "\n").strip()
    if not raw:
        return {"ok": False, "sections": 0, "errors": ["尚未填写更新日志。"]}
    sep_count = len(re.findall(r"(?m)^----------\s*$", raw))
    parts = [p.strip() for p in re.split(r"(?m)^----------\s*$", raw)]
    errors = []
    if sep_count != 2:
        errors.append(f"更新日志须包含恰好 2 条独立分隔线 '----------'（依次为简体中文 / 英语 / 日语），当前检测到 {sep_count} 条。")
    if any(not p for p in parts):
        errors.append("更新日志存在空白语种段落，请补全简体中文、英语与日语三段内容。")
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

    def get(self, job_id, include_logs=True):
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
                "logs": list(rec["logs"]) if include_logs else [],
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


TQDM_LINE_RE = re.compile(r"^\s*(\d{1,3})%\|.*\|")


def run_subprocess_logged(cmd, log_fn, cwd, env=None, timeout=None, on_line=None):
    log_fn("$ " + " ".join(str(c) for c in cmd))
    merged_env = dict(os.environ if env is None else env)
    merged_env.setdefault("PYTHONIOENCODING", "utf-8")
    merged_env.setdefault("PYTHONUTF8", "1")
    proc = subprocess.Popen(
        [str(c) for c in cmd],
        cwd=str(cwd),
        env=merged_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    job_handle = None
    if os.name == "nt" and timeout is not None:
        # An owned job can terminate descendants even when taskkill cannot enumerate them.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.TerminateJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        job_handle = kernel32.CreateJobObjectW(None, None)
        if job_handle and not kernel32.AssignProcessToJobObject(job_handle, int(proc._handle)):
            kernel32.CloseHandle(job_handle)
            job_handle = None
    lines = []
    assert proc.stdout is not None

    def _drain():
        try:
            for line in proc.stdout:
                text = line.rstrip("\r\n")
                lines.append(text)
                if on_line is not None:
                    try:
                        on_line(text)
                    except Exception:
                        pass
                # Suppress noisy intermediate tqdm redraw bars in studio.log while keeping 100% summaries.
                m_tqdm = TQDM_LINE_RE.match(text)
                if m_tqdm and int(m_tqdm.group(1)) < 100:
                    continue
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
                if not job_handle or not kernel32.TerminateJobObject(job_handle, 1):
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
            log_fn(f"[超时 {timeout}s]")
            raise RuntimeError(f"子进程执行超时（{timeout}s）：{cmd[0]}")
        reader.join(timeout=5)
    finally:
        if job_handle:
            kernel32.CloseHandle(job_handle)
        try:
            proc.stdout.close()
        except OSError:
            pass
    log_fn(f"[exit {rc}]")
    return rc, "\n".join(lines)


def find_app_dir(repo_root, configuration="Auto", exact_version=False):
    cfg_norm = str(configuration or "Auto").lower()
    configs = ["Debug"] if cfg_norm == "debug" else (["Release"] if cfg_norm == "release" else ["Release", "Debug"])
    expected_info_ver = str(read_build_props(repo_root).get("informational_version") or "").strip()
    for cfg in configs:
        cfg_root = Path(repo_root) / "bin" / "x64" / cfg
        if not cfg_root.is_dir():
            continue
        if expected_info_ver:
            exact = cfg_root / f"LumiTrackerApp-{expected_info_ver}"
            if exact.is_dir() and (exact / "LumiTrackerApp.exe").is_file():
                return exact
        if exact_version:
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
    env = os.environ.copy()
    env.setdefault("LUMITRACKER_TOOLING_PYTHON", sys.executable)
    rc, _ = ctx.run_subprocess_logged(cmd, log_fn, env=env)
    if rc != 0:
        raise RuntimeError(f"数据库构建失败（build_database.py 退出码 {rc}）。")


def run_msbuild(ctx, log_fn, configuration="Release"):
    set_prog = getattr(log_fn, "set_progress", lambda data: None)
    set_prog({"pct": 10, "detail": f"准备编译 {configuration} x64"})
    cmd = [
        "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(ctx.repo_root / "cicd/scripts/build.ps1"),
        "-Action", "Build", "-Configuration", configuration,
    ]
    built_projects = set()

    def _track_build(line):
        m = re.search(r"->\s+.*[\\/](LumiTracker[^\\/]*?\.(?:dll|exe))\s*$", line, re.IGNORECASE)
        if m:
            proj = m.group(1)
            built_projects.add(proj.lower())
            set_prog({"pct": min(92, 15 + len(built_projects) * 11), "detail": f"已编译 {proj}"})
        elif "Build succeeded." in line:
            set_prog({"pct": 98, "detail": "编译完成"})

    rc, _ = ctx.run_subprocess_logged(cmd, log_fn, on_line=_track_build)
    if rc != 0:
        raise RuntimeError(f"MSBuild 编译 {configuration} x64 失败（退出码 {rc}）。")
    set_prog({"pct": 100, "detail": f"{configuration} x64 编译完成"})


def run_publish_and_package(ctx, log_fn, mode="patch", publish_dir=None):
    pkg_mode = "full" if str(mode).lower() == "full" else "patch"
    set_prog = getattr(log_fn, "set_progress", lambda data: None)
    set_prog({"pct": 5, "detail": "编译 Release x64"})
    cmd = [
        "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(ctx.repo_root / "cicd/scripts/build.ps1"),
        "-Action", "Publish",
        "-Configuration", "Release",
        "-PackageMode", pkg_mode,
    ]
    if publish_dir:
        cmd.extend(["-PublishDir", str(Path(publish_dir).resolve())])

    def _track_line(line):
        if "Preparing publish staging" in line:
            set_prog({"pct": 20, "detail": "清理与准备 publish 目录"})
        elif "Publishing LumiTracker + OB" in line:
            set_prog({"pct": 35, "detail": "发布 Main 与 OB 程序"})
        elif "Validating staged release protocol" in line:
            set_prog({"pct": 50, "detail": "校验发布结构与冒烟"})
        elif "Checking Package-Python" in line or "Packaging Package-Assets" in line or "Packaging Package-Patch" in line:
            set_prog({"pct": 65 if pkg_mode == "full" else 78, "detail": "压缩更新包"})
        elif "Packaging Full App" in line:
            set_prog({"pct": 80, "detail": "生成便携版 .7z"})
        elif "Creating setup files" in line or "Running InnoSetup" in line:
            set_prog({"pct": 92, "detail": "编译 Inno 安装包"})

    rc, _ = ctx.run_subprocess_logged(cmd, log_fn, on_line=_track_line)
    if rc != 0:
        raise RuntimeError(f"发布打包（{'完整包' if pkg_mode == 'full' else '补丁包'}）失败（退出码 {rc}）。")
    set_prog({"pct": 100, "detail": "打包完成"})


def run_release_smoke(ctx, log_fn, exact_version=False):
    log_fn("=== [1/2 客户端资源冒烟 (Release x64)] ===")
    app_dir = ctx.find_app_dir("Release", exact_version=True) if exact_version else ctx.find_app_dir("Release")
    if app_dir is None:
        if exact_version:
            raise RuntimeError("未找到当前版本的 Release 程序，请先编译当前版本 Release x64。")
        raise RuntimeError("未在 bin/x64/Release/ 下找到已编译程序，请先执行「编译 Release x64」。")

    log_fn("[Smoke] 注：LumiTrackerApp 资源冒烟包含 GameWatcher 异常退出恢复自测，期间预期出现退出测试日志，exit 0 即正常通过。")
    smoke_base = ctx.repo_root / "agent/temp/smoke-resources"
    smoke_root = smoke_base / uuid.uuid4().hex
    smoke_root.mkdir(parents=True, exist_ok=True)
    try:
        for exe_name in ("LumiTrackerApp.exe", "LumiTrackerOB.exe"):
            exe_path = app_dir / exe_name
            if not exe_path.is_file():
                raise RuntimeError(f"缺少 Release 可执行文件：{exe_path}")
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
                raise RuntimeError(f"Release {exe_name} 资源冒烟失败（退出码 {rc}）。")
            log_fn(f"Release {exe_name} --smoke-resources: PASS")
    finally:
        shutil.rmtree(smoke_root, ignore_errors=True)


def run_csharp_xunit_tests(ctx, log_fn):
    cmd = [
        "dotnet", "test", "tests/LumiTracker.Tests/LumiTracker.Tests.csproj",
        "-p:Configuration=Debug", "-p:Platform=x64", "-p:LumiTestBuild=true",
        "--verbosity", "minimal",
    ]
    env = dict(os.environ)
    env["DOTNET_CLI_UI_LANGUAGE"] = "en-US"
    env["VSLANG"] = "1033"
    rc, output = ctx.run_subprocess_logged(cmd, log_fn, env=env)
    if rc != 0:
        raise RuntimeError(f"C# 单测失败（退出码 {rc}）。")
    counts = re.findall(r"(?:Passed|已通过|通过)\s*:\s*(\d+)", output, re.IGNORECASE)
    return sum(int(count) for count in counts) if counts else None


def run_app_only_smoke_and_tests(ctx, log_fn):
    set_prog = getattr(log_fn, "set_progress", lambda data: None)
    set_prog({"pct": 0, "detail": "客户端资源冒烟 (Release x64)"})
    run_release_smoke(ctx, log_fn, exact_version=True)
    set_prog({"pct": 45, "detail": "C# 单测回归"})
    passed_count = run_csharp_xunit_tests(ctx, log_fn)
    set_prog({"pct": 100, "detail": "冒烟与 C# 单测通过"})
    return {"mode": "app_only", "smoke_ok": True, "xunit_ok": True, "passed_tests": passed_count}


def run_fast_verify(ctx, log_fn):
    log_fn("=== [2/2 离线识别快速回归 (fast)] ===")
    bundled = ctx.repo_root / "python/python.exe"
    exe = str(bundled if bundled.is_file() else sys.executable)
    pipeline_script = ctx.repo_root / "src/LumiTracker.Watcher/watcher/test/run_pipeline.py"
    if not pipeline_script.is_file():
        raise RuntimeError(f"未找到离线识别回归脚本：{pipeline_script}")
    pack_path = ctx.cards_dir / "testcases/pack.json"
    if not pack_path.is_file():
        raise RuntimeError(f"未找到离线识别测试集: {pack_path}")

    base_cmd = [exe, "-E", "-B", str(pipeline_script)]
    pack_args = ["--pack", str(pack_path)] if ctx.cards_dir != (ctx.repo_root / "cards").resolve() else []
    val_cmd = base_cmd + ["validate", "--all"] + pack_args
    log_fn("$ " + " ".join(str(c) for c in val_cmd))
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("LUMITRACKER_TOOLING_PYTHON", sys.executable)
    val_proc = subprocess.run(
        val_cmd,
        cwd=str(ctx.repo_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    val_err_lines = [ln.rstrip("\r\n") for ln in (val_proc.stderr or "").splitlines() if ln.strip()]
    if val_proc.returncode != 0:
        for ln in val_err_lines:
            log_fn(ln)
        if (val_proc.stdout or "").strip():
            log_fn(val_proc.stdout.strip())
        log_fn(f"[exit {val_proc.returncode}]")
        raise RuntimeError(f"测试集结构校验失败（run_pipeline.py validate --all 退出码 {val_proc.returncode}）。")
    for ln in val_err_lines:
        if ln.startswith("Summary:") or "FAIL" in ln or "ERROR" in ln:
            log_fn(ln)
    log_fn("[exit 0]")

    run_cmd = base_cmd + ["run", "--suite", "fast"] + pack_args
    log_fn("$ " + " ".join(str(c) for c in run_cmd))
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
    if rc == 3:
        log_fn("[exit 3]（含预期 OBSERVED/XFAIL，无失败用例）")
    else:
        log_fn(f"[exit {rc}]")
    if rc not in (0, 3):
        raise RuntimeError(f"离线识别快速回归失败（退出码 {rc}）。")
    raw_json = "".join(stdout_chunks).strip()
    try:
        report = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"离线识别回归输出了无效 JSON 报告：{exc}") from exc
    results = report.get("results") or []
    if not results:
        raise RuntimeError("离线识别快速回归未返回任何用例结果。")
    disallowed = [r for r in results if r.get("status") not in ("PASS", "XFAIL", "OBSERVED")]
    if disallowed:
        summary = ", ".join(f"{r.get('id')}={r.get('status')}" for r in disallowed)
        raise RuntimeError(f"离线识别快速回归存在未通过用例：{summary}")
    log_fn(f"Fast regression PASS ({len(results)} cases, report={report.get('run_dir', '')})")
    return {"fast_cases": len(results), "summary": report.get("summary", {})}


def run_release_smoke_and_fast_verify(ctx, log_fn):
    set_prog = getattr(log_fn, "set_progress", lambda data: None)
    set_prog({"pct": 20, "detail": "客户端资源冒烟 (Release x64)"})
    run_release_smoke(ctx, log_fn)
    set_prog({"pct": 55, "detail": "离线识别快速回归 (fast)"})
    fast_res = run_fast_verify(ctx, log_fn)
    set_prog({"pct": 100, "detail": "冒烟与快速回归通过"})
    return {"smoke": "PASS", **fast_res}
