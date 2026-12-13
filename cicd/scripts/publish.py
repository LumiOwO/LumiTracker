"""Ordered GitHub + Gitee release publisher (pure stdlib HTTP, --dry-run by default)."""

import argparse
import hashlib
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cicd.card_studio.credentials import resolve_all_credentials
from cicd.card_studio.git_sync import inspect_git_release_state, resolve_git_tag, sync_git_release
from cicd.scripts.ghproxy_sync import execute_ghproxy_sync, plan_ghproxy_sync

CHANNEL_CONFIG = {
    "stable": {
        "github_repo": "LumiOwO/LumiTracker",
        "github_packages_tag": "Packages",
        "gitee_repo": "LumiOwO/LumiTracker",
        "publish_github_version_release": True,
        "prerelease": False,
        "gitee_prerelease": False,
    },
    "beta": {
        "github_repo": "LumiOwO/LumiTracker",
        "github_packages_tag": "Packages-Beta",
        "gitee_repo": "LumiOwO/LumiTracker-Beta",
        "publish_github_version_release": False,
        "prerelease": True,
        "gitee_prerelease": False,
    },
}

PACKAGE_KINDS = ("Patch", "Assets", "Python")
ZIP_RE = re.compile(r"^Package-(Patch|Assets|Python)-([0-9a-f]{32})\.zip$")
TXT_RE = re.compile(r"^Package-(Patch|Assets|Python)-([0-9a-f]{32})-(\d+)-([0-9a-f]{32})\.txt$")
TRANSIENT_HTTP_CODES = {429, 500, 502, 503, 504}


def should_use_system_proxy(url):
    """GitHub traffic prioritizes the Windows system proxy; Gitee connects directly."""
    host = (urllib.parse.urlparse(str(url)).hostname or "").lower()
    if host == "gitee.com" or host.endswith(".gitee.com"):
        return False
    return True


class _PreserveHeadRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Preserve HTTP HEAD across 301/302/303/307/308 redirects (Python 3.9 stdlib turns HEAD into GET)."""

    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        norm_code = 307 if code == 308 else code
        redirected = super().redirect_request(req, fp, norm_code, msg, headers, newurl)
        if redirected is not None and req.get_method() == "HEAD":
            redirected.method = "HEAD"
        return redirected


def _build_ssl_context():
    """Prefer certifi CA bundle when installed so proxy TLS works across Python builds."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def build_http_opener(url):
    redirect_handler = _PreserveHeadRedirectHandler()
    https_handler = urllib.request.HTTPSHandler(context=_build_ssl_context())
    if should_use_system_proxy(url):
        return urllib.request.build_opener(urllib.request.ProxyHandler(), redirect_handler, https_handler)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), redirect_handler, https_handler)


def read_build_props(repo_root=REPO_ROOT):
    props_path = Path(repo_root) / "Directory.Build.props"
    if not props_path.is_file():
        raise FileNotFoundError(f"Directory.Build.props not found: {props_path}")
    text = props_path.read_text(encoding="utf-8")
    out = {}
    for tag, key in (
        ("VersionNumber", "version_number"),
        ("BetaNumber", "beta_number"),
        ("PatchNumber", "patch_number"),
    ):
        m = re.search(rf"<{tag}>(.*?)</{tag}>", text)
        out[key] = m.group(1).strip() if m else ""
    ver = out["version_number"]
    beta = out["beta_number"]
    out["informational_version"] = f"{ver}-beta{beta}" if beta else ver
    out["tag"] = f"v{out['informational_version']}"
    return out


def validate_changelog(text):
    """Validate LumiTracker's 3-language changelog separator contract (2 lines of '----------')."""
    raw = str(text or "").replace("\r\n", "\n").strip()
    if not raw:
        return {"ok": False, "sections": 0, "separator_count": 0, "errors": ["尚未填写更新日志。"]}
    sep_count = len(re.findall(r"(?m)^----------\s*$", raw))
    sections = [part.strip() for part in re.split(r"(?m)^----------\s*$", raw)]
    errors = []
    if sep_count != 2:
        errors.append(f"更新日志须包含恰好 2 条独立分隔线 '----------'（依次为简体中文 / 英语 / 日语），当前检测到 {sep_count} 条。")
    if any(not s for s in sections):
        errors.append("更新日志存在空白语种段落，请补全简体中文、英语与日语三段内容。")
    return {"ok": not errors, "sections": len(sections), "separator_count": sep_count, "errors": errors}


