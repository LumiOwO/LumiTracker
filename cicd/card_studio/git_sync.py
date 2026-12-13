"""Controlled Git release sync (fast-forward master, tag, push GitHub & Gitee).

Design boundary: commits remain developer-owned. This module never runs
`git add`, `git commit`, `git checkout`, or `git push --force`.
"""

import os
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

FORBIDDEN_CARDS_EXTS = {".ttf", ".otf", ".mp4", ".mkv", ".avi", ".mov", ".webm"}
ALLOWED_RELEASE_BRANCHES = {"develop", "master"}


def resolve_git_tag(props):
    """Return the Git commit tag for Directory.Build.props (PatchN gets its own suffix)."""
    base_tag = str((props or {}).get("tag") or "").strip()
    if not base_tag:
        ver = str((props or {}).get("informational_version") or (props or {}).get("version_number") or "").strip()
        base_tag = f"v{ver}" if ver else ""
    patch_num = int((props or {}).get("patch_number") or "0")
    if base_tag and patch_num > 0:
        return f"{base_tag}-Patch{patch_num}"
    return base_tag


def _is_http_url(url):
    low = str(url or "").strip().lower()
    return low.startswith("https://") or low.startswith("http://")


def _remote_host(url):
    if not _is_http_url(url):
        return ""
    return (urllib.parse.urlparse(str(url)).hostname or "").lower()


def _is_github_url(url):
    host = _remote_host(url)
    return host == "github.com" or host.endswith(".github.com")


def _is_gitee_url(url):
    host = _remote_host(url)
    return host == "gitee.com" or host.endswith(".gitee.com")


def _extract_https_username(url):
    """Resolve non-hardcoded HTTPS username for PAT auth (GitHub: x-access-token, Gitee: URL owner)."""
    if _is_github_url(url):
        return "x-access-token"
    parsed = urllib.parse.urlparse(str(url or ""))
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if parts:
        return parts[0]
    return "oauth2"


def _scrub(text, secrets):
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "***")
    return out


