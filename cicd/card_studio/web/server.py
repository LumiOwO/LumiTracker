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
import uuid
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
from .ops import JobManager, read_build_props, validate_trilingual_changelog
from ..apply import (
    PartialRecoveryError, ROLLBACK_DIR_NAME, apply_planned_writes, compute_artifact_insertions,
    format_plan_report, has_rollback_snapshot, plan_update, reset_batch_draft,
    rollback_last_apply, save_rollback_snapshot, write_qq_sync_artifacts,
)
from ..batch import (
    DEFAULT_WORKFLOW_STATE,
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
    utc_now_iso,
)
from ..eagle_sync import plan_and_sync_eagle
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
from ..verify_workbook import verify_workbook

SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._\-\u4e00-\u9fff\u3040-\u30ff]+$")


def _safe_segment(value, label="segment"):
    value = str(value or "").strip()
    if not value or "/" in value or "\\" in value or ".." in value or not SAFE_SEGMENT_RE.match(value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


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
        self.log_file = self.logs_dir / "studio.log"
        self.url = ""
        self.logger = None
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.opener = opener or getattr(os, "startfile", None)
        self.jobs = JobManager(self.log)
        self._batch_lock = threading.Lock()
        self._dataset_lock = threading.Lock()
        self._applying_version = None
        self.web_dir = Path(__file__).resolve().parent
        self.index_html_path = self.web_dir / "index.html"

    def start_exclusive_job(self, name, target):
        """Start a dataset/build/package job only if no other mutation job holds _dataset_lock."""
        if not self._dataset_lock.acquire(blocking=False):
            return None

        def _wrapped(log_fn):
            try:
                return target(log_fn)
            finally:
                self._dataset_lock.release()

        try:
            return self.jobs.start(name, _wrapped)
        except BaseException:
            self._dataset_lock.release()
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
        safe_ver = _safe_segment(version, "version")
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

    def load_batch_bundle(self, version):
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

    def run_subprocess_logged(self, cmd, log_fn, cwd=None, env=None, timeout=None):
        return _ops.run_subprocess_logged(cmd, log_fn, cwd=cwd or self.repo_root, env=env, timeout=timeout)

    def find_app_dir(self, configuration="Auto"):
        return _ops.find_app_dir(self.repo_root, configuration=configuration)

    def run_db_build(self, log_fn, build_images=True):
        return _ops.run_db_build(self, log_fn, build_images=build_images)

    def run_msbuild(self, log_fn, configuration="Release"):
        return _ops.run_msbuild(self, log_fn, configuration=configuration)

    def find_default_workbook_path(self):
        return _ops.find_default_workbook_path(self.cards_dir)

    def run_release_smoke_and_fast_verify(self, log_fn):
        return _ops.run_release_smoke_and_fast_verify(self, log_fn)


class StudioHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, context):
        self.studio_ctx = context
        super().__init__(server_address, handler_cls)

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
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, status, data, content_type, cache_control="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self.end_headers()
        self.wfile.write(data)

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
            if path == "/api/eagle/status":
                res = plan_and_sync_eagle(self.ctx.cards_dir, execute=False)
                if res.get("skipped"):
                    self.ctx.log(f"[Eagle Check] skipped: {res.get('reason', '')}")
                else:
                    self.ctx.log(
                        f"[Eagle Check] version={res.get('eagle_version', '')} "
                        f"missing={res.get('total_to_add', 0)}"
                    )
                return self._send_json(HTTPStatus.OK, res)
            if path == "/api/jobs":
                return self._send_json(HTTPStatus.OK, {"ok": True, "jobs": self.ctx.jobs.list_recent()})

            m_job = re.match(r"^/api/jobs/([A-Za-z0-9_-]+)(?:/logs)?$", path)
            if m_job:
                job = self.ctx.jobs.get(m_job.group(1))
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
                udir = self.ctx.batch_dir(m_qq.group(1))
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

            if path == "/api/changelog/validate":
                return self._send_json(HTTPStatus.OK, validate_trilingual_changelog(body.get("text", "")))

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

            m_act = re.match(r"^/api/batch/([^/]+)/([a-z0-9-]+)$", path)
            if m_act:
                ver, action = m_act.group(1), m_act.group(2)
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
                    if not self.ctx._dataset_lock.acquire(blocking=False):
                        return self._send_json(
                            HTTPStatus.CONFLICT,
                            {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
                        )
                    try:
                        with self.ctx._batch_lock:
                            result = reset_batch_draft(self.ctx.batch_dir(ver), self.ctx.allow_shared_write)
                    finally:
                        self.ctx._dataset_lock.release()
                    return self._send_json(HTTPStatus.OK, {"ok": True, "result": result})
                if action == "verify-workbook":
                    return self._handle_verify_workbook(ver, body)
                if action == "eagle-sync":
                    return self._handle_eagle_sync(ver, body)

            return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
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
                "cards_metadata": read_cards_metadata(self.ctx.cards_dir),
                "props": read_build_props(self.ctx.repo_root),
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
                "existing_characters": char_shares,
                "existing_cards": existing_cards,
            },
        )

    def _handle_list_batches(self):
        batches = []
        if self.ctx.updates_root.is_dir():
            for child in sorted(self.ctx.updates_root.iterdir(), reverse=True):
                if not child.is_dir():
                    continue
                b = load_batch(child)
                if b is None:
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
            changelog_changed = "changelog_draft" in body and body["changelog_draft"] != batch.get("changelog_draft")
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
            batch = fetch_batch(
                version=_safe_segment(version, "version"),
                cards_dir=self.ctx.cards_dir,
                updates_dir=udir,
                announcement_input=ann,
                allow_shared_write=self.ctx.allow_shared_write,
                use_cardsquare=use_cs,
                use_obc=use_obc,
                use_announcement=use_ann,
                log_cb=log_fn,
                batch_lock=self.ctx._batch_lock,
            )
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
        job_id = self.ctx.jobs.start(f"fetch {version}", _work)
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_batch_rescan_obc(self, version, body):
        udir = self.ctx.batch_dir(version)

        def _work(log_fn):
            res = rescan_obc_batch(
                version=_safe_segment(version, "version"),
                cards_dir=self.ctx.cards_dir,
                updates_dir=udir,
                allow_shared_write=self.ctx.allow_shared_write,
                log_cb=log_fn,
                batch_lock=self.ctx._batch_lock,
            )
            return {"added": res["added"], "backfilled": res["backfilled"], "noise_filtered": res["noise_filtered"]}

        if body.get("sync"):
            res = _work(lambda m: None)
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **self.ctx.load_batch_bundle(version)})
        job_id = self.ctx.jobs.start(f"rescan-obc {version}", _work)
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

    def _encode_test_codes_for_batch(self, batch, key_val=None):
        shares = read_csv_rows(self.ctx.cards_dir / "generated/share_code.csv")
        fb_chars = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 1]
        fb_actions = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 0]
        new_chars = [int(r["share_id"]) for r in (batch.get("characters") or []) if str(r.get("share_id") or "").strip()]
        new_actions = [int(r["share_id"]) for r in (batch.get("actions") or []) if str(r.get("share_id") or "").strip()]
        return generate_test_deck_codes(new_chars, new_actions, fb_chars, fb_actions, key=key_val)

    def _handle_encode_test_codes(self, version, body):
        udir = self.ctx.batch_dir(version)
        batch = load_batch(udir)
        if batch is None:
            return self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Batch not found"})
        key = body.get("key")
        key_val = int(key) if key is not None and str(key).strip() != "" else None
        decks = self._encode_test_codes_for_batch(batch, key_val=key_val)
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
            step_res = self._execute_apply_and_db_step(
                udir, log_fn, run_db=run_db, run_images=run_images,
            )
            if run_fast:
                self.ctx.run_release_smoke_and_fast_verify(log_fn)
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    if batch is not None:
                        batch["workflow_state"]["fast_verified"] = True
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return {"summary": step_res["summary"], "qq_paste": step_res["qq_paste"]}

        if body.get("sync"):
            if not self.ctx._dataset_lock.acquire(blocking=False):
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
                )
            try:
                res = _work(lambda m: None)
            finally:
                self.ctx._dataset_lock.release()
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **self.ctx.load_batch_bundle(version)})
        job_id = self.ctx.start_exclusive_job(f"apply-and-build {version}", _work)
        if job_id is None:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
            )
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_run_stage3_pipeline(self, version, body):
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
                for s in steps:
                    if s["id"] == step_id:
                        s["status"] = status
                set_prog({"current": step_id, "steps": [dict(s) for s in steps]})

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

            # Step 3: Build Release x64
            if wf.get("built"):
                mark("build", "skipped")
                log_fn("[Step 3/5] Release x64 已编译，跳过。")
            else:
                mark("build", "running")
                try:
                    log_fn(f"=== [Step 3/5 编译 Release x64 {version}] ===")
                    self.ctx.run_msbuild(log_fn, configuration="Release")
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
                    verify_res = self.ctx.run_release_smoke_and_fast_verify(log_fn)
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
                decks = self._encode_test_codes_for_batch(batch, key_val=None)
                keys = ", ".join(str(d["key"]) for d in decks)
                log_fn(f"Generated {len(decks)} test deck code(s) (keys: {keys})")
                mark("test_codes", "done")
            except Exception:
                mark("test_codes", "error")
                raise

            return {"decks": decks, "verify": verify_res, "steps": steps}

        if body.get("sync"):
            if not self.ctx._dataset_lock.acquire(blocking=False):
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
                )
            try:
                res = _work(lambda m: None)
            finally:
                self.ctx._dataset_lock.release()
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **self.ctx.load_batch_bundle(version)})
        job_id = self.ctx.start_exclusive_job(f"stage3-pipeline {version}", _work)
        if job_id is None:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
            )
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_rollback(self, version, body):
        udir = self.ctx.batch_dir(version)
        rebuild_db = bool(body.get("rebuild_db", True))
        if not self.ctx._dataset_lock.acquire(blocking=False):
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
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
                self.ctx.run_db_build(log_fn, build_images=True)
                log_fn("Old runtime database restored in sync with cards/.")
                return result

            if rebuild_db:
                if not body.get("sync"):
                    def _async_work(log_fn):
                        try:
                            return _work(log_fn)
                        finally:
                            self.ctx._dataset_lock.release()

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
                self.ctx._dataset_lock.release()

    def _handle_verify_workbook(self, version, body):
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
            raise ValueError("Provide either workbook_path or uploaded xlsx file data.")

        result = verify_workbook(wb_path, self.ctx.cards_dir, scratch_parent=self.ctx.updates_root.parent / "workbook-verify")
        table_lines = "\n".join(f"  {t.get('table')}: {t.get('status')}" for t in (result.get("tables") or []))
        self.ctx.log(f"=== [Workbook Verify {version}] ok={result.get('ok')} ===\n{table_lines}")
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is not None:
                batch["workflow_state"]["workbook_verified"] = bool(result.get("ok"))
                save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(HTTPStatus.OK, {"ok": result.get("ok", False), "result": result, "batch": batch})

    def _handle_eagle_sync(self, version, body):
        execute = bool(body.get("execute", False))
        if execute and not body.get("confirm"):
            return self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Explicit confirm=true is required to import items into Eagle."},
            )
        result = plan_and_sync_eagle(self.ctx.cards_dir, execute=execute)
        self.ctx.log(
            f"=== [Eagle Sync {version}] execute={execute} ok={result.get('ok')} "
            f"skipped={result.get('skipped', False)} total_to_add={result.get('total_to_add', 0)} "
            f"added={result.get('added', 0)} ==="
        )
        udir = self.ctx.batch_dir(version)
        with self.ctx._batch_lock:
            batch = load_batch(udir)
            if batch is not None and execute and result.get("ok") and not result.get("skipped"):
                batch["workflow_state"]["eagle_synced"] = True
                save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(HTTPStatus.OK, {**result, "batch": batch})

    def _handle_ops_build(self, body):
        config = "Debug" if str(body.get("configuration") or "").lower() == "debug" else "Release"
        version = str(body.get("version") or "").strip()

        def _work(log_fn):
            self.ctx.run_msbuild(log_fn, configuration=config)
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

        job_id = self.ctx.start_exclusive_job(f"build {config} x64", _work)
        if job_id is None:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
            )
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_ops_verify_fast(self, body):
        version = str(body.get("version") or "").strip()

        def _work(log_fn):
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
            if not self.ctx._dataset_lock.acquire(blocking=False):
                return self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
                )
            try:
                res = _work(lambda m: None)
            finally:
                self.ctx._dataset_lock.release()
            extra = self.ctx.load_batch_bundle(version) if version else {}
            return self._send_json(HTTPStatus.OK, {"ok": True, "result": res, **(extra or {})})
        job_id = self.ctx.start_exclusive_job("verify-fast (smoke + fast)", _work)
        if job_id is None:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
            )
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_ops_launch(self, body):
        config = str(body.get("configuration") or "Auto")
        app_dir = self.ctx.find_app_dir(config)
        if app_dir is None:
            msg = "未在 bin/x64/ 下找到已编译的 LumiTrackerApp.exe，请先执行编译。"
            self.ctx.log(f"[Launch App] {msg}")
            return self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "stderr": msg})
        found_exe = app_dir / "LumiTrackerApp.exe"
        subprocess.Popen([str(found_exe)], cwd=str(app_dir))
        self.ctx.log(f"[Launch App] Started {found_exe}")
        return self._send_json(HTTPStatus.OK, {"ok": True, "stdout": f"已启动: {found_exe}"})

    def _handle_ops_package(self, body):
        mode = str(body.get("mode") or "patch")
        version = str(body.get("version") or "").strip()
        publish_dir = Path(body.get("publish_dir") or (self.ctx.repo_root / "publish")).resolve()

        def _work(log_fn):
            cmd = [sys.executable, "-B", str(self.ctx.repo_root / "cicd/packaging/package.py"), str(publish_dir)]
            if mode != "full":
                cmd.append("skip_full")
            rc, _ = self.ctx.run_subprocess_logged(cmd, log_fn)
            if rc != 0:
                raise RuntimeError(f"package.py failed with exit code {rc}")
            if version:
                udir = self.ctx.batch_dir(version)
                with self.ctx._batch_lock:
                    batch = load_batch(udir)
                    if batch is not None and (batch.get("workflow_state") or {}).get("applied"):
                        batch["workflow_state"]["packaged"] = True
                        save_batch(udir, batch, allow_shared_write=self.ctx.allow_shared_write)
            return {"mode": mode}

        job_id = self.ctx.start_exclusive_job(f"package ({mode})", _work)
        if job_id is None:
            return self._send_json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": "已有写入、构建或打包任务正在运行，请等待当前任务完成。"},
            )
        return self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": job_id})

    def _handle_ops_release_dry_run(self, body):
        channel = "beta" if str(body.get("channel") or "").lower() == "beta" else "stable"
        changelog = str(body.get("changelog") or "")
        version = str(body.get("version") or "").strip()
        publish_dir = str(body.get("publish_dir") or "").strip()
        target_dir = self.ctx.batch_dir(version) if version else (self.ctx.updates_root / "_release")

        cmd = [
            sys.executable, "-B", "-m", "cicd.scripts.publish",
            "--channel", channel, "--dry-run", "--json",
        ]
        if publish_dir:
            cmd.extend(["--publish-dir", publish_dir])
        if changelog.strip():
            cl_file = check_write(target_dir / "changelog_draft.md", self.ctx.allow_shared_write)
            cl_file.parent.mkdir(parents=True, exist_ok=True)
            cl_file.write_text(changelog, encoding="utf-8")
            cmd.extend(["--changelog-file", str(cl_file)])

        proc = subprocess.run(cmd, cwd=str(self.ctx.repo_root), capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip()}

        self.ctx.log(
            f"=== [Release Dry-Run channel={channel} version={version or '-'}] ok={payload.get('ok')} ===\n"
            + json.dumps(payload, ensure_ascii=False, indent=2)
        )
        if version:
            with self.ctx._batch_lock:
                batch = load_batch(target_dir)
                if batch is not None:
                    batch["workflow_state"]["release_dry_run_ok"] = bool(payload.get("ok"))
                    save_batch(target_dir, batch, allow_shared_write=self.ctx.allow_shared_write)
        return self._send_json(HTTPStatus.OK if payload.get("ok") else HTTPStatus.BAD_REQUEST, payload)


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
            print(f"Reusing LumiTracker Card Studio at {existing_url}")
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
    print(f"LumiTracker Card Studio running at {url}")
    print(f"  cards_dir: {server.studio_ctx.cards_dir}")
    print("  Press Ctrl+C to stop.")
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
        print("\nShutting down LumiTracker Card Studio...")
    finally:
        server.server_close()
        if reuse:
            try:
                record = json.loads(instance_file.read_text(encoding="utf-8"))
                if isinstance(record, dict) and record.get("pid") == os.getpid():
                    instance_file.unlink()
            except (OSError, ValueError):
                pass