def _file_md5(path):
    h = hashlib.md5()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_publish_artifacts(publish_dir, props, skip_checksum=False):
    """Inspect publish_dir and verify Package-{Patch,Assets,Python} ZIP/TXT checksum & size parity."""
    publish_dir = Path(publish_dir).resolve()
    if not publish_dir.is_dir():
        raise FileNotFoundError(f"未找到发布打包目录：{publish_dir}")

    zips = {}
    txts = {}
    for entry in sorted(publish_dir.iterdir()):
        if not entry.is_file():
            continue
        mz = ZIP_RE.match(entry.name)
        if mz:
            zips.setdefault(mz.group(1), []).append((entry, mz.group(2)))
        mt = TXT_RE.match(entry.name)
        if mt:
            txts.setdefault(mt.group(1), []).append((entry, mt.group(2), int(mt.group(3)), mt.group(4)))

    errors = []
    packages = []
    for kind in PACKAGE_KINDS:
        z_list = zips.get(kind, [])
        t_list = txts.get(kind, [])
        if len(z_list) != 1:
            errors.append(f"发布目录中应恰好存在 1 个 Package-{kind}-<id>.zip，当前找到 {len(z_list)} 个（请先执行 Release 打包）。")
            continue
        if len(t_list) != 1:
            errors.append(f"发布目录中应恰好存在 1 个 Package-{kind}-<id>-<size>-<md5>.txt，当前找到 {len(t_list)} 个。")
            continue
        zip_path, zip_id = z_list[0]
        txt_path, txt_id, expected_size, expected_md5 = t_list[0]
        if zip_id != txt_id:
            errors.append(f"Package-{kind} 标识不一致：zip={zip_id}，txt={txt_id}。")
        actual_size = zip_path.stat().st_size
        if actual_size != expected_size:
            errors.append(f"Package-{kind} 体积不一致：zip={actual_size}，txt={expected_size}。")
        actual_md5 = expected_md5 if skip_checksum else _file_md5(zip_path)
        if actual_md5 != expected_md5:
            errors.append(f"Package-{kind} MD5 校验不一致：zip={actual_md5}，txt={expected_md5}。")
        packages.append({
            "kind": kind,
            "package_id": zip_id,
            "zip_path": str(zip_path),
            "zip_name": zip_path.name,
            "zip_size": actual_size,
            "zip_md5": actual_md5,
            "txt_path": str(txt_path),
            "txt_name": txt_path.name,
        })

    ver = props["informational_version"]
    full_7z = publish_dir / f"LumiTracker_v{ver}.7z"
    setup_exe = publish_dir / f"LumiTracker_v{ver}_Setup.exe"
    full_assets = []
    for candidate in (full_7z, setup_exe):
        if candidate.is_file():
            full_assets.append({"path": str(candidate), "name": candidate.name, "size": candidate.stat().st_size})

    patch_num = int(props.get("patch_number") or "0")
    extra_gitee = []
    if patch_num > 0:
        patch_md = publish_dir / f"Patch{patch_num}.md"
        if not patch_md.is_file():
            errors.append(f"PatchNumber={patch_num} 需要在发布目录中提供热修说明文件 {patch_md.name}。")
        elif not patch_md.read_text(encoding="utf-8").strip():
            errors.append(f"热修说明文件 {patch_md.name} 内容不能为空。")
        else:
            extra_gitee.append({"path": str(patch_md), "name": patch_md.name, "size": patch_md.stat().st_size})

    return {
        "publish_dir": str(publish_dir),
        "version": ver,
        "tag": props["tag"],
        "packages": packages,
        "full_assets": full_assets,
        "extra_gitee_assets": extra_gitee,
        "errors": errors,
    }


def load_tokens(
    tokens_file=None,
    credentials_file=None,
    repo_root=REPO_ROOT,
    enable_git_fallback=True,
    git_probe_fn=None,
):
    resolved = resolve_all_credentials(
        repo_root=repo_root,
        credentials_file=credentials_file,
        legacy_tokens_file=tokens_file,
        enable_git_fallback=enable_git_fallback,
        git_probe_fn=git_probe_fn,
    )
    return {
        "github_token": resolved["GITHUB_TOKEN"]["value"],
        "gitee_token": resolved["GITEE_TOKEN"]["value"],
        "github_source": resolved["GITHUB_TOKEN"]["source"],
        "gitee_source": resolved["GITEE_TOKEN"]["source"],
    }


def _default_http(method, url, headers=None, body=None, timeout=60):
    opener = build_http_opener(url)
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, dict(resp.headers.items()), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp else b""
        return exc.code, dict(exc.headers.items()), raw


