"""Offline tests for cicd/card_studio/git_sync.py using isolated local bare Git repos."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AGENT_TEMP = REPO / "agent/temp"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from cicd.card_studio import git_sync


def _temp_dir(prefix):
    AGENT_TEMP.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=AGENT_TEMP, prefix=prefix)


def _git(cwd, *args):
    proc = subprocess.run(
        ["git", "-C", str(cwd)] + list(args),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr or proc.stdout}")
    return proc.stdout.strip()


def _init_repo_fixture(base):
    """Create local main repo (develop + master), origin/gitee bare remotes, and nested cards repo."""
    base = Path(base)
    origin_bare = base / "origin.git"
    gitee_bare = base / "gitee.git"
    cards_bare = base / "cards-origin.git"
    main_repo = base / "work"
    cards_repo = main_repo / "cards"

    for bare in (origin_bare, gitee_bare, cards_bare):
        bare.mkdir(parents=True)
        _git(bare, "init", "--bare")

    main_repo.mkdir(parents=True)
    _git(main_repo, "init")
    _git(main_repo, "config", "user.name", "Test Bot")
    _git(main_repo, "config", "user.email", "bot@example.invalid")
    _git(main_repo, "checkout", "-b", "master")
    (main_repo / ".gitignore").write_text("cards/\n", encoding="utf-8")
    (main_repo / "README.md").write_text("v1\n", encoding="utf-8")
    _git(main_repo, "add", ".gitignore", "README.md")
    _git(main_repo, "commit", "-m", "initial")
    _git(main_repo, "remote", "add", "origin", str(origin_bare))
    _git(main_repo, "remote", "add", "gitee", str(gitee_bare))
    _git(main_repo, "push", "-u", "origin", "master")
    _git(main_repo, "push", "gitee", "master")

    _git(main_repo, "checkout", "-b", "develop")
    _git(main_repo, "push", "-u", "origin", "develop")
    _git(main_repo, "push", "gitee", "develop")

    cards_repo.mkdir(parents=True)
    _git(cards_repo, "init")
    _git(cards_repo, "config", "user.name", "Test Bot")
    _git(cards_repo, "config", "user.email", "bot@example.invalid")
    _git(cards_repo, "checkout", "-b", "master")
    (cards_repo / "tokens.csv").write_text("id,name\n0,init\n", encoding="utf-8")
    _git(cards_repo, "add", "tokens.csv")
    _git(cards_repo, "commit", "-m", "cards init")
    _git(cards_repo, "remote", "add", "origin", str(cards_bare))
    _git(cards_repo, "push", "-u", "origin", "master")

    return main_repo, cards_repo, origin_bare, gitee_bare, cards_bare


class GitSyncTests(unittest.TestCase):
    def test_resolve_git_tag_and_https_username(self):
        self.assertEqual("v1.4.0", git_sync.resolve_git_tag({"tag": "v1.4.0", "patch_number": "0"}))
        self.assertEqual("v1.4.0-beta2", git_sync.resolve_git_tag({"tag": "v1.4.0-beta2", "patch_number": "0"}))
        self.assertEqual("v1.4.0-Patch1", git_sync.resolve_git_tag({"tag": "v1.4.0", "patch_number": "1"}))
        self.assertEqual("x-access-token", git_sync._extract_https_username("https://github.com/org/repo.git"))
        self.assertEqual("demo-owner", git_sync._extract_https_username("https://gitee.com/demo-owner/repo.git"))
        self.assertTrue(git_sync._is_gitee_url("https://gitee.com/demo-owner/repo.git"))
        self.assertFalse(git_sync._is_gitee_url("https://github.com/demo-owner/repo.git"))

    def test_happy_path_ff_master_tag_dual_push_and_idempotent_rerun(self):
        with _temp_dir("git-sync-ok-") as tmp:
            main_repo, cards_repo, origin_bare, gitee_bare, cards_bare = _init_repo_fixture(tmp)

            # Commit new changes in both develop and cards.
            (main_repo / "README.md").write_text("v1.4.0\n", encoding="utf-8")
            _git(main_repo, "add", "README.md")
            _git(main_repo, "commit", "-m", "release v1.4.0")
            expected_sha = _git(main_repo, "rev-parse", "HEAD")

            (cards_repo / "tokens.csv").write_text("id,name\n0,init\n1,new\n", encoding="utf-8")
            _git(cards_repo, "add", "tokens.csv")
            _git(cards_repo, "commit", "-m", "add token 1")
            expected_cards_sha = _git(cards_repo, "rev-parse", "HEAD")

            state = git_sync.inspect_git_release_state(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertTrue(state["ok"], state["errors"])
            self.assertTrue(state["main"]["master_needs_ff"])
            self.assertTrue(state["main"]["tag_needs_create"])
            self.assertEqual(1, state["cards"]["ahead_count"])

            res = git_sync.sync_git_release(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertTrue(res["ok"])
            self.assertEqual(expected_sha, _git(main_repo, "rev-parse", "refs/heads/master"))
            self.assertEqual(expected_sha, _git(main_repo, "rev-parse", "refs/tags/v1.4.0"))
            for bare in (origin_bare, gitee_bare):
                self.assertEqual(expected_sha, _git(bare, "rev-parse", "refs/heads/develop"))
                self.assertEqual(expected_sha, _git(bare, "rev-parse", "refs/heads/master"))
                self.assertEqual(expected_sha, _git(bare, "rev-parse", "refs/tags/v1.4.0"))
            self.assertEqual(expected_cards_sha, _git(cards_bare, "rev-parse", "refs/heads/master"))

            # Re-running is 100% idempotent (skips cards push, ff, and tag creation).
            res2 = git_sync.sync_git_release(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertTrue(res2["ok"])
            actions2 = [a["action"] for a in res2["executed"]]
            self.assertNotIn("cards_push", actions2)
            self.assertNotIn("fast_forward_master", actions2)
            self.assertNotIn("create_tag", actions2)

    def test_hotfix_patch_tag_does_not_collide_with_base_tag(self):
        with _temp_dir("git-sync-hotfix-") as tmp:
            main_repo, cards_repo, origin_bare, gitee_bare, _ = _init_repo_fixture(tmp)
            # Base v1.4.0 already released on earlier commit.
            base_sha = _git(main_repo, "rev-parse", "HEAD")
            git_sync.sync_git_release(main_repo, "v1.4.0", cards_dir=cards_repo)

            # New hotfix commit on develop -> PatchNumber=1 uses v1.4.0-Patch1.
            (main_repo / "README.md").write_text("v1.4.0 hotfix\n", encoding="utf-8")
            _git(main_repo, "add", "README.md")
            _git(main_repo, "commit", "-m", "hotfix 1")
            hotfix_sha = _git(main_repo, "rev-parse", "HEAD")

            # Re-using old v1.4.0 tag on new commit MUST be blocked.
            conflict = git_sync.inspect_git_release_state(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertFalse(conflict["ok"])
            self.assertTrue(any("拒绝覆盖" in e for e in conflict["errors"]), conflict["errors"])

            # Patch1 tag succeeds cleanly and leaves base v1.4.0 untouched.
            patch_tag = git_sync.resolve_git_tag({"tag": "v1.4.0", "patch_number": "1"})
            self.assertEqual("v1.4.0-Patch1", patch_tag)
            res = git_sync.sync_git_release(main_repo, patch_tag, cards_dir=cards_repo)
            self.assertTrue(res["ok"])
            for bare in (origin_bare, gitee_bare):
                self.assertEqual(base_sha, _git(bare, "rev-parse", "refs/tags/v1.4.0"))
                self.assertEqual(hotfix_sha, _git(bare, "rev-parse", "refs/tags/v1.4.0-Patch1"))

    def test_guards_block_dirty_trees_non_ff_wrong_branch_and_forbidden_cards_files(self):
        with _temp_dir("git-sync-guards-") as tmp:
            main_repo, cards_repo, _, _, _ = _init_repo_fixture(tmp)

            # 1. Dirty main working tree blocked.
            (main_repo / "scratch.txt").write_text("uncommitted", encoding="utf-8")
            st_dirty = git_sync.inspect_git_release_state(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertFalse(st_dirty["ok"])
            self.assertTrue(any("主仓库工作区存在未提交改动" in e for e in st_dirty["errors"]), st_dirty["errors"])
            (main_repo / "scratch.txt").unlink()

            # 2. Dirty cards working tree blocked.
            (cards_repo / "temp.csv").write_text("dirty", encoding="utf-8")
            st_cdirty = git_sync.inspect_git_release_state(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertFalse(st_cdirty["ok"])
            self.assertTrue(any("cards 仓库存在未提交改动" in e for e in st_cdirty["errors"]), st_cdirty["errors"])
            (cards_repo / "temp.csv").unlink()

            # 3. Forbidden .ttf committed in cards blocked before push.
            (cards_repo / "commercial.ttf").write_bytes(b"fake-font")
            _git(cards_repo, "add", "commercial.ttf")
            _git(cards_repo, "commit", "-m", "accidental font")
            st_font = git_sync.inspect_git_release_state(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertFalse(st_font["ok"])
            self.assertTrue(any("禁止入库的字体或视频" in e for e in st_font["errors"]), st_font["errors"])
            _git(cards_repo, "reset", "--hard", "origin/master")

            # 4. Feature branch blocked.
            _git(main_repo, "checkout", "-b", "feat/experimental")
            st_feat = git_sync.inspect_git_release_state(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertFalse(st_feat["ok"])
            self.assertTrue(any("仅允许在 develop 或 master" in e for e in st_feat["errors"]), st_feat["errors"])

            # 5. Diverged master/develop (non-fast-forward) blocked.
            _git(main_repo, "checkout", "master")
            (main_repo / "master_only.txt").write_text("diverge", encoding="utf-8")
            _git(main_repo, "add", "master_only.txt")
            _git(main_repo, "commit", "-m", "master commit")
            _git(main_repo, "checkout", "develop")
            (main_repo / "develop_only.txt").write_text("diverge", encoding="utf-8")
            _git(main_repo, "add", "develop_only.txt")
            _git(main_repo, "commit", "-m", "develop commit")
            st_div = git_sync.inspect_git_release_state(main_repo, "v1.4.0", cards_dir=cards_repo)
            self.assertFalse(st_div["ok"])
            self.assertTrue(any("已分叉" in e for e in st_div["errors"]), st_div["errors"])
            with self.assertRaises(ValueError):
                git_sync.sync_git_release(main_repo, "v1.4.0", cards_dir=cards_repo)


if __name__ == "__main__":
    unittest.main(verbosity=2)
