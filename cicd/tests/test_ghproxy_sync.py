"""Offline unit tests for cicd/scripts/ghproxy_sync.py."""

import base64
import hashlib
import io
import json
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from cicd.scripts import ghproxy_sync


class _FakeResponse(io.BytesIO):
    def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class _FakeOpener:
    def __init__(self, handler):
        self._handler = handler

    def open(self, req, timeout=15.0):
        return self._handler(req, timeout)


class GhProxySyncTests(unittest.TestCase):
    def test_direct_opener_always_bypasses_system_proxy(self):
        fake_proxies = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
        with patch.object(ghproxy_sync.urllib.request, "getproxies", return_value=fake_proxies):
            opener = ghproxy_sync.build_direct_opener()
        proxy_handlers = [h for h in opener.handlers if isinstance(h, ghproxy_sync.urllib.request.ProxyHandler)]
        self.assertEqual([], proxy_handlers)

    def test_parse_and_format_mirrors(self):
        raw = "\n# comment\nhttps://a.test\nhttps://a.test/\nftp://bad.test/\nnot-a-url\nhttps://b.test/prefix\n"
        parsed = ghproxy_sync.parse_mirror_list(raw)
        self.assertEqual(["https://a.test/", "https://b.test/prefix/"], parsed)
        self.assertEqual("https://a.test/\nhttps://b.test/prefix/\n", ghproxy_sync.format_mirror_list(parsed))
        self.assertEqual("", ghproxy_sync.format_mirror_list([]))

    def test_probe_mirror_verifies_md5_range_206_and_guards_oversized_or_corrupt(self):
        payload = b"verified-download-test-payload" * 64
        expected_md5 = hashlib.md5(payload).hexdigest()

        def ok_206_handler(req, timeout):
            if req.get_header("Range") == "bytes=0-1023":
                return _FakeResponse(
                    payload[:1024],
                    status=206,
                    headers={"Content-Range": f"bytes 0-1023/{len(payload)}"},
                )
            return _FakeResponse(payload, status=200)

        res_ok = ghproxy_sync.probe_mirror(
            "https://good.test",
            expected_md5=expected_md5,
            opener_factory=lambda: _FakeOpener(ok_206_handler),
        )
        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["md5_ok"])
        self.assertTrue(res_ok["range_206"])
        self.assertEqual(len(payload), res_ok["bytes"])

        # Malformed 206 responses (missing/wrong Content-Range or body length mismatch) must NOT mark range_206.
        for bad_headers, bad_body in (
            ({}, b"x"),
            ({"Content-Range": f"items 0-1023/{len(payload)}"}, payload[:1024]),
            ({"Content-Range": f"bytes 1-1023/{len(payload)}"}, payload[1:1024]),
            ({"Content-Range": f"bytes 0-1023/{len(payload) + 1}"}, payload[:1024]),
            ({"Content-Range": f"bytes 0-1023/{len(payload)}"}, payload[:10]),
        ):
            def bad_206_handler(req, timeout, hdrs=bad_headers, body=bad_body):
                if req.get_header("Range") == "bytes=0-1023":
                    return _FakeResponse(body, status=206, headers=hdrs)
                return _FakeResponse(payload, status=200)

            res_bad_range = ghproxy_sync.probe_mirror(
                "https://bad-range.test/",
                expected_md5=expected_md5,
                opener_factory=lambda h=bad_206_handler: _FakeOpener(h),
            )
            self.assertTrue(res_bad_range["ok"])
            self.assertFalse(res_bad_range["range_206"], f"Expected range_206=False for {bad_headers}")

        # Corrupt HTML 200 response must fail MD5 verification.
        res_fake = ghproxy_sync.probe_mirror(
            "https://html.test/",
            expected_md5=expected_md5,
            opener_factory=lambda: _FakeOpener(lambda req, timeout: _FakeResponse(b"<html>blocked</html>", status=200)),
        )
        self.assertFalse(res_fake["ok"])
        self.assertFalse(res_fake["md5_ok"])
        self.assertIn("MD5 mismatch", res_fake["error"])

        # Oversized body exceeding max_bytes must be rejected.
        res_big = ghproxy_sync.probe_mirror(
            "https://huge.test/",
            expected_md5=expected_md5,
            max_bytes=128,
            opener_factory=lambda: _FakeOpener(lambda req, timeout: _FakeResponse(b"x" * 1024, status=200)),
        )
        self.assertFalse(res_big["ok"])
        self.assertIn("exceeded max probe limit", res_big["error"])

    def test_trickling_read1_and_hung_worker_respect_deadlines(self):
        class _TrickleResponse:
            status = 200
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read1(self, n=-1):
                time.sleep(0.08)
                return b"a"

            def read(self, n=-1):
                raise AssertionError("Expected single-recv read1() rather than buffered read().")

        started = time.perf_counter()
        res = ghproxy_sync.probe_mirror(
            "https://trickle.test/",
            timeout=0.25,
            opener_factory=lambda: _FakeOpener(lambda req, timeout: _TrickleResponse()),
        )
        elapsed = time.perf_counter() - started
        self.assertFalse(res["ok"])
        self.assertIn("deadline", res["error"])
        self.assertLess(elapsed, 1.0)

        # Real stdlib urllib/HTTPResponse loopback trickle test (1 byte every 80ms must abort near 0.3s deadline).
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        stop_srv = threading.Event()

        def _trickle_server():
            try:
                srv.settimeout(3.0)
                conn, _ = srv.accept()
                with conn:
                    conn.recv(4096)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\nConnection: close\r\n\r\n")
                    while not stop_srv.is_set():
                        try:
                            conn.sendall(b"x")
                        except OSError:
                            break
                        stop_srv.wait(0.08)
            except OSError:
                pass
            finally:
                srv.close()

        t_srv = threading.Thread(target=_trickle_server, daemon=True)
        t_srv.start()
        t_real = time.perf_counter()
        try:
            res_real = ghproxy_sync.probe_mirror(
                f"http://127.0.0.1:{port}/",
                probe_url="trickle",
                timeout=0.35,
            )
        finally:
            stop_srv.set()
            t_srv.join(timeout=2.0)
        self.assertFalse(res_real["ok"])
        self.assertLess(time.perf_counter() - t_real, 1.5)

        # Hung worker in plan_ghproxy_sync must not block past overall scan deadline.
        release_hung = threading.Event()

        def mixed_probe(mirror):
            if "hung" in mirror:
                release_hung.wait(timeout=10.0)
                return {
                    "mirror": mirror, "ok": False, "status": 0, "bytes": 0, "md5": "",
                    "md5_ok": False, "range_206": False, "elapsed_ms": 10000, "speed_kbps": 0.0, "error": "hung",
                }
            return {
                "mirror": mirror, "ok": True, "status": 200, "bytes": 100, "md5": "abc",
                "md5_ok": True, "range_206": True, "elapsed_ms": 50, "speed_kbps": 200.0, "error": "",
            }

        t0 = time.perf_counter()
        try:
            plan = ghproxy_sync.plan_ghproxy_sync(
                candidate_mirrors=["https://fast.test/", "https://hung.test/"],
                current_mirrors=[],
                timeout=0.2,
                max_workers=2,
                probe_fn=mixed_probe,
            )
        finally:
            release_hung.set()
        self.assertLess(time.perf_counter() - t0, 4.5)
        self.assertEqual(["https://fast.test/"], plan["selected_mirrors"])
        hung_row = next(r for r in plan["results"] if r["mirror"] == "https://hung.test/")
        self.assertFalse(hung_row["ok"])
        self.assertIn("deadline", hung_row["error"])

    def test_header_trickling_mirror_does_not_hang_subprocess_exit(self):
        # Reproduce a mirror that trickles HTTP header bytes indefinitely inside opener.open().
        # The publishing subprocess must exit cleanly without waiting for the stalled daemon worker.
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(2)
        port = srv.getsockname()[1]
        stop_srv = threading.Event()

        def _header_trickle_server():
            try:
                srv.settimeout(8.0)
                conn, _ = srv.accept()
                with conn:
                    conn.recv(4096)
                    conn.sendall(b"HTTP/1.1 200 OK\r\n")
                    idx = 0
                    while not stop_srv.is_set():
                        try:
                            conn.sendall(f"X-Slow-{idx}: 1\r\n".encode("ascii"))
                        except OSError:
                            break
                        idx += 1
                        stop_srv.wait(0.04)
            except OSError:
                pass
            finally:
                srv.close()

        t_srv = threading.Thread(target=_header_trickle_server, daemon=True)
        t_srv.start()
        code = (
            "import json; from cicd.scripts import ghproxy_sync; "
            f"plan = ghproxy_sync.plan_ghproxy_sync("
            f"candidate_mirrors=['http://127.0.0.1:{port}/'], current_mirrors=[], "
            f"probe_url='hdr', timeout=0.1, max_workers=1); "
            "print(json.dumps({'skip': plan['skip_update'], 'err': plan['results'][0]['error']}))"
        )
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [sys.executable, "-B", "-c", code],
                cwd=str(REPO),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=6.0,
            )
        finally:
            stop_srv.set()
            t_srv.join(timeout=2.0)
        elapsed = time.perf_counter() - t0
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertLess(elapsed, 4.5)
        out = json.loads(proc.stdout.strip())
        self.assertTrue(out["skip"])
        self.assertIn("deadline", out["err"])

    def test_plan_ranks_range_206_and_latency_and_blocks_on_zero_healthy(self):
        metrics = {
            "https://old-dead.test/": (False, False, 500),
            "https://fast-no-range.test/": (True, False, 100),
            "https://fast-206.test/": (True, True, 300),
            "https://faster-206.test/": (True, True, 150),
            "https://slow-206.test/": (True, True, 20000),
        }

        def fake_probe(mirror):
            ok, r206, ms = metrics[mirror]
            return {
                "mirror": mirror,
                "ok": ok,
                "status": 200 if ok else 502,
                "bytes": 2184439 if ok else 0,
                "md5": ghproxy_sync.DEFAULT_EXPECTED_MD5 if ok else "",
                "md5_ok": ok,
                "range_206": r206,
                "elapsed_ms": ms,
                "speed_kbps": 1000.0 if ok else 0.0,
                "error": "" if ok else "HTTP 502",
            }

        plan = ghproxy_sync.plan_ghproxy_sync(
            candidate_mirrors=list(metrics.keys()),
            current_mirrors=["https://old-dead.test/"],
            max_mirrors=3,
            max_probe_ms=12000,
            probe_fn=fake_probe,
        )
        self.assertTrue(plan["ok"])
        self.assertFalse(plan["skip_update"])
        self.assertTrue(plan["changed"])
        # fast-206 & faster-206 (<=12s) beat fast-no-range; slow-206 (>12s) excluded because fast ones exist.
        self.assertEqual(
            ["https://faster-206.test/", "https://fast-206.test/", "https://fast-no-range.test/"],
            plan["selected_mirrors"],
        )

        # Zero healthy mirrors -> hard safety guard prevents wiping remote ghproxy.txt.
        zero_plan = ghproxy_sync.plan_ghproxy_sync(
            candidate_mirrors=["https://dead1.test/", "https://dead2.test/"],
            current_mirrors=["https://dead1.test/"],
            probe_fn=lambda m: {
                "mirror": m, "ok": False, "status": 502, "bytes": 0, "md5": "",
                "md5_ok": False, "range_206": False, "elapsed_ms": 100, "speed_kbps": 0.0, "error": "HTTP 502",
            },
        )
        self.assertTrue(zero_plan["skip_update"])
        self.assertFalse(zero_plan["changed"])
        self.assertEqual([], zero_plan["selected_mirrors"])
        self.assertTrue(any("保护性跳过" in w for w in zero_plan["warnings"]))

    def test_execute_ghproxy_sync_commits_base64_idempotent_and_never_leaks_token(self):
        # 1) Refuses to hit network when plan has 0 healthy mirrors.
        called = []
        skipped = ghproxy_sync.execute_ghproxy_sync(
            {"skip_update": True, "selected_mirrors": []},
            "secret-gitee-token",
            http_fn=lambda *a, **kw: called.append(a),
        )
        self.assertTrue(skipped["skipped"])
        self.assertFalse(skipped["updated"])
        self.assertEqual([], called)

        # 2) Idempotent skip when remote content already matches selected_mirrors.
        plan = {
            "target_repo": "LumiOwO/LumiTracker-Beta",
            "target_path": "ghproxy.txt",
            "target_branch": "master",
            "selected_mirrors": ["https://a.test/", "https://b.test/"],
            "skip_update": False,
        }
        same_b64 = base64.b64encode(b"https://a.test/\nhttps://b.test/\n").decode("ascii")
        trace = []

        def same_http(method, url, headers=None, body=None, timeout=15.0):
            trace.append((method, url))
            return 200, {}, json.dumps({"sha": "abc123", "content": same_b64}).encode("utf-8")

        res_same = ghproxy_sync.execute_ghproxy_sync(plan, "secret-token", http_fn=same_http)
        self.assertTrue(res_same["skipped"])
        self.assertEqual("already_up_to_date", res_same["reason"])
        self.assertEqual(1, len(trace))

        # 3) Updates via PUT with sha + Base64 content when remote differs.
        old_b64 = base64.b64encode(b"https://old.test/\n").decode("ascii")
        put_payloads = []

        def update_http(method, url, headers=None, body=None, timeout=15.0):
            if method == "GET":
                return 200, {}, json.dumps({"sha": "sha-old", "content": old_b64}).encode("utf-8")
            if method == "PUT":
                put_payloads.append((url, json.loads(body.decode("utf-8"))))
                return 200, {}, json.dumps({"commit": {"sha": "commit-new-1234"}}).encode("utf-8")
            raise AssertionError(f"Unexpected call: {method} {url}")

        res_upd = ghproxy_sync.execute_ghproxy_sync(plan, "secret-token", http_fn=update_http)
        self.assertTrue(res_upd["updated"])
        self.assertEqual("commit-new-1234", res_upd["commit_sha"])
        self.assertEqual(1, len(put_payloads))
        url, body = put_payloads[0]
        self.assertIn("/repos/LumiOwO/LumiTracker-Beta/contents/ghproxy.txt", url)
        self.assertEqual("sha-old", body["sha"])
        self.assertEqual("master", body["branch"])
        self.assertEqual("https://a.test/\nhttps://b.test/\n", base64.b64decode(body["content"]).decode("utf-8"))

        # 4) Never leaks GITEE_TOKEN even when token crosses the 200-byte truncation boundary or in transport errors.
        secret = "SUPER_SECRET_GITEE_TOKEN_99999999"
        boundary_body = ("x" * 190 + secret + "tail").encode("utf-8")
        with self.assertRaises(RuntimeError) as ctx:
            ghproxy_sync.execute_ghproxy_sync(
                plan,
                secret,
                http_fn=lambda m, u, **kw: (500, {}, boundary_body),
            )
        self.assertNotIn(secret, str(ctx.exception))
        self.assertNotIn("SUPER_SECRET", str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

        # Also sanitize transport exceptions echoing the request URL with access_token query param.
        def raising_http(method, url, **kw):
            raise OSError(f"connection failed for {url}")

        with self.assertRaises(RuntimeError) as ctx2:
            ghproxy_sync.execute_ghproxy_sync(plan, secret, http_fn=raising_http)
        self.assertNotIn(secret, str(ctx2.exception))
        self.assertIn("***", str(ctx2.exception))

    def test_cli_help(self):
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "cicd.scripts.ghproxy_sync", "--help"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("--dry-run", proc.stdout)
        self.assertIn("--execute", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