def _http_with_retry(http_fn, method, url, headers=None, body=None, timeout=60, retries=3, sleep_fn=time.sleep):
    last_exc = None
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            status, resp_headers, raw = http_fn(method, url, headers=headers, body=body, timeout=timeout)
            if status in TRANSIENT_HTTP_CODES and attempt + 1 < attempts:
                sleep_fn(1.0 * (attempt + 1))
                continue
            return status, resp_headers, raw
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                sleep_fn(1.0 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {method} {url} failed after {attempts} attempts: {exc}") from exc
    raise RuntimeError(f"HTTP {method} {url} failed: {last_exc}")


def _gh_headers(token, content_type="application/json"):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "LumiTracker-Release-Publisher/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _encode_multipart(field_name, filename, file_bytes, fields=None):
    boundary = "----LumiTrackerBoundary7MA4YWxkTrZu0gW"
    parts = []
    for k, v in (fields or {}).items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


APP_VERSION_SEG_RE = re.compile(r"^(beta|patch)(\d+)$", re.IGNORECASE)
PATCH_MD_RE = re.compile(r"^Patch(\d+)\.md$", re.IGNORECASE)


def parse_app_version(version_text, patch_override=None):
    """Mirror src/LumiTracker.Config/Version.cs AppVersion parsing and 32-bit comparison key."""
    raw = str(version_text or "").strip()
    if raw.lower().startswith("v"):
        raw = raw[1:]
    segments = [seg for seg in raw.split("-") if seg]
    if not segments:
        raise ValueError("Empty version string")
    core = segments[0].split(".")
    if not (1 <= len(core) <= 3):
        raise ValueError(f"Invalid core version format: {version_text}")
    vals = []
    for part in core:
        if not part.isdigit():
            raise ValueError(f"Invalid numeric version component: {version_text}")
        vals.append(int(part))
    major = vals[0]
    minor = vals[1] if len(vals) >= 2 else 0
    build = vals[2] if len(vals) >= 3 else 0
    beta = 0
    patch = 0
    has_beta = False
    has_patch = False
    for seg in segments[1:]:
        m = APP_VERSION_SEG_RE.fullmatch(seg)
        if not m:
            raise ValueError(f"Invalid version suffix: {seg}")
        kind, num = m.group(1).lower(), int(m.group(2))
        if kind == "beta":
            if has_beta:
                raise ValueError("Multiple Beta components")
            beta = num
            has_beta = True
        else:
            if has_patch:
                raise ValueError("Multiple Patch components")
            patch = num
            has_patch = True
    if patch_override is not None:
        patch = int(patch_override)
    if not (0 <= major <= 7 and 0 <= minor <= 31 and 0 <= build <= 255 and 0 <= beta <= 255 and 0 <= patch <= 255):
        raise ValueError(f"Version component out of AppVersion bit range: {version_text}")
    # Exact 32-bit packing from Version.cs: beta=0 maps to 0xFF (higher than any BetaN).
    packed = (
        ((major & 0x7) << 29)
        | ((minor & 0x1F) << 24)
        | ((build & 0xFF) << 16)
        | (((beta - 1) & 0xFF) << 8)
        | (patch & 0xFF)
    )
    beta_str = f"-Beta{beta}" if beta > 0 else ""
    patch_str = f"-Patch{patch}" if patch > 0 else ""
    return {
        "major": major,
        "minor": minor,
        "build": build,
        "beta": beta,
        "patch": patch,
        "packed": packed,
        "info_name": f"{major}.{minor}.{build}{beta_str}",
        "full_name": f"v{major}.{minor}.{build}{beta_str}{patch_str}",
    }


def _extract_release_max_patch(release_obj):
    patch = 0
    for asset in (release_obj.get("assets") or []):
        m = PATCH_MD_RE.fullmatch(str(asset.get("name") or "").strip())
        if m:
            patch = max(patch, int(m.group(1)))
    return patch


def check_remote_latest_version(channel, props, http_fn=_default_http, gitee_token="", timeout=6):
    """Compare local Directory.Build.props AppVersion against latest remote Gitee release(s)."""
    local_patch = int(props.get("patch_number") or "0")
    local_ver = parse_app_version(props.get("tag") or props.get("informational_version"), patch_override=local_patch)
    repos = [CHANNEL_CONFIG["stable"]["gitee_repo"]]
    if channel == "beta":
        repos.append(CHANNEL_CONFIG["beta"]["gitee_repo"])

    latest_remote = None
    latest_repo = ""
    warnings = []
    for repo in repos:
        url = f"https://gitee.com/api/v5/repos/{repo}/releases/latest"
        if gitee_token:
            url += "?" + urllib.parse.urlencode({"access_token": gitee_token})
        try:
            status, _, raw = http_fn(
                "GET", url, headers={"User-Agent": "LumiTracker-Release-Publisher/1.0"}, timeout=timeout
            )
        except Exception as exc:
            warnings.append(f"无法连接 Gitee ({repo}) 校验远端最新版本：{exc}")
            continue
        if status == 404:
            continue
        if status != 200:
            warnings.append(f"Gitee ({repo}) 返回 HTTP {status}，未能校验远端最新版本。")
            continue
        try:
            data = json.loads(raw.decode("utf-8"))
            tag = str(data.get("tag_name") or "").strip()
            if not tag:
                continue
            remote_ver = parse_app_version(tag, patch_override=_extract_release_max_patch(data))
            if latest_remote is None or remote_ver["packed"] > latest_remote["packed"]:
                latest_remote = remote_ver
                latest_repo = repo
        except Exception as exc:
            warnings.append(f"解析远端版本号 ({repo}) 失败：{exc}")

    if latest_remote is not None and local_ver["packed"] <= latest_remote["packed"]:
        return {
            "ok": False,
            "local": local_ver["full_name"],
            "remote_latest": latest_remote["full_name"],
            "remote_repo": latest_repo,
            "error": (
                f"当前版本 {local_ver['full_name']} 不大于线上最新版本 {latest_remote['full_name']}"
                f"（{latest_repo}），请先提高记牌器版本号（或递增 Beta / Patch）后再发布。"
            ),
            "warnings": warnings,
        }
    return {
        "ok": True,
        "local": local_ver["full_name"],
        "remote_latest": latest_remote["full_name"] if latest_remote else "",
        "remote_repo": latest_repo,
        "error": "",
        "warnings": warnings,
    }


def plan_release(
    publish_dir,
    channel="stable",
    changelog_text="",
    repo_root=REPO_ROOT,
    patch_only=False,
    skip_checksum=False,
    check_remote_version=False,
    http_fn=_default_http,
    gitee_token="",
    scan_ghproxy=False,
    ghproxy_scan_fn=None,
    github_target_commitish=None,
    target_commitish=None,
    sync_git=False,
    cards_dir=None,
    git_inspect_fn=None,
):
    if channel not in CHANNEL_CONFIG:
        raise ValueError(f"Unsupported channel: {channel}")
    cfg = CHANNEL_CONFIG[channel]
    props = read_build_props(repo_root)
    if channel == "beta" and not props.get("beta_number"):
        channel_warning = "当前为内测版渠道（beta），但 Directory.Build.props 中的 BetaNumber 为空。"
    elif channel == "stable" and props.get("beta_number"):
        channel_warning = f"当前为正式版渠道（stable），但 Directory.Build.props 中 BetaNumber={props['beta_number']} 非空。"
    else:
        channel_warning = ""

    artifacts = inspect_publish_artifacts(publish_dir, props, skip_checksum=skip_checksum)
    cl_check = validate_changelog(changelog_text) if changelog_text.strip() else {
        "ok": False, "sections": 0, "separator_count": 0,
        "errors": ["尚未填写更新日志（请先填写三语更新说明）。"],
    }

    steps = []
    # Step 1: GitHub Packages / Packages-Beta ZIP upload
    for pkg in artifacts["packages"]:
        steps.append({
            "order": 1,
            "stage": "github_packages_upload",
            "target": f"github:{cfg['github_repo']}@{cfg['github_packages_tag']}",
            "asset": pkg["zip_name"],
            "size": pkg["zip_size"],
            "md5": pkg["zip_md5"],
            "path": pkg["zip_path"],
            "download_url": (
                f"https://github.com/{cfg['github_repo']}/releases/download/"
                f"{cfg['github_packages_tag']}/{pkg['zip_name']}"
            ),
        })
    # Step 2: GitHub ZIP HEAD reachability + DownloadTest probe verification
    for pkg in artifacts["packages"]:
        steps.append({
            "order": 2,
            "stage": "github_packages_head_verify",
            "url": (
                f"https://github.com/{cfg['github_repo']}/releases/download/"
                f"{cfg['github_packages_tag']}/{pkg['zip_name']}"
            ),
            "asset": pkg["zip_name"],
        })
    steps.append({
        "order": 2,
        "stage": "github_download_test_verify",
        "url": (
            f"https://github.com/{cfg['github_repo']}/releases/download/"
            f"{cfg['github_packages_tag']}/DownloadTest"
        ),
        "asset": "DownloadTest",
    })
    gh_commitish = (github_target_commitish or "").strip() or None
    gt_commitish = (target_commitish or "").strip() or None
    next_order = 3

    # Step 3 (stable only): GitHub version release v<ver> + full 7z/Setup.exe.
    # Beta updates exclusively via GitHub Packages-Beta + Gitee LumiTracker-Beta metadata.
    if cfg.get("publish_github_version_release", True):
        steps.append({
            "order": next_order,
            "stage": "github_version_release",
            "target": f"github:{cfg['github_repo']}@{props['tag']}",
            "target_commitish": gh_commitish,
            "prerelease": cfg["prerelease"],
            "assets": [] if patch_only else artifacts["full_assets"],
        })
        next_order += 1

    # Gitee metadata release v<ver> + 3 .txt metadata files (prerelease=False so /releases/latest sees it).
    gitee_assets = [
        {"path": p["txt_path"], "name": p["txt_name"], "size": Path(p["txt_path"]).stat().st_size}
        for p in artifacts["packages"]
    ] + artifacts["extra_gitee_assets"]
    steps.append({
        "order": next_order,
        "stage": "gitee_metadata_release",
        "target": f"gitee:{cfg['gitee_repo']}@{props['tag']}",
        "target_commitish": gt_commitish,
        "prerelease": cfg.get("gitee_prerelease", False),
        "assets": gitee_assets,
    })
    next_order += 1

    # Post-cutover cleanup: remove superseded Package-{Patch,Assets,Python}-*.zip from Packages(-Beta),
    # keeping current ZIPs and DownloadTest intact for zero-downtime upgrades.
    steps.append({
        "order": next_order,
        "stage": "github_packages_prune_old",
        "target": f"github:{cfg['github_repo']}@{cfg['github_packages_tag']}",
        "keep_assets": [p["zip_name"] for p in artifacts["packages"]],
    })
    next_order += 1

    warnings = [w for w in (channel_warning,) if w]
    if cfg.get("publish_github_version_release", True) and not patch_only and len(artifacts["full_assets"]) < 2:
        warnings.append(
            f"发布目录中缺少全量便携包/安装包（LumiTracker_v{props['informational_version']}.7z / "
            "_Setup.exe）；若仅发布热修补丁属正常现象，否则请先执行「打包完整安装包」。"
        )
    staged_root = Path(publish_dir) / "LumiTracker"
    if staged_root.is_dir():
        app_dirs = sorted(p.name for p in staged_root.glob("LumiTrackerApp-*") if p.is_dir())
        expected_app_dir = f"LumiTrackerApp-{props['informational_version']}"
        if app_dirs and expected_app_dir not in app_dirs:
            warnings.append(
                f"暂存目录 publish/LumiTracker 中的程序目录（{', '.join(app_dirs)}）与当前版本号 "
                f"{props['informational_version']} 不一致，请重新打包。"
            )
    errors = list(artifacts["errors"])
    if not cl_check["ok"]:
        errors.extend(cl_check["errors"])

    remote_version_check = None
    if check_remote_version:
        remote_version_check = check_remote_latest_version(
            channel, props, http_fn=http_fn, gitee_token=gitee_token
        )
        warnings.extend(remote_version_check.get("warnings") or [])
        if not remote_version_check.get("ok") and remote_version_check.get("error"):
            errors.append(remote_version_check["error"])

    ghproxy_plan = None
    if scan_ghproxy:
        scan_fn = ghproxy_scan_fn or plan_ghproxy_sync
        try:
            ghproxy_plan = scan_fn()
            warnings.extend(ghproxy_plan.get("warnings") or [])
            if ghproxy_plan.get("changed") and not ghproxy_plan.get("skip_update"):
                steps.append({
                    "order": next_order,
                    "stage": "gitee_ghproxy_sync",
                    "target": (
                        f"gitee:{ghproxy_plan.get('target_repo')}@"
                        f"{ghproxy_plan.get('target_branch')}:{ghproxy_plan.get('target_path')}"
                    ),
                    "selected_mirrors": list(ghproxy_plan.get("selected_mirrors") or []),
                    "current_mirrors": list(ghproxy_plan.get("current_mirrors") or []),
                })
        except Exception as exc:
            warnings.append(f"公共 GitHub 镜像探测失败（不影响本次发布）：{exc}")

    git_plan = None
    if sync_git:
        git_tag = resolve_git_tag(props)
        inspect_fn = git_inspect_fn or inspect_git_release_state
        git_plan = inspect_fn(repo_root, git_tag, cards_dir=cards_dir)
        warnings.extend(git_plan.get("warnings") or [])
        errors.extend(git_plan.get("errors") or [])
        steps.insert(0, {
            "order": 0,
            "stage": "git_release_sync",
            "target": f"git:{git_tag}",
            "git_tag": git_tag,
            "repo_root": str(Path(repo_root).resolve()),
            "cards_dir": str(Path(cards_dir).resolve()) if cards_dir is not None else None,
            "actions": list(git_plan.get("actions") or []),
        })

    return {
        "ok": not errors,
        "channel": channel,
        "config": cfg,
        "props": props,
        "artifacts": artifacts,
        "changelog_check": cl_check,
        "remote_version_check": remote_version_check,
        "ghproxy_plan": ghproxy_plan,
        "git_plan": git_plan,
        "warnings": warnings,
        "errors": errors,
        "ordered_steps": steps,
    }


def _github_get_or_create_release(
    repo,
    tag,
    body_text,
    prerelease,
    token,
    http_fn,
    target_commitish=None,
    sleep_fn=time.sleep,
):
    url = f"https://api.github.com/repos/{repo}/releases/tags/{urllib.parse.quote(tag)}"
    status, _, raw = _http_with_retry(http_fn, "GET", url, headers=_gh_headers(token), sleep_fn=sleep_fn)
    if status == 200:
        return json.loads(raw.decode("utf-8"))
    if status != 404:
        raise RuntimeError(f"GitHub GET release {tag} failed ({status}): {raw[:200]!r}")
    create_url = f"https://api.github.com/repos/{repo}/releases"
    payload_obj = {
        "tag_name": tag,
        "name": tag,
        "body": body_text,
        "draft": False,
        "prerelease": prerelease,
    }
    commitish = (target_commitish or "").strip()
    if commitish:
        payload_obj["target_commitish"] = commitish
    payload = json.dumps(payload_obj).encode("utf-8")
    status, _, raw = _http_with_retry(
        http_fn, "POST", create_url, headers=_gh_headers(token), body=payload, sleep_fn=sleep_fn
    )
    if status not in (200, 201):
        raise RuntimeError(f"GitHub POST release {tag} failed ({status}): {raw[:200]!r}")
    return json.loads(raw.decode("utf-8"))


def _github_delete_asset(repo, asset_id, token, http_fn, sleep_fn=time.sleep):
    del_url = f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}"
    status, _, raw = _http_with_retry(http_fn, "DELETE", del_url, headers=_gh_headers(token), sleep_fn=sleep_fn)
    if status not in (200, 204, 404):
        raise RuntimeError(f"GitHub DELETE asset {asset_id} failed ({status}): {raw[:200]!r}")


