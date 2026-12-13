"""Isolated runtime, logging, summaries, and frontend contract checks."""

import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
import zlib

from cicd.card_studio import DEFAULT_INSTANCE_FILE, DEFAULT_LOGS_DIR, DEFAULT_UPDATES_ROOT, REPO_ROOT, STUDIO_RUNTIME_DIR
from cicd.card_studio import batch as batch_mod, cli
from cicd.card_studio.sources import yatta
from cicd.card_studio.web import server
from cicd.card_studio.web.instance import (
    find_running_instance,
    preferred_port_for_repo,
    stop_running_instance,
)
from cicd.card_studio.web.logging_utils import MAX_ARCHIVED_LOGS, StudioLogger
from agent.scripts.patch_context import build_agent_context


class StudioRuntimeTests(unittest.TestCase):
    def setUp(self):
        root = REPO_ROOT / "agent/temp"
        root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=root, prefix="studio-runtime-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_paths_and_cli_port_defaults(self):
        self.assertEqual(STUDIO_RUNTIME_DIR, REPO_ROOT / "temp/card_studio")
        self.assertEqual(DEFAULT_UPDATES_ROOT, STUDIO_RUNTIME_DIR / "updates")
        self.assertEqual(DEFAULT_LOGS_DIR, STUDIO_RUNTIME_DIR / "logs")
        self.assertEqual(DEFAULT_INSTANCE_FILE, STUDIO_RUNTIME_DIR / "instance.json")
        self.assertEqual(cli._resolve_updates_dir("v7.9", None), DEFAULT_UPDATES_ROOT / "v7.9")
        self.assertEqual(cli._resolve_updates_dir("v7.9", self.root), self.root)
        self.assertIsNone(cli.build_parser().parse_args(["studio"]).port)
        self.assertEqual(cli.build_parser().parse_args(["studio", "--port", "0"]).port, 0)
        ctx = server.StudioContext(repo_root=self.root)
        self.assertEqual(ctx.updates_root, self.root / "temp/card_studio/updates")
        self.assertEqual(ctx.logs_dir, self.root / "temp/card_studio/logs")
        self.assertEqual(ctx.instance_file, self.root / "temp/card_studio/instance.json")
        ctx.close()

    def test_app_only_batch_model_and_no_csv_mirrors(self):
        batch = batch_mod.make_app_only_batch("1.3.15|1|2")
        other = batch_mod.make_app_only_batch()
        batch["workflow_state"]["built"] = True
        self.assertFalse(other["workflow_state"]["built"])
        self.assertTrue(batch_mod.is_app_only_batch(batch))
        self.assertTrue(batch_mod.is_app_only_batch({"version": batch_mod.APP_ONLY_VERSION}))
        self.assertFalse(batch_mod.is_app_only_batch(None))
        self.assertEqual(batch["schema_version"], 2)
        batch_mod.save_batch(self.root, batch)
        self.assertEqual({p.name for p in self.root.iterdir()}, {"batch.json"})
        self.assertEqual(batch_mod.load_batch(self.root)["app_props_key"], "1.3.15|1|2")
        batch_mod.save_json_atomic(self.root / "batch.json", {"version": batch_mod.APP_ONLY_VERSION})
        loaded = batch_mod.load_batch(self.root)
        self.assertEqual(loaded["mode"], "app_only")
        self.assertEqual(loaded["app_props_key"], "")
        self.assertFalse(loaded["workflow_state"]["qq_sync_pending"])
        batch_mod.save_json_atomic(self.root / "batch.json", {"version": "v7.2"})
        self.assertEqual(batch_mod.load_batch(self.root)["mode"], "cards")

    def test_app_only_exact_release_smoke_and_csharp_tests(self):
        from cicd.card_studio.web import ops
        (self.root / "Directory.Build.props").write_text(
            "<Project><VersionNumber>1.3.15</VersionNumber><BetaNumber>1</BetaNumber>"
            "<PatchNumber>0</PatchNumber></Project>", encoding="utf-8",
        )
        stale = self.root / "bin/x64/Release/LumiTrackerApp-1.3.14"
        stale.mkdir(parents=True)
        (stale / "LumiTrackerApp.exe").write_bytes(b"fixture")
        self.assertEqual(ops.find_app_dir(self.root, "Release"), stale)
        self.assertIsNone(ops.find_app_dir(self.root, "Release", exact_version=True))
        ctx = server.StudioContext(repo_root=self.root)
        with self.assertRaisesRegex(RuntimeError, "Release"):
            ops.run_release_smoke(ctx, lambda line: None, exact_version=True)
        current = stale.parent / "LumiTrackerApp-1.3.15-beta1"
        current.mkdir()
        for name in ("LumiTrackerApp.exe", "LumiTrackerOB.exe"):
            (current / name).write_bytes(b"fixture")
        progress = []
        log = mock.Mock()
        log.set_progress = progress.append
        with mock.patch.object(ctx, "run_subprocess_logged", side_effect=[
            (0, ""), (0, ""), (0, "Passed! - Failed: 0, Passed: 258, Skipped: 0, Total: 258"),
        ]) as runner:
            result = ctx.run_app_only_smoke_and_tests(log)
        self.assertEqual(result, {"mode": "app_only", "smoke_ok": True, "xunit_ok": True, "passed_tests": 258})
        self.assertEqual([p["pct"] for p in progress], [0, 45, 100])
        for call in runner.call_args_list[:2]:
            self.assertEqual(Path(call.args[0][0]).parent, current)
            self.assertEqual(call.args[0][1], "--smoke-resources")
            self.assertTrue(Path(call.kwargs["env"]["LUMITRACKER_DATA_ROOT"]).is_relative_to(self.root / "agent/temp"))
        self.assertEqual(runner.call_args.args[0], [
            "dotnet", "test", "tests/LumiTracker.Tests/LumiTracker.Tests.csproj",
            "-p:Configuration=Debug", "-p:Platform=x64", "-p:LumiTestBuild=true", "--verbosity", "minimal",
        ])
        with mock.patch.object(ctx, "run_subprocess_logged", return_value=(1, "Failed")):
            with self.assertRaises(RuntimeError):
                ops.run_csharp_xunit_tests(ctx, log)
        with mock.patch.object(ctx, "run_subprocess_logged", return_value=(0, "已通过: 258")):
            self.assertEqual(ops.run_csharp_xunit_tests(ctx, log), 258)
        with mock.patch.object(ctx, "run_subprocess_logged", return_value=(0, "unknown summary")):
            self.assertIsNone(ops.run_csharp_xunit_tests(ctx, log))

    def test_app_only_cycle_and_localization_gate(self):
        batch = batch_mod.make_app_only_batch("old")
        batch.update(changelog_draft="notes", patch_notes_draft="patch", manual_checklist={"git_review_commit": True})
        batch["workflow_state"].update({key: True for key in (
            "built", "fast_verified", "packaged", "release_dry_run_ok", "release_published", "workbook_verified", "qq_sync_pending",
        )})
        batch["workflow_state"]["packaged_mode"] = "full"
        self.assertTrue(server._sync_app_only_cycle(batch, "new"))
        self.assertFalse(server._sync_app_only_cycle(batch, "new"))
        self.assertEqual(batch["changelog_draft"], "notes")
        self.assertEqual(batch["patch_notes_draft"], "patch")
        self.assertEqual(batch["manual_checklist"], {})
        self.assertTrue(batch["workflow_state"]["qq_sync_pending"])
        for key in ("built", "fast_verified", "packaged", "release_dry_run_ok", "release_published", "workbook_verified", "packaged_mode"):
            self.assertFalse(batch["workflow_state"][key])
        for drift, blocked in [
            ({"available": False}, False),
            ({"available": True, "csv_only": ["Historical"]}, False),
            ({"available": True, "missing_in_csv": ["New"]}, True),
            ({"available": True, "value_diffs": ["Changed"]}, True),
            ({"available": True, "error": "missing language.csv"}, True),
        ]:
            with self.subTest(drift=drift), mock.patch.object(server, "check_language_resx_drift", return_value=drift):
                self.assertEqual(server._evaluate_resx_drift_gate(self.root, self.root)["blocked"], blocked)
        with mock.patch.object(server, "check_language_resx_drift", return_value={"available": True}):
            self.assertTrue(server._evaluate_resx_drift_gate(self.root, self.root, batch)["blocked"])

    def test_rotation_collision_pruning_and_thread_safe_flush(self):
        logs = self.root / "logs"
        logger = StudioLogger(logs)
        logger.write("original")
        logger.close()
        stamp = 1700000000
        os.utime(logs / "studio.log", (stamp, stamp))
        first = StudioLogger(logs)
        first.close()
        os.utime(logs / "studio.log", (stamp, stamp))
        second = StudioLogger(logs)
        archives = list(logs.glob("studio_*.log"))
        self.assertEqual(len(archives), 2)
        self.assertTrue(any(p.name.endswith("_1.log") for p in archives))
        second.close()
        for i in range(205):
            path = logs / f"studio_old_{i:03d}.log"
            path.write_text("old", encoding="utf-8")
            os.utime(path, (i + 1, i + 1))
        logger = StudioLogger(logs)
        self.addCleanup(logger.close)
        self.assertEqual(len(list(logs.glob("studio_*.log"))), MAX_ARCHIVED_LOGS)
        self.assertFalse((logs / "studio_old_000.log").exists())
        threads = [threading.Thread(target=lambda n=n: [logger.write(f"worker={n} line={i}") for i in range(20)]) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        lines = logger.log_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 80)
        self.assertTrue(all("worker=" in line and "line=" in line for line in lines))
        self.assertEqual(logger.tail()["lines"], lines)
        self.assertEqual(logger.tail()["next_seq"], 80)
        logger.close()
        logger.close()

    def test_log_ring_cursor_limits_and_eviction(self):
        logger = StudioLogger(self.root / "logs")
        self.addCleanup(logger.close)
        self.assertEqual(logger.tail(), {"lines": [], "next_seq": 0, "truncated": False})
        logger.write("first\nsecond")
        lines = logger.log_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(logger.tail()["lines"], lines)
        self.assertEqual(logger.tail(1)["lines"], lines[1:])
        self.assertEqual(logger.tail(2)["lines"], [])
        self.assertTrue(logger.tail(limit=1)["truncated"])
        for i in range(1001):
            logger.write(f"line={i}")
        disk = logger.log_file.read_text(encoding="utf-8").splitlines()
        latest = logger.tail(limit=1000)
        self.assertEqual(latest["lines"], disk[-1000:])
        self.assertEqual(latest["next_seq"], 1003)
        self.assertTrue(latest["truncated"])
        page = logger.tail(1, 2)
        self.assertTrue(page["truncated"])
        self.assertEqual(page["next_seq"], 5)
        self.assertEqual(page["lines"], disk[3:5])
        self.assertFalse(logger.tail(3)["truncated"])
        self.assertEqual(logger.tail(page["next_seq"], 2)["lines"], disk[5:7])

    def test_logs_http_polling_does_not_pollute_log(self):
        ctx = self.start_server().studio_ctx
        before = ctx.logger.tail(limit=1000)
        status, initial = self.request("/api/logs")
        self.assertEqual(status, 200)
        self.assertEqual(initial, {"ok": True, **before})
        self.assertEqual(self.request(f'/api/logs?since={initial["next_seq"]}')[1]["lines"], [])
        ctx.logger.write("after cursor")
        incremental = self.request(f'/api/logs?since={initial["next_seq"]}')[1]
        self.assertEqual(len(incremental["lines"]), 1)
        self.assertTrue(incremental["lines"][0].endswith("after cursor"))
        for i in range(1001):
            ctx.logger.write(str(i))
        page = self.request("/api/logs?since=1&limit=2000")[1]
        self.assertTrue(page["truncated"])
        self.assertEqual(len(page["lines"]), 1000)
        self.assertEqual(len(self.request("/api/logs?limit=-1")[1]["lines"]), 1)
        self.assertNotIn("GET /api/logs", ctx.log_file.read_text(encoding="utf-8"))
        self.assertEqual(self.request("/api/logs?since=invalid")[0], 400)

    def start_server(self):
        self.opened = []
        httpd = server.create_studio_server(repo_root=self.root, opener=self.opened.append)
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.httpd = httpd
        self.url = f"http://127.0.0.1:{httpd.server_port}"
        return httpd

    def request(self, path, method="GET", data=None):
        request = urllib.request.Request(self.url + path, method=method,
                                         data=json.dumps(data or {}).encode() if method != "GET" else None)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def test_favicon_serves_repo_icon_with_cache_headers(self):
        icon = self.root / "src/LumiTracker/Assets/LumiTracker.ico"
        icon.parent.mkdir(parents=True)
        data = b"\x00\x00\x01\x00\x01\x00fixture-icon"
        icon.write_bytes(data)
        self.start_server()
        with urllib.request.urlopen(self.url + "/favicon.ico", timeout=10) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Content-Type"], "image/x-icon")
            self.assertEqual(response.headers["Cache-Control"], "max-age=86400")
            self.assertEqual(int(response.headers["Content-Length"]), len(data))
            self.assertEqual(response.read(), data)

    def test_favicon_missing_in_isolated_repo_returns_no_content(self):
        self.start_server()
        with urllib.request.urlopen(self.url + "/favicon.ico", timeout=10) as response:
            self.assertEqual(response.status, 204)
            self.assertEqual(response.read(), b"")

    def test_static_and_old_card_asset_routes(self):
        (self.root / "assets/images/avatars").mkdir(parents=True)
        (self.root / "assets/images/avatars/7.png").write_bytes(b"\x89PNGavatar7")
        (self.root / "cards/avatars").mkdir(parents=True)
        (self.root / "cards/avatars/avatar_12_Amber.png").write_bytes(b"\x89PNGfallback12")
        (self.root / "assets/images/snapshots").mkdir(parents=True)
        (self.root / "assets/images/snapshots/42.jpg").write_bytes(b"\xff\xd8\xffsnap42")
        self.start_server()
        with urllib.request.urlopen(self.url + "/static/studio.css", timeout=2) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/css", resp.headers["Content-Type"])
            self.assertIn("--bg: #090d16", resp.read().decode("utf-8"))
        with urllib.request.urlopen(self.url + "/static/js/state.js", timeout=2) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("application/javascript", resp.headers["Content-Type"])
            self.assertIn("DEFAULT_FONT_SIZE = 16", resp.read().decode("utf-8"))
        for bad_path, expected_status in (
            ("/static/../server.py", 400),
            ("/static/server.py", 404),
            ("/static/index.html", 404),
            ("/static/js/missing.js", 404),
        ):
            self.assertEqual(self.request(bad_path)[0], expected_status)
        with urllib.request.urlopen(self.url + "/assets/avatars/7.png", timeout=2) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers["Content-Type"], "image/png")
            self.assertEqual(resp.read(), b"\x89PNGavatar7")
        with urllib.request.urlopen(self.url + "/assets/avatars/12.png", timeout=2) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.read(), b"\x89PNGfallback12")
        self.assertEqual(self.request("/assets/avatars/999.png")[0], 404)
        with urllib.request.urlopen(self.url + "/assets/snapshots/42.jpg", timeout=2) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers["Content-Type"], "image/jpeg")
            self.assertEqual(resp.read(), b"\xff\xd8\xffsnap42")
        self.assertEqual(self.request("/assets/snapshots/999.jpg")[0], 404)

    def test_ping_state_api_logging_open_logs_and_shutdown(self):
        httpd = self.start_server()
        ctx = httpd.studio_ctx
        status, ping = self.request("/api/ping")
        self.assertEqual(status, 200)
        self.assertEqual(ping, ctx.ping())
        status, state = self.request("/api/state")
        self.assertEqual(state["logs_dir"], str(ctx.logs_dir))
        self.assertEqual(state["log_file"], str(ctx.log_file))
        self.assertEqual(state["worktree_name"], self.root.name)
        self.assertEqual(self.request("/api/ops/open-logs", "POST")[0], 200)
        self.assertEqual(self.opened, [str(ctx.logs_dir)])
        self.assertEqual(self.request("/api/batch/missing/save", "POST")[0], 404)
        self.assertEqual(self.request("/api/jobs/missing")[0], 404)
        self.assertEqual(self.request("/api/anything", "DELETE")[0], 501)
        self.assertEqual(self.request("/api/anything", "PUT")[0], 501)
        httpd.shutdown()
        httpd.server_close()
        text = ctx.log_file.read_text(encoding="utf-8")
        for part in ("Startup pid=", "url=", "repo_root=", "cards_dir=", "updates_root=", "logs_dir=", "Shutdown pid=",
                     "POST /api/ops/open-logs status=200", "status=404", "error=Batch not found", "elapsed_ms=", "DELETE", "PUT"):
            self.assertIn(part, text)
        self.assertNotIn("HTTP GET /api/ping", text)

    def test_job_lines_completion_and_failure_traceback(self):
        logger = StudioLogger(self.root / "logs")
        self.addCleanup(logger.close)
        jobs = server.JobManager(logger.write)

        def fail(log):
            log("before failure")
            raise ValueError("fixture failure")

        ids = [jobs.start("success", lambda log: log("hello")), jobs.start("failure", fail)]
        deadline = time.monotonic() + 2
        while any(jobs.get(job)["status"] == "running" for job in ids) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual([jobs.get(job)["status"] for job in ids], ["done", "error"])
        text = logger.log_file.read_text(encoding="utf-8")
        for part in ("started: success", "hello", "completed: success", "before failure", "failed: failure", "Traceback", "ValueError: fixture failure"):
            self.assertIn(part, text)

    def test_preferred_port_and_instance_reuse(self):
        expected = 17620 + zlib.crc32(str(self.root.resolve()).lower().encode()) % 80
        self.assertEqual(preferred_port_for_repo(self.root), expected)
        self.assertEqual(preferred_port_for_repo(self.root / "child/.."), expected)
        httpd = self.start_server()
        lock = self.root / "instance.json"
        batch_mod.save_json_atomic(lock, {"port": httpd.server_port})
        self.assertEqual(find_running_instance(lock, self.root), self.url + "/")
        self.assertIsNone(find_running_instance(lock, self.root / "different"))
        before = httpd.studio_ctx.log_file.read_bytes()
        with mock.patch.object(server, "create_studio_server", side_effect=AssertionError("duplicate server")):
            with mock.patch.object(server.webbrowser, "open") as opened, contextlib.redirect_stdout(io.StringIO()) as output:
                server.run_studio_server(repo_root=self.root, instance_file=lock)
        self.assertIn("直接复用", output.getvalue())
        opened.assert_called_once_with(self.url + "/")
        self.assertEqual(httpd.studio_ctx.log_file.read_bytes(), before)

    def test_api_shutdown_conflict_and_cli_stop(self):
        httpd = self.start_server()
        lock = self.root / "instance.json"
        batch_mod.save_json_atomic(lock, {"port": httpd.server_port, "pid": os.getpid()})

        # Active domain lock blocks /api/shutdown with HTTP 409.
        ok, _ = httpd.studio_ctx._domain_locks.try_acquire("cards_write")
        self.assertTrue(ok)
        try:
            busy_res = stop_running_instance(lock, self.root)
            self.assertFalse(busy_res["ok"])
            self.assertEqual(busy_res.get("status"), 409)
            self.assertTrue(busy_res["was_running"])
            self.assertFalse(busy_res["stopped"])
            self.assertEqual(find_running_instance(lock, self.root), self.url + "/")
        finally:
            httpd.studio_ctx._domain_locks.release("cards_write")

        # Idle instance shuts down cleanly via POST /api/shutdown.
        stop_res = stop_running_instance(lock, self.root)
        self.assertTrue(stop_res["ok"])
        self.assertTrue(stop_res["was_running"])
        self.assertTrue(stop_res["stopped"])
        self.assertIsNone(find_running_instance(lock, self.root))

        # Second stop is an idempotent no-op.
        stop_again = stop_running_instance(lock, self.root)
        self.assertTrue(stop_again["ok"])
        self.assertFalse(stop_again["was_running"])
        self.assertFalse(stop_again["stopped"])

        # CLI entrypoint without --instance-file must resolve studio_runtime_dir without NameError.
        buf_stop = io.StringIO()
        with contextlib.redirect_stdout(buf_stop):
            rc_stop = cli.main(["studio-stop", "--repo-root", str(self.root), "--json"])
        self.assertEqual(rc_stop, 0)
        stop_json = json.loads(buf_stop.getvalue())
        self.assertTrue(stop_json["ok"])
        self.assertFalse(stop_json["was_running"])

    def test_stale_instance_fallback_ephemeral_bypass_and_owned_cleanup(self):
        lock = self.root / "instance.json"
        lock.write_text("invalid json", encoding="utf-8")
        observed = []

        def stop(httpd):
            observed.append((httpd.server_port, json.loads(lock.read_text()) if lock.exists() else None))

        real_create = server.create_studio_server
        attempted = []

        def create(**kwargs):
            attempted.append(kwargs["port"])
            if kwargs["port"] == 17620:
                raise OSError(10048, "occupied fixture")
            kwargs["port"] = 0
            return real_create(**kwargs)

        with mock.patch.object(server, "preferred_port_for_repo", return_value=17620):
            with mock.patch.object(server, "create_studio_server", side_effect=create), mock.patch.object(server.StudioHTTPServer, "serve_forever", stop):
                with contextlib.redirect_stdout(io.StringIO()):
                    server.run_studio_server(repo_root=self.root, instance_file=lock, open_browser=False)
        self.assertEqual(attempted, [17620, 17621])
        self.assertEqual(observed[0][0], observed[0][1]["port"])
        self.assertEqual(observed[0][1]["pid"], os.getpid())
        self.assertFalse(lock.exists())
        lock.write_text('{"pid": -1}', encoding="utf-8")
        with mock.patch.object(server, "find_running_instance", side_effect=AssertionError("must bypass reuse")):
            with mock.patch.object(server.StudioHTTPServer, "serve_forever", lambda httpd: None), contextlib.redirect_stdout(io.StringIO()):
                server.run_studio_server(repo_root=self.root, instance_file=lock, port=0, open_browser=False)
        self.assertEqual(json.loads(lock.read_text())["pid"], -1)

    def test_exhausted_port_window_and_foreign_ping(self):
        attempted = []
        real_create = server.create_studio_server

        def create(**kwargs):
            attempted.append(kwargs["port"])
            if kwargs["port"]:
                raise OSError(10048, "occupied fixture")
            return real_create(**kwargs)

        with mock.patch.object(server, "create_studio_server", side_effect=create):
            with mock.patch.object(server.StudioHTTPServer, "serve_forever", lambda httpd: None), contextlib.redirect_stdout(io.StringIO()):
                server.run_studio_server(repo_root=self.root, open_browser=False)
        self.assertEqual(len(attempted), 81)
        self.assertEqual(set(attempted[:-1]), set(range(17620, 17700)))
        self.assertEqual(attempted[-1], 0)
        lock = self.root / "instance.json"
        batch_mod.save_json_atomic(lock, {"port": 17620})
        with mock.patch("cicd.card_studio.web.instance.urllib.request.urlopen") as request:
            request.return_value.__enter__.return_value = io.StringIO(json.dumps({"app": "unrelated", "repo_root": str(self.root)}))
            self.assertIsNone(find_running_instance(lock, self.root))
            request.return_value.__enter__.return_value = io.StringIO("[]")
            self.assertIsNone(find_running_instance(lock, self.root))
        self.assertEqual(request.call_args.kwargs["timeout"], 0.5)

    def test_instance_cleanup_leaves_replacement_owner(self):
        lock = self.root / "instance.json"

        def replace(httpd):
            batch_mod.save_json_atomic(lock, {"pid": -1})

        with mock.patch.object(server.StudioHTTPServer, "serve_forever", replace), contextlib.redirect_stdout(io.StringIO()):
            server.run_studio_server(repo_root=self.root, instance_file=lock, open_browser=False)
        self.assertEqual(json.loads(lock.read_text())["pid"], -1)

    def test_preferred_probe_recovers_missing_malformed_and_dead_record(self):
        lock = self.root / "instance.json"
        preferred = preferred_port_for_repo(self.root)
        for content in (None, "{bad", json.dumps({"port": 1})):
            if content is not None:
                lock.write_text(content)
            calls = []
            def probe(url, timeout):
                calls.append(url)
                self.assertEqual(timeout, 0.5)
                if url == "http://127.0.0.1:1/api/ping":
                    raise OSError("dead port")
                return io.StringIO(json.dumps({"app": "lumitracker-card-studio", "repo_root": str(self.root)}))
            with mock.patch("cicd.card_studio.web.instance.urllib.request.urlopen", side_effect=probe):
                with mock.patch.object(server, "create_studio_server") as create, contextlib.redirect_stdout(io.StringIO()):
                    server.run_studio_server(repo_root=self.root, instance_file=lock, open_browser=False)
                create.assert_not_called()
            self.assertEqual(calls[-1], f"http://127.0.0.1:{preferred}/api/ping")

    def test_html_contract_and_javascript_behaviour(self):
        web_dir = REPO_ROOT / "cicd/card_studio/web"
        html_path = web_dir / "index.html"
        html = html_path.read_text(encoding="utf-8")
        css = (web_dir / "studio.css").read_text(encoding="utf-8")
        expected_scripts = [
            "js/state.js",
            "js/stage1.js",
            "js/ai_review.js",
            "js/overview.js",
            "js/stage2.js",
            "js/stage3_local.js",
            "js/stage3_release.js",
            "js/app.js",
        ]
        self.assertFalse((web_dir / "js/stage34.js").exists())
        self.assertFalse((web_dir / "js/stage3.js").exists())
        self.assertFalse((web_dir / "js/stage4.js").exists())
        self.assertIn('<link rel="stylesheet" href="/static/studio.css" />', html)
        self.assertEqual(re.findall(r'<script defer src="/static/([^"]+)"></script>', html), expected_scripts)
        js_bundle = "\n".join((web_dir / rel).read_text(encoding="utf-8") for rel in expected_scripts)
        combined = "\n".join((html, css, js_bundle))
        for marker in ("⚙", "settings-popover hidden", 'html { font-size: 16px; }', "DEFAULT_FONT_SIZE = 16",
                       'id="fontSizeRange" type="range" min="12" max="20" step="0.5"',
                       'id="fontSizeInput" type="number" min="12" max="20" step="0.5"',
                       'id="btnResetFontSize"', '<link rel="icon" href="/favicon.ico" />',
                       "lumitracker.card_studio.fontSize", "打开日志目录", "stopPropagation()", "disconnectBanner",
                       "AbortController", "2500", "4000", "服务在线", "服务已断开", "母卡与词条效果参考",
                       "AI 核对建议", "整组采纳", "整组拒绝", "⚠ 风险提醒", "alert-ack-btn", "renderStage2Nav", "handleFieldKeydown", "missing-image dropzone", "input[type=\"checkbox\"]:checked",
                       "width: 100vw", "height: 100vh", "overflow: hidden",
                       'id="btnOnlyNewCards"', "只显示新卡", "window.reorderShareSlots",
                       "window.reorderTokenCandidate", "window.moveTokenCandidate",
                       'id="btnMoveTokenUp"', 'id="btnMoveTokenDown"', "token-draggable",
                       "window.reorderActionOrder", "window.moveActionOrder", "function getSortedActionEntries(",
                       'id="btnMoveActionUp"', 'id="btnMoveActionDown"', "action-draggable",
                       "window.resetShareOrder", "window.clearShareCodes", "window.removeShareCode",
                       "window.copyShareCode", "window.submitShareCodeInput", "window.toggleOnlyNewCards",
                       "ordered_new_char_sids", "ordered_new_action_sids", "sortedActionIndices",
                       "share-slot.drag-over", "data-slot-sid", "未匹配槽位",
                       "char-slots-row", "action-slots-list", ".s2-preview.overview-deck",
                       "overview-right-diag", "topbar-center",
                       "oldAvatarUrl", "oldSnapshotUrl", "share-card",
                       "--card-w: clamp(210px, min(15.5vw, 24vh), 300px)", "height: 46px",
                       "left: 2.8571%; width: 94.2857%; height: 20.8333%", "stage.clientHeight || 360",
                       'id="stage-3"', 'id="saveStatus"', 'id="btnUndoDraft"', 'max-width: 820px',
                       'id="btnRunAllPipeline"', 'id="btnOpsVerifyFast"',
                       'id="releaseDryRunSummary"', 'id="btnClearLogs"', 'id="logBarChevron"',
                       'id="globalTaskText"', 'id="globalTaskMeter"', 'id="globalTaskBar"', 'id="globalTaskPct"',
                       'id="taskPillWrap"', 'id="globalTaskMore"', 'id="taskListPopover"',
                       'id="propsDraftStatus"', 'id="btnConfirmArtifacts"', 'id="btnConfirmPatches"',
                       'id="s2ChecklistCard"', 'id="s2ChecklistFlow"', 'class="s2-center-col"',
                       'id="btnShutdownStudio"', 'id="disconnectBannerText"', "/api/shutdown",
                       "function shutdownStudioServer(",
                       "function computeStage2ChecklistItems(", "function getMissingStage2Checklist(",
                       "window.toggleStage2Check", "window.jumpStage2Check",
                       'button.danger-solid', '.alert.info', 'button.tonal.is-done', '.global-task-track',
                       'id="logBarResize"', 'id="qqModHints"', "function svgIcon(",
                       "function classifyLogLine(", "function getStage2ShareCodes(",
                       "function isDomainBusy(", "function ensurePropsReadyBeforeAction(",
                       "function formatCardVersionSummary(", "≠ 运行库",
                       "function formatArtifactInsertion(", "正在拉取数据..."):
            self.assertIn(marker, combined)
        self.assertNotIn("data-font-size=", combined)
        self.assertIsNone(re.search(r"[✓√✔✕⏸]", combined), "Raw text checkmark/cross/pause glyphs must be replaced with SVG icons")
        top_nav = js_bundle.split("let navHtml = state.reviewHints", 1)[1].split("if (chars.length)", 1)[0]
        self.assertNotIn('class="nav-sub"', top_nav)
        for removed in ("aiReviewModal", "btnAiReview", "待裁剪视觉卡", "tier1Actions", "btnHintsPill", "s2HintsBanner", "fetchGameVersion", "chkApplySids", "centerSnapNum", "btnGotoS2", "btnGotoS3", "btnModeDetail", "chkShowShareAnchors", "chkOnlyNewCards", "share-slot-controls", "const I18N", "stage34.js", "stage4.js", "dryRunReport", "releaseDryRunBox", "btnRerollTestCodes", "chkRunFastVerify", "chkRollbackDb", "chkEagleConfirm", 'id="stage-4"', 'id="s4Badge"', 'id="s4WorkbookPill"', 'id="s4EaglePill"', 'id="s4PkgPill"', 'id="qqPreviewBox"', "stage-pinned", "SHA-256", 'id="s3Stepper"', 'id="s3PipelinePill"', 'id="s3BuildReadyPill"', 'id="s3EaglePill"', 'id="s3PkgPill"', 'id="changelogBadge"', 'id="s3CredPills"', 'id="s3QqCredPill"', 'id="s3WorkbookPill"', 'id="logBarHint"', 'id="btnSaveProps"', "三语分隔符 ----------"):
            self.assertNotIn(removed, combined)
        # Verify Stage 2 global checklist sits inside .s2-center-col above .pane.s2-center.
        s2_html = html.split('id="stage-2"')[1].split("</section>")[0]
        self.assertIn('class="s2-center-col"', s2_html)
        self.assertLess(s2_html.index('class="s2-center-col"'), s2_html.index('id="s2ChecklistCard"'))
        self.assertLess(s2_html.index('id="s2ChecklistCard"'), s2_html.index('class="pane s2-center"'))
        # Verify Stage 3 rebalanced column placement: App Version & Eagle on left, Packaging/Release above QQ Sync on right.
        s3_cols = html.split('id="stage-3"')[1].split("</section>")[0].split('<div class="pane s3-col">')
        self.assertEqual(len(s3_cols), 3)
        left_col, right_col = s3_cols[1], s3_cols[2]
        self.assertIn('id="propVersionInput"', left_col)
        self.assertIn('id="propsDraftStatus"', left_col)
        self.assertNotIn('id="propVersionInput"', right_col)
        self.assertIn('id="btnRunAllPipeline"', left_col)
        self.assertIn('id="testCodesBox"', left_col)
        self.assertIn('id="btnEagleSync"', left_col)
        self.assertLess(left_col.index('id="propVersionInput"'), left_col.index('id="btnRunAllPipeline"'))
        self.assertLess(left_col.index('id="btnRunAllPipeline"'), left_col.index('id="testCodesBox"'))
        self.assertLess(left_col.index('id="testCodesBox"'), left_col.index('id="btnEagleSync"'))
        self.assertIn('id="btnReleaseDryRun"', right_col)
        self.assertIn('id="btnVerifyWorkbook"', right_col)
        self.assertLess(right_col.index('id="btnReleaseDryRun"'), right_col.index('id="btnVerifyWorkbook"'))
        node = shutil.which("node")
        if node:
            metadata = {"character_element_options": server.CHARACTER_ELEMENT_OPTIONS,
                        "element_options": server.COST_ELEMENT_OPTIONS, "type_options": server.ACTION_TYPE_OPTIONS,
                        "element_labels": server.ELEMENT_LABELS_ZH, "type_labels": server.ACTION_TYPE_LABELS_ZH}
            result = subprocess.run([node, str(REPO_ROOT / "cicd/tests/card_studio_ui_checks.js"), str(html_path), json.dumps(server.SNAPSHOT_RULES), json.dumps(metadata)],
                                    capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Frontend state checks passed", result.stdout)

    def test_obsidian_controls_and_preview_layout_contract(self):
        web_dir = REPO_ROOT / "cicd/card_studio/web"
        html = (web_dir / "index.html").read_text(encoding="utf-8")
        css = (web_dir / "studio.css").read_text(encoding="utf-8")
        js_bundle = "\n".join((web_dir / "js" / name).read_text(encoding="utf-8")
                              for name in ("state.js", "stage1.js", "ai_review.js", "overview.js", "stage2.js", "stage3_local.js", "stage3_release.js", "app.js"))
        combined = "\n".join((html, css, js_bundle))

        def rule(selector):
            return re.search(r"(?m)^\s*" + re.escape(selector) + r"\s*\{([^}]+)\}", css).group(1)

        for color in ("--bg: #090d16", "--panel: #111827", "--panel-2: #161f32"):
            self.assertIn(color, css)
        self.assertIn("color-scheme: dark", rule(":root"))
        self.assertIn("width: 5px", rule("*::-webkit-scrollbar"))
        self.assertIn("border-radius: 99px", rule("*::-webkit-scrollbar-thumb"))
        self.assertIn("background: transparent", rule("*::-webkit-scrollbar-corner"))
        self.assertIn("inset 0 1px 0", rule("button.primary"))
        self.assertNotIn("filter: brightness", rule("button.primary:hover:not(:disabled)"))
        self.assertNotIn("max-width: 280px", rule(".global-task-pill"))
        self.assertNotIn("text-overflow: ellipsis", rule(".global-task-text"))
        self.assertIn("contain: layout style", rule(".pane"))
        self.assertNotIn("vertical-align: -3px", css)
        self.assertIn("border-radius: 5px", rule(".pill"))
        self.assertIn("height: 20px", rule(".count-badge"))
        self.assertIn("line-height: 1", rule(".count-badge"))
        self.assertIn("display: inline-flex", rule(".nav-chevron"))
        self.assertIn("clamp(296px, 19vw, 360px)", rule(".brand"))
        self.assertIn("margin: 0", rule(".topbar-center"))
        self.assertIn("clamp(116px, 9.5vw, 156px)", rule(".char-avatar-card"))
        self.assertIn("width: 28px", rule("button.icon-btn"))
        self.assertIn("height: 28px", rule("button.icon-btn"))
        self.assertIn("#fda4af", rule(".icon-btn.reject"))
        self.assertIn("height: 26px", rule("button.group-action-btn"))
        self.assertIn("height: 28px", rule("button.alert-ack-btn"))
        self.assertIn("#fde68a", rule("button.alert-ack-btn"))
        self.assertIn("color: var(--amber)", rule(".hint-alerts .subcard-title strong"))
        self.assertIn("font-size: 0.92rem", rule(".share-slot-id"))
        self.assertIn("#fda4af", rule(".group-action-btn.reject"))
        self.assertIn("white-space: pre-line", rule(".reference-text"))
        self.assertIn("appearance: textfield", rule('.input-group input[type="number"]'))
        self.assertIn("-moz-appearance: textfield", rule('.input-group input[type="number"]'))
        self.assertIn('input[type="number"]::-webkit-outer-spin-button,', css)
        self.assertIn("-webkit-appearance: none", rule('.input-group input[type="number"]::-webkit-inner-spin-button'))
        self.assertIn("margin: 0", rule('.input-group input[type="number"]::-webkit-inner-spin-button'))
        self.assertIn("height: 36px", rule(".cost-combo"))
        self.assertIn("position: absolute", rule(".cost-popover"))
        self.assertIn("z-index: 20", rule(".cost-popover"))
        self.assertNotIn("overflow: hidden", rule(".subcard"))
        self.assertIn("height: 15px", rule('input[type="checkbox"]'))
        self.assertIn("data:image/svg+xml", rule('input[type="checkbox"]:checked'))
        self.assertNotIn("display: block", rule('td input[type="checkbox"]'))
        self.assertNotIn("费用元素", js_bundle)
        self.assertNotIn("角色元素", js_bundle)
        for value in ("background: #141d31", "position: sticky", "top: -11px", "z-index: 2"):
            self.assertIn(value, rule("thead th"))
        self.assertIn("white-space: nowrap", rule("th:nth-child(-n+3), td:nth-child(-n+3)"))
        self.assertIn("repeat(3, minmax(0, 1fr))", rule(".source-toggles"))
        self.assertIn("repeat(2, minmax(0, 1fr))", rule("#draftActions"))
        self.assertIn("height: 36px", rule("#shareCodesInput"))
        self.assertIn("repeat(3, minmax(0, 1fr))", rule(".overview-ops-actions"))
        self.assertIn("repeat(6, 1fr)", rule(".preset-seg"))
        self.assertIn("height: 34px", rule("#btnResetSnap"))
        self.assertIn("repeat(2, minmax(0, 1fr))", rule(".s3-step-grid"))
        self.assertIn("height: 44px", rule("button.hero-pipeline"))
        self.assertIn("--log-h: 155px", rule(".logbar"))
        self.assertIn("#fda4af", rule(".log-line.log-err"))
        self.assertIn("#fde68a", rule(".log-line.log-warn"))
        self.assertIn("position: absolute", rule(".image-popover"))
        self.assertIn("position: relative", rule(".topbar"))
        self.assertIn("max-width: 820px", rule(".s2-center .pane-body .subcard:not(.overview-card)"))
        self.assertIn('class="subcard overview-card"', combined)
        self.assertIn("z-index: 60", rule(".topbar"))
        self.assertIn('class="source-toggles"', html)
        self.assertRegex(html, r'<div class="topbar-center">\s*<select id="batchSelect"[\s\S]*?<nav class="stage-nav"')
        self.assertNotIn('id="shareCodesInput"', html)
        for removed in ("image-menu", "previewTopInput", "btnResetSnapshot", "preset-row"):
            self.assertNotIn(removed, combined)

    def test_local_timezone_logs_and_handle_error_disconnect_suppression(self):
        httpd = self.start_server()
        # 1. StudioLogger writes local-timezone offset timestamps rather than raw UTC Z.
        httpd.studio_ctx.logger.write("tz_probe")
        log_text = httpd.studio_ctx.log_file.read_text(encoding="utf-8")
        self.assertRegex(log_text, r"(?m)^20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d tz_probe$")
        # 2. Benign browser disconnect errors are silently dropped; real exceptions log to studio.log without raw stderr spam.
        stderr_buf = io.StringIO()
        with contextlib.redirect_stderr(stderr_buf):
            try:
                raise ConnectionResetError(10054, "peer closed")
            except ConnectionResetError:
                httpd.handle_error(None, ("127.0.0.1", 12345))
            try:
                raise RuntimeError("boom_test_handler")
            except RuntimeError:
                httpd.handle_error(None, ("127.0.0.1", 12346))
        self.assertEqual(stderr_buf.getvalue(), "")
        log_after = httpd.studio_ctx.log_file.read_text(encoding="utf-8")
        self.assertNotIn("peer closed", log_after)
        self.assertIn("boom_test_handler", log_after)


class YattaSummaryTests(unittest.TestCase):
    def test_scoped_params_and_structured_details(self):
        detail = {
            "id": 1517, "name": "法尔伽", "hp": 10, "energy": 2,
            "tags": {"ANEMO": "风元素"}, "story": {"title": "北风", "detail": "故事<br>续行"},
            "dictionary": {"C115172": {"name": "烈风终坠", "tags": {"GCG_TAG_NON_DISCOVERABLE": True},
                "description": "$[A1517]$[K59]：造成$[K105]。\\n$[C115]。", "effect": "造成$[K105]。",
                "params": {"A1517": "法尔伽", "K59": "<color=white>挑选</color>", "K105": "{SPRITE_PRESET#2105}<color=green>风元素伤害</color>", "C115": "燃烧烈焰"}}},
            "talent": {
                "1": {"tag": "普通攻击", "name": "斩击", "description": "造成$[D__KEY__DAMAGE]点$[D__KEY__ELEMENT]。", "effect": "重复效果",
                      "params": {"D__KEY__DAMAGE": 2, "D__KEY__ELEMENT": "{SPRITE_PRESET#2100}<b>物理伤害</b>"}},
                "2": {"name": "风击", "desc": "造成$[D__KEY__DAMAGE]点$[D__KEY__ELEMENT]。<br>下一行", "effect": 1234,
                      "params": {"D__KEY__DAMAGE": 4, "D__KEY__ELEMENT": "风元素伤害"}},
            },
        }
        lookup = yatta.detail_lookup(detail)
        self.assertNotIn("D__KEY__DAMAGE", lookup)
        self.assertEqual(lookup["K105"], "风元素伤害")
        data = yatta.card_details(detail, lookup, True)
        self.assertEqual((data["hp"], data["energy"], data["tags"]), (10, 2, ["风元素"]))
        self.assertEqual(data["story_detail"], "故事\n续行")
        self.assertEqual(data["skills"][0]["description"], "造成2点物理伤害。")
        self.assertEqual(data["skills"][1]["description"], "造成4点风元素伤害。\n下一行")
        summary = yatta.detail_summary(detail, lookup=lookup)
        self.assertNotIn("重复效果", summary)
        self.assertNotIn("1234", summary)
        self.assertNotIn("D__KEY__", summary)
        token = yatta.extract_detail_token_candidates([1517], {("1517", "chs"): detail}, set(), set())[0]
        self.assertEqual(token["description"], "法尔伽挑选：造成风元素伤害。\n燃烧烈焰。")
        self.assertIn("造成2点物理伤害", token["parent_context"])
        self.assertEqual(yatta.strip_markup("$[D__KEY__DAMAGE]$[D__KEY__ELEMENT]$[D__KEY__UNKNOWN|bad]"), "?元素伤害")
        self.assertEqual(yatta.strip_markup("a  b\\n\r\n\n<br> c </p> d", preserve_newlines=True), "a b\n\nc\nd")
        self.assertEqual(yatta.node_description({"description": " ", "effect": "Fallback"}), "Fallback")
        self.assertEqual(yatta.node_description({"effect": 123}), "")
        self.assertEqual(yatta.node_description({"description": "$[D__KEY__DAMAGE]", "params": {"D__KEY__DAMAGE": 0}}), "0")
        live_shape = {
            "id": 1517, "name": "法尔伽", "props": {"GCG_PROP_HP": 12, "GCG_PROP_ENERGY": 3},
            "storyTitle": "北风骑士·法尔伽", "storyDetail": "凡铁之剑，斩魔之锋。",
            "relatedEntries": [{"id": 215172, "name": "重光临晨"}],
            "talent": {"15171": {"name": "西风剑术", "tags": {"GCG_SKILL_TAG_A": "普通攻击"}, "description": "造成2点伤害。"}},
        }
        live_data = yatta.card_details(live_shape, {}, True)
        self.assertEqual((live_data["story_title"], live_data["story_detail"]), ("北风骑士·法尔伽", "凡铁之剑，斩魔之锋。"))
        self.assertEqual(live_data["skills"][0]["tag"], "普通攻击")
        self.assertNotIn("重光临晨", yatta.detail_summary(live_shape))
        act_shape = {"id": 215172, "name": "重光临晨", "talent": {"1": {"name": "重光临晨", "description": "快速行动。"}}}
        self.assertEqual(yatta.card_details(act_shape, {}, False)["description"], "快速行动。")

    def test_placeholder_resolution_uses_dictionary_catalog_and_parent(self):
        detail = {"id": "115172", "name": "<color=red>重光临晨</color>",
                  "description": "$[C115172] {SPRITE_PRESET#1103} $[K2]：装备给我方的$[A1517]，生成$[C99]。",
                  "dictionary": {"K2": {"name": "<b>战斗行动</b>"}, "C99": {
                      "name": "烈风终坠", "desc": "$[A115172]生成$[C99]。", "tags": {"GCG_TAG_NON_DISCOVERABLE": True}}}}
        catalog = {"1517": {"name": "法尔伽"}, "115172": {"name": "重光临晨"}}
        lookup = yatta.detail_lookup(detail, catalog)
        self.assertEqual(yatta.detail_summary(detail, lookup=lookup), "重光临晨 战斗行动：装备给我方的法尔伽，生成烈风终坠。")
        tokens = yatta.extract_detail_token_candidates(["115172"], {("115172", "chs"): detail}, set(), set(), catalog)
        self.assertEqual(tokens[0]["description"], "重光临晨生成烈风终坠。")
        self.assertNotIn("SPRITE", tokens[0]["parent_context"])
        self.assertEqual(yatta.strip_markup("$[Unknown]", lookup), "Unknown")

    def test_fetch_persists_summaries_without_extra_http(self):
        with tempfile.TemporaryDirectory(dir=REPO_ROOT / "agent/temp", prefix="summary-fetch-") as tmp:
            root = Path(tmp)
            requests = []

            def getter(url, **kwargs):
                requests.append(url)
                if url.endswith("/gcg"):
                    return {"data": {"items": {"1": {"name": "New", "type": "actionCard", "icon": "New"}}}}
                return {"data": {"description": "Draw a Token.", "name": "New", "dictionary": {
                    "C1": {"name": "Token", "desc": "Token effect.", "tags": {"GCG_TAG_NON_DISCOVERABLE": True}}
                }}}

            batch = batch_mod.fetch_batch(
                "v-test", cards_dir=root / "cards", updates_dir=root / "batch", json_getter=getter,
                image_downloader=lambda *args, **kwargs: {"ok": False, "error": "fixture has no art"},
                use_cardsquare=False, use_obc=False, use_announcement=False,
            )
            self.assertEqual(len(requests), 6)
            saved = batch_mod.load_batch(root / "batch")
            self.assertEqual(saved["actions"][0]["effect_summary"], "Draw a Token.")
            self.assertEqual(saved["token_candidates"][0]["description"], "Token effect.")
            self.assertEqual(saved["token_candidates"][0]["parent_context"], "Draw a Token.")
            self.assertEqual(batch["actions"], saved["actions"])

    def test_markup_summary_limits_and_zero_extra_requests(self):
        self.assertEqual(yatta.strip_markup('<color=#fff>Card</color><br>$[C1|Token] &amp; <b>effect</b>\n next'), "Card Token & effect next")
        bulk = {lang: {"1": {"name": "New Char", "type": "characterCard"},
                       "2": {"name": "New Action", "type": "actionCard"}} for lang in ("chs", "en", "jp")}
        calls = []

        def getter(url):
            calls.append(url)
            return {"data": {"name": "Parent", "description": "<b>Main effect</b>",
                             "skills": {"1": {"name": "Skill", "description": "Create $[C1|Token] in hand."}},
                             "dictionary": {"C1": {"name": "Token", "description": "<color=x>Token effect</color> " + "a" * 400,
                                                    "tags": {"GCG_TAG_NON_DISCOVERABLE": True}}}}}

        chars, actions, _, details, _ = yatta.discover_new_cards(set(), bulk, getter)
        self.assertEqual(len(calls), 6)
        candidates = yatta.extract_detail_token_candidates(["1", "2"], details, set(), set())
        self.assertEqual(len(calls), 6)
        for row in chars + actions:
            self.assertIn("card_details", row)
            self.assertIn("Create Token in hand.", row["effect_summary"])
            self.assertLessEqual(len(row["effect_summary"]), 400)
        candidate = candidates[0]
        self.assertEqual(candidate["parent_name"], "Parent")
        self.assertEqual(len(candidate["description"]), 300)
        self.assertIn("Create Token in hand.", candidate["parent_context"])
        self.assertEqual(len(yatta.detail_summary({"description": "x" * 450})), 400)
        self.assertEqual(yatta.detail_summary(None), "")
        context = build_agent_context({"characters": chars, "actions": actions, "token_candidates": candidates})
        self.assertEqual(context["new_characters"][0]["effect_summary"], chars[0]["effect_summary"])
        self.assertEqual(context["new_actions"][0]["effect_summary"], actions[0]["effect_summary"])
        for key in ("parent_name", "description", "parent_context"):
            self.assertEqual(context["token_candidates"][0][key], candidate[key])

    def test_run_subprocess_logged_timeout_kills_process_tree(self):
        import sys
        from cicd.card_studio.web import ops as ops_mod

        logs = []
        # Parent spawns a grandchild inheriting stdout that sleeps 30s; timeout must terminate the tree promptly.
        script = (
            "import subprocess, sys, time; "
            "print('parent_started', flush=True); "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            "time.sleep(30)"
        )
        t0 = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "执行超时"):
            ops_mod.run_subprocess_logged([sys.executable, "-c", script], logs.append, cwd=REPO_ROOT, timeout=0.6)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 8.0)
        self.assertTrue(any("超时" in line for line in logs), logs)


if __name__ == "__main__":
    unittest.main()
