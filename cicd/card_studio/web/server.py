"""Stdlib ThreadingHTTPServer backend for LumiTracker Card Studio (127.0.0.1 only)."""

import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from PIL import Image

from .. import REPO_ROOT, studio_runtime_dir
from .instance import APP_ID, find_running_instance, preferred_port_for_repo
from .logging_utils import StudioLogger
from . import ops as _ops
from .ops import (
    JobManager,
    read_build_props,
    read_runtime_db_version,
    validate_trilingual_changelog,
    write_build_props,
)
from ..apply import (
    PartialRecoveryError, ROLLBACK_DIR_NAME, apply_planned_writes, compute_artifact_insertions,
    format_plan_report, has_rollback_snapshot, plan_update, reset_batch_draft,
    rollback_last_apply, save_rollback_snapshot, write_qq_sync_artifacts,
)
from ..batch import (
    APP_ONLY_VERSION,
    DEFAULT_WORKFLOW_STATE,
    is_app_only_batch,
    make_app_only_batch,
    fetch_batch,
    load_batch,
    load_json_file,
    read_cards_metadata,
    read_csv_rows,
    refresh_batch_image_health,
    rescan_obc_batch,
    save_batch,
    save_json_atomic,
    set_workflow_flags,
)
from ..credentials import (
    default_credentials_file,
    get_credentials_status,
    update_local_credentials,
    verify_credentials,
)
from ..eagle_sync import plan_and_sync_eagle
from ..qq_docs import check_language_resx_drift, sync_qq_docs, sync_resx_to_language_csv
from ..rules import (
    ACTION_TYPE_LABELS_ZH,
    ACTION_TYPE_OPTIONS,
    CHARACTER_ELEMENT_OPTIONS,
    COST_ELEMENT_OPTIONS,
    ELEMENT_LABELS_ZH,
    SNAPSHOT_RULES,
    check_write,
    inspect_image_health,
    normalize_name,
)
from ..share_code import (
    analyze_share_codes,
    apply_share_code_analysis,
    enrich_decoded_decks,
    generate_test_deck_codes,
)
from ..sources import cardsquare, miyoushe, obc, token_enrich, yatta
from ..sources.http_utils import download_png
from ..verify_workbook import WORKBOOK_FILENAME, verify_workbook

SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._\-\u4e00-\u9fff\u3040-\u30ff]+$")


def _safe_segment(value, label="segment"):
    value = str(value or "").strip()
    if not value or "/" in value or "\\" in value or ".." in value or not SAFE_SEGMENT_RE.match(value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def _normalize_version(value):
    raw = str(value or "")
    ver = raw.strip()
    if not ver:
        return ""
    if ver.rstrip(". ").casefold() == APP_ONLY_VERSION.casefold():
        if raw != APP_ONLY_VERSION:
            raise ValueError(f"保留工作区名称必须严格使用 {APP_ONLY_VERSION}：{raw!r}")
        return APP_ONLY_VERSION
    return ver


def _current_app_props_key(repo_root):
    props = read_build_props(repo_root)
    return f"{props['version_number']}|{props['beta_number']}|{props['patch_number']}"


def _sync_app_only_cycle(batch, props_key):
    if not is_app_only_batch(batch) or batch.get("app_props_key") == props_key:
        return False
    set_workflow_flags(batch, {
        "built": False, "fast_verified": False, "packaged": False, "packaged_mode": "",
        "release_dry_run_ok": False, "release_published": False, "workbook_verified": False,
    })
    batch["manual_checklist"] = {}
    batch["app_props_key"] = props_key
    return True


def _evaluate_resx_drift_gate(repo_root, cards_dir, batch=None):
    drift = check_language_resx_drift(repo_root, cards_dir)
    has_drift = bool(drift.get("missing_in_csv") or drift.get("value_diffs"))
    has_error = bool(drift.get("available") and drift.get("error"))
    wf = (batch or {}).get("workflow_state") or {}
    pending = bool(wf.get("qq_sync_pending"))
    verified = bool(wf.get("workbook_verified"))
    return {
        "has_drift": has_drift, "has_error": has_error, "pending": pending,
        "verified": verified, "blocked": has_error or has_drift or (pending and not verified),
    }


DOMAIN_CONFLICTS = {
    "cards_write": frozenset({"cards_write", "build_pkg", "eagle", "qq_docs", "fetch", "props_write"}),
    "build_pkg": frozenset({"cards_write", "build_pkg", "props_write"}),
    "eagle": frozenset({"cards_write", "eagle"}),
    "qq_docs": frozenset({"cards_write", "qq_docs", "props_write"}),
    "props_write": frozenset({"props_write", "cards_write", "build_pkg", "qq_docs"}),
    "fetch": frozenset({"cards_write", "fetch"}),
}

DOMAIN_CONFLICT_MESSAGES = {
    "props_write": "已有构建、写入或 QQ 文档任务正在运行，请等待完成后再修改版本号。",
    "cards_write": "当前正在写入或还原 cards/ 数据集，请等待完成后再执行此操作。",
    "build_pkg": "已有编译、回归、打包或发布任务正在运行，请等待当前构建类任务完成。",
    "eagle": "已有 Eagle 图库同步任务正在运行，请等待完成。",
    "qq_docs": "已有 QQ 文档比对、同步或表格校验任务正在运行，请等待完成。",
    "fetch": "已有数据拉取或补图任务正在运行，请等待完成。",
}


class DomainLockManager:
    """Deadlock-free scoped concurrency manager allowing non-conflicting domains in parallel."""

    def __init__(self):
        self._lock = threading.Lock()
        self._active = {}

    def try_acquire(self, domain):
        conflicts = DOMAIN_CONFLICTS.get(domain, frozenset({domain}))
        with self._lock:
            blocking = [d for d in conflicts if self._active.get(d, 0) > 0]
            if blocking:
                return False, blocking
            self._active[domain] = self._active.get(domain, 0) + 1
            return True, []

    def downgrade(self, old_domain, new_domain):
        with self._lock:
            if self._active.get(old_domain, 0) > 0:
                self._active[old_domain] -= 1
                if self._active[old_domain] <= 0:
                    del self._active[old_domain]
            self._active[new_domain] = self._active.get(new_domain, 0) + 1

    def release(self, domain):
        with self._lock:
            if self._active.get(domain, 0) > 0:
                self._active[domain] -= 1
                if self._active[domain] <= 0:
                    del self._active[domain]

    def is_blocked(self, domain):
        conflicts = DOMAIN_CONFLICTS.get(domain, frozenset({domain}))
        with self._lock:
            return any(self._active.get(d, 0) > 0 for d in conflicts)

    def active_domains(self):
        with self._lock:
            return sorted(d for d, count in self._active.items() if count > 0)

    def conflict_message(self, domain, blocking=None):
        blocking = list(blocking or [])
        if "cards_write" in blocking:
            return DOMAIN_CONFLICT_MESSAGES["cards_write"]
        if domain == "cards_write" and blocking:
            return "已有构建、Eagle、QQ 文档或版本号写入任务正在运行，请等待完成后再写入或还原 cards/。"
        return DOMAIN_CONFLICT_MESSAGES.get(domain, "已有冲突任务正在运行，请等待当前任务完成。")


class _DatasetLockCompat:
    """Backward-compatible acquire/release shim backed by DomainLockManager('cards_write')."""

    def __init__(self, manager):
        self._manager = manager

    def acquire(self, blocking=True):
        ok, _ = self._manager.try_acquire("cards_write")
        return ok

    def release(self):
        self._manager.release("cards_write")


class StudioContext:
    """Shared server state injected into the ThreadingHTTPServer."""

    def __init__(
        self,
        repo_root=REPO_ROOT,
        cards_dir=None,
        updates_root=None,
        assets_dir=None,
        allow_shared_write=False,
        initial_version="",
        logs_dir=None,
        instance_file=None,
        opener=None,
        credentials_file=None,
    ):
        self.repo_root = Path(repo_root).resolve()
        self.cards_dir = Path(cards_dir).resolve() if cards_dir else (self.repo_root / "cards").resolve()
        self.updates_root = (
            Path(updates_root).resolve()
            if updates_root
            else studio_runtime_dir(self.repo_root) / "updates"
        )
        self.assets_dir = Path(assets_dir).resolve() if assets_dir else (self.repo_root / "assets").resolve()
        self.allow_shared_write = bool(allow_shared_write)
        self.initial_version = str(initial_version or "")
        runtime_dir = studio_runtime_dir(self.repo_root)
        self.logs_dir = check_write(logs_dir or runtime_dir / "logs", allow_shared_write)
        self.instance_file = Path(instance_file or runtime_dir / "instance.json").resolve()
        self.credentials_file = Path(credentials_file or default_credentials_file(self.repo_root)).resolve()
        self.log_file = self.logs_dir / "studio.log"
        self.url = ""
        self.logger = None
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.opener = opener or getattr(os, "startfile", None)
        self.jobs = JobManager(self.log)
        self._batch_lock = threading.Lock()
        self._domain_locks = DomainLockManager()
        self._dataset_lock = _DatasetLockCompat(self._domain_locks)
        self._applying_version = None
        self._last_eagle_reachable = None
        self.web_dir = Path(__file__).resolve().parent
        self.index_html_path = self.web_dir / "index.html"

    def start_domain_job(self, domain, name, target):
        """Start a background job holding `domain` unless a conflicting domain is active."""
        ok, blocking = self._domain_locks.try_acquire(domain)
        if not ok:
            return None, self._domain_locks.conflict_message(domain, blocking)
        held = {"domain": domain}

        def _wrapped(log_fn):
            def _downgrade(next_domain):
                if held["domain"] != next_domain:
                    self._domain_locks.downgrade(held["domain"], next_domain)
                    held["domain"] = next_domain

            log_fn.downgrade_lock = _downgrade
            try:
                return target(log_fn)
            finally:
                self._domain_locks.release(held["domain"])

        try:
            return self.jobs.start(name, _wrapped), ""
        except BaseException:
            self._domain_locks.release(domain)
            raise

    def log(self, message):
        if self.logger is not None:
            self.logger.write(message)

    def close(self):
        if self.logger is not None:
            self.log(
                f"Shutdown pid={os.getpid()} url={self.url} repo_root={self.repo_root} "
                f"cards_dir={self.cards_dir} updates_root={self.updates_root} logs_dir={self.logs_dir}"
            )
            self.logger.close()

    def ping(self):
        return {
            "ok": True, "app": APP_ID, "pid": os.getpid(),
            "repo_root": str(self.repo_root), "worktree_name": self.repo_root.name,
            "started_at": self.started_at,
        }

    def batch_dir(self, version):
        safe_ver = _safe_segment(_normalize_version(version), "version")
        return self.updates_root / safe_ver

    def _hydrate_batch_share_decks(self, batch):
        decks = ((batch.get("share_codes") or {}).get("analysis") or {}).get("decoded_decks")
        if not decks:
            return
        share_csv = self.cards_dir / "generated/share_code.csv"
        if not share_csv.is_file():
            return
        chars_csv = self.cards_dir / "generated/characters.csv"
        acts_csv = self.cards_dir / "generated/actions.csv"
        enrich_decoded_decks(
            decks,
            read_csv_rows(share_csv),
            read_csv_rows(chars_csv) if chars_csv.is_file() else [],
            read_csv_rows(acts_csv) if acts_csv.is_file() else [],
        )

    def _hydrate_qq_paste(self, batch, qq_paste):
        if not isinstance(qq_paste, dict) or qq_paste.get("artifacts_insertions"):
            return qq_paste
        tsv = str(qq_paste.get("artifacts_full_tsv") or "").strip()
        if not tsv:
            qq_paste.setdefault("artifacts_insertions", [])
            return qq_paste
        new_names = {
            str(e.get("zh-HANS") or "").strip()
            for e in ((batch or {}).get("artifacts_plan") or {}).get("ordered_entries", [])
            if e.get("is_new")
        }
        entries = []
        new_ids = set()
        for line in tsv.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            try:
                aid = int(parts[0].strip())
            except ValueError:
                continue
            name = parts[1].strip()
            entries.append({"internal_id": aid, "zh-HANS": name})
            if name in new_names:
                new_ids.add(aid)
        qq_paste["artifacts_insertions"] = compute_artifact_insertions(entries, new_ids)
        return qq_paste

    def load_or_init_app_only_batch(self):
        udir = self.batch_dir(APP_ONLY_VERSION)
        batch = load_batch(udir)
        props_key = _current_app_props_key(self.repo_root)
        changed = batch is None
        if batch is None:
            batch = make_app_only_batch(props_key)
        changed = _sync_app_only_cycle(batch, props_key) or changed
        if _evaluate_resx_drift_gate(self.repo_root, self.cards_dir, batch)["has_drift"]:
            changed = set_workflow_flags(batch, {"qq_sync_pending": True, "workbook_verified": False}) or changed
        if changed:
            save_batch(udir, batch, allow_shared_write=self.allow_shared_write)
        return batch

    def start_app_only_cycle(self):
        with self._batch_lock:
            return self.load_or_init_app_only_batch()["app_props_key"]

    def complete_app_only_work(self, started_key, flags, require_built=False, drafts=None):
        with self._batch_lock:
            batch = self.load_or_init_app_only_batch()
            if batch.get("app_props_key") != started_key or _current_app_props_key(self.repo_root) != started_key:
                return False
            if require_built and not batch["workflow_state"].get("built"):
                return False
            if drafts is not None and drafts != (batch.get("changelog_draft", ""), batch.get("patch_notes_draft", "")):
                return False
            set_workflow_flags(batch, flags)
            save_batch(self.batch_dir(APP_ONLY_VERSION), batch, allow_shared_write=self.allow_shared_write)
            return True

    def _latch_app_only_qq_pending(self):
        with self._batch_lock:
            batch = self.load_or_init_app_only_batch()
            set_workflow_flags(batch, {"qq_sync_pending": True, "workbook_verified": False})
            save_batch(self.batch_dir(APP_ONLY_VERSION), batch, allow_shared_write=self.allow_shared_write)
            return batch["app_props_key"]

    def load_batch_bundle(self, version):
        version = _normalize_version(version)
        if version == APP_ONLY_VERSION:
            with self._batch_lock:
                batch = self.load_or_init_app_only_batch()
            return {"batch": batch, "review_hints": None, "qq_paste": None, "rollback_info": {"available": False}}
        udir = self.batch_dir(version)
        batch = load_batch(udir)
        if batch is None:
            return None
        refresh_batch_image_health(udir, batch)
        self._hydrate_batch_share_decks(batch)
        hints = load_json_file(udir / "review_hints.json", default=None)
        qq_paste = None
        if batch["workflow_state"].get("applied"):
            qq_paste = self._hydrate_qq_paste(batch, load_json_file(udir / "qq_doc_paste.json", default=None))
        return {
            "batch": batch, "review_hints": hints, "qq_paste": qq_paste,
            "rollback_info": has_rollback_snapshot(udir),
        }

    def run_subprocess_logged(self, cmd, log_fn, cwd=None, env=None, timeout=None, on_line=None):
        return _ops.run_subprocess_logged(
            cmd, log_fn, cwd=cwd or self.repo_root, env=env, timeout=timeout, on_line=on_line
        )

    def find_app_dir(self, configuration="Auto", exact_version=False):
        return _ops.find_app_dir(self.repo_root, configuration=configuration, exact_version=exact_version)

    def run_db_build(self, log_fn, build_images=True):
        return _ops.run_db_build(self, log_fn, build_images=build_images)

    def run_msbuild(self, log_fn, configuration="Release"):
        return _ops.run_msbuild(self, log_fn, configuration=configuration)

    def run_publish_and_package(self, log_fn, mode="patch", publish_dir=None):
        return _ops.run_publish_and_package(self, log_fn, mode=mode, publish_dir=publish_dir)

    def find_default_workbook_path(self):
        return _ops.find_default_workbook_path(self.cards_dir)

    def run_release_smoke_and_fast_verify(self, log_fn):
        return _ops.run_release_smoke_and_fast_verify(self, log_fn)

    def run_app_only_smoke_and_tests(self, log_fn):
        return _ops.run_app_only_smoke_and_tests(self, log_fn)


class StudioHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, context):
        self.studio_ctx = context
        super().__init__(server_address, handler_cls)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054):
            return
        self.studio_ctx.log(f"[HTTP Server Error] client={client_address}\n{traceback.format_exc()}")

    def server_close(self):
        try:
            super().server_close()
        finally:
            self.studio_ctx.close()


class StudioRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle_one_request(self):
        self._request_started = time.perf_counter()
        self._status = None
        self._error = ""
        try:
            super().handle_one_request()
        finally:
            if self._status is not None and (self.command in ("POST", "PUT", "DELETE") or self._status >= 400):
                elapsed = (time.perf_counter() - self._request_started) * 1000
                self.ctx.log(f"HTTP {self.command} {self.path} status={self._status} elapsed_ms={elapsed:.1f} error={self._error}")

    def send_response(self, code, message=None):
        self._status = int(code)
        super().send_response(code, message)

    def parse_request(self):
        parsed = super().parse_request()
        self._request_started = time.perf_counter()
        return parsed

    def send_error(self, code, message=None, explain=None):
        self._error = message or self.responses.get(code, ("",))[0]
        super().send_error(code, message, explain)

    def log_message(self, fmt, *args):
        return

    @property
    def ctx(self) -> StudioContext:
        return self.server.studio_ctx

    def _send_json(self, status, payload):
        self._error = payload.get("error", "")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self._status = None

    def _send_bytes(self, status, data, content_type, cache_control="no-store"):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self._status = None

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > 50 * 1024 * 1024:
            raise ValueError("Request body exceeds 50 MB limit")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            if path in ("/", "/index.html"):
                html = self.ctx.index_html_path.read_bytes()
                return self._send_bytes(HTTPStatus.OK, html, "text/html; charset=utf-8")
            if path.startswith("/static/"):
                rel = path[len("/static/"):]
                parts = [p for p in rel.split("/") if p]
                if not parts or ".." in parts or any(not SAFE_SEGMENT_RE.fullmatch(p) for p in parts):
                    raise ValueError(f"Invalid static asset path: {rel}")
                target = (self.ctx.web_dir / Path(*parts)).resolve()
                allowed_dirs = (self.ctx.web_dir.resolve(), (self.ctx.web_dir / "js").resolve())
                if target.parent not in allowed_dirs or target.suffix not in (".css", ".js"):
                    return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Static asset not found"})
                if not target.is_file():
                    return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Static asset not found"})
                ctype = "text/css; charset=utf-8" if target.suffix == ".css" else "application/javascript; charset=utf-8"
                return self._send_bytes(HTTPStatus.OK, target.read_bytes(), ctype)
            if path == "/favicon.ico":
                icon = self.ctx.repo_root / "src/LumiTracker/Assets/LumiTracker.ico"
                if icon.is_file():
                    return self._send_bytes(HTTPStatus.OK, icon.read_bytes(), "image/x-icon", "max-age=86400")
                return self._send_bytes(HTTPStatus.NO_CONTENT, b"", "image/x-icon", "max-age=86400")

            if path == "/api/ping":
                return self._send_json(HTTPStatus.OK, self.ctx.ping())
            if path == "/api/logs":
                query = urllib.parse.parse_qs(parsed.query)
                since = int(query.get("since", ["0"])[0])
                limit = max(1, min(1000, int(query.get("limit", ["500"])[0])))
                return self._send_json(HTTPStatus.OK, {"ok": True, **self.ctx.logger.tail(since, limit)})
            if path in ("/api/meta", "/api/state"):
                return self._handle_meta()
            if path == "/api/batches":
                return self._handle_list_batches()
            if path == "/api/props":
                return self._send_json(HTTPStatus.OK, {"ok": True, "props": read_build_props(self.ctx.repo_root)})
            if path == "/api/credentials":
                status = get_credentials_status(
                    repo_root=self.ctx.repo_root,
                    credentials_file=self.ctx.credentials_file,
                )
                return self._send_json(HTTPStatus.OK, {"ok": True, **status})
            if path == "/api/eagle/status":
                query = urllib.parse.parse_qs(parsed.query)
                quiet = query.get("quiet", ["0"])[0] in ("1", "true", "yes")
                ver = _normalize_version(query.get("version", [""])[0])
                res = plan_and_sync_eagle(self.ctx.cards_dir, execute=False, lightweight=quiet)
                reachable = not bool(res.get("skipped"))
                changed = self.ctx._last_eagle_reachable is not None and self.ctx._last_eagle_reachable != reachable
                self.ctx._last_eagle_reachable = reachable
                batch = None
                if not quiet and ver and ver != APP_ONLY_VERSION and res.get("ok") and reachable and int(res.get("total_to_add") or 0) == 0:
                    udir = self.ctx.batch_dir(ver)
                    with self.ctx._batch_lock:
                        loaded = load_batch(udir)
                        if loaded is not None:
                            loaded["workflow_state"]["eagle_synced"] = True
                            save_batch(udir, loaded, allow_shared_write=self.ctx.allow_shared_write)
                            batch = loaded
                if not quiet or changed:
                    if res.get("skipped"):
                        self.ctx.log(f"[Eagle Check] offline: {res.get('reason', '')}")
                    elif res.get("lightweight"):
                        self.ctx.log(f"[Eagle Check] online version={res.get('eagle_version', '')}")
                    else:
                        self.ctx.log(
                            f"[Eagle Check] online version={res.get('eagle_version', '')} "
                            f"missing={res.get('total_to_add', 0)}"
                        )
                out = {**res, "reachable": reachable}
                if batch is not None:
                    out["batch"] = batch
                return self._send_json(HTTPStatus.OK, out)
            if path == "/api/jobs":
                return self._send_json(HTTPStatus.OK, {"ok": True, "jobs": self.ctx.jobs.list_recent()})

            m_job = re.match(r"^/api/jobs/([A-Za-z0-9_-]+)(?:/logs)?$", path)
            if m_job:
                query = urllib.parse.parse_qs(parsed.query)
                include_logs = query.get("include_logs", ["1"])[0] not in ("0", "false", "no")
                job = self.ctx.jobs.get(m_job.group(1), include_logs=include_logs)
                if job is None:
                    return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Job not found"})
                return self._send_json(HTTPStatus.OK, {"ok": True, "job": job})

            m_batch = re.match(r"^/api/batch/([^/]+)$", path)
            if m_batch:
                bundle = self.ctx.load_batch_bundle(m_batch.group(1))
                if bundle is None:
                    return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
                return self._send_json(HTTPStatus.OK, {"ok": True, **bundle})

            m_qq = re.match(r"^/api/batch/([^/]+)/qq-paste$", path)
            if m_qq:
                qq_ver = _normalize_version(m_qq.group(1))
                if qq_ver == APP_ONLY_VERSION:
                    raise ValueError("纯程序发布模式不支持卡牌操作。")
                udir = self.ctx.batch_dir(qq_ver)
                batch = load_batch(udir)
                if batch is not None and batch["workflow_state"].get("applied"):
                    cached = load_json_file(udir / "qq_doc_paste.json", default=None)
                    if cached is not None:
                        return self._send_json(
                            HTTPStatus.OK,
                            {"ok": True, "qq_paste": self.ctx._hydrate_qq_paste(batch, cached), "source": "saved"},
                        )
                plan = plan_update(self.ctx.cards_dir, udir)
                return self._send_json(HTTPStatus.OK, {"ok": True, "qq_paste": plan.qq_paste, "source": "preview"})

            m_cost = re.match(r"^/assets/costs/([^/]+)$", path)
            if m_cost:
                name = _safe_segment(m_cost.group(1), "cost asset")
                for base in (self.ctx.cards_dir / "costs", self.ctx.assets_dir / "images/costs"):
                    candidate = base / name
                    if candidate.is_file():
                        return self._send_bytes(HTTPStatus.OK, candidate.read_bytes(), "image/png", "max-age=3600")
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Cost icon not found"})

            m_avatar = re.match(r"^/assets/avatars/(\d+)\.png$", path)
            if m_avatar:
                cid = m_avatar.group(1)
                candidate = self.ctx.assets_dir / "images/avatars" / f"{cid}.png"
                if not candidate.is_file():
                    cards_av = self.ctx.cards_dir / "avatars"
                    matches = sorted(cards_av.glob(f"avatar_{cid}_*.png")) if cards_av.is_dir() else []
                    candidate = matches[0] if matches else None
                if candidate and candidate.is_file():
                    return self._send_bytes(HTTPStatus.OK, candidate.read_bytes(), "image/png", "max-age=3600")
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Avatar asset not found"})

            m_snap = re.match(r"^/assets/snapshots/(\d+)\.jpg$", path)
            if m_snap:
                aid = m_snap.group(1)
                candidate = self.ctx.assets_dir / "images/snapshots" / f"{aid}.jpg"
                if candidate.is_file():
                    return self._send_bytes(HTTPStatus.OK, candidate.read_bytes(), "image/jpeg", "max-age=3600")
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Snapshot asset not found"})

            m_img = re.match(r"^/batch-images/([^/]+)/([^/]+)$", path)
            if m_img:
                udir = self.ctx.batch_dir(m_img.group(1))
                fname = _safe_segment(m_img.group(2), "image filename")
                img_path = udir / "images" / fname
                if not img_path.is_file():
                    return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Image not found"})
                ctype = mimetypes.guess_type(str(img_path))[0] or "image/png"
                return self._send_bytes(HTTPStatus.OK, img_path.read_bytes(), ctype)

            return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self._status = None
            return
        except ValueError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self.ctx.log(traceback.format_exc())
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            body = self._read_json_body()

            if path == "/api/ops/open-logs":
                self.ctx.logs_dir.mkdir(parents=True, exist_ok=True)
                if self.ctx.opener is None:
                    raise ValueError("Opening the log directory requires Windows.")
                self.ctx.opener(str(self.ctx.logs_dir))
                return self._send_json(HTTPStatus.OK, {"ok": True})

            if path == "/api/shutdown":
                return self._handle_shutdown(body)

            if path == "/api/changelog/validate":
                return self._send_json(HTTPStatus.OK, validate_trilingual_changelog(body.get("text", "")))

            if path == "/api/props":
                return self._handle_update_props(body)
            if path == "/api/props/check-remote":
                return self._handle_check_remote_version(body)
            if path == "/api/credentials":
                return self._handle_update_credentials(body)
            if path == "/api/credentials/verify":
                return self._handle_verify_credentials(body)
            if path == "/api/language/sync-resx":
                return self._handle_sync_resx_language(body)
            if path == "/api/qq-docs/diff":
                return self._handle_qq_docs(body, execute=False)
            if path == "/api/qq-docs/sync":
                return self._handle_qq_docs(body, execute=True)

            if path == "/api/ops/build":
                return self._handle_ops_build(body)
            if path == "/api/ops/verify-fast":
                return self._handle_ops_verify_fast(body)
            if path == "/api/ops/launch-app":
                return self._handle_ops_launch(body)
            if path == "/api/ops/package":
                return self._handle_ops_package(body)
            if path == "/api/ops/release-dry-run":
                return self._handle_ops_release_dry_run(body)
            if path == "/api/ops/release-execute":
                return self._handle_ops_release_execute(body)

            m_act = re.match(r"^/api/batch/([^/]+)/([a-z0-9-]+)$", path)
            if m_act:
                ver, action = _normalize_version(m_act.group(1)), m_act.group(2)
                if ver == APP_ONLY_VERSION and action in {
                    "fetch", "rescan-obc", "enrich-tokens", "announcement", "decode-share-codes",
                    "insert-placeholder", "encode-test-codes", "upload-image", "switch-image-source",
                    "dry-run", "apply-and-build", "rollback", "reset-draft", "eagle-sync",
                }:
                    raise ValueError("纯程序发布模式不支持卡牌操作。")
                if action == "save":
                    return self._handle_batch_save(ver, body)
                if action == "fetch":
                    return self._handle_batch_fetch(ver, body)
                if action == "rescan-obc":
                    return self._handle_batch_rescan_obc(ver, body)
                if action == "enrich-tokens":
                    return self._handle_enrich_tokens(ver, body)
                if action == "announcement":
                    return self._handle_announcement(ver, body)
                if action == "decode-share-codes":
                    return self._handle_decode_share_codes(ver, body)
                if action == "insert-placeholder":
                    return self._handle_insert_placeholder(ver, body)
                if action == "encode-test-codes":
                    return self._handle_encode_test_codes(ver, body)
                if action == "upload-image":
                    return self._handle_upload_image(ver, body)
                if action == "switch-image-source":
                    return self._handle_switch_image_source(ver, body)
                if action == "dry-run":
                    return self._handle_batch_dry_run(ver)
                if action == "apply-and-build":
                    return self._handle_apply_and_build(ver, body)
                if action == "run-stage3-pipeline":
                    return self._handle_run_stage3_pipeline(ver, body)
                if action == "rollback":
                    return self._handle_rollback(ver, body)
                if action == "reset-draft":
                    ok, blocking = self.ctx._domain_locks.try_acquire("cards_write")
                    if not ok:
                        return self._send_json(
                            HTTPStatus.CONFLICT,
                            {"ok": False, "error": self.ctx._domain_locks.conflict_message("cards_write", blocking)},
                        )
                    try:
                        with self.ctx._batch_lock:
                            result = reset_batch_draft(self.ctx.batch_dir(ver), self.ctx.allow_shared_write)
                    finally:
                        self.ctx._domain_locks.release("cards_write")
                    return self._send_json(HTTPStatus.OK, {"ok": True, "result": result})
                if action == "verify-workbook":
                    return self._handle_verify_workbook(ver, body)
                if action == "eagle-sync":
                    return self._handle_eagle_sync(ver, body)

            return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self._status = None
            return
        except ValueError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self.ctx.log(traceback.format_exc())
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    def _handle_meta(self):
        gen_dir = self.ctx.cards_dir / "generated"
        shares = read_csv_rows(gen_dir / "share_code.csv")
        chars = read_csv_rows(gen_dir / "characters.csv")
        actions = read_csv_rows(gen_dir / "actions.csv")
        tokens = read_csv_rows(gen_dir / "tokens.csv")
        char_shares = [
            {"share_id": r["share_id"], "internal_id": r["internal_id"], "name": r["name"]}
            for r in shares
            if int(r.get("is_character") or 0) == 1
        ]
        existing_cards = {
            "action": [
                {
                    "id": int(r["id"]), "zh-HANS": r.get("zh-HANS", ""),
                    "ja-JP": r.get("ja-JP", ""), "en-US": r.get("en-US", ""),
                    "type": r.get("type", ""), "element": r.get("element", ""), "cost": r.get("cost", ""),
                }
                for r in actions if str(r.get("id", "")).isdigit()
            ],
            "character": [
                {
                    "id": int(r["id"]), "zh-HANS": r.get("zh-HANS", ""),
                    "ja-JP": r.get("ja-JP", ""), "en-US": r.get("en-US", ""),
                    "element": r.get("element", ""),
                    "zh-HANS_short": r.get("zh-HANS_short", ""),
                    "ja-JP_short": r.get("ja-JP_short", ""),
                    "en-US_short": r.get("en-US_short", ""),
                }
                for r in chars if str(r.get("id", "")).isdigit()
            ],
            "token": [
                {
                    "id": int(r["id"]), "zh-HANS": r.get("zh-HANS", ""),
                    "ja-JP": r.get("ja-JP", ""), "en-US": r.get("en-US", ""),
                    "type": r.get("type", ""), "element": r.get("element", ""), "cost": r.get("cost", ""),
                }
                for r in tokens if str(r.get("id", "")).isdigit()
            ],
        }
        max_sid = max((int(r["share_id"]) for r in shares if r.get("share_id")), default=0)
        next_token_id = max((int(r["id"]) for r in tokens if str(r.get("id", "")).isdigit()), default=-1) + 1
        cards_meta = read_cards_metadata(self.ctx.cards_dir)
        return self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "cards_dir": str(self.ctx.cards_dir),
                **self.ctx.ping(),
                "logs_dir": str(self.ctx.logs_dir),
                "log_file": str(self.ctx.log_file),
                "updates_root": str(self.ctx.updates_root),
                "initial_version": self.ctx.initial_version,
                "cards_metadata": cards_meta,
                "cards_version": str((cards_meta or {}).get("game_version") or ""),
                "db_version": read_runtime_db_version(self.ctx.assets_dir),
                "props": read_build_props(self.ctx.repo_root),
                "credentials": get_credentials_status(
                    repo_root=self.ctx.repo_root,
                    credentials_file=self.ctx.credentials_file,
                ),
                "language_resx_drift": check_language_resx_drift(self.ctx.repo_root, self.ctx.cards_dir),
                "release_ready": self.ctx.find_app_dir("Release") is not None,
                "default_workbook_path": self.ctx.find_default_workbook_path(),
                "character_element_options": CHARACTER_ELEMENT_OPTIONS,
                "element_options": COST_ELEMENT_OPTIONS,
                "type_options": ACTION_TYPE_OPTIONS,
                "element_labels": ELEMENT_LABELS_ZH,
                "type_labels": ACTION_TYPE_LABELS_ZH,
                "snapshot_rules": SNAPSHOT_RULES,
                "existing_char_count": len(chars),
                "existing_share_max": max_sid,
                "existing_token_next_id": next_token_id,
                "existing_characters": char_shares,
                "existing_cards": existing_cards,
            },
        )

    def _handle_list_batches(self):
        batches = []
        if self.ctx.updates_root.is_dir():
            for child in sorted(self.ctx.updates_root.iterdir(), reverse=True):
                if not child.is_dir() or child.name.rstrip(". ").casefold() == APP_ONLY_VERSION.casefold():
                    continue
                b = load_batch(child)
                if b is None or is_app_only_batch(b):
                    continue
                batches.append(
                    {
                        "version": b.get("version") or child.name,
                        "game_version": b.get("game_version") or "",
                        "updated_at": b.get("updated_at") or "",
                        "characters": len(b.get("characters") or []),
                        "actions": len(b.get("actions") or []),
                        "token_candidates": len(b.get("token_candidates") or []),
                        "patches": len(b.get("patches") or []),
                        "workflow_state": b.get("workflow_state") or dict(DEFAULT_WORKFLOW_STATE),
                    }
                )
        return self._send_json(HTTPStatus.OK, {"ok": True, "batches": batches})

    def _handle_batch_save(self, version, body):
        udir = self.ctx.batch_dir(version)
        if version == APP_ONLY_VERSION:
            with self.ctx._batch_lock:
                batch = self.ctx.load_or_init_app_only_batch()
                for key in ("changelog_draft", "patch_notes_draft"):
                    if key in body and body[key] != batch.get(key):
                        batch[key] = body[key]
                        set_workflow_flags(batch, {"release_dry_run_ok": False})
                if body.get("app_props_key") == batch.get("app_props_key") and "manual_checklist" in body:
                    batch["manual_checklist"] = body["manual_checklist"]
                save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return self._send_json(HTTPStatus.OK, {"ok": True, "batch": batch})
        editable_keys = (
            "game_version",
            "characters",
            "actions",
            "tokens",
            "token_candidates",
            "patches",
            "artifacts_plan",
            "announcement",
            "share_codes",
            "changelog_draft",
            "patch_notes_draft",
            "manual_checklist",
            "hints_review",
        )
        draft_content_keys = (
            "game_version",
            "characters",
            "actions",
            "tokens",
            "token_candidates",
            "patches",
            "artifacts_plan",
            "share_codes",
        )
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is None:
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
            draft_changed = any(key in body and body[key] != batch.get(key) for key in draft_content_keys)
            if draft_changed and self.ctx._applying_version == udir.name:
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": "当前批次正在写入 cards/，请等待写入完成后再保存草稿修改。"},
                )
            changelog_changed = (
                ("changelog_draft" in body and body["changelog_draft"] != batch.get("changelog_draft"))
                or ("patch_notes_draft" in body and body["patch_notes_draft"] != batch.get("patch_notes_draft"))
            )
            for key in editable_keys:
                if key in body:
                    batch[key] = body[key]
            if isinstance(body.get("workflow_state"), dict):
                batch["workflow_state"].update(body["workflow_state"])
            if draft_changed:
                set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True)
            if changelog_changed:
                set_workflow_flags(batch, {"release_dry_run_ok": False})
            refresh_batch_image_health(udir, batch)
            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(HTTPStatus.OK, {"ok": True, "batch": batch})

    def _handle_announcement(self, version, body):
        batch_path = check_write(self.ctx.batch_dir(version) / "batch.json", self.ctx.allow_shared_write)
        if not batch_path.is_file():
            return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "请先创建批次。"})
        announcement_input = body.get("announcement")
        if not isinstance(announcement_input, str) or not miyoushe.parse_post_id(announcement_input):
            raise ValueError("请输入有效的米游社公告链接或帖子编号。")
        try:
            announcement = miyoushe.fetch_announcement(announcement_input.strip())
            if not announcement or not miyoushe.parse_post_id(announcement.get("post_id")):
                raise ValueError("未找到有效的帖子编号")
        except Exception as exc:
            raise ValueError(f"公告获取失败，请检查链接或稍后重试：{exc}") from exc
        # Reload under lock after network request to preserve edits saved while fetching.
        with self.ctx._batch_lock:
            batch = load_json_file(batch_path)
            if not announcement.get("recent_posts"):
                announcement["recent_posts"] = (batch.get("announcement") or {}).get("recent_posts", [])
            excerpts = announcement.get("tcg_excerpts") or []
            batch["announcement"] = announcement
            batch.setdefault("sources_status", {})["miyoushe"] = {"ok": True, "excerpts": len(excerpts)}
            save_json_atomic(batch_path, batch)
        warning = "" if excerpts else f"已切换至「{announcement.get('title', '')}」，但该帖未包含「七圣召唤」更新段落。"
        return self._send_json(HTTPStatus.OK, {"ok": True, "has_tcg_excerpts": bool(excerpts), "warning": warning, "batch": batch})

    def _handle_batch_fetch(self, version, body):
        udir = self.ctx.batch_dir(version)
        existing = load_batch(udir)
        if (existing is not None and existing["workflow_state"].get("applied")) or (udir / ROLLBACK_DIR_NAME).exists():
            return self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "该批次已写入 cards/，重新拉取前请先撤销写入。"},
            )
        ann = str(body.get("announcement") or "").strip()
        use_cs = bool(body.get("use_cardsquare", True))
        use_obc = bool(body.get("use_obc", True))
        use_ann = bool(body.get("use_announcement", True))

        def _work(log_fn):
            set_prog = getattr(log_fn, "set_progress", lambda data: None)
            set_prog({"pct": 5, "detail": "准备拉取数据源"})

            def _tracked_log(msg):
                text = str(msg)
                if "[1/4]" in text:
                    set_prog({"pct": 15, "detail": "拉取 Yatta 三语库"})
                elif "[2/4]" in text:
                    set_prog({"pct": 35, "detail": "拉取卡牌广场立绘"})
                elif "[3/4]" in text:
                    set_prog({"pct": 55, "detail": "拉取 OBC 卡图与衍生卡"})
                elif "[4/4]" in text:
                    set_prog({"pct": 72, "detail": "拉取米游社公告"})
                elif "Downloading " in text:
                    set_prog({"pct": 88, "detail": "并行下载卡图与头像"})
                log_fn(msg)

            batch = fetch_batch(
                version=_safe_segment(version, "version"),
                cards_dir=self.ctx.cards_dir,
                updates_dir=udir,
                announcement_input=ann,
                allow_shared_write=self.ctx.allow_shared_write,
                use_cardsquare=use_cs,
                use_obc=use_obc,
                use_announcement=use_ann,
                log_cb=_tracked_log,
                batch_lock=self.ctx._batch_lock,
            )
            set_prog({"pct": 100, "detail": "拉取完成"})
            return {
                "version": batch["version"],
                "characters": len(batch["characters"]),
                "actions": len(batch["actions"]),
                "token_candidates": len(batch["token_candidates"]),
                "patches": len(batch["patches"]),
            }

        if body.get("sync"):
            res = _work(lambda m: None)
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **self.ctx.load_batch_bundle(version)})
        job_id, err_msg = self.ctx.start_domain_job("fetch", f"fetch {version}", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_batch_rescan_obc(self, version, body):
        udir = self.ctx.batch_dir(version)

        def _work(log_fn):
            set_prog = getattr(log_fn, "set_progress", lambda data: None)
            set_prog({"pct": 15, "detail": "扫描 OBC 图库与衍生卡"})

            def _tracked_log(msg):
                text = str(msg)
                if "Downloading " in text or "Enriching " in text:
                    set_prog({"pct": 70, "detail": "补查词条与下载增量图"})
                log_fn(msg)

            res = rescan_obc_batch(
                version=_safe_segment(version, "version"),
                cards_dir=self.ctx.cards_dir,
                updates_dir=udir,
                allow_shared_write=self.ctx.allow_shared_write,
                log_cb=_tracked_log,
                batch_lock=self.ctx._batch_lock,
            )
            set_prog({"pct": 100, "detail": "增量补图完成"})
            return {"added": res["added"], "backfilled": res["backfilled"], "noise_filtered": res["noise_filtered"]}

        if body.get("sync"):
            res = _work(lambda m: None)
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **self.ctx.load_batch_bundle(version)})
        job_id, err_msg = self.ctx.start_domain_job("fetch", f"rescan-obc {version}", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_enrich_tokens(self, version, body):
        udir = self.ctx.batch_dir(version)
        with self.ctx._batch_lock:
            batch = load_batch(udir)
        if batch is None:
            return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})

        def _cand_key(row):
            cid = str(row.get("obc_content_id") or "").strip()
            if cid:
                return ("cid", cid)
            icon = str(row.get("icon_name") or "").strip()
            if icon:
                return ("icon", icon)
            return ("name", normalize_name(row.get("zh-HANS", "")))

        def _work(log_fn):
            with self.ctx._batch_lock:
                snap = load_batch(udir)
                if snap is None:
                    raise ValueError("Batch not found")
                cands = snap.get("token_candidates") or []
                idx = body.get("index")
                if idx is not None and 0 <= int(idx) < len(cands):
                    work_copies = [dict(cands[int(idx)])]
                else:
                    work_copies = [dict(c) for c in cands]

            yatta_bulk = None
            try:
                yatta_bulk = yatta.fetch_bulk_all_langs()
            except Exception as exc:
                log_fn(f"Yatta catalog unavailable during token enrichment: {exc}")
            enriched = token_enrich.enrich_obc_token_candidates(
                work_copies,
                yatta_bulk=yatta_bulk,
                log_cb=log_fn,
                enable_fandom=bool(body.get("enable_fandom", True)),
            )
            if not enriched:
                return {"enriched": 0}

            # Reload latest batch under lock and merge only reference/missing enrichment fields.
            by_key = {_cand_key(c): c for c in work_copies}
            merged = 0
            with self.ctx._batch_lock:
                latest = load_batch(udir)
                if latest is None:
                    raise ValueError("Batch not found")
                for target in latest.get("token_candidates") or []:
                    src = by_key.get(_cand_key(target))
                    if src is None:
                        continue
                    row_changed = False
                    for ref_field in ("parent_name", "parent_context", "enrichment_source"):
                        val = str(src.get(ref_field) or "").strip()
                        if val and (ref_field == "enrichment_source" or not str(target.get(ref_field) or "").strip()):
                            if target.get(ref_field) != val:
                                target[ref_field] = val
                                row_changed = True
                    src_desc = str(src.get("description") or "").strip()
                    cur_desc = str(target.get("description") or "").strip()
                    if src_desc and (not cur_desc or (cur_desc.startswith("[") and cur_desc.endswith("]") and src_desc != cur_desc)):
                        target["description"] = src_desc
                        row_changed = True
                    for lang_field in ("en-US", "ja-JP"):
                        if not str(target.get(lang_field) or "").strip() and str(src.get(lang_field) or "").strip():
                            target[lang_field] = src[lang_field]
                            row_changed = True
                    if (
                        src.get("element_verified")
                        and src.get("element")
                        and not target.get("element_verified")
                        and str(target.get("element") or "Same") == "Same"
                    ):
                        target["element"] = src["element"]
                        target["element_verified"] = True
                        if not str(target.get("cost") or "").strip() and str(src.get("cost") or "").strip():
                            target["cost"] = src["cost"]
                        row_changed = True
                    if row_changed:
                        merged += 1
                if merged:
                    save_batch(udir, latest, allow_shared_write=self.ctx.allow_shared_write)
            return {"enriched": merged}

        if body.get("sync"):
            res = _work(lambda m: None)
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **self.ctx.load_batch_bundle(version)})
        job_id = self.ctx.jobs.start(f"enrich-tokens {version}", _work)
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_decode_share_codes(self, version, body):
        udir = self.ctx.batch_dir(version)
        raw_codes = body.get("codes") or []
        if isinstance(raw_codes, str):
            raw_codes = [line.strip() for line in raw_codes.splitlines() if line.strip()]
        shares = read_csv_rows(self.ctx.cards_dir / "generated/share_code.csv")
        chars_csv = self.ctx.cards_dir / "generated/characters.csv"
        acts_csv = self.ctx.cards_dir / "generated/actions.csv"
        existing_characters = read_csv_rows(chars_csv) if chars_csv.is_file() else []
        existing_actions = read_csv_rows(acts_csv) if acts_csv.is_file() else []
        apply_flag = bool(body.get("apply_to_batch", True))

        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is None:
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
            characters = body.get("characters", batch.get("characters")) or []
            actions = body.get("actions", batch.get("actions")) or []
            analysis = analyze_share_codes(
                raw_codes,
                shares,
                characters,
                actions,
                existing_characters=existing_characters,
                existing_actions=existing_actions,
            )
            if analysis["errors"]:
                return self._send_json(HTTPStatus.OK, {"ok": False, "analysis": analysis})
            if not apply_flag:
                return self._send_json(HTTPStatus.OK, {"ok": True, "analysis": analysis})
            applied_res = apply_share_code_analysis(batch, raw_codes, analysis)
            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "applied": applied_res["applied"],
                "blocked_conflicts": applied_res["blocked_conflicts"],
                "analysis": analysis,
                "batch": batch,
            },
        )

    def _handle_insert_placeholder(self, version, body):
        udir = self.ctx.batch_dir(version)
        sid = int(body["share_id"])
        name = f"Unknown{sid}"
        placeholder_png = check_write(udir / "images" / f"{name}.png", self.ctx.allow_shared_write)
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is None:
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
            for existing in batch.get("actions") or []:
                if str(existing.get("share_id")) == str(sid) or existing.get("zh-HANS") == name:
                    return self._send_json(HTTPStatus.OK, {"ok": True, "already_exists": True, "batch": batch})

            placeholder_png.parent.mkdir(parents=True, exist_ok=True)
            if not placeholder_png.is_file():
                empty_src = self.ctx.cards_dir / "empty.png"
                if empty_src.is_file():
                    with Image.open(empty_src) as img:
                        img.convert("RGBA").resize((420, 720)).save(placeholder_png, format="PNG")
                else:
                    Image.new("RGBA", (420, 720), (30, 35, 48, 255)).save(placeholder_png, format="PNG")

            new_row = {
                "yatta_id": "",
                "zh-HANS": name,
                "ja-JP": name,
                "en-US": name,
                "type": "Event",
                "element": "Same",
                "cost": "0",
                "snapshot_top": 80,
                "snapshot_tier": 1,
                "snapshot_reason": "UnknownNNN placeholder default (80)",
                "share_id": str(sid),
                "character_share_id": "",
                "icon_name": name,
                "card_image_source": "placeholder",
                "is_placeholder": True,
            }
            batch.setdefault("actions", []).append(new_row)
            set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True)
            refresh_batch_image_health(udir, batch)
            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(HTTPStatus.OK, {"ok": True, "row": new_row, "batch": batch})

    def _encode_test_codes_for_batch(self, batch, key_val=None, allow_fallback_only=True):
        shares = read_csv_rows(self.ctx.cards_dir / "generated/share_code.csv")
        fb_chars = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 1]
        fb_actions = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 0]
        new_chars = [int(r["share_id"]) for r in (batch.get("characters") or []) if str(r.get("share_id") or "").strip()]
        new_actions = [int(r["share_id"]) for r in (batch.get("actions") or []) if str(r.get("share_id") or "").strip()]
        return generate_test_deck_codes(
            new_chars,
            new_actions,
            fb_chars,
            fb_actions,
            key=key_val,
            allow_fallback_only=allow_fallback_only,
        )

    def _handle_encode_test_codes(self, version, body):
        udir = self.ctx.batch_dir(version)
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is None:
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
            key = body.get("key")
            key_val = int(key) if key is not None and str(key).strip() != "" else None
            decks = self._encode_test_codes_for_batch(batch, key_val=key_val, allow_fallback_only=True)
            batch["test_decks"] = decks
            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        keys = ", ".join(str(d["key"]) for d in decks)
        self.ctx.log(f"[Test Codes {version}] Generated {len(decks)} deck code(s) (keys: {keys})")
        return self._send_json(HTTPStatus.OK, {"ok": True, "decks": decks})

    def _handle_upload_image(self, version, body):
        udir = self.ctx.batch_dir(version)
        filename = _safe_segment(body.get("filename", ""), "filename")
        if not filename.lower().endswith(".png"):
            filename += ".png"
        b64 = str(body.get("data_base64") or "")
        if "," in b64:
            b64 = b64.split(",", 1)[1]
        raw = base64.b64decode(b64)
        dest = check_write(udir / "images" / filename, self.ctx.allow_shared_write)
        kind = "avatar" if body.get("kind") == "avatar" else "card"
        row_group = body.get("row_group")
        row_index = body.get("row_index")
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is None:
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            health = inspect_image_health(dest, kind=kind)
            if row_group in ("characters", "actions", "tokens", "token_candidates") and isinstance(row_index, int):
                rows = batch.get(row_group) or []
                if 0 <= row_index < len(rows):
                    src_field = "avatar_image_source" if kind == "avatar" else "card_image_source"
                    rows[row_index][src_field] = "manual"
            set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True)
            refresh_batch_image_health(udir, batch)
            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(HTTPStatus.OK, {"ok": True, "health": health, "batch": batch})

    def _handle_switch_image_source(self, version, body):
        udir = self.ctx.batch_dir(version)
        row_group = body.get("row_group")
        row_index = int(body.get("row_index", -1))
        slot = "avatar" if body.get("slot") == "avatar" else "card"
        source = str(body.get("source") or "").strip().lower()
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is None:
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
            rows = batch.get(row_group) or []
            if not (0 <= row_index < len(rows)):
                raise ValueError("Invalid row_index")
            row = rows[row_index]
            urls = row.get("image_urls") or {}
            url_map = {
                ("card", "cardsquare"): (urls.get("cardsquare_card"), cardsquare.CARDSQUARE_HEADERS, False),
                ("avatar", "cardsquare"): (urls.get("cardsquare_avatar"), cardsquare.CARDSQUARE_HEADERS, False),
                ("card", "obc"): (urls.get("obc_card") or row.get("obc_icon_url"), obc.OBC_HEADERS, False),
                ("card", "yatta"): (urls.get("yatta_card") or yatta.icon_url(row.get("icon_name", "")), None, True),
            }
            if (slot, source) not in url_map:
                raise ValueError(f"Unsupported source switch: {slot}/{source}")
            url, headers, allow_webp = url_map[(slot, source)]
            if not url:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"No URL recorded for {source}"})
            stem = row["avatar_name"] if slot == "avatar" else row["icon_name"]
            icon_key = row.get("icon_name", "")
        dest = check_write(udir / "images" / f"{stem}.png", self.ctx.allow_shared_write)
        res = download_png(url, dest, headers=headers, allow_webp_convert=allow_webp, overwrite=True)
        if not res.get("ok"):
            return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": res.get("error", "Download failed")})
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is None:
                return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
            rows = batch.get(row_group) or []
            target = rows[row_index] if 0 <= row_index < len(rows) and rows[row_index].get("icon_name", "") == icon_key else next(
                (r for r in rows if r.get("icon_name", "") == icon_key), None
            )
            if target is not None:
                target["avatar_image_source" if slot == "avatar" else "card_image_source"] = source
            set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True)
            refresh_batch_image_health(udir, batch)
            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(HTTPStatus.OK, {"ok": True, "batch": batch})

    def _handle_batch_dry_run(self, version):
        udir = self.ctx.batch_dir(version)
        try:
            plan = plan_update(self.ctx.cards_dir, udir)
        except Exception as exc:
            with self.ctx._batch_lock:
                batch = load_batch(udir)
                if batch is not None and set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True):
                    save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            self.ctx.log(f"=== [Dry-Run {version} FAILED] ===\n{exc}")
            raise
        report = format_plan_report(plan, dry_run=True, allow_shared_write=self.ctx.allow_shared_write)
        self.ctx.log(f"=== [Dry-Run {version}] ===\n{report}")
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is not None:
                batch["workflow_state"]["dry_run_ok"] = True
                save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "report": report,
                "rollback_info": has_rollback_snapshot(udir),
                "summary": plan.summary,
                "has_artifact": plan.has_artifact,
                "qq_paste": plan.qq_paste,
                "writes": [
                    {
                        "destination": str(w.destination),
                        "kind": "PNG" if w.source is not None else w.destination.suffix.lstrip(".").upper(),
                        "operation": "overwrite" if w.destination.exists() else "create",
                    }
                    for w in plan.writes
                ],
                "batch": batch,
            },
        )

    def _execute_apply_and_db_step(self, udir, log_fn, run_db=True, run_images=True, existing_plan=None):
        """Shared transactional apply + DB rebuild step supporting applied=true && db_built=false resume."""
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            wf = dict((batch or {}).get("workflow_state") or {})
        plan = existing_plan
        if not wf.get("applied"):
            if (udir / ROLLBACK_DIR_NAME).exists():
                raise RuntimeError(
                    f"检测到未消费的 {ROLLBACK_DIR_NAME}/ 快照（上次写入可能部分恢复失败），"
                    "请先执行「撤销本次写入」还原后再重试。"
                )
            with self.ctx._batch_lock:
                self.ctx._applying_version = udir.name
            try:
                if plan is None:
                    log_fn(f"Planning transactional update into {self.ctx.cards_dir} ...")
                    plan = plan_update(self.ctx.cards_dir, udir)
                    log_fn(format_plan_report(plan, dry_run=False, allow_shared_write=self.ctx.allow_shared_write))
                save_rollback_snapshot(udir, plan, allow_shared_write=self.ctx.allow_shared_write)
                try:
                    apply_planned_writes(plan, allow_shared_write=self.ctx.allow_shared_write)
                except PartialRecoveryError:
                    # Preserve .rollback/ because in-memory recovery left unrecovered files.
                    raise
                except BaseException:
                    shutil.rmtree(check_write(udir / ROLLBACK_DIR_NAME, self.ctx.allow_shared_write))
                    raise
                # Commit applied=True before derived QQ Docs export so failure cannot lose applied state.
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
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
                            "packaged_mode": "",
                        })
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
                        wf = dict(batch["workflow_state"])
            finally:
                with self.ctx._batch_lock:
                    if self.ctx._applying_version == udir.name:
                        self.ctx._applying_version = None
            write_qq_sync_artifacts(udir, plan, allow_shared_write=self.ctx.allow_shared_write)
            log_fn("cards/ update applied and QQ Docs sync artifacts written.")
        else:
            log_fn("cards/ already applied; preserving rollback snapshot and skipping re-apply.")

        if run_db and not wf.get("db_built"):
            self.ctx.run_db_build(log_fn, build_images=run_images)
            with self.ctx._batch_lock:
                batch = load_batch(udir)
                if batch is not None:
                    set_workflow_flags(batch, {
                        "db_built": True,
                        "built": False,
                        "fast_verified": False,
                        "packaged": False,
                        "packaged_mode": "",
                    })
                    save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
                    wf = dict(batch["workflow_state"])
        elif run_db:
            log_fn("Runtime database already built; skipping DB rebuild.")

        qq_paste = plan.qq_paste if plan is not None else load_json_file(udir / "qq_doc_paste.json", default=None)
        summary = plan.summary if plan is not None else {"resumed_db_only": True}
        return {"summary": summary, "qq_paste": qq_paste, "workflow_state": wf}

    def _handle_apply_and_build(self, version, body):
        udir = self.ctx.batch_dir(version)
        run_db = bool(body.get("build_db", True))
        run_images = bool(body.get("build_images", True))
        run_fast = bool(body.get("run_fast_verify", False))

        def _work(log_fn):
            set_prog = getattr(log_fn, "set_progress", lambda data: None)
            set_prog({"pct": 25, "detail": "写入 cards/ 并生成数据库"})
            step_res = self._execute_apply_and_db_step(
                udir, log_fn, run_db=run_db, run_images=run_images,
            )
            if run_fast:
                set_prog({"pct": 70, "detail": "冒烟与快速回归"})
                self.ctx.run_release_smoke_and_fast_verify(log_fn)
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    if batch is not None:
                        batch["workflow_state"]["fast_verified"] = True
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            set_prog({"pct": 100, "detail": "写入与建库完成"})
            return {"summary": step_res["summary"], "qq_paste": step_res["qq_paste"]}

        if body.get("sync"):
            ok, blocking = self.ctx._domain_locks.try_acquire("cards_write")
            if not ok:
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": self.ctx._domain_locks.conflict_message("cards_write", blocking)},
                )
            try:
                res = _work(lambda m: None)
            finally:
                self.ctx._domain_locks.release("cards_write")
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **self.ctx.load_batch_bundle(version)})
        job_id, err_msg = self.ctx.start_domain_job("cards_write", f"apply-and-build {version}", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_run_stage3_pipeline(self, version, body):
        if version == APP_ONLY_VERSION:
            return self._handle_app_only_pipeline(body)
        udir = self.ctx.batch_dir(version)
        if load_batch(udir) is None:
            return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})

        def _work(log_fn):
            steps = [
                {"id": "dry_run", "label": "预检 Dry-Run", "status": "pending"},
                {"id": "apply_db", "label": "写入并重建 DB", "status": "pending"},
                {"id": "build", "label": "编译 Release x64", "status": "pending"},
                {"id": "verify", "label": "冒烟与快速回归", "status": "pending"},
                {"id": "test_codes", "label": "生成测试码", "status": "pending"},
            ]
            set_prog = getattr(log_fn, "set_progress", lambda data: None)

            def mark(step_id, status):
                detail = ""
                done_count = 0
                for s in steps:
                    if s["id"] == step_id:
                        s["status"] = status
                    if s["status"] in ("done", "skipped"):
                        done_count += 1
                    elif s["status"] == "running":
                        detail = s["label"]
                pct = int(done_count * 100 / len(steps))
                if not detail and done_count < len(steps):
                    detail = next((s["label"] for s in steps if s["id"] == step_id), "")
                set_prog({"current": step_id, "pct": pct, "detail": detail, "steps": [dict(s) for s in steps]})

            set_prog({"current": "", "steps": [dict(s) for s in steps]})
            with self.ctx._batch_lock:
                batch = load_batch(udir)
                wf = dict(batch.get("workflow_state") or {})
            plan = None

            # Step 1: Dry-Run
            if wf.get("applied"):
                mark("dry_run", "skipped")
                log_fn("[Step 1/5] 已写入 cards/，跳过预检 Dry-Run。")
            else:
                mark("dry_run", "running")
                try:
                    log_fn(f"=== [Step 1/5 预检 Dry-Run {version}] ===")
                    plan = plan_update(self.ctx.cards_dir, udir)
                    log_fn(format_plan_report(plan, dry_run=True, allow_shared_write=self.ctx.allow_shared_write))
                    with self.ctx._batch_lock:
                        batch = load_batch(udir)
                        batch["workflow_state"]["dry_run_ok"] = True
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
                        wf = dict(batch["workflow_state"])
                    mark("dry_run", "done")
                except Exception:
                    with self.ctx._batch_lock:
                        batch = load_batch(udir)
                        if batch is not None and set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True):
                            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
                    mark("dry_run", "error")
                    raise

            # Step 2: Apply cards/ and rebuild DB
            if wf.get("applied") and wf.get("db_built"):
                mark("apply_db", "skipped")
                log_fn("[Step 2/5] cards/ 与运行时数据库已就绪，跳过。")
            else:
                mark("apply_db", "running")
                try:
                    log_fn(f"=== [Step 2/5 写入 cards/ 并重建 DB {version}] ===")
                    step_res = self._execute_apply_and_db_step(
                        udir, log_fn, run_db=True, run_images=True, existing_plan=plan,
                    )
                    wf = step_res["workflow_state"]
                    mark("apply_db", "done")
                except Exception:
                    mark("apply_db", "error")
                    raise

            # cards/ writes are finished; downgrade lock to build_pkg so Eagle/QQ can run concurrently.
            downgrade = getattr(log_fn, "downgrade_lock", None)
            if callable(downgrade):
                downgrade("build_pkg")

            def scoped_log(step_id, start_pct, end_pct):
                def _inner(msg):
                    log_fn(msg)

                def _sub_prog(data):
                    if not isinstance(data, dict):
                        return
                    sub_pct = data.get("pct")
                    mapped = start_pct
                    if isinstance(sub_pct, (int, float)):
                        mapped = int(start_pct + (end_pct - start_pct) * max(0, min(100, sub_pct)) / 100)
                    set_prog({
                        "current": step_id,
                        "pct": mapped,
                        "detail": str(data.get("detail") or ""),
                        "steps": [dict(s) for s in steps],
                    })

                _inner.set_progress = _sub_prog
                return _inner

            # Step 3: Build Release x64
            if wf.get("built"):
                mark("build", "skipped")
                log_fn("[Step 3/5] Release x64 已编译，跳过。")
            else:
                mark("build", "running")
                try:
                    log_fn(f"=== [Step 3/5 编译 Release x64 {version}] ===")
                    self.ctx.run_msbuild(scoped_log("build", 40, 60), configuration="Release")
                    with self.ctx._batch_lock:
                        batch = load_batch(udir)
                        batch["workflow_state"]["built"] = True
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
                        wf = dict(batch["workflow_state"])
                    mark("build", "done")
                except Exception:
                    mark("build", "error")
                    raise

            # Step 4: Release resource smoke & fast recognition regression
            verify_res = None
            if wf.get("fast_verified"):
                mark("verify", "skipped")
                log_fn("[Step 4/5] 冒烟与快速回归已通过，跳过。")
            else:
                mark("verify", "running")
                try:
                    log_fn(f"=== [Step 4/5 冒烟与快速回归 {version}] ===")
                    verify_res = self.ctx.run_release_smoke_and_fast_verify(scoped_log("verify", 60, 80))
                    with self.ctx._batch_lock:
                        batch = load_batch(udir)
                        batch["workflow_state"]["fast_verified"] = True
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
                    mark("verify", "done")
                except Exception:
                    mark("verify", "error")
                    raise

            # Step 5: Generate test share codes
            mark("test_codes", "running")
            try:
                log_fn(f"=== [Step 5/5 生成测试卡组分享码 {version}] ===")
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    decks = self._encode_test_codes_for_batch(batch, key_val=None, allow_fallback_only=True)
                    batch["test_decks"] = decks
                    save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
                keys = ", ".join(str(d["key"]) for d in decks)
                log_fn(f"Generated {len(decks)} test deck code(s) (keys: {keys})")
                mark("test_codes", "done")
            except Exception:
                mark("test_codes", "error")
                raise

            return {"decks": decks, "verify": verify_res, "steps": steps}

        if body.get("sync"):
            ok, blocking = self.ctx._domain_locks.try_acquire("cards_write")
            if not ok:
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": self.ctx._domain_locks.conflict_message("cards_write", blocking)},
                )
            try:
                res = _work(lambda m: None)
            finally:
                self.ctx._domain_locks.release("cards_write")
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **self.ctx.load_batch_bundle(version)})
        job_id, err_msg = self.ctx.start_domain_job("cards_write", f"stage3-pipeline {version}", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_app_only_pipeline(self, body):
        def _work(log_fn):
            started_key = self.ctx.start_app_only_cycle()
            steps = [
                {"id": "build", "label": "编译 Release x64", "status": "pending"},
                {"id": "verify", "label": "冒烟与单测回归", "status": "pending"},
            ]
            set_prog = getattr(log_fn, "set_progress", lambda data: None)
            verify_res = None
            for index, step in enumerate(steps):
                with self.ctx._batch_lock:
                    batch = self.ctx.load_or_init_app_only_batch()
                    if batch["app_props_key"] != started_key:
                        raise RuntimeError("版本号已改变，请重新执行当前版本的构建。")
                    wf = batch["workflow_state"]
                flag = "built" if step["id"] == "build" else "fast_verified"
                step["status"] = "skipped" if wf.get(flag) else "running"

                def report(data):
                    set_prog({
                        "current": step["id"], "pct": index * 50 + float(data.get("pct", 0)) / 2,
                        "detail": data.get("detail", step["label"]), "steps": [dict(s) for s in steps],
                    })

                def scoped_log(message):
                    log_fn(message)

                scoped_log.set_progress = report
                report({"pct": 0})
                if step["status"] == "skipped":
                    report({"pct": 100})
                    continue
                try:
                    if step["id"] == "build":
                        self.ctx.run_msbuild(scoped_log, configuration="Release")
                        flags = {
                            "built": True, "fast_verified": False, "packaged": False,
                            "packaged_mode": "", "release_dry_run_ok": False,
                        }
                    else:
                        verify_res = self.ctx.run_app_only_smoke_and_tests(scoped_log)
                        flags = {"fast_verified": True}
                    if not self.ctx.complete_app_only_work(started_key, flags, require_built=step["id"] == "verify"):
                        raise RuntimeError("版本号已改变，请重新执行当前版本的构建。")
                    step["status"] = "done"
                    report({"pct": 100})
                except Exception:
                    step["status"] = "error"
                    report({"pct": 0})
                    raise
            return {"mode": "app_only", "verify": verify_res, "steps": steps}

        if body.get("sync"):
            ok, blocking = self.ctx._domain_locks.try_acquire("build_pkg")
            if not ok:
                return self._send_json(HTTPStatus.CONFLICT, {
                    "ok": False, "error": self.ctx._domain_locks.conflict_message("build_pkg", blocking),
                })
            try:
                result = _work(lambda m: None)
            finally:
                self.ctx._domain_locks.release("build_pkg")
            return self._send_json(HTTPStatus.OK, {
                "ok": True, "result": result, **self.ctx.load_batch_bundle(APP_ONLY_VERSION),
            })
        job_id, error = self.ctx.start_domain_job("build_pkg", "stage3-pipeline app_only", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": error})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_rollback(self, version, body):
        udir = self.ctx.batch_dir(version)
        rebuild_db = bool(body.get("rebuild_db", True))
        ok, blocking = self.ctx._domain_locks.try_acquire("cards_write")
        if not ok:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": self.ctx._domain_locks.conflict_message("cards_write", blocking)},
            )
        lock_handed_off = False
        try:
            with self.ctx._batch_lock:
                result = rollback_last_apply(
                    udir, expected_cards_dir=self.ctx.cards_dir,
                    allow_shared_write=self.ctx.allow_shared_write,
                    updates_root=self.ctx.updates_root,
                )
            self.ctx.log(
                f"=== [Rollback {version}] restored={result['restored']} "
                f"deleted={result['deleted']} rebuild_db={rebuild_db} ==="
            )

            def _work(log_fn):
                set_prog = getattr(log_fn, "set_progress", lambda data: None)
                set_prog({"pct": 35, "detail": "重建旧版运行时数据库"})
                self.ctx.run_db_build(log_fn, build_images=True)
                set_prog({"pct": 100, "detail": "旧版数据库还原完成"})
                log_fn("Old runtime database restored in sync with cards/.")
                return result

            if rebuild_db:
                if not body.get("sync"):
                    def _async_work(log_fn):
                        try:
                            return _work(log_fn)
                        finally:
                            self.ctx._domain_locks.release("cards_write")

                    job_id = self.ctx.jobs.start(f"rollback database {version}", _async_work)
                    lock_handed_off = True
                    return self._send_json(HTTPStatus.ACCEPTED, {
                        "ok": True, "job_id": job_id, "result": result,
                        **self.ctx.load_batch_bundle(version),
                    })
                _work(lambda m: None)
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": result, **self.ctx.load_batch_bundle(version)})
        finally:
            if not lock_handed_off:
                self.ctx._domain_locks.release("cards_write")

    def _handle_verify_workbook(self, version, body):
        ok, blocking = self.ctx._domain_locks.try_acquire("qq_docs")
        if not ok:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": self.ctx._domain_locks.conflict_message("qq_docs", blocking)},
            )
        try:
            started_key = self.ctx.start_app_only_cycle() if version == APP_ONLY_VERSION else None
            udir = self.ctx.batch_dir(version)
            wb_path_raw = str(body.get("workbook_path") or "").strip()
            if body.get("data_base64"):
                b64 = str(body["data_base64"])
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                dest = check_write(udir / "uploaded_cards.xlsx", self.ctx.allow_shared_write)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(base64.b64decode(b64))
                wb_path = dest
            elif wb_path_raw:
                wb_path = Path(wb_path_raw)
            else:
                wb_path = self.ctx.cards_dir / WORKBOOK_FILENAME
                if not wb_path.is_file():
                    raise ValueError(f"未找到默认表格文件：{wb_path}")

            save_local = bool(body.get("save_local_copy", True))
            save_target = (self.ctx.cards_dir / WORKBOOK_FILENAME) if save_local else None
            result = verify_workbook(
                wb_path,
                self.ctx.cards_dir,
                scratch_parent=self.ctx.updates_root.parent / "workbook-verify",
                save_verified_to=save_target,
                allow_shared_write=self.ctx.allow_shared_write,
            )
            table_lines = "\n".join(f"  {t.get('table')}: {t.get('status')}" for t in (result.get("tables") or []))
            self.ctx.log(
                f"=== [Workbook Verify {version}] ok={result.get('ok')} saved_local={result.get('saved_local_copy', False)} ===\n"
                f"{table_lines}"
            )
            if version == APP_ONLY_VERSION:
                gate = _evaluate_resx_drift_gate(self.ctx.repo_root, self.ctx.cards_dir)
                verified = bool(result.get("ok")) and not gate["has_drift"] and not gate["has_error"]
                flags = {"workbook_verified": verified}
                if verified:
                    flags["qq_sync_pending"] = False
                self.ctx.complete_app_only_work(started_key, flags)
                batch = self.ctx.load_batch_bundle(version)["batch"]
            else:
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    if batch is not None:
                        batch["workflow_state"]["workbook_verified"] = bool(result.get("ok"))
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return self._send_json(HTTPStatus.OK, {"ok": result.get("ok", False), "result": result, "batch": batch})
        finally:
            self.ctx._domain_locks.release("qq_docs")

    def _handle_update_props(self, body):
        version = _normalize_version(body.get("version"))
        ok, blocking = self.ctx._domain_locks.try_acquire("props_write")
        if not ok:
            return self._send_json(HTTPStatus.CONFLICT, {
                "ok": False, "error": self.ctx._domain_locks.conflict_message("props_write", blocking),
            })
        try:
            return self._update_props_locked(body, version)
        finally:
            self.ctx._domain_locks.release("props_write")

    def _update_props_locked(self, body, version=""):
        props, changed = write_build_props(
            self.ctx.repo_root,
            body.get("version_number", ""),
            body.get("beta_number", ""),
            body.get("patch_number", "0"),
            allow_shared_write=self.ctx.allow_shared_write,
        )
        batch = None
        if changed and version and version != APP_ONLY_VERSION:
            udir = self.ctx.batch_dir(version)
            with self.ctx._batch_lock:
                loaded = load_batch(udir)
                if loaded is not None:
                    set_workflow_flags(loaded, {
                        "built": False,
                        "fast_verified": False,
                        "packaged": False,
                        "packaged_mode": "",
                        "release_dry_run_ok": False,
                        "release_published": False,
                    })
                    save_batch(udir, loaded, allow_shared_write=self.ctx.allow_shared_write)
                    batch = loaded
        if version == APP_ONLY_VERSION or (changed and (self.ctx.batch_dir(APP_ONLY_VERSION) / "batch.json").is_file()):
            with self.ctx._batch_lock:
                app_batch = self.ctx.load_or_init_app_only_batch()
                if version == APP_ONLY_VERSION:
                    batch = app_batch
        self.ctx.log(
            f"[Build Props] updated={changed} version={props.get('informational_version')} "
            f"patch={props.get('patch_number')}"
        )
        return self._send_json(HTTPStatus.OK, {"ok": True, "changed": changed, "props": props, "batch": batch})

    def _handle_check_remote_version(self, body):
        from cicd.scripts.publish import check_remote_latest_version, load_tokens as load_release_tokens

        props = read_build_props(self.ctx.repo_root)
        ver = str(body.get("version_number") if body.get("version_number") is not None else props.get("version_number") or "").strip()
        beta = str(body.get("beta_number") if body.get("beta_number") is not None else props.get("beta_number") or "").strip()
        if beta == "0":
            beta = ""
        patch = str(body.get("patch_number") if body.get("patch_number") is not None else props.get("patch_number") or "0").strip() or "0"
        info_ver = f"{ver}-beta{beta}" if beta else ver
        candidate = {
            "version_number": ver,
            "beta_number": beta,
            "patch_number": patch,
            "informational_version": info_ver,
            "tag": f"v{info_ver}" if info_ver else "",
        }
        channel = "beta" if beta else "stable"
        tokens = load_release_tokens(
            credentials_file=self.ctx.credentials_file,
            repo_root=self.ctx.repo_root,
        )
        res = check_remote_latest_version(
            channel,
            candidate,
            gitee_token=tokens.get("gitee_token", ""),
            timeout=3,
        )
        self.ctx.log(
            f"[Remote Version Check] channel={channel} local={res.get('local')} "
            f"remote_latest={res.get('remote_latest') or '-'} ok={res.get('ok')}"
        )
        return self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "remote_ok": bool(res.get("ok")),
                "channel": channel,
                "local": res.get("local", ""),
                "remote_latest": res.get("remote_latest", ""),
                "remote_repo": res.get("remote_repo", ""),
                "error": res.get("error", ""),
                "warnings": res.get("warnings") or [],
            },
        )

    def _handle_update_credentials(self, body):
        updates = body.get("updates") if isinstance(body.get("updates"), dict) else {}
        clear = body.get("clear") if isinstance(body.get("clear"), list) else []
        update_local_credentials(
            updates=updates,
            clear=clear,
            repo_root=self.ctx.repo_root,
            credentials_file=self.ctx.credentials_file,
            allow_shared_write=self.ctx.allow_shared_write,
        )
        updated_keys = sorted(k for k, v in updates.items() if str(v or "").strip())
        cleared_keys = sorted(str(k) for k in clear)
        # Never log secret values; log only modified key names.
        self.ctx.log(f"[Credentials] updated_keys={updated_keys} cleared_keys={cleared_keys}")
        status = get_credentials_status(
            repo_root=self.ctx.repo_root,
            credentials_file=self.ctx.credentials_file,
        )
        return self._send_json(HTTPStatus.OK, {"ok": True, **status})

    def _handle_verify_credentials(self, body):
        res = verify_credentials(
            repo_root=self.ctx.repo_root,
            credentials_file=self.ctx.credentials_file,
        )
        r = res.get("results") or {}
        parts = []
        for label, key in (("github", "GITHUB_TOKEN"), ("gitee", "GITEE_TOKEN"), ("qq_docs", "QQ_DOCS")):
            item = r.get(key) or {}
            st = item.get("status", "unknown")
            if item.get("configured") and not item.get("ok") and item.get("message"):
                parts.append(f"{label}={st}({item['message']})")
            else:
                parts.append(f"{label}={st}")
        self.ctx.log("[Credentials Verify] " + " ".join(parts))
        return self._send_json(HTTPStatus.OK, res)

    def _handle_sync_resx_language(self, body):
        ok, blocking = self.ctx._domain_locks.try_acquire("cards_write")
        if not ok:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": self.ctx._domain_locks.conflict_message("cards_write", blocking)},
            )
        try:
            if _evaluate_resx_drift_gate(self.ctx.repo_root, self.ctx.cards_dir)["has_drift"]:
                self.ctx._latch_app_only_qq_pending()
            res = sync_resx_to_language_csv(
                self.ctx.repo_root, self.ctx.cards_dir, allow_shared_write=self.ctx.allow_shared_write
            )
            drift = check_language_resx_drift(self.ctx.repo_root, self.ctx.cards_dir)
            self.ctx.log(f"[Language CSV] synced from Lang*.resx: added={res['added']} updated={res['updated']}")
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, "language_resx_drift": drift})
        finally:
            self.ctx._domain_locks.release("cards_write")

    def _log_qq_docs_summary(self, version, execute, res):
        mode = "Sync" if execute else "Diff"
        if not res.get("configured", True) and res.get("error"):
            self.ctx.log(f"=== [QQ Docs {mode} {version or '-'}] unconfigured: {res.get('error')} ===")
            return
        sheets = res.get("sheets") or {}
        total_conflicts = res.get("total_conflicts")
        if total_conflicts is None:
            total_conflicts = sum(len(s.get("conflicts") or []) for s in sheets.values())
        lines = [
            f"=== [QQ Docs {mode} {version or '-'}] ok={res.get('ok')} changes={res.get('has_changes')} "
            f"appends={res.get('total_appends', 0)} updates={res.get('total_cell_updates', 0)} "
            f"insertions={res.get('total_insertions', 0)} conflicts={total_conflicts} ==="
        ]
        for name, sheet in sheets.items():
            c_list = sheet.get("conflicts") or []
            lines.append(
                f"  [{name}] +{len(sheet.get('appends') or [])} "
                f"~{len(sheet.get('cell_updates') or [])} "
                f"ins={len(sheet.get('row_insertions') or [])} conflicts={len(c_list)}"
            )
            for item in c_list[:10]:
                lines.append(f"    [CONFLICT] {item.get('message') or item.get('type')}")
        if res.get("error"):
            lines.append(f"  [ERR] {res.get('error')}")
        self.ctx.log("\n".join(lines))

    def _handle_qq_docs(self, body, execute=False):
        if execute and not body.get("confirm"):
            return self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "同步到在线 QQ 文档需要明确确认（confirm=true）。"},
            )
        version = _normalize_version(body.get("version"))
        update_local_xlsx = bool(body.get("update_local_xlsx", True))
        expected_mod = body.get("expected_modify_time")

        def _work(log_fn):
            started_key = _current_app_props_key(self.ctx.repo_root)
            if version == APP_ONLY_VERSION:
                started_key = self.ctx.start_app_only_cycle()
            if execute and _evaluate_resx_drift_gate(self.ctx.repo_root, self.ctx.cards_dir)["has_drift"]:
                self.ctx._latch_app_only_qq_pending()
            set_prog = getattr(log_fn, "set_progress", lambda data: None)
            dl_dir = (self.ctx.batch_dir(version) if version else (self.ctx.updates_root / "_qq_docs"))
            res = sync_qq_docs(
                cards_dir=self.ctx.cards_dir,
                repo_root=self.ctx.repo_root,
                execute=execute,
                update_local_xlsx=update_local_xlsx,
                credentials_file=self.ctx.credentials_file,
                allow_shared_write=self.ctx.allow_shared_write,
                download_dir=dl_dir,
                expected_modify_time=expected_mod,
                log_cb=log_fn,
                progress_cb=lambda pct, detail: set_prog({"pct": pct, "detail": detail}),
                on_before_resx_sync=self.ctx._latch_app_only_qq_pending,
            )
            self._log_qq_docs_summary(version, execute, res)
            auto_verified = (not execute) and res.get("ok") and not res.get("has_conflicts") and not res.get("has_changes")
            if version and version != APP_ONLY_VERSION and res.get("ok") and (execute or auto_verified):
                udir = self.ctx.batch_dir(version)
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    if batch is not None:
                        batch["workflow_state"]["workbook_verified"] = True
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            if version == APP_ONLY_VERSION or (execute and (self.ctx.batch_dir(APP_ONLY_VERSION) / "batch.json").is_file()):
                with self.ctx._batch_lock:
                    app_batch = self.ctx.load_or_init_app_only_batch()
                    gate = _evaluate_resx_drift_gate(self.ctx.repo_root, self.ctx.cards_dir, app_batch)
                clean_sync = execute and res.get("ok") and not res.get("has_conflicts") and (res.get("verify") or {}).get("ok")
                clean_preview = auto_verified and not gate["pending"]
                if (clean_sync or clean_preview) and not gate["has_drift"] and not gate["has_error"]:
                    self.ctx.complete_app_only_work(started_key, {"workbook_verified": True, "qq_sync_pending": False})
            if execute and not res.get("ok"):
                raise RuntimeError(res.get("error") or "QQ 文档同步或 6 表校验未通过。")
            return res

        if body.get("sync"):
            ok, blocking = self.ctx._domain_locks.try_acquire("qq_docs")
            if not ok:
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": self.ctx._domain_locks.conflict_message("qq_docs", blocking)},
                )
            try:
                res = _work(lambda m: self.ctx.log(f"[QQ Docs] {m}"))
            finally:
                self.ctx._domain_locks.release("qq_docs")
            return self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
        label = f"qq-docs {'sync' if execute else 'diff'} {version or ''}".strip()
        job_id, err_msg = self.ctx.start_domain_job("qq_docs", label, _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_eagle_sync(self, version, body):
        execute = bool(body.get("execute", False))
        if execute and not body.get("confirm"):
            return self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "同步到 Eagle 图库需要明确确认（confirm=true）。"},
            )
        ok, blocking = self.ctx._domain_locks.try_acquire("eagle")
        if not ok:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": self.ctx._domain_locks.conflict_message("eagle", blocking)},
            )
        try:
            result = plan_and_sync_eagle(self.ctx.cards_dir, execute=execute)
            self.ctx.log(
                f"=== [Eagle Sync {version}] execute={execute} ok={result.get('ok')} "
                f"skipped={result.get('skipped', False)} total_to_add={result.get('total_to_add', 0)} "
                f"added={result.get('added', 0)} ==="
            )
            udir = self.ctx.batch_dir(version)
            with self.ctx._batch_lock:
                batch = load_batch(udir)
                zero_missing_pass = (not execute) and result.get("ok") and not result.get("skipped") and int(result.get("total_to_add") or 0) == 0
                if batch is not None and result.get("ok") and not result.get("skipped") and (execute or zero_missing_pass):
                    batch["workflow_state"]["eagle_synced"] = True
                    save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return self._send_json(HTTPStatus.OK, {**result, "batch": batch})
        finally:
            self.ctx._domain_locks.release("eagle")

    def _handle_ops_build(self, body):
        config = "Debug" if str(body.get("configuration") or "").lower() == "debug" else "Release"
        version = _normalize_version(body.get("version"))

        def _work(log_fn):
            started_key = self.ctx.start_app_only_cycle() if version == APP_ONLY_VERSION else None
            if version == APP_ONLY_VERSION and config == "Release":
                self.ctx.complete_app_only_work(started_key, {
                    "built": False, "fast_verified": False, "packaged": False,
                    "packaged_mode": "", "release_dry_run_ok": False,
                })
            self.ctx.run_msbuild(log_fn, configuration=config)
            if version == APP_ONLY_VERSION and config == "Release":
                self.ctx.complete_app_only_work(started_key, {"built": True})
                return {"configuration": config}
            if version and config == "Release":
                udir = self.ctx.batch_dir(version)
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    if batch is not None:
                        wf = batch.get("workflow_state") or {}
                        if wf.get("applied") and wf.get("db_built"):
                            batch["workflow_state"]["built"] = True
                            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return {"configuration": config}

        job_id, err_msg = self.ctx.start_domain_job("build_pkg", f"build {config} x64", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_ops_verify_fast(self, body):
        version = _normalize_version(body.get("version"))

        def _work(log_fn):
            if version == APP_ONLY_VERSION:
                started_key = self.ctx.start_app_only_cycle()
                self.ctx.complete_app_only_work(started_key, {
                    "fast_verified": False, "release_dry_run_ok": False,
                })
                res = self.ctx.run_app_only_smoke_and_tests(log_fn)
                self.ctx.complete_app_only_work(started_key, {"fast_verified": True}, require_built=True)
                return res
            res = self.ctx.run_release_smoke_and_fast_verify(log_fn)
            if version:
                udir = self.ctx.batch_dir(version)
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    if batch is not None:
                        wf = batch.get("workflow_state") or {}
                        if wf.get("applied") and wf.get("built"):
                            batch["workflow_state"]["fast_verified"] = True
                            save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return res

        if body.get("sync"):
            ok, blocking = self.ctx._domain_locks.try_acquire("build_pkg")
            if not ok:
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": self.ctx._domain_locks.conflict_message("build_pkg", blocking)},
                )
            try:
                res = _work(lambda m: None)
            finally:
                self.ctx._domain_locks.release("build_pkg")
            extra = self.ctx.load_batch_bundle(version) if version else {}
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **(extra or {})})
        job_id, err_msg = self.ctx.start_domain_job("build_pkg", "verify-fast (smoke + fast)", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_shutdown(self, body):
        active = self.ctx._domain_locks.active_domains()
        if active:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "ok": False,
                    "active_domains": active,
                    "error": "当前仍有任务正在运行，请等待任务完成后再关闭 Card Studio。",
                },
            )
        self.ctx.log("[Shutdown] Requested via /api/shutdown")
        self._send_json(
            HTTPStatus.OK,
            {"ok": True, "message": "Card Studio 服务正在关闭..."},
        )
        try:
            self.wfile.flush()
        except OSError:
            pass
        srv = self.server

        def _stop():
            time.sleep(0.05)
            try:
                srv.shutdown()
            except Exception:
                pass

        threading.Thread(target=_stop, daemon=True).start()

    def _handle_ops_launch(self, body):
        config = str(body.get("configuration") or "Auto")
        app_dir = self.ctx.find_app_dir(config)
        if app_dir is None:
            msg = "未在 bin/x64/ 下找到已编译的 LumiTrackerApp.exe，请先执行编译。"
            self.ctx.log(f"[Launch App] {msg}")
            return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "stderr": msg})
        found_exe = app_dir / "LumiTrackerApp.exe"
        popen_kwargs = {
            "cwd": str(app_dir),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([str(found_exe)], **popen_kwargs)
        self.ctx.log(f"[Launch App] Started {found_exe}")
        return self._send_json(HTTPStatus.OK, {"ok": True, "stdout": f"已启动: {found_exe}"})

    def _handle_ops_package(self, body):
        mode = "full" if str(body.get("mode") or "patch").lower() == "full" else "patch"
        version = _normalize_version(body.get("version"))
        publish_dir = Path(body.get("publish_dir") or (self.ctx.repo_root / "publish")).resolve()

        def _work(log_fn):
            started_key = self.ctx.start_app_only_cycle() if version == APP_ONLY_VERSION else None
            if version == APP_ONLY_VERSION:
                self.ctx.complete_app_only_work(started_key, {
                    "packaged": False, "packaged_mode": "", "release_dry_run_ok": False,
                })
            self.ctx.run_publish_and_package(log_fn, mode=mode, publish_dir=publish_dir)
            if version == APP_ONLY_VERSION:
                self.ctx.complete_app_only_work(started_key, {
                    "built": True, "packaged": True, "packaged_mode": mode, "release_dry_run_ok": False,
                })
                return {"mode": mode}
            if version:
                udir = self.ctx.batch_dir(version)
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    if batch is not None:
                        set_workflow_flags(batch, {
                            "built": True,
                            "packaged": True,
                            "packaged_mode": mode,
                            "release_dry_run_ok": False,
                        })
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return {"mode": mode}

        job_id, err_msg = self.ctx.start_domain_job("build_pkg", f"publish & package ({mode})", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _prepare_release_command(self, body, execute=False):
        props = read_build_props(self.ctx.repo_root)
        raw_channel = str(body.get("channel") or "").strip().lower()
        if raw_channel in ("beta", "stable"):
            channel = raw_channel
        else:
            channel = "beta" if str(props.get("beta_number") or "").strip() else "stable"
        changelog = str(body.get("changelog") or "")
        version = _normalize_version(body.get("version"))
        publish_dir = Path(body.get("publish_dir") or (self.ctx.repo_root / "publish")).resolve()
        target_dir = self.ctx.batch_dir(version) if version else (self.ctx.updates_root / "_release")

        cmd = [
            sys.executable, "-B", "-m", "cicd.scripts.publish",
            "--channel", channel,
            "--publish-dir", str(publish_dir),
            "--repo-root", str(self.ctx.repo_root),
            "--credentials-file", str(self.ctx.credentials_file),
        ]
        default_sync_git = (Path(self.ctx.repo_root) / ".git").exists()
        if body.get("sync_git", default_sync_git):
            cmd.extend(["--sync-git", "--cards-dir", str(self.ctx.cards_dir)])
        if execute:
            cmd.extend(["--execute", "--yes"])
            if body.get("sync_ghproxy", True):
                cmd.append("--sync-ghproxy")
        else:
            cmd.extend(["--dry-run", "--json"])
            check_remote = body.get("check_remote_version", True)
            if check_remote:
                cmd.append("--check-remote-version")
            if body.get("scan_ghproxy", check_remote):
                cmd.append("--scan-ghproxy")
        if changelog.strip():
            cmd.extend(["--changelog-file", str(target_dir / "changelog_draft.md")])
        return channel, version, target_dir, props, cmd

    def _write_release_files(self, body, target_dir, props):
        publish_dir = Path(body.get("publish_dir") or (self.ctx.repo_root / "publish")).resolve()
        patch_num = int(props.get("patch_number") or "0")
        patch_notes = str(body.get("patch_notes") or "")
        if patch_num > 0 and patch_notes.strip():
            patch_md = check_write(publish_dir / f"Patch{patch_num}.md", self.ctx.allow_shared_write)
            patch_md.parent.mkdir(parents=True, exist_ok=True)
            patch_md.write_text(patch_notes, encoding="utf-8")
        changelog = str(body.get("changelog") or "")
        if changelog.strip():
            cl_file = check_write(target_dir / "changelog_draft.md", self.ctx.allow_shared_write)
            cl_file.parent.mkdir(parents=True, exist_ok=True)
            cl_file.write_text(changelog, encoding="utf-8")

    def _validate_release_request(self, body, props, execute=False):
        if execute:
            expected_tag = str(props.get("tag") or "").strip()
            if not expected_tag or str(body.get("confirm_tag") or "").strip() != expected_tag:
                raise ValueError(f"请准确输入待发布 Tag「{expected_tag}」以确认正式上传发布。")
            cl_check = validate_trilingual_changelog(body.get("changelog", ""))
            if not cl_check.get("ok"):
                raise ValueError("；".join(cl_check.get("errors") or ["更新日志格式无效"]))
        if _normalize_version(body.get("version")) == APP_ONLY_VERSION:
            with self.ctx._batch_lock:
                batch = self.ctx.load_or_init_app_only_batch()
                gate = _evaluate_resx_drift_gate(self.ctx.repo_root, self.ctx.cards_dir, batch)
            if gate["blocked"]:
                raise ValueError("Lang*.resx 尚未完成 QQ 文档同步与六表校验，请先完成同步。")

    def _handle_ops_release_dry_run(self, body):
        ok, blocking = self.ctx._domain_locks.try_acquire("build_pkg")
        if not ok:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": self.ctx._domain_locks.conflict_message("build_pkg", blocking)},
            )
        try:
            channel, version, target_dir, props, cmd = self._prepare_release_command(body, execute=False)
            started_key = self.ctx.start_app_only_cycle() if version == APP_ONLY_VERSION else None
            drafts = (str(body.get("changelog") or ""), str(body.get("patch_notes") or ""))
            self._validate_release_request(body, props)
            self._write_release_files(body, target_dir, props)
            proc = subprocess.run(cmd, cwd=str(self.ctx.repo_root), capture_output=True, text=True, encoding="utf-8", errors="replace")
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError:
                payload = {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip()}

            errors = [str(e) for e in (payload.get("errors") or []) if str(e).strip()]
            warnings = [str(w) for w in (payload.get("warnings") or []) if str(w).strip()]
            if not payload.get("ok") and not payload.get("error"):
                payload["error"] = "；".join(errors) if errors else (proc.stderr.strip() or "发布预演未通过")

            tag = (payload.get("props") or {}).get("tag") or "-"
            remote_info = payload.get("remote_version_check") or {}
            remote_latest = remote_info.get("remote_latest") or "-"
            step_count = len(payload.get("ordered_steps") or [])
            summary_lines = [
                f"=== [Release Dry-Run channel={channel} tag={tag} remote_latest={remote_latest} version={version or '-'}] ok={payload.get('ok')} steps={step_count} ==="
            ]
            for err in errors:
                summary_lines.append(f"  [ERR] {err}")
            for warn in warnings:
                summary_lines.append(f"  [WARN] {warn}")
            git_plan = payload.get("git_plan") or {}
            if git_plan:
                acts = git_plan.get("actions") or []
                summary_lines.append(
                    f"  [git] ok={git_plan.get('ok')} tag={git_plan.get('expected_tag', '-')} "
                    f"actions={'; '.join(acts) if acts else 'none'}"
                )
            gp = payload.get("ghproxy_plan") or {}
            if gp:
                sel = gp.get("selected_mirrors") or []
                summary_lines.append(
                    f"  [ghproxy] healthy={gp.get('healthy_count', 0)}/{gp.get('scanned_count', 0)} "
                    f"selected={len(sel)} changed={gp.get('changed', False)} "
                    f"mirrors={', '.join(sel) if sel else '-'}"
                )
            self.ctx.log("\n".join(summary_lines))
            if version == APP_ONLY_VERSION:
                self.ctx.complete_app_only_work(started_key, {"release_dry_run_ok": bool(payload.get("ok"))}, drafts=drafts)
            elif version:
                with self.ctx._batch_lock:
                    batch = load_batch(target_dir)
                    if batch is not None:
                        batch["workflow_state"]["release_dry_run_ok"] = bool(payload.get("ok"))
                        save_batch(target_dir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return self._send_json(HTTPStatus.OK if payload.get("ok") else HTTPStatus.BAD_REQUEST, payload)
        finally:
            self.ctx._domain_locks.release("build_pkg")

    def _handle_ops_release_execute(self, body):
        channel, _, _, props, _ = self._prepare_release_command(body, execute=True)
        self._validate_release_request(body, props, execute=True)
        expected_tag = str(props.get("tag") or "").strip()
        confirmed_key = f"{props['version_number']}|{props['beta_number']}|{props['patch_number']}"

        def _work(log_fn):
            channel, version, target_dir, props, cmd = self._prepare_release_command(body, execute=True)
            started_key = self.ctx.start_app_only_cycle() if version == APP_ONLY_VERSION else _current_app_props_key(self.ctx.repo_root)
            self._validate_release_request(body, props, execute=True)
            if started_key != confirmed_key:
                raise ValueError("版本号已改变，请重新确认待发布版本。")
            self._write_release_files(body, target_dir, props)
            set_prog = getattr(log_fn, "set_progress", lambda data: None)
            set_prog({"pct": 5, "detail": f"准备推送 {expected_tag}"})
            log_fn(f"=== [Release Execute channel={channel} tag={expected_tag}] ===")

            def _track_release(line):
                if "Syncing Git branches" in line:
                    set_prog({"pct": 10, "detail": "合并分支、打 Tag 并推送双远端"})
                elif "Syncing package ZIPs" in line:
                    set_prog({"pct": 25, "detail": "上传 GitHub 更新包"})
                elif "Verifying GitHub ZIP HTTP HEAD" in line:
                    set_prog({"pct": 45, "detail": "校验 GitHub 资产可达性"})
                elif "Creating/updating GitHub release" in line:
                    set_prog({"pct": 65, "detail": f"发布 GitHub {expected_tag}"})
                elif "Creating/updating Gitee release" in line:
                    set_prog({"pct": 80, "detail": f"发布 Gitee {expected_tag}"})
                elif "Pruning " in line and "superseded package ZIP" in line:
                    set_prog({"pct": 90, "detail": "清理 GitHub 旧版更新包"})
                elif "[ghproxy]" in line:
                    set_prog({"pct": 96, "detail": "同步 Gitee 镜像列表 ghproxy.txt"})

            rc, _ = self.ctx.run_subprocess_logged(cmd, log_fn, on_line=_track_release)
            if rc != 0:
                raise RuntimeError(f"正式上传发布失败（publish.py 退出码 {rc}），请查看实时日志。")
            set_prog({"pct": 100, "detail": f"已发布 {expected_tag}"})
            if version == APP_ONLY_VERSION:
                self.ctx.complete_app_only_work(
                    started_key, {"release_dry_run_ok": True, "release_published": True},
                    drafts=(str(body.get("changelog") or ""), str(body.get("patch_notes") or "")),
                )
            elif version:
                with self.ctx._batch_lock:
                    batch = load_batch(target_dir)
                    if batch is not None:
                        set_workflow_flags(batch, {"release_dry_run_ok": True, "release_published": True})
                        save_batch(target_dir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return {"channel": channel, "tag": expected_tag}

        job_id, err_msg = self.ctx.start_domain_job("build_pkg", f"release {channel} {expected_tag}", _work)
        if job_id is None:
            return self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": err_msg})
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})


def create_studio_server(
    repo_root=REPO_ROOT,
    cards_dir=None,
    updates_root=None,
    assets_dir=None,
    host="127.0.0.1",
    port=0,
    allow_shared_write=False,
    initial_version="",
    logs_dir=None,
    instance_file=None,
    opener=None,
    credentials_file=None,
):
    ctx = StudioContext(
        repo_root=repo_root,
        cards_dir=cards_dir,
        updates_root=updates_root,
        assets_dir=assets_dir,
        allow_shared_write=allow_shared_write,
        initial_version=initial_version,
        logs_dir=logs_dir,
        instance_file=instance_file,
        opener=opener,
        credentials_file=credentials_file,
    )
    server = StudioHTTPServer((host, port), StudioRequestHandler, ctx)
    try:
        ctx.logger = StudioLogger(ctx.logs_dir)
        ctx.url = f"http://{host}:{server.server_port}/"
        ctx.log(
            f"Startup pid={os.getpid()} url=http://{host}:{server.server_port}/ "
            f"repo_root={ctx.repo_root} cards_dir={ctx.cards_dir} "
            f"updates_root={ctx.updates_root} logs_dir={ctx.logs_dir}"
        )
    except BaseException:
        server.server_close()
        raise
    return server


def run_studio_server(
    cards_dir=None,
    updates_root=None,
    host="127.0.0.1",
    port=None,
    open_browser=True,
    initial_version="",
    allow_shared_write=False,
    repo_root=REPO_ROOT,
    assets_dir=None,
    logs_dir=None,
    instance_file=None,
    single_instance=True,
    opener=None,
):
    repo_root = Path(repo_root).resolve()
    reuse = single_instance and port is None
    instance_file = Path(instance_file or studio_runtime_dir(repo_root) / "instance.json").resolve()
    if reuse:
        existing_url = find_running_instance(instance_file, repo_root)
        if existing_url:
            print(f"检测到 LumiTracker Card Studio 已在运行，直接复用：{existing_url}")
            if open_browser:
                webbrowser.open(existing_url)
            return
        check_write(instance_file, allow_shared_write)
    preferred = preferred_port_for_repo(repo_root)
    ports = [17620 + (preferred - 17620 + offset) % 80 for offset in range(80)] + [0] if port is None else [port]
    for candidate in ports:
        try:
            server = create_studio_server(
                repo_root=repo_root, cards_dir=cards_dir, updates_root=updates_root,
                assets_dir=assets_dir, host=host, port=candidate,
                allow_shared_write=allow_shared_write, initial_version=initial_version,
                logs_dir=logs_dir, instance_file=instance_file, opener=opener,
            )
            break
        except OSError as exc:
            if candidate == ports[-1] or exc.errno not in (98, 48, 10048) and getattr(exc, "winerror", None) != 10048:
                raise
    actual_host, actual_port = server.server_address
    url = f"http://{actual_host}:{actual_port}/"
    print(f"LumiTracker Card Studio 已启动：{url}")
    print(f"  卡库目录：{server.studio_ctx.cards_dir}")
    print(f"  日志文件：{server.studio_ctx.log_file}")
    print("  提示：所有运行日志请查看网页底部「实时运行日志」或上述日志文件；按 Ctrl+C 停止服务。")
    try:
        if reuse:
            save_json_atomic(instance_file, {
                "pid": os.getpid(), "host": actual_host, "port": actual_port,
                "repo_root": str(repo_root), "started_at": server.studio_ctx.started_at,
            })
        if open_browser:
            webbrowser.open(url)
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭 LumiTracker Card Studio...")
    finally:
        server.server_close()
        if reuse:
            try:
                record = json.loads(instance_file.read_text(encoding="utf-8"))
                if isinstance(record, dict) and record.get("pid") == os.getpid():
                    instance_file.unlink()
            except (OSError, ValueError):
                pass