def _github_upload_asset(
    repo,
    release_obj,
    file_path,
    token,
    http_fn,
    replace_if_different=False,
    sleep_fn=time.sleep,
):
    file_path = Path(file_path)
    existing = {a["name"]: a for a in (release_obj.get("assets") or [])}
    size = file_path.stat().st_size
    if file_path.name in existing:
        remote = existing[file_path.name]
        state = str(remote.get("state") or "uploaded").lower()
        remote_size = int(remote.get("size", -1))
        if state == "starter":
            # Broken interrupted upload left by GitHub; clean up before retrying.
            if remote.get("id") is not None:
                _github_delete_asset(repo, remote["id"], token, http_fn, sleep_fn=sleep_fn)
        elif remote_size == size:
            return {"uploaded": False, "skipped": True, "name": file_path.name}
        elif replace_if_different and remote.get("id") is not None:
            _github_delete_asset(repo, remote["id"], token, http_fn, sleep_fn=sleep_fn)
        else:
            raise RuntimeError(
                f"GitHub asset conflict for {file_path.name}: remote size={remote_size} "
                f"!= local size={size} (state={state})."
            )
    upload_base = release_obj["upload_url"].split("{", 1)[0]
    upload_url = f"{upload_base}?name={urllib.parse.quote(file_path.name)}"
    headers = _gh_headers(token, content_type="application/octet-stream")
    status, _, raw = _http_with_retry(
        http_fn, "POST", upload_url, headers=headers, body=file_path.read_bytes(), timeout=600, sleep_fn=sleep_fn
    )
    if status not in (200, 201):
        raise RuntimeError(f"GitHub upload {file_path.name} failed ({status}): {raw[:200]!r}")
    return {"uploaded": True, "skipped": False, "name": file_path.name}


