"""Offline tests for cicd/scripts/publish.py (dry-run, checksums, changelog, strict upload order)."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AGENT_TEMP = REPO / "agent/temp"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _temp_dir(prefix):
    AGENT_TEMP.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=AGENT_TEMP, prefix=prefix)

from cicd.scripts import publish


def _make_publish_fixture(root, version="1.3.14", beta="", patch="0"):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    props = (
        f"<Project><PropertyGroup>"
        f"<VersionNumber>{version}</VersionNumber>"
        f"<BetaNumber>{beta}</BetaNumber>"
        f"<PatchNumber>{patch}</PatchNumber>"
        f"</PropertyGroup></Project>"
    )
    (root / "Directory.Build.props").write_text(props, encoding="utf-8")
    pub = root / "publish"
    pub.mkdir()
    info_ver = f"{version}-beta{beta}" if beta else version
    for idx, kind in enumerate(("Patch", "Assets", "Python"), start=1):
        pkg_id = f"{idx:032x}"
        payload = f"zip-content-{kind}".encode("utf-8")
        zip_path = pub / f"Package-{kind}-{pkg_id}.zip"
        zip_path.write_bytes(payload)
        md5 = hashlib.md5(payload).hexdigest()
        txt_path = pub / f"Package-{kind}-{pkg_id}-{len(payload)}-{md5}.txt"
        txt_path.write_bytes(b"")
    (pub / f"LumiTracker_v{info_ver}.7z").write_bytes(b"7z-data")
    (pub / f"LumiTracker_v{info_ver}_Setup.exe").write_bytes(b"exe-data")
    return pub


VALID_CHANGELOG = "### 新增功能\n- 7.2 新卡\n----------\n### New Features\n- 7.2 cards\n----------\n### 新機能\n- 7.2 カード\n"


class ReleasePublishTests(unittest.TestCase):
    def test_changelog_validator(self):
        self.assertTrue(publish.validate_changelog(VALID_CHANGELOG)["ok"])
        self.assertFalse(publish.validate_changelog("only zh\n----------\nonly en")["ok"])
        self.assertFalse(publish.validate_changelog("zh\n----------\n\n----------\nja")["ok"])
        self.assertFalse(publish.validate_changelog("")["ok"])

    def test_plan_release_validates_checksums_and_channels(self):
        with _temp_dir("rel-plan-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0", beta="")
            plan = publish.plan_release(pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root)
            self.assertTrue(plan["ok"], plan["errors"])
            self.assertEqual(plan["config"]["github_packages_tag"], "Packages")
            self.assertEqual(plan["config"]["gitee_repo"], "LumiOwO/LumiTracker")

            # Beta channel mapping
            pub_beta = _make_publish_fixture(root / "beta_repo", version="1.4.0", beta="1")
            bplan = publish.plan_release(pub_beta, channel="beta", changelog_text=VALID_CHANGELOG, repo_root=root / "beta_repo")
            self.assertTrue(bplan["ok"], bplan["errors"])
            self.assertEqual(bplan["config"]["github_packages_tag"], "Packages-Beta")
            self.assertEqual(bplan["config"]["gitee_repo"], "LumiOwO/LumiTracker-Beta")

            # Corrupt a ZIP byte -> MD5 mismatch caught before any upload!
            patch_zip = next(pub.glob("Package-Patch-*.zip"))
            patch_zip.write_bytes(b"corrupted-zip-data")
            bad = publish.plan_release(pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root)
            self.assertFalse(bad["ok"])
            self.assertTrue(any("校验和不匹配" in e or "MD5" in e for e in bad["errors"]), bad["errors"])

    def test_plan_release_rejects_empty_changelog_and_missing_hotfix_patch_md(self):
        with _temp_dir("rel-gates-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0", beta="", patch="0")
            empty_cl = publish.plan_release(pub, channel="stable", changelog_text="   ", repo_root=root)
            self.assertFalse(empty_cl["ok"])
            self.assertTrue(any("更新日志" in e for e in empty_cl["errors"]), empty_cl["errors"])

            # Hotfix (PatchNumber=2) requires non-empty Patch2.md in publish_dir.
            hotfix_root = root / "hotfix"
            hotfix_pub = _make_publish_fixture(hotfix_root, version="1.4.0", beta="", patch="2")
            missing = publish.plan_release(hotfix_pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=hotfix_root)
            self.assertFalse(missing["ok"])
            self.assertTrue(any("Patch2.md" in e for e in missing["errors"]))

            (hotfix_pub / "Patch2.md").write_text("  \n", encoding="utf-8")
            blank = publish.plan_release(hotfix_pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=hotfix_root)
            self.assertFalse(blank["ok"])
            self.assertTrue(any("Patch2.md 内容不能为空" in e for e in blank["errors"]), blank["errors"])

            (hotfix_pub / "Patch2.md").write_text("- Fixed 7.2 token bug\n", encoding="utf-8")
            ok_plan = publish.plan_release(hotfix_pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=hotfix_root)
            self.assertTrue(ok_plan["ok"], ok_plan["errors"])
            self.assertTrue(any(a["name"] == "Patch2.md" for a in ok_plan["artifacts"]["extra_gitee_assets"]))

    def test_execute_enforces_strict_github_before_gitee_order_and_head_gate(self):
        with _temp_dir("rel-exec-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0")
            plan = publish.plan_release(pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root)
            self.assertTrue(plan["ok"])

            python_zip_name = next(pub.glob("Package-Python-*.zip")).name
            python_zip_size = (pub / python_zip_name).stat().st_size
            trace = []

            def make_http(head_status=200, download_test_status=200):
                def fake_http(method, url, headers=None, body=None, timeout=60):
                    trace.append((method, url))
                    if method == "GET" and "/releases/tags/Packages" in url:
                        return 200, {}, json.dumps({
                            "id": 100,
                            "upload_url": "https://uploads.github.com/repos/LumiOwO/LumiTracker/releases/100/assets{?name}",
                            "assets": [{"name": python_zip_name, "size": python_zip_size, "state": "uploaded"}],
                        }).encode("utf-8")
                    if method == "GET" and "api.github.com" in url and "/releases/tags/v1.4.0" in url:
                        return 404, {}, b"{}"
                    if method == "POST" and "api.github.com" in url:
                        return 201, {}, json.dumps({
                            "id": 200,
                            "upload_url": "https://uploads.github.com/repos/LumiOwO/LumiTracker/releases/200/assets{?name}",
                            "assets": [],
                        }).encode("utf-8")
                    if method == "POST" and "uploads.github.com" in url:
                        return 201, {}, b"{}"
                    if method == "HEAD":
                        if url.endswith("/DownloadTest"):
                            return download_test_status, {}, b""
                        return head_status, {}, b""
                    if method == "GET" and "gitee.com" in url and "/releases/tags/" in url:
                        return 404, {}, b"{}"
                    if method == "GET" and "gitee.com" in url and "/repos/LumiOwO/LumiTracker?" in url:
                        return 200, {}, json.dumps({"default_branch": "master"}).encode("utf-8")
                    if method == "POST" and "gitee.com" in url and url.endswith("/releases"):
                        return 201, {}, json.dumps({"id": 9001, "assets": []}).encode("utf-8")
                    if method == "GET" and "gitee.com" in url and "/attach_files" in url:
                        return 200, {}, b"[]"
                    if method == "POST" and "gitee.com" in url and "/attach_files" in url:
                        return 201, {}, b"{}"
                    raise AssertionError(f"Unexpected HTTP call: {method} {url}")
                return fake_http

            # 1) If HEAD check fails, abort strictly BEFORE touching Gitee or GitHub v1.4.0!
            with self.assertRaisesRegex(RuntimeError, "HEAD check failed"):
                publish.execute_release(
                    plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                    http_fn=make_http(head_status=404), sleep_fn=lambda _: None,
                )
            self.assertFalse(any("gitee.com" in url for _, url in trace))

            # 2) Full happy path verifies strict stage order & skipping unchanged Python ZIP.
            trace.clear()
            res = publish.execute_release(
                plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                http_fn=make_http(head_status=302, download_test_status=200), sleep_fn=lambda _: None,
            )
            self.assertTrue(res["ok"])
            self.assertEqual([], res["warnings"])
            # Python ZIP was skipped; Patch & Assets ZIPs were uploaded.
            pkg_uploads = [r for r in res["executed"] if r["stage"] == "github_packages_upload"]
            self.assertEqual(sum(1 for r in pkg_uploads if r["skipped"]), 1)
            self.assertEqual(sum(1 for r in pkg_uploads if r["uploaded"]), 2)

            # Verify every GitHub Packages upload & HEAD check happened BEFORE GitHub v1.4.0 and BEFORE Gitee!
            idx_last_pkg_upload = max(i for i, (_, u) in enumerate(trace) if "releases/100/assets" in u)
            idx_first_head = min(i for i, (m, _) in enumerate(trace) if m == "HEAD")
            idx_last_head = max(i for i, (m, _) in enumerate(trace) if m == "HEAD")
            idx_gh_tag = min(i for i, (_, u) in enumerate(trace) if "api.github.com" in u and "releases/tags/v1.4.0" in u)
            idx_first_gitee = min(i for i, (_, u) in enumerate(trace) if "gitee.com" in u)
            self.assertLess(idx_last_pkg_upload, idx_first_head)
            self.assertLess(idx_last_head, idx_gh_tag)
            self.assertLess(idx_gh_tag, idx_first_gitee)

    def test_proxy_routing_github_uses_system_proxy_and_gitee_is_direct(self):
        from unittest.mock import patch

        self.assertTrue(publish.should_use_system_proxy("https://api.github.com/repos/LumiOwO/LumiTracker/releases"))
        self.assertTrue(publish.should_use_system_proxy("https://uploads.github.com/repos/LumiOwO/LumiTracker/releases/1/assets"))
        self.assertTrue(publish.should_use_system_proxy("https://github.com/LumiOwO/LumiTracker/releases/download/Packages/a.zip"))
        self.assertFalse(publish.should_use_system_proxy("https://gitee.com/api/v5/repos/LumiOwO/LumiTracker/releases"))
        self.assertFalse(publish.should_use_system_proxy("https://api.gitee.com/test"))

        fake_proxies = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
        with patch.object(publish.urllib.request, "getproxies", return_value=fake_proxies):
            gh_opener = publish.build_http_opener("https://api.github.com/repos/LumiOwO/LumiTracker/releases")
            gt_opener = publish.build_http_opener("https://gitee.com/api/v5/repos/LumiOwO/LumiTracker/releases")

        gh_proxy_handlers = [h for h in gh_opener.handlers if isinstance(h, publish.urllib.request.ProxyHandler)]
        gt_proxy_handlers = [h for h in gt_opener.handlers if isinstance(h, publish.urllib.request.ProxyHandler)]
        self.assertEqual(1, len(gh_proxy_handlers))
        self.assertEqual(fake_proxies, gh_proxy_handlers[0].proxies)
        self.assertEqual([], gt_proxy_handlers)

        # Verify HEAD method is preserved across 301/302/307/308 redirects (avoid downloading full ZIPs on HEAD check).
        handler = publish._PreserveHeadRedirectHandler()
        for code in (301, 302, 307, 308):
            req = publish.urllib.request.Request("https://github.com/a.zip", method="HEAD")
            nxt = handler.redirect_request(req, None, code, "Found", {}, "https://objects.githubusercontent.com/a.zip")
            self.assertIsNotNone(nxt)
            self.assertEqual("HEAD", nxt.get_method())

    def test_gitee_resume_idempotency_github_starter_cleanup_and_download_test_warning(self):
        with _temp_dir("rel-resume-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0", beta="1")
            plan = publish.plan_release(pub, channel="beta", changelog_text=VALID_CHANGELOG, repo_root=root)
            self.assertTrue(plan["ok"], plan["errors"])

            patch_zip = next(pub.glob("Package-Patch-*.zip"))
            assets_zip = next(pub.glob("Package-Assets-*.zip"))
            python_zip = next(pub.glob("Package-Python-*.zip"))
            patch_txt = next(pub.glob("Package-Patch-*.txt"))

            deleted_assets = []
            uploaded_gitee = []
            gitee_post_release_calls = 0
            transient_hits = {"count": 0}

            def fake_http(method, url, headers=None, body=None, timeout=60):
                nonlocal gitee_post_release_calls
                if method == "GET" and "/releases/tags/Packages-Beta" in url:
                    return 200, {}, json.dumps({
                        "id": 101,
                        "upload_url": "https://uploads.github.com/repos/LumiOwO/LumiTracker/releases/101/assets{?name}",
                        "assets": [
                            {"id": 501, "name": patch_zip.name, "size": 3, "state": "starter"},  # broken partial upload!
                            {"id": 502, "name": assets_zip.name, "size": assets_zip.stat().st_size, "state": "uploaded"},
                            {"id": 503, "name": python_zip.name, "size": python_zip.stat().st_size, "state": "uploaded"},
                        ],
                    }).encode("utf-8")
                if method == "DELETE" and "/releases/assets/" in url:
                    deleted_assets.append(url.rsplit("/", 1)[-1])
                    return 204, {}, b""
                if method == "POST" and "uploads.github.com" in url:
                    # Simulate one transient 502 that recovers on retry.
                    transient_hits["count"] += 1
                    if transient_hits["count"] == 1:
                        return 502, {}, b"bad gateway"
                    return 201, {}, b"{}"
                if method == "HEAD":
                    if url.endswith("/DownloadTest"):
                        return 404, {}, b""
                    return 302, {}, b""
                if method == "GET" and "gitee.com" in url and "/releases/tags/v1.4.0-beta1" in url:
                    return 200, {}, json.dumps({"id": 777, "assets": []}).encode("utf-8")
                if method == "POST" and "gitee.com" in url and url.endswith("/releases"):
                    gitee_post_release_calls += 1
                    return 201, {}, json.dumps({"id": 778}).encode("utf-8")
                if method == "GET" and "gitee.com" in url and "/releases/777/attach_files" in url:
                    return 200, {}, json.dumps([{"name": patch_txt.name}]).encode("utf-8")
                if method == "POST" and "gitee.com" in url and "/releases/777/attach_files" in url:
                    uploaded_gitee.append(body)
                    return 201, {}, b"{}"
                raise AssertionError(f"Unexpected HTTP call: {method} {url}")

            res = publish.execute_release(
                plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                http_fn=fake_http, sleep_fn=lambda _: None,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(["501"], deleted_assets)  # starter broken asset deleted before re-upload
            self.assertEqual(0, gitee_post_release_calls)  # reused existing Gitee release!
            self.assertEqual(2, len(uploaded_gitee))  # skipped Patch .txt, uploaded only Assets & Python .txt
            self.assertEqual(1, len(res["warnings"]))
            self.assertIn("DownloadTest", res["warnings"][0])

    def test_plan_release_warns_missing_full_assets_and_staged_version_mismatch(self):
        with _temp_dir("pub-warn-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0", beta="", patch="0")
            (pub / "LumiTracker_v1.4.0.7z").unlink()
            (pub / "LumiTracker_v1.4.0_Setup.exe").unlink()
            # Simulate stale staged app directory under publish/LumiTracker.
            (pub / "LumiTracker" / "LumiTrackerApp-1.3.9").mkdir(parents=True)

            plan = publish.plan_release(pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root)
            self.assertTrue(plan["ok"], plan["errors"])
            self.assertTrue(any("缺少全量便携包/安装包" in w for w in plan["warnings"]), plan["warnings"])
            self.assertTrue(any("LumiTrackerApp-1.3.9" in w for w in plan["warnings"]), plan["warnings"])

    def test_app_version_ordering_and_remote_latest_version_gate(self):
        # Exact parity with src/LumiTracker.Config/Version.cs bit packing.
        ordered = [
            "v1.3.14",
            "v1.3.14-Patch1",
            "v1.3.14-Patch2",
            "v1.4.0-Beta1",
            "v1.4.0-Beta1-Patch1",
            "v1.4.0-Beta2",
            "v1.4.0",
            "v1.4.0-Patch1",
        ]
        packed = [publish.parse_app_version(v)["packed"] for v in ordered]
        self.assertEqual(packed, sorted(packed))
        self.assertEqual(len(set(packed)), len(ordered))

        with _temp_dir("pub-remote-ver-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.3.14", beta="", patch="0")

            def remote_http(method, url, headers=None, body=None, timeout=6):
                if "LumiTracker/releases/latest" in url:
                    return 200, {}, json.dumps({"tag_name": "v1.3.14", "assets": []}).encode("utf-8")
                if "LumiTracker-Beta/releases/latest" in url:
                    return 200, {}, json.dumps({"tag_name": "v1.4.0-beta1", "assets": [{"name": "Patch1.md"}]}).encode("utf-8")
                return 404, {}, b"{}"

            # 1) Same version (v1.3.14 <= remote v1.3.14) MUST fail dry-run!
            same_plan = publish.plan_release(
                pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root,
                check_remote_version=True, http_fn=remote_http,
            )
            self.assertFalse(same_plan["ok"])
            self.assertTrue(any("不大于线上最新版本" in e for e in same_plan["errors"]), same_plan["errors"])

            # 2) Patch hotfix (v1.3.14-Patch1 > remote v1.3.14) passes!
            pub_p1 = _make_publish_fixture(root / "p1", version="1.3.14", beta="", patch="1")
            (pub_p1 / "Patch1.md").write_text(VALID_CHANGELOG, encoding="utf-8")
            p1_plan = publish.plan_release(
                pub_p1, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root / "p1",
                check_remote_version=True, http_fn=remote_http,
            )
            self.assertTrue(p1_plan["ok"], p1_plan["errors"])

            # 3) Beta channel compares against BOTH stable & beta repos (v1.4.0-beta1 <= remote v1.4.0-Beta1-Patch1 fails; beta2 passes!).
            pub_b1 = _make_publish_fixture(root / "b1", version="1.4.0", beta="1", patch="0")
            b1_plan = publish.plan_release(
                pub_b1, channel="beta", changelog_text=VALID_CHANGELOG, repo_root=root / "b1",
                check_remote_version=True, http_fn=remote_http,
            )
            self.assertFalse(b1_plan["ok"])
            pub_b2 = _make_publish_fixture(root / "b2", version="1.4.0", beta="2", patch="0")
            b2_plan = publish.plan_release(
                pub_b2, channel="beta", changelog_text=VALID_CHANGELOG, repo_root=root / "b2",
                check_remote_version=True, http_fn=remote_http,
            )
            self.assertTrue(b2_plan["ok"], b2_plan["errors"])

    def test_consolidated_scripts_layout_and_entrypoints(self):
        self.assertFalse((REPO / "cicd/release").exists())
        self.assertFalse((REPO / "run_app.bat").exists())
        self.assertTrue((REPO / "cicd/run_app.bat").is_file())
        self.assertTrue((REPO / "cicd/scripts/build.ps1").is_file())
        self.assertTrue((REPO / "cicd/scripts/publish.py").is_file())
        self.assertEqual(publish.REPO_ROOT, REPO)

        build_bat = (REPO / "cicd/build_release.bat").read_text(encoding="utf-8")
        self.assertIn(r"scripts\build.ps1", build_bat)
        self.assertNotIn(r"release\build.ps1", build_bat)

        # Verify module CLI invocation under cicd.scripts.publish.
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "cicd.scripts.publish", "--help"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--dry-run", proc.stdout)

        # Verify cicd/run_app.bat resolves REPO_ROOT to its parent directory (even with spaces).
        with _temp_dir("run app bat ") as tmp:
            fake_root = Path(tmp)
            fake_cicd = fake_root / "cicd"
            fake_cicd.mkdir()
            copied = fake_cicd / "run_app.bat"
            copied.write_bytes((REPO / "cicd/run_app.bat").read_bytes())
            res = subprocess.run(
                ["cmd", "/c", str(copied)],
                cwd=str(fake_cicd),
                input="\r\n",
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            self.assertEqual(res.returncode, 1)
            expected_bin = str(fake_root / "bin" / "x64") + "\\"
            self.assertIn(expected_bin, res.stdout)

    def test_ghproxy_scan_in_dry_run_and_sync_in_execute_are_non_fatal_and_ordered(self):
        with _temp_dir("pub-ghproxy-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0")
            fake_gh_plan = {
                "ok": True,
                "target_repo": "LumiOwO/LumiTracker-Beta",
                "target_path": "ghproxy.txt",
                "target_branch": "master",
                "current_mirrors": ["https://dead.test/"],
                "selected_mirrors": ["https://fast.test/"],
                "healthy_count": 1,
                "scanned_count": 2,
                "changed": True,
                "skip_update": False,
                "warnings": [],
            }

            plan = publish.plan_release(
                pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root,
                scan_ghproxy=True, ghproxy_scan_fn=lambda: fake_gh_plan,
            )
            self.assertTrue(plan["ok"], plan["errors"])
            self.assertEqual(fake_gh_plan, plan["ghproxy_plan"])
            self.assertTrue(any(s["stage"] == "gitee_ghproxy_sync" and s["order"] == 6 for s in plan["ordered_steps"]))

            # Scan failure in dry-run must only emit a warning, never fail plan_release.
            def failing_scan():
                raise RuntimeError("network offline")

            warn_plan = publish.plan_release(
                pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root,
                scan_ghproxy=True, ghproxy_scan_fn=failing_scan,
            )
            self.assertTrue(warn_plan["ok"], warn_plan["errors"])
            self.assertTrue(any("公共 GitHub 镜像探测失败" in w for w in warn_plan["warnings"]), warn_plan["warnings"])

            # Execute with sync_ghproxy=True runs ghproxy sync AFTER Gitee release, and sync errors stay warning-only.
            events = []

            def fake_http(method, url, headers=None, body=None, timeout=60):
                events.append((method, url))
                if method == "GET" and "/releases/tags/Packages" in url:
                    return 200, {}, json.dumps({"id": 100, "upload_url": "https://uploads.github.com/u{?name}", "assets": []}).encode("utf-8")
                if method == "GET" and "api.github.com" in url:
                    return 404, {}, b"{}"
                if method == "POST" and "api.github.com" in url:
                    return 201, {}, json.dumps({"id": 200, "upload_url": "https://uploads.github.com/u{?name}", "assets": []}).encode("utf-8")
                if method == "POST" and "uploads.github.com" in url:
                    return 201, {}, b"{}"
                if method == "HEAD":
                    return 200, {}, b""
                if method == "GET" and "gitee.com" in url and "/releases/tags/" in url:
                    return 404, {}, b"{}"
                if method == "GET" and "gitee.com" in url and "/repos/" in url:
                    return 200, {}, json.dumps({"default_branch": "master"}).encode("utf-8")
                if method == "POST" and "gitee.com" in url and url.endswith("/releases"):
                    return 201, {}, json.dumps({"id": 9001, "assets": []}).encode("utf-8")
                if method == "GET" and "gitee.com" in url and "/attach_files" in url:
                    return 200, {}, b"[]"
                if method == "POST" and "gitee.com" in url and "/attach_files" in url:
                    return 201, {}, b"{}"
                raise AssertionError(f"Unexpected HTTP call: {method} {url}")

            def fake_sync(gp, token):
                events.append(("SYNC_GHPROXY", gp["selected_mirrors"]))
                self.assertEqual("gt", token)
                return {"ok": True, "updated": True, "skipped": False, "commit_sha": "deadbeef00", "selected_mirrors": gp["selected_mirrors"]}

            res = publish.execute_release(
                plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                http_fn=fake_http, sleep_fn=lambda _: None,
                sync_ghproxy=True, ghproxy_sync_fn=fake_sync,
            )
            self.assertTrue(res["ok"])
            self.assertEqual("SYNC_GHPROXY", events[-1][0])
            self.assertTrue(res["ghproxy_result"]["updated"])

            # Non-fatal sync failure after Gitee release still reports ok=True with runtime warning.
            def broken_sync(gp, token):
                raise RuntimeError("gitee 500")

            res_warn = publish.execute_release(
                plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                http_fn=fake_http, sleep_fn=lambda _: None,
                sync_ghproxy=True, ghproxy_sync_fn=broken_sync,
            )
            self.assertTrue(res_warn["ok"])
            self.assertTrue(any("同步 Gitee ghproxy.txt 失败" in w for w in res_warn["warnings"]), res_warn["warnings"])

    def test_github_target_commitish_isolated_from_gitee_default_branch(self):
        with _temp_dir("rel-gh-commitish-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0", beta="")
            plan = publish.plan_release(
                pub,
                channel="stable",
                changelog_text=VALID_CHANGELOG,
                repo_root=root,
                github_target_commitish="develop",
            )
            self.assertTrue(plan["ok"], plan["errors"])
            gh_step = next(s for s in plan["ordered_steps"] if s["stage"] == "github_version_release")
            gt_step = next(s for s in plan["ordered_steps"] if s["stage"] == "gitee_metadata_release")
            self.assertEqual("develop", gh_step["target_commitish"])
            self.assertIsNone(gt_step["target_commitish"])

            gh_posts = []
            gt_posts = []

            def fake_http(method, url, headers=None, body=None, timeout=60):
                if method == "GET" and "/releases/tags/Packages" in url:
                    return 404, {}, b"{}"
                if method == "GET" and "api.github.com" in url:
                    return 404, {}, b"{}"
                if method == "POST" and "api.github.com" in url:
                    payload = json.loads(body.decode("utf-8"))
                    gh_posts.append(payload)
                    return 201, {}, json.dumps({"id": 200, "upload_url": "https://uploads.github.com/u{?name}", "assets": []}).encode("utf-8")
                if method == "POST" and "uploads.github.com" in url:
                    return 201, {}, b"{}"
                if method == "HEAD":
                    return 200, {}, b""
                if method == "GET" and "gitee.com" in url and "/releases/tags/" in url:
                    return 404, {}, b"{}"
                if method == "GET" and "gitee.com" in url and "/repos/" in url:
                    return 200, {}, json.dumps({"default_branch": "master"}).encode("utf-8")
                if method == "POST" and "gitee.com" in url and url.endswith("/releases"):
                    gt_posts.append(json.loads(body.decode("utf-8")))
                    return 201, {}, json.dumps({"id": 9001, "assets": []}).encode("utf-8")
                if method == "GET" and "gitee.com" in url and "/attach_files" in url:
                    return 200, {}, b"[]"
                if method == "POST" and "gitee.com" in url and "/attach_files" in url:
                    return 201, {}, b"{}"
                raise AssertionError(f"Unexpected HTTP call: {method} {url}")

            res = publish.execute_release(
                plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                http_fn=fake_http, sleep_fn=lambda _: None,
            )
            self.assertTrue(res["ok"])
            # Packages release does not receive target_commitish; version release does.
            pkg_post = next(p for p in gh_posts if p["tag_name"] == "Packages")
            ver_post = next(p for p in gh_posts if p["tag_name"] == "v1.4.0")
            self.assertNotIn("target_commitish", pkg_post)
            self.assertEqual("develop", ver_post.get("target_commitish"))
            # Gitee stays on its own auto-detected master branch with prerelease=False.
            self.assertEqual("master", gt_posts[0].get("target_commitish"))
            self.assertFalse(gt_posts[0].get("prerelease"))

    def test_beta_skips_github_version_release_uses_gitee_non_prerelease_and_prunes_stale_packages(self):
        with _temp_dir("rel-beta-prune-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0", beta="1")
            # Missing full .7z/Setup.exe must NOT warn on beta since beta skips GitHub full release.
            (pub / "LumiTracker_v1.4.0-beta1.7z").unlink()
            (pub / "LumiTracker_v1.4.0-beta1_Setup.exe").unlink()

            plan = publish.plan_release(pub, channel="beta", changelog_text=VALID_CHANGELOG, repo_root=root)
            self.assertTrue(plan["ok"], plan["errors"])
            self.assertEqual([], plan["warnings"])
            self.assertFalse(any(s["stage"] == "github_version_release" for s in plan["ordered_steps"]))
            self.assertTrue(any(s["stage"] == "github_packages_prune_old" for s in plan["ordered_steps"]))

            python_zip = next(pub.glob("Package-Python-*.zip"))
            trace = []
            gt_posts = []
            deleted_ids = []

            def make_http(fail_gitee=False):
                def fake_http(method, url, headers=None, body=None, timeout=60):
                    trace.append((method, url))
                    if method == "GET" and "/releases/tags/Packages-Beta" in url:
                        return 200, {}, json.dumps({
                            "id": 101,
                            "upload_url": "https://uploads.github.com/repos/LumiOwO/LumiTracker/releases/101/assets{?name}",
                            "assets": [
                                {"id": 600, "name": "DownloadTest", "size": 2184439, "state": "uploaded"},
                                {"id": 601, "name": "Package-Patch-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.zip", "size": 10, "state": "uploaded"},
                                {"id": 602, "name": "Package-Assets-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.zip", "size": 10, "state": "uploaded"},
                                {"id": 603, "name": python_zip.name, "size": python_zip.stat().st_size, "state": "uploaded"},
                            ],
                        }).encode("utf-8")
                    if method == "POST" and "uploads.github.com" in url:
                        return 201, {}, b"{}"
                    if method == "HEAD":
                        return 200, {}, b""
                    if method == "GET" and "gitee.com" in url and "/releases/tags/v1.4.0-beta1" in url:
                        # Gitee returns HTTP 200 with literal JSON null when a release tag does not exist yet.
                        return 200, {}, b"null"
                    if method == "GET" and "gitee.com" in url and "/repos/LumiOwO/LumiTracker-Beta?" in url:
                        return 200, {}, json.dumps({"default_branch": "master"}).encode("utf-8")
                    if method == "POST" and "gitee.com" in url and url.endswith("/releases"):
                        if fail_gitee:
                            return 500, {}, b"gitee outage"
                        gt_posts.append(json.loads(body.decode("utf-8")))
                        return 201, {}, json.dumps({"id": 9100, "assets": []}).encode("utf-8")
                    if method == "GET" and "gitee.com" in url and "/attach_files" in url:
                        return 200, {}, b"[]"
                    if method == "POST" and "gitee.com" in url and "/attach_files" in url:
                        return 201, {}, b"{}"
                    if method == "DELETE" and "/releases/assets/" in url:
                        deleted_ids.append(url.rsplit("/", 1)[-1])
                        return 204, {}, b""
                    raise AssertionError(f"Unexpected HTTP call: {method} {url}")
                return fake_http

            # If Gitee fails, superseded GitHub packages MUST NOT be pruned (zero-downtime safety).
            with self.assertRaises(RuntimeError):
                publish.execute_release(
                    plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                    http_fn=make_http(fail_gitee=True), sleep_fn=lambda _: None,
                )
            self.assertEqual([], deleted_ids)

            # Happy path: Gitee gets prerelease=False, no GitHub v1.4.0-beta1 call,
            # and stale ZIPs (601, 602) are deleted strictly AFTER Gitee attachments while 600 (DownloadTest) & 603 stay.
            trace.clear()
            res = publish.execute_release(
                plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                http_fn=make_http(fail_gitee=False), sleep_fn=lambda _: None,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(1, len(gt_posts))
            self.assertFalse(gt_posts[0]["prerelease"])
            self.assertEqual("master", gt_posts[0]["target_commitish"])
            self.assertFalse(any("api.github.com" in u and "v1.4.0-beta1" in u for _, u in trace))
            self.assertEqual(["601", "602"], deleted_ids)
            idx_last_gitee = max(i for i, (_, u) in enumerate(trace) if "gitee.com" in u)
            idx_first_delete = min(i for i, (m, _) in enumerate(trace) if m == "DELETE")
            self.assertLess(idx_last_gitee, idx_first_delete)

    def test_sync_git_preflight_blocks_dirty_and_executes_strictly_before_upload(self):
        with _temp_dir("rel-sync-git-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0", beta="")

            # Dirty git state blocks plan_release dry-run.
            bad_plan = publish.plan_release(
                pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root,
                sync_git=True,
                git_inspect_fn=lambda r, t, cards_dir=None: {
                    "ok": False, "expected_tag": t, "actions": [], "warnings": [],
                    "errors": ["主仓库工作区存在未提交改动"],
                },
            )
            self.assertFalse(bad_plan["ok"])
            self.assertTrue(any("未提交改动" in e for e in bad_plan["errors"]), bad_plan["errors"])

            # Clean git state prepends Step 0 and executes BEFORE any GitHub upload.
            ok_plan = publish.plan_release(
                pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=root,
                sync_git=True,
                git_inspect_fn=lambda r, t, cards_dir=None: {
                    "ok": True, "expected_tag": t, "actions": [f"main: tag {t}", f"main: push origin ({t})"],
                    "warnings": [], "errors": [],
                },
            )
            self.assertTrue(ok_plan["ok"], ok_plan["errors"])
            self.assertEqual("git_release_sync", ok_plan["ordered_steps"][0]["stage"])
            self.assertEqual(0, ok_plan["ordered_steps"][0]["order"])

            events = []

            def fake_git_sync(r, t, tokens=None, cards_dir=None, log_cb=None):
                events.append(("GIT_SYNC", t))
                return {"ok": True, "tag": t, "head_sha": "abc1234", "executed": []}

            def fake_http(method, url, headers=None, body=None, timeout=60):
                events.append((method, url))
                if method == "GET" and "/releases/tags/Packages" in url:
                    return 200, {}, json.dumps({"id": 100, "upload_url": "https://uploads.github.com/u{?name}", "assets": []}).encode("utf-8")
                if method == "GET" and "api.github.com" in url:
                    return 404, {}, b"{}"
                if method == "POST" and "api.github.com" in url:
                    return 201, {}, json.dumps({"id": 200, "upload_url": "https://uploads.github.com/u{?name}", "assets": []}).encode("utf-8")
                if method == "POST" and "uploads.github.com" in url:
                    return 201, {}, b"{}"
                if method == "HEAD":
                    return 200, {}, b""
                if method == "GET" and "gitee.com" in url and "/releases/tags/" in url:
                    return 200, {}, b"null"
                if method == "GET" and "gitee.com" in url and "/repos/" in url:
                    return 200, {}, json.dumps({"default_branch": "master"}).encode("utf-8")
                if method == "POST" and "gitee.com" in url and url.endswith("/releases"):
                    return 201, {}, json.dumps({"id": 9001, "assets": []}).encode("utf-8")
                if method == "GET" and "gitee.com" in url and "/attach_files" in url:
                    return 200, {}, b"[]"
                if method == "POST" and "gitee.com" in url and "/attach_files" in url:
                    return 201, {}, b"{}"
                raise AssertionError(f"Unexpected HTTP call: {method} {url}")

            res = publish.execute_release(
                ok_plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"},
                http_fn=fake_http, sleep_fn=lambda _: None, git_sync_fn=fake_git_sync,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(("GIT_SYNC", "v1.4.0"), events[0])
            self.assertTrue(res["git_result"]["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
