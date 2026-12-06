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
            self.assertTrue(any("mismatch" in e.lower() for e in bad["errors"]))

    def test_plan_release_rejects_empty_changelog_and_missing_hotfix_patch_md(self):
        with _temp_dir("rel-gates-") as tmp:
            root = Path(tmp)
            pub = _make_publish_fixture(root, version="1.4.0", beta="", patch="0")
            empty_cl = publish.plan_release(pub, channel="stable", changelog_text="   ", repo_root=root)
            self.assertFalse(empty_cl["ok"])
            self.assertTrue(any("changelog" in e.lower() for e in empty_cl["errors"]))

            # Hotfix (PatchNumber=2) requires non-empty Patch2.md in publish_dir.
            hotfix_root = root / "hotfix"
            hotfix_pub = _make_publish_fixture(hotfix_root, version="1.4.0", beta="", patch="2")
            missing = publish.plan_release(hotfix_pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=hotfix_root)
            self.assertFalse(missing["ok"])
            self.assertTrue(any("Patch2.md" in e for e in missing["errors"]))

            (hotfix_pub / "Patch2.md").write_text("  \n", encoding="utf-8")
            blank = publish.plan_release(hotfix_pub, channel="stable", changelog_text=VALID_CHANGELOG, repo_root=hotfix_root)
            self.assertFalse(blank["ok"])
            self.assertTrue(any("Patch2.md is empty" in e for e in blank["errors"]))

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

            def make_http(head_status=200):
                def fake_http(method, url, headers=None, body=None, timeout=60):
                    trace.append((method, url))
                    if method == "GET" and "/releases/tags/Packages" in url:
                        return 200, {}, json.dumps({
                            "id": 100,
                            "upload_url": "https://uploads.github.com/repos/LumiOwO/LumiTracker/releases/100/assets{?name}",
                            "assets": [{"name": python_zip_name, "size": python_zip_size}],  # already exists -> skip!
                        }).encode("utf-8")
                    if method == "GET" and "/releases/tags/v1.4.0" in url:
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
                        return head_status, {}, b""
                    if method == "POST" and "gitee.com" in url and url.endswith("/releases"):
                        return 201, {}, json.dumps({"id": 9001}).encode("utf-8")
                    if method == "POST" and "gitee.com" in url and "/attach_files" in url:
                        return 201, {}, b"{}"
                    raise AssertionError(f"Unexpected HTTP call: {method} {url}")
                return fake_http

            # 1) If HEAD check fails, abort strictly BEFORE touching Gitee or GitHub v1.4.0!
            with self.assertRaisesRegex(RuntimeError, "HEAD check failed"):
                publish.execute_release(
                    plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"}, http_fn=make_http(head_status=404)
                )
            self.assertFalse(any("gitee.com" in url for _, url in trace))

            # 2) Full happy path verifies strict stage order & skipping unchanged Python ZIP.
            trace.clear()
            res = publish.execute_release(
                plan, VALID_CHANGELOG, {"github_token": "gh", "gitee_token": "gt"}, http_fn=make_http(head_status=302)
            )
            self.assertTrue(res["ok"])
            # Python ZIP was skipped; Patch & Assets ZIPs were uploaded.
            pkg_uploads = [r for r in res["executed"] if r["stage"] == "github_packages_upload"]
            self.assertEqual(sum(1 for r in pkg_uploads if r["skipped"]), 1)
            self.assertEqual(sum(1 for r in pkg_uploads if r["uploaded"]), 2)

            # Verify every GitHub Packages upload & HEAD check happened BEFORE GitHub v1.4.0 and BEFORE Gitee!
            idx_last_pkg_upload = max(i for i, (_, u) in enumerate(trace) if "releases/100/assets" in u)
            idx_first_head = min(i for i, (m, _) in enumerate(trace) if m == "HEAD")
            idx_last_head = max(i for i, (m, _) in enumerate(trace) if m == "HEAD")
            idx_gh_tag = min(i for i, (_, u) in enumerate(trace) if "releases/tags/v1.4.0" in u)
            idx_first_gitee = min(i for i, (_, u) in enumerate(trace) if "gitee.com" in u)
            self.assertLess(idx_last_pkg_upload, idx_first_head)
            self.assertLess(idx_last_head, idx_gh_tag)
            self.assertLess(idx_gh_tag, idx_first_gitee)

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
            self.assertTrue(any("Full portable/installer assets" in w for w in plan["warnings"]), plan["warnings"])
            self.assertTrue(any("LumiTrackerApp-1.3.9" in w for w in plan["warnings"]), plan["warnings"])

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