def _gitee_detect_default_branch(repo, token, http_fn, sleep_fn=time.sleep):
    url = f"https://gitee.com/api/v5/repos/{repo}?access_token={urllib.parse.quote(token)}"
    status, _, raw = _http_with_retry(http_fn, "GET", url, sleep_fn=sleep_fn)
    if status == 200:
        try:
            data = json.loads(raw.decode("utf-8"))
            branch = str(data.get("default_branch") or "").strip()
            if branch:
                return branch
        except ValueError:
            pass
    return "master"


def _gitee_get_or_create_release(
    repo,
    tag,
    body_text,
    prerelease,
    token,
    http_fn,
    target_commitish=None,
    sleep_fn=time.sleep,
):
    get_url = (
        f"https://gitee.com/api/v5/repos/{repo}/releases/tags/{urllib.parse.quote(tag)}"
        f"?access_token={urllib.parse.quote(token)}"
    )
    status, _, raw = _http_with_retry(http_fn, "GET", get_url, sleep_fn=sleep_fn)
    if status == 200:
        rel = json.loads(raw.decode("utf-8"))
        if isinstance(rel, dict) and rel.get("id") is not None:
            rel["_reused"] = True
            return rel
    elif status == 401:
        raise RuntimeError(
            "Gitee API 鉴权失败（HTTP 401）。Gitee Releases 接口需要配置具备 projects 权限的私人令牌（PAT），而非普通 Git 密码。"
        )
    elif status != 404:
        raise RuntimeError(f"Gitee GET release {tag} failed ({status}): {raw[:200]!r}")

    branch = (target_commitish or "").strip() or _gitee_detect_default_branch(repo, token, http_fn, sleep_fn=sleep_fn)
    create_url = f"https://gitee.com/api/v5/repos/{repo}/releases"
    gt_payload = json.dumps({
        "access_token": token,
        "tag_name": tag,
        "name": tag,
        "body": body_text,
        "prerelease": prerelease,
        "target_commitish": branch,
    }).encode("utf-8")
    status, _, raw = _http_with_retry(
        http_fn, "POST", create_url, headers={"Content-Type": "application/json"}, body=gt_payload, sleep_fn=sleep_fn
    )
    if status == 401:
        raise RuntimeError(
            "Gitee API 鉴权失败（HTTP 401）。请在 Card Studio 右上角 ⚙ 设置中配置有效的 Gitee 私人令牌（PAT）。"
        )
    if status not in (200, 201):
        raise RuntimeError(f"Gitee POST release {tag} failed ({status}): {raw[:200]!r}")
    rel = json.loads(raw.decode("utf-8"))
    rel["_reused"] = False
    return rel