def _run_git(repo_dir, args, token="", remote_url="", direct_no_proxy=False, timeout=180):
    """Run a non-interactive git command with optional ephemeral GIT_ASKPASS for HTTPS PATs."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"

    prefix = ["git", "-C", str(repo_dir), "-c", "core.quotepath=false"]
    if direct_no_proxy:
        prefix.extend(["-c", "http.proxy=", "-c", "https.proxy="])

    secret_token = str(token or "").strip()
    use_askpass = bool(secret_token) and _is_http_url(remote_url)

    if use_askpass:
        with tempfile.TemporaryDirectory(prefix="lumi-git-askpass-") as td:
            if os.name == "nt":
                askpass = Path(td) / "askpass.cmd"
                askpass.write_text(
                    "@echo off\r\n"
                    "\"%LUMITRACKER_ASKPASS_PY%\" -c "
                    "\"import os, sys; p = (sys.argv[1] if len(sys.argv) > 1 else '').lower(); "
                    "print(os.environ['LUMITRACKER_GIT_USER'] if 'username' in p else os.environ['LUMITRACKER_GIT_PASS'])\" "
                    "%1\r\n",
                    encoding="ascii",
                )
            else:
                askpass = Path(td) / "askpass.sh"
                askpass.write_text(
                    "#!/bin/sh\n"
                    "exec \"$LUMITRACKER_ASKPASS_PY\" -c "
                    "\"import os, sys; p = (sys.argv[1] if len(sys.argv) > 1 else '').lower(); "
                    "print(os.environ['LUMITRACKER_GIT_USER'] if 'username' in p else os.environ['LUMITRACKER_GIT_PASS'])\" "
                    "\"$1\"\n",
                    encoding="ascii",
                )
                askpass.chmod(0o700)
            env["GIT_ASKPASS"] = str(askpass)
            env["LUMITRACKER_ASKPASS_PY"] = sys.executable
            env["LUMITRACKER_GIT_USER"] = _extract_https_username(remote_url)
            env["LUMITRACKER_GIT_PASS"] = secret_token
            cmd = prefix + ["-c", "credential.helper="] + list(args)
            proc = subprocess.run(
                cmd, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
    else:
        cmd = prefix + list(args)
        proc = subprocess.run(
            cmd, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )

    return (
        proc.returncode,
        _scrub(proc.stdout, [secret_token]),
        _scrub(proc.stderr, [secret_token]),
    )


def _git_rev_parse(repo_dir, ref):
    rc, out, _ = _run_git(repo_dir, ["rev-parse", "--verify", ref])
    return out.strip() if rc == 0 else ""


def _git_remote_url(repo_dir, name):
    rc, out, _ = _run_git(repo_dir, ["remote", "get-url", name])
    return out.strip() if rc == 0 else ""


def _git_status_files(repo_dir):
    rc, out, err = _run_git(repo_dir, ["status", "--porcelain"])
    if rc != 0:
        raise RuntimeError(f"git status failed in {repo_dir}: {err.strip() or out.strip()}")
    return [line.rstrip("\r\n") for line in out.splitlines() if line.strip()]


def inspect_git_release_state(repo_root, expected_tag, cards_dir=None):
    """Read-only preflight inspection of main repo and optional nested cards repo."""
    repo = Path(repo_root).resolve()
    cards = Path(cards_dir).resolve() if cards_dir is not None else (repo / "cards").resolve()
    tag = str(expected_tag or "").strip()

    errors = []
    warnings = []
    actions = []

    if not tag:
        errors.append("缺少待同步的目标 Git Tag。")

    if not (repo / ".git").exists():
        return {
            "ok": False,
            "repo_root": str(repo),
            "expected_tag": tag,
            "main": {"available": False},
            "cards": {"available": False},
            "actions": [],
            "warnings": [],
            "errors": [f"未检测到 Git 仓库根目录：{repo}"],
        }

    # --- Main repository inspection ---
    rc_br, out_br, err_br = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = out_br.strip() if rc_br == 0 else ""
    head_sha = _git_rev_parse(repo, "HEAD")
    dirty_main = _git_status_files(repo)

    if not head_sha:
        errors.append(f"无法读取主仓库 HEAD 提交：{err_br.strip()}")
    if branch not in ALLOWED_RELEASE_BRANCHES:
        errors.append(
            f"主仓库当前位于「{branch or 'detached HEAD'}」，仅允许在 develop 或 master 分支执行发布同步。"
        )
    if dirty_main:
        sample = "、".join(item.strip() for item in dirty_main[:6])
        more = f" 等共 {len(dirty_main)} 项" if len(dirty_main) > 6 else ""
        errors.append(f"主仓库工作区存在未提交改动，请先手工提交后再发布：{sample}{more}")

    origin_url = _git_remote_url(repo, "origin")
    gitee_url = _git_remote_url(repo, "gitee")
    if not origin_url:
        errors.append("主仓库未配置 origin 远端。")

    master_sha = _git_rev_parse(repo, "refs/heads/master")
    master_needs_ff = False
    master_can_ff = True
    if branch == "develop" and head_sha:
        if not master_sha:
            master_needs_ff = True
        elif master_sha != head_sha:
            rc_anc, _, _ = _run_git(repo, ["merge-base", "--is-ancestor", "refs/heads/master", "HEAD"])
            if rc_anc == 0:
                master_needs_ff = True
            else:
                master_can_ff = False
                errors.append(
                    f"本地 master ({master_sha[:7]}) 与 develop ({head_sha[:7]}) 已分叉，"
                    "无法严格快进合并，请手工处理后再试。"
                )

    tag_sha = _git_rev_parse(repo, f"refs/tags/{tag}^{{commit}}") if tag else ""
    tag_needs_create = False
    if tag and head_sha:
        if not tag_sha:
            tag_needs_create = True
        elif tag_sha != head_sha:
            errors.append(
                f"本地 Tag {tag} 已存在且指向旧提交 {tag_sha[:7]}（当前 HEAD 为 {head_sha[:7]}），拒绝覆盖。"
            )

    push_refs = []
    if branch == "develop":
        push_refs = ["develop", "master"]
    elif branch == "master":
        push_refs = ["master"]
    if tag:
        push_refs.append(tag)

    push_remotes = []
    for name, url in (("origin", origin_url), ("gitee", gitee_url)):
        if url:
            push_remotes.append({"name": name, "url": url, "refs": list(push_refs)})

    # --- Optional nested cards repository inspection ---
    cards_info = {"available": False, "path": str(cards)}
    if cards.is_dir() and (cards / ".git").exists():
        cards_info["available"] = True
        rc_cb, out_cb, _ = _run_git(cards, ["rev-parse", "--abbrev-ref", "HEAD"])
        c_branch = out_cb.strip() if rc_cb == 0 else ""
        c_head = _git_rev_parse(cards, "HEAD")
        c_dirty = _git_status_files(cards)
        c_origin_url = _git_remote_url(cards, "origin")
        c_upstream = f"refs/remotes/origin/{c_branch}" if c_branch else ""
        c_upstream_sha = _git_rev_parse(cards, c_upstream) if c_upstream else ""
        c_ahead = 0
        c_forbidden = []

        if c_dirty:
            sample = "、".join(item.strip() for item in c_dirty[:6])
            more = f" 等共 {len(c_dirty)} 项" if len(c_dirty) > 6 else ""
            errors.append(f"cards 仓库存在未提交改动，请先手工提交或还原：{sample}{more}")

        if c_branch in ("", "HEAD"):
            errors.append("cards 仓库处于 detached HEAD，无法推送。")
        elif c_origin_url and c_head:
            if c_upstream_sha:
                rc_cnt, out_cnt, _ = _run_git(cards, ["rev-list", "--count", f"{c_upstream}..HEAD"])
                if rc_cnt == 0 and out_cnt.strip().isdigit():
                    c_ahead = int(out_cnt.strip())
                if c_ahead > 0:
                    rc_diff, out_diff, _ = _run_git(cards, ["diff", "--name-only", f"{c_upstream}..HEAD"])
                    if rc_diff == 0:
                        for rel in out_diff.splitlines():
                            p = rel.strip()
                            if p and Path(p).suffix.lower() in FORBIDDEN_CARDS_EXTS:
                                c_forbidden.append(p)
            else:
                # Fresh remote without tracking ref yet: scan tracked files at HEAD.
                c_ahead = 1
                rc_ls, out_ls, _ = _run_git(cards, ["ls-files"])
                if rc_ls == 0:
                    for rel in out_ls.splitlines():
                        p = rel.strip()
                        if p and Path(p).suffix.lower() in FORBIDDEN_CARDS_EXTS:
                            c_forbidden.append(p)

        if c_forbidden:
            sample = "、".join(c_forbidden[:5])
            errors.append(f"cards 待推送提交包含禁止入库的字体或视频文件：{sample}")

        cards_info.update({
            "branch": c_branch,
            "head_sha": c_head,
            "clean": not c_dirty,
            "dirty_files": c_dirty,
            "origin_url": c_origin_url,
            "ahead_count": c_ahead,
            "forbidden_files": c_forbidden,
        })
        if c_ahead > 0 and c_origin_url and not c_dirty and not c_forbidden:
            actions.append(f"cards: push origin/{c_branch} (+{c_ahead} commit)")

    if master_needs_ff and head_sha:
        actions.append(f"main: fast-forward master -> develop ({head_sha[:7]})")
    if tag_needs_create and head_sha:
        actions.append(f"main: tag {tag} at {head_sha[:7]}")
    for remote in push_remotes:
        actions.append(f"main: push {remote['name']} ({', '.join(remote['refs'])})")

    return {
        "ok": not errors,
        "repo_root": str(repo),
        "expected_tag": tag,
        "main": {
            "available": True,
            "branch": branch,
            "head_sha": head_sha,
            "clean": not dirty_main,
            "dirty_files": dirty_main,
            "master_sha": master_sha,
            "master_needs_ff": master_needs_ff,
            "master_can_ff": master_can_ff,
            "tag_sha": tag_sha,
            "tag_needs_create": tag_needs_create,
            "push_remotes": push_remotes,
        },
        "cards": cards_info,
        "actions": actions,
        "warnings": warnings,
        "errors": errors,
    }


def _select_token_for_url(url, tokens):
    tokens = tokens or {}
    if _is_github_url(url):
        return str(tokens.get("github_token") or "").strip()
    if _is_gitee_url(url):
        return str(tokens.get("gitee_token") or "").strip()
    return ""


def sync_git_release(repo_root, expected_tag, tokens=None, cards_dir=None, log_cb=None):
    """Execute strict fast-forward master merge, lightweight tagging, and dual-remote push."""
    log = log_cb or (lambda msg: None)
    state = inspect_git_release_state(repo_root, expected_tag, cards_dir=cards_dir)
    if not state["ok"]:
        raise ValueError("Git 发布同步前置校验未通过：" + "；".join(state["errors"]))

    repo = Path(state["repo_root"])
    main = state["main"]
    cards = state["cards"]
    tag = state["expected_tag"]
    executed = []

    # 1. Push cards repo first if it has local commits ahead of origin.
    if cards.get("available") and cards.get("ahead_count", 0) > 0 and cards.get("origin_url"):
        c_url = cards["origin_url"]
        c_branch = cards["branch"]
        c_token = _select_token_for_url(c_url, tokens)
        log(f"  [git] pushing cards -> origin/{c_branch} (+{cards['ahead_count']} commit)...")
        rc, out, err = _run_git(
            cards["path"],
            ["push", "origin", c_branch],
            token=c_token,
            remote_url=c_url,
            direct_no_proxy=_is_gitee_url(c_url),
        )
        if rc != 0:
            raise RuntimeError(f"cards 推送 origin/{c_branch} 失败：{err.strip() or out.strip()}")
        executed.append({"action": "cards_push", "remote": "origin", "ref": c_branch})

    # 2. Fast-forward local master -> develop without switching the working tree.
    if main.get("master_needs_ff"):
        log(f"  [git] fast-forwarding master -> develop ({main['head_sha'][:7]})...")
        rc, out, err = _run_git(repo, ["fetch", ".", "develop:master"])
        if rc != 0:
            raise RuntimeError(f"快进合并 master 失败：{err.strip() or out.strip()}")
        executed.append({"action": "fast_forward_master", "sha": main["head_sha"]})

    # 3. Create lightweight commit tag (never overwrite an existing tag).
    if main.get("tag_needs_create"):
        log(f"  [git] creating tag {tag} at {main['head_sha'][:7]}...")
        rc, out, err = _run_git(repo, ["tag", tag, "HEAD"])
        if rc != 0:
            raise RuntimeError(f"创建 Git Tag {tag} 失败：{err.strip() or out.strip()}")
        executed.append({"action": "create_tag", "tag": tag, "sha": main["head_sha"]})
    else:
        log(f"  [git] tag {tag} already points to {main['head_sha'][:7]} (skipped)")

    # 4. Push branches + tag to each configured remote (GitHub proxy, Gitee direct).
    for remote in main.get("push_remotes") or []:
        r_name = remote["name"]
        r_url = remote["url"]
        r_refs = remote["refs"]
        r_token = _select_token_for_url(r_url, tokens)
        direct = _is_gitee_url(r_url)
        route = "direct, no proxy" if direct else "system proxy"
        log(f"  [git] pushing {r_name} ({', '.join(r_refs)}) [{route}]...")
        rc, out, err = _run_git(
            repo,
            ["push", r_name] + r_refs,
            token=r_token,
            remote_url=r_url,
            direct_no_proxy=direct,
        )
        if rc != 0:
            raise RuntimeError(f"推送 {r_name} ({', '.join(r_refs)}) 失败：{err.strip() or out.strip()}")
        executed.append({"action": "push_remote", "remote": r_name, "refs": list(r_refs)})

    return {
        "ok": True,
        "tag": tag,
        "head_sha": main["head_sha"],
        "executed": executed,
        "state": state,
    }