def _gitee_existing_attachment_names(repo, release_id, token, http_fn, release_obj=None, sleep_fn=time.sleep):
    names = set()
    for item in (release_obj or {}).get("assets") or []:
        if isinstance(item, dict) and item.get("name"):
            names.add(str(item["name"]))
    list_url = (
        f"https://gitee.com/api/v5/repos/{repo}/releases/{release_id}/attach_files"
        f"?access_token={urllib.parse.quote(token)}"
    )
    status, _, raw = _http_with_retry(http_fn, "GET", list_url, sleep_fn=sleep_fn)
    if status == 200:
        try:
            items = json.loads(raw.decode("utf-8"))
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and item.get("name"):
                        names.add(str(item["name"]))
        except ValueError:
            pass
    return names


def execute_release(
    plan,
    changelog_text,
    tokens,
    http_fn=_default_http,
    log_cb=None,
    target_commitish=None,
    github_target_commitish=None,
    replace_full_assets=False,
    strict_download_test=False,
    sleep_fn=time.sleep,
    sync_ghproxy=False,
    ghproxy_scan_fn=None,
    ghproxy_sync_fn=None,
    sync_git=False,
    repo_root=None,
    cards_dir=None,
    git_sync_fn=None,
):
    """Execute a validated release plan in strict Git -> GitHub Packages -> HEAD -> Release -> Gitee order."""
    log = log_cb or (lambda msg: None)
    if not plan.get("ok"):
        raise ValueError("发布计划校验未通过：" + "；".join(plan.get("errors") or []))
    cl_check = validate_changelog(changelog_text)
    if not cl_check["ok"]:
        raise ValueError("三语更新日志格式无效：" + "；".join(cl_check["errors"]))
    gh_token = (tokens or {}).get("github_token", "").strip()
    gt_token = (tokens or {}).get("gitee_token", "").strip()
    if not gh_token or not gt_token:
        raise ValueError("正式上传发布需要同时配置 GITHUB_TOKEN 与 GITEE_TOKEN。")

    cfg = plan["config"]
    props = plan["props"]
    executed = []
    runtime_warnings = []

    total_stages = 5 if any(s["stage"] == "github_version_release" for s in plan["ordered_steps"]) else 4
    git_result = None
    git_step = next((s for s in plan["ordered_steps"] if s["stage"] == "git_release_sync"), None)
    if sync_git or git_step is not None:
        git_tag = (git_step or {}).get("git_tag") or resolve_git_tag(props)
        git_repo = repo_root or (git_step or {}).get("repo_root") or REPO_ROOT
        git_cards = cards_dir if cards_dir is not None else (git_step or {}).get("cards_dir")
        log(f"[0/{total_stages}] Syncing Git branches & tag {git_tag}...")
        sync_fn = git_sync_fn or sync_git_release
        git_result = sync_fn(git_repo, git_tag, tokens=tokens, cards_dir=git_cards, log_cb=log)
        executed.append({"stage": "git_release_sync", **git_result})

    # 1. GitHub Packages / Packages-Beta ZIP upload
    stage_idx = 1
    log(f"[{stage_idx}/{total_stages}] Syncing package ZIPs to GitHub {cfg['github_repo']}@{cfg['github_packages_tag']}...")
    pkg_rel = _github_get_or_create_release(
        cfg["github_repo"], cfg["github_packages_tag"],
        f"LumiTracker {plan['channel']} packages", False, gh_token, http_fn, sleep_fn=sleep_fn,
    )
    for step in [s for s in plan["ordered_steps"] if s["stage"] == "github_packages_upload"]:
        res = _github_upload_asset(
            cfg["github_repo"], pkg_rel, step["path"], gh_token, http_fn,
            replace_if_different=False, sleep_fn=sleep_fn,
        )
        executed.append({"stage": "github_packages_upload", **res})
        log(f"  {step['asset']}: {'skipped (already exists)' if res['skipped'] else 'uploaded'}")

    # 2. Verify GitHub ZIP HTTP HEAD reachability + DownloadTest probe before touching Gitee
    stage_idx += 1
    log(f"[{stage_idx}/{total_stages}] Verifying GitHub ZIP HTTP HEAD reachability...")
    for step in [s for s in plan["ordered_steps"] if s["stage"] == "github_packages_head_verify"]:
        status, _, _ = _http_with_retry(
            http_fn, "HEAD", step["url"],
            headers={"User-Agent": "LumiTracker-Release-Publisher/1.0"}, sleep_fn=sleep_fn,
        )
        if status not in (200, 301, 302, 307, 308):
            raise RuntimeError(f"GitHub HEAD check failed for {step['url']} (HTTP {status}). Aborting before Gitee!")
        executed.append({"stage": "github_packages_head_verify", "asset": step["asset"], "status": status})
        log(f"  HEAD {step['asset']}: HTTP {status} OK")

    for step in [s for s in plan["ordered_steps"] if s["stage"] == "github_download_test_verify"]:
        status, _, _ = _http_with_retry(
            http_fn, "HEAD", step["url"],
            headers={"User-Agent": "LumiTracker-Release-Publisher/1.0"}, sleep_fn=sleep_fn,
        )
        ok_probe = status in (200, 301, 302, 307, 308)
        executed.append({"stage": "github_download_test_verify", "asset": step["asset"], "status": status, "ok": ok_probe})
        if ok_probe:
            log(f"  HEAD DownloadTest: HTTP {status} OK")
        else:
            msg = (
                f"未能访问 DownloadTest 探测文件（{step['url']}，HTTP {status}）；"
                "客户端镜像测速将回退为直连下载。"
            )
            if strict_download_test:
                raise RuntimeError(msg)
            runtime_warnings.append(msg)
            log(f"  [WARN] {msg}")

    # 3 (stable only). GitHub version release + full .7z / Setup.exe
    gh_step = next((s for s in plan["ordered_steps"] if s["stage"] == "github_version_release"), None)
    if gh_step is not None:
        stage_idx += 1
        gh_commitish = (github_target_commitish or "").strip() or gh_step.get("target_commitish")
        commitish_suffix = f" (target_commitish={gh_commitish})" if gh_commitish else ""
        log(f"[{stage_idx}/{total_stages}] Creating/updating GitHub release {cfg['github_repo']}@{props['tag']}{commitish_suffix}...")
        gh_rel = _github_get_or_create_release(
            cfg["github_repo"], props["tag"], changelog_text, cfg["prerelease"], gh_token, http_fn,
            target_commitish=gh_commitish, sleep_fn=sleep_fn,
        )
        for asset in gh_step["assets"]:
            res = _github_upload_asset(
                cfg["github_repo"], gh_rel, asset["path"], gh_token, http_fn,
                replace_if_different=replace_full_assets, sleep_fn=sleep_fn,
            )
            executed.append({"stage": "github_version_release", **res})
            log(f"  {asset['name']}: {'skipped' if res['skipped'] else 'uploaded'}")

    # 4. Gitee metadata release + 3 .txt files (+ optional PatchN.md), prerelease=False for /releases/latest
    stage_idx += 1
    gt_step = next(s for s in plan["ordered_steps"] if s["stage"] == "gitee_metadata_release")
    gt_commitish = (target_commitish or "").strip() or gt_step.get("target_commitish")
    gt_suffix = f", target_commitish={gt_commitish}" if gt_commitish else ""
    log(f"[{stage_idx}/{total_stages}] Creating/updating Gitee release {cfg['gitee_repo']}@{props['tag']} (direct, no proxy{gt_suffix})...")
    gt_rel = _gitee_get_or_create_release(
        cfg["gitee_repo"], props["tag"], changelog_text, cfg.get("gitee_prerelease", False),
        gt_token, http_fn, target_commitish=gt_commitish, sleep_fn=sleep_fn,
    )
    gt_rel_id = gt_rel["id"]
    if gt_rel.get("_reused"):
        log(f"  Reusing existing Gitee release id={gt_rel_id} for {props['tag']}")
    existing_gt_names = _gitee_existing_attachment_names(
        cfg["gitee_repo"], gt_rel_id, gt_token, http_fn, release_obj=gt_rel, sleep_fn=sleep_fn,
    )

    for asset in gt_step["assets"]:
        if asset["name"] in existing_gt_names:
            executed.append({"stage": "gitee_metadata_release", "name": asset["name"], "uploaded": False, "skipped": True})
            log(f"  {asset['name']}: skipped (already attached)")
            continue
        attach_url = f"https://gitee.com/api/v5/repos/{cfg['gitee_repo']}/releases/{gt_rel_id}/attach_files"
        ctype, multipart_body = _encode_multipart(
            "file", asset["name"], Path(asset["path"]).read_bytes(), fields={"access_token": gt_token}
        )
        status, _, raw = _http_with_retry(
            http_fn, "POST", attach_url, headers={"Content-Type": ctype}, body=multipart_body, sleep_fn=sleep_fn
        )
        if status not in (200, 201):
            raise RuntimeError(f"Gitee attach {asset['name']} failed ({status}): {raw[:200]!r}")
        executed.append({"stage": "gitee_metadata_release", "name": asset["name"], "uploaded": True, "skipped": False})
        log(f"  attached {asset['name']}")

    # 5. Post-cutover cleanup: delete superseded Package-{Patch,Assets,Python}-*.zip from Packages(-Beta).
    # Runs strictly AFTER Gitee metadata is live so active upgrades never observe 404s; never deletes DownloadTest.
    prune_step = next((s for s in plan["ordered_steps"] if s["stage"] == "github_packages_prune_old"), None)
    if prune_step is not None:
        stage_idx += 1
        keep_names = set(prune_step.get("keep_assets") or [])
        stale_assets = [
            a for a in (pkg_rel.get("assets") or [])
            if a.get("id") is not None
            and ZIP_RE.match(str(a.get("name") or ""))
            and str(a.get("name") or "") not in keep_names
        ]
        log(f"[{stage_idx}/{total_stages}] Pruning {len(stale_assets)} superseded package ZIP(s) on GitHub {cfg['github_packages_tag']}...")
        for asset in stale_assets:
            try:
                _github_delete_asset(cfg["github_repo"], asset["id"], gh_token, http_fn, sleep_fn=sleep_fn)
                executed.append({"stage": "github_packages_prune_old", "name": asset["name"], "deleted": True})
                log(f"  deleted old {asset['name']}")
            except Exception as exc:
                msg = f"清理旧包 {asset['name']} 失败（新版本已发布成功，可手动删除）：{exc}"
                runtime_warnings.append(msg)
                executed.append({"stage": "github_packages_prune_old", "name": asset["name"], "deleted": False, "error": str(exc)})
                log(f"  [WARN] {msg}")

    ghproxy_result = None
    if sync_ghproxy:
        log("[ghproxy] Scanning public GitHub mirrors and syncing Gitee ghproxy.txt...")
        try:
            gh_plan = plan.get("ghproxy_plan")
            if gh_plan is None:
                scan_fn = ghproxy_scan_fn or plan_ghproxy_sync
                gh_plan = scan_fn()
            runtime_warnings.extend(gh_plan.get("warnings") or [])
            sync_fn = ghproxy_sync_fn or execute_ghproxy_sync
            ghproxy_result = sync_fn(gh_plan, gt_token)
            executed.append({"stage": "gitee_ghproxy_sync", **ghproxy_result})
            if ghproxy_result.get("updated"):
                log(
                    f"  ghproxy.txt updated ({len(ghproxy_result.get('selected_mirrors') or [])} mirrors, "
                    f"commit={str(ghproxy_result.get('commit_sha') or '')[:10]})"
                )
            else:
                log(f"  ghproxy.txt skipped ({ghproxy_result.get('reason', 'unchanged')})")
        except Exception as exc:
            # Mirror refresh is non-fatal after the version release has already published.
            safe_err = str(exc).replace(gt_token, "***") if gt_token else str(exc)
            msg = f"同步 Gitee ghproxy.txt 失败（版本发布已完成）：{safe_err}"
            runtime_warnings.append(msg)
            log(f"  [WARN] {msg}")

    out = {"ok": True, "executed": executed, "warnings": runtime_warnings}
    if git_result is not None:
        out["git_result"] = git_result
    if ghproxy_result is not None:
        out["ghproxy_result"] = ghproxy_result
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description="LumiTracker ordered GitHub + Gitee release publisher.")
    parser.add_argument("--channel", choices=("stable", "beta"), default="stable")
    parser.add_argument("--publish-dir", type=Path, default=REPO_ROOT / "publish")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--changelog-file", type=Path)
    parser.add_argument("--tokens-file", type=Path)
    parser.add_argument("--credentials-file", type=Path)
    parser.add_argument("--target-commitish", default="", help="Optional Gitee target branch (auto-detected if omitted).")
    parser.add_argument(
        "--github-target-commitish", default="",
        help="Optional GitHub target branch or commit SHA for the version release tag (defaults to repo default branch).",
    )
    parser.add_argument("--replace-full-assets", action="store_true", help="Replace mismatched .7z/Setup.exe on GitHub.")
    parser.add_argument("--strict-download-test", action="store_true", help="Fail if DownloadTest is unreachable.")
    parser.add_argument("--check-remote-version", action="store_true", help="Verify local AppVersion > latest remote Gitee release.")
    parser.add_argument("--scan-ghproxy", action="store_true", help="Scan public GitHub mirrors during dry-run (read-only).")
    parser.add_argument("--sync-ghproxy", action="store_true", help="Refresh Gitee ghproxy.txt after publishing.")
    parser.add_argument(
        "--sync-git", action="store_true",
        help="Preflight clean Git state in dry-run; fast-forward master, tag, and push GitHub & Gitee before publishing.",
    )
    parser.add_argument("--cards-dir", type=Path, default=None, help="Optional nested cards repo path for --sync-git.")
    parser.add_argument("--patch-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument("--execute", action="store_true", help="Actually publish to GitHub and Gitee (requires tokens).")
    parser.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt when --execute is set.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    changelog_text = ""
    if args.changelog_file:
        changelog_text = args.changelog_file.read_text(encoding="utf-8")

    try:
        tokens = load_tokens(
            tokens_file=args.tokens_file,
            credentials_file=args.credentials_file,
            repo_root=args.repo_root,
        )
        plan = plan_release(
            publish_dir=args.publish_dir,
            channel=args.channel,
            changelog_text=changelog_text,
            repo_root=args.repo_root,
            patch_only=args.patch_only,
            check_remote_version=args.check_remote_version,
            gitee_token=tokens.get("gitee_token", ""),
            scan_ghproxy=args.scan_ghproxy,
            github_target_commitish=args.github_target_commitish or None,
            target_commitish=args.target_commitish or None,
            sync_git=args.sync_git,
            cards_dir=args.cards_dir,
        )
        plan["dry_run"] = not args.execute
        plan["tokens_configured"] = {
            "github": bool(tokens["github_token"]),
            "gitee": bool(tokens["gitee_token"]),
            "github_source": tokens["github_source"],
            "gitee_source": tokens["gitee_source"],
        }

        if not args.execute:
            if args.json:
                print(json.dumps(plan, ensure_ascii=False, indent=2))
            else:
                print(f"Release DRY-RUN ({args.channel}) for {plan['props']['tag']}: {'OK' if plan['ok'] else 'ERRORS'}")
                for w in plan["warnings"]:
                    print(f"  [WARN] {w}")
                for e in plan["errors"]:
                    print(f"  [ERR]  {e}")
                for s in plan["ordered_steps"]:
                    label = s.get("asset") or s.get("target")
                    if s.get("target_commitish"):
                        label = f"{label} (target_commitish={s['target_commitish']})"
                    print(f"  Step {s['order']} [{s['stage']}]: {label}")
                if plan.get("git_plan"):
                    gp_git = plan["git_plan"]
                    for act in gp_git.get("actions") or []:
                        print(f"  [git] {act}")
                if plan.get("ghproxy_plan"):
                    gp = plan["ghproxy_plan"]
                    print(
                        f"  [ghproxy] healthy={gp.get('healthy_count', 0)}/{gp.get('scanned_count', 0)} "
                        f"selected={len(gp.get('selected_mirrors') or [])} changed={gp.get('changed')}"
                    )
                print(
                    "Dry-run only: read-only checks complete, zero publish writes sent."
                    if (args.check_remote_version or args.scan_ghproxy)
                    else "Dry-run only: zero network requests sent."
                )
            return 0 if plan["ok"] else 1

        if not args.yes:
            confirm = input(f"Type '{plan['props']['tag']}' to publish to {args.channel} GitHub+Gitee: ").strip()
            if confirm != plan["props"]["tag"]:
                print("Release aborted by user.", file=sys.stderr)
                return 1

        result = execute_release(
            plan,
            changelog_text,
            tokens,
            log_cb=None if args.json else print,
            target_commitish=args.target_commitish or None,
            github_target_commitish=args.github_target_commitish or None,
            replace_full_assets=args.replace_full_assets,
            strict_download_test=args.strict_download_test,
            sync_ghproxy=args.sync_ghproxy,
            sync_git=args.sync_git,
            repo_root=args.repo_root,
            cards_dir=args.cards_dir,
        )
        if args.json:
            print(json.dumps({"ok": True, "plan": plan, "result": result}, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Release failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
