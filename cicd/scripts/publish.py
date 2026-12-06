"""Ordered GitHub + Gitee release publisher (pure stdlib HTTP, --dry-run by default)."""

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

CHANNEL_CONFIG = {
    "stable": {
        "github_repo": "LumiOwO/LumiTracker",
        "github_packages_tag": "Packages",
        "gitee_repo": "LumiOwO/LumiTracker",
        "prerelease": False,
    },
    "beta": {
        "github_repo": "LumiOwO/LumiTracker",
        "github_packages_tag": "Packages-Beta",
        "gitee_repo": "LumiOwO/LumiTracker-Beta",
        "prerelease": True,
    },
}

PACKAGE_KINDS = ("Patch", "Assets", "Python")
ZIP_RE = re.compile(r"^Package-(Patch|Assets|Python)-([0-9a-f]{32})\.zip$")
TXT_RE = re.compile(r"^Package-(Patch|Assets|Python)-([0-9a-f]{32})-(\d+)-([0-9a-f]{32})\.txt$")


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
        return {"ok": False, "sections": 0, "separator_count": 0, "errors": ["Changelog is empty."]}
    sep_count = len(re.findall(r"(?m)^----------\s*$", raw))
    sections = [part.strip() for part in re.split(r"(?m)^----------\s*$", raw)]
    errors = []
    if sep_count != 2:
        errors.append(f"Expected exactly 2 '----------' separator lines (zh-HANS / en-US / ja-JP), found {sep_count}.")
    if any(not s for s in sections):
        errors.append("One or more language sections are empty.")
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
        raise FileNotFoundError(f"Publish directory not found: {publish_dir}")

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
            errors.append(f"Expected exactly 1 Package-{kind}-<id>.zip, found {len(z_list)}.")
            continue
        if len(t_list) != 1:
            errors.append(f"Expected exactly 1 Package-{kind}-<id>-<size>-<md5>.txt, found {len(t_list)}.")
            continue
        zip_path, zip_id = z_list[0]
        txt_path, txt_id, expected_size, expected_md5 = t_list[0]
        if zip_id != txt_id:
            errors.append(f"Package-{kind} id mismatch: zip={zip_id} vs txt={txt_id}.")
        actual_size = zip_path.stat().st_size
        if actual_size != expected_size:
            errors.append(f"Package-{kind} size mismatch: zip={actual_size} vs txt={expected_size}.")
        actual_md5 = expected_md5 if skip_checksum else _file_md5(zip_path)
        if actual_md5 != expected_md5:
            errors.append(f"Package-{kind} MD5 mismatch: zip={actual_md5} vs txt={expected_md5}.")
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
            errors.append(f"PatchNumber={patch_num} requires {patch_md.name} in publish directory.")
        elif not patch_md.read_text(encoding="utf-8").strip():
            errors.append(f"{patch_md.name} is empty.")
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


def load_tokens(tokens_file=None):
    gh = os.environ.get("GITHUB_TOKEN", "").strip()
    gt = os.environ.get("GITEE_TOKEN", "").strip()
    candidate = Path(tokens_file) if tokens_file else (REPO_ROOT / "agent/temp/release_tokens.json")
    if candidate.is_file():
        data = json.loads(candidate.read_text(encoding="utf-8"))
        gh = gh or str(data.get("GITHUB_TOKEN") or "").strip()
        gt = gt or str(data.get("GITEE_TOKEN") or "").strip()
    return {"github_token": gh, "gitee_token": gt}


def _default_http(method, url, headers=None, body=None, timeout=60):
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, dict(resp.headers.items()), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp else b""
        return exc.code, dict(exc.headers.items()), raw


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


def plan_release(
    publish_dir,
    channel="stable",
    changelog_text="",
    repo_root=REPO_ROOT,
    patch_only=False,
    skip_checksum=False,
):
    if channel not in CHANNEL_CONFIG:
        raise ValueError(f"Unsupported channel: {channel}")
    cfg = CHANNEL_CONFIG[channel]
    props = read_build_props(repo_root)
    if channel == "beta" and not props.get("beta_number"):
        # Allowed as warning so dry-run still reports clearly.
        channel_warning = "Beta channel selected while Directory.Build.props BetaNumber is empty."
    elif channel == "stable" and props.get("beta_number"):
        channel_warning = f"Stable channel selected while BetaNumber={props['beta_number']} is non-empty."
    else:
        channel_warning = ""

    artifacts = inspect_publish_artifacts(publish_dir, props, skip_checksum=skip_checksum)
    cl_check = validate_changelog(changelog_text) if changelog_text.strip() else {
        "ok": False, "sections": 0, "separator_count": 0,
        "errors": ["No changelog supplied (--changelog-file required for execution)."],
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
    # Step 2: GitHub ZIP HEAD reachability verification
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
    # Step 3: GitHub version release v<ver> + full 7z/Setup.exe
    steps.append({
        "order": 3,
        "stage": "github_version_release",
        "target": f"github:{cfg['github_repo']}@{props['tag']}",
        "prerelease": cfg["prerelease"],
        "assets": [] if patch_only else artifacts["full_assets"],
    })
    # Step 4 (MUST BE LAST): Gitee version release v<ver> + 3 .txt metadata files
    gitee_assets = [
        {"path": p["txt_path"], "name": p["txt_name"], "size": Path(p["txt_path"]).stat().st_size}
        for p in artifacts["packages"]
    ] + artifacts["extra_gitee_assets"]
    steps.append({
        "order": 4,
        "stage": "gitee_metadata_release",
        "target": f"gitee:{cfg['gitee_repo']}@{props['tag']}",
        "prerelease": cfg["prerelease"],
        "assets": gitee_assets,
    })

    warnings = [w for w in (channel_warning,) if w]
    if not patch_only and len(artifacts["full_assets"]) < 2:
        warnings.append(
            f"Full portable/installer assets (LumiTracker_v{props['informational_version']}.7z / "
            "_Setup.exe) are absent in publish_dir; this is normal for Patch-only packaging, "
            "or run full packaging before uploading full assets."
        )
    staged_root = Path(publish_dir) / "LumiTracker"
    if staged_root.is_dir():
        app_dirs = sorted(p.name for p in staged_root.glob("LumiTrackerApp-*") if p.is_dir())
        expected_app_dir = f"LumiTrackerApp-{props['informational_version']}"
        if app_dirs and expected_app_dir not in app_dirs:
            warnings.append(
                f"Staged publish/LumiTracker contains {', '.join(app_dirs)} which does not match "
                f"Directory.Build.props version {props['informational_version']}."
            )
    errors = list(artifacts["errors"])
    if not cl_check["ok"]:
        errors.extend(cl_check["errors"])

    return {
        "ok": not errors,
        "channel": channel,
        "config": cfg,
        "props": props,
        "artifacts": artifacts,
        "changelog_check": cl_check,
        "warnings": warnings,
        "errors": errors,
        "ordered_steps": steps,
    }


def _github_get_or_create_release(repo, tag, body_text, prerelease, token, http_fn):
    url = f"https://api.github.com/repos/{repo}/releases/tags/{urllib.parse.quote(tag)}"
    status, _, raw = http_fn("GET", url, headers=_gh_headers(token))
    if status == 200:
        return json.loads(raw.decode("utf-8"))
    if status != 404:
        raise RuntimeError(f"GitHub GET release {tag} failed ({status}): {raw[:200]!r}")
    create_url = f"https://api.github.com/repos/{repo}/releases"
    payload = json.dumps({
        "tag_name": tag,
        "name": tag,
        "body": body_text,
        "draft": False,
        "prerelease": prerelease,
    }).encode("utf-8")
    status, _, raw = http_fn("POST", create_url, headers=_gh_headers(token), body=payload)
    if status not in (200, 201):
        raise RuntimeError(f"GitHub POST release {tag} failed ({status}): {raw[:200]!r}")
    return json.loads(raw.decode("utf-8"))


def _github_upload_asset(release_obj, file_path, token, http_fn):
    file_path = Path(file_path)
    existing = {a["name"]: a for a in (release_obj.get("assets") or [])}
    size = file_path.stat().st_size
    if file_path.name in existing and int(existing[file_path.name].get("size", -1)) == size:
        return {"uploaded": False, "skipped": True, "name": file_path.name}
    upload_base = release_obj["upload_url"].split("{", 1)[0]
    upload_url = f"{upload_base}?name={urllib.parse.quote(file_path.name)}"
    headers = _gh_headers(token, content_type="application/octet-stream")
    status, _, raw = http_fn("POST", upload_url, headers=headers, body=file_path.read_bytes(), timeout=600)
    if status not in (200, 201):
        raise RuntimeError(f"GitHub upload {file_path.name} failed ({status}): {raw[:200]!r}")
    return {"uploaded": True, "skipped": False, "name": file_path.name}


def execute_release(plan, changelog_text, tokens, http_fn=_default_http, log_cb=None):
    """Execute a validated release plan in strict GitHub Packages -> HEAD -> GitHub Tag -> Gitee order."""
    log = log_cb or (lambda msg: None)
    if not plan.get("ok"):
        raise ValueError("Cannot execute invalid release plan: " + "; ".join(plan.get("errors") or []))
    cl_check = validate_changelog(changelog_text)
    if not cl_check["ok"]:
        raise ValueError("Invalid trilingual changelog: " + "; ".join(cl_check["errors"]))
    gh_token = (tokens or {}).get("github_token", "").strip()
    gt_token = (tokens or {}).get("gitee_token", "").strip()
    if not gh_token or not gt_token:
        raise ValueError("Both GITHUB_TOKEN and GITEE_TOKEN are required for --execute.")

    cfg = plan["config"]
    props = plan["props"]
    executed = []

    # 1. GitHub Packages / Packages-Beta ZIP upload
    log(f"[1/4] Syncing package ZIPs to GitHub {cfg['github_repo']}@{cfg['github_packages_tag']}...")
    pkg_rel = _github_get_or_create_release(
        cfg["github_repo"], cfg["github_packages_tag"],
        f"LumiTracker {plan['channel']} packages", cfg["prerelease"], gh_token, http_fn,
    )
    for step in [s for s in plan["ordered_steps"] if s["stage"] == "github_packages_upload"]:
        res = _github_upload_asset(pkg_rel, step["path"], gh_token, http_fn)
        executed.append({"stage": "github_packages_upload", **res})
        log(f"  {step['asset']}: {'skipped (already exists)' if res['skipped'] else 'uploaded'}")

    # 2. Verify GitHub ZIP HTTP HEAD reachability before touching Gitee
    log("[2/4] Verifying GitHub ZIP HTTP HEAD reachability...")
    for step in [s for s in plan["ordered_steps"] if s["stage"] == "github_packages_head_verify"]:
        status, _, _ = http_fn("HEAD", step["url"], headers={"User-Agent": "LumiTracker-Release-Publisher/1.0"})
        if status not in (200, 301, 302, 307, 308):
            raise RuntimeError(f"GitHub HEAD check failed for {step['url']} (HTTP {status}). Aborting before Gitee!")
        executed.append({"stage": "github_packages_head_verify", "asset": step["asset"], "status": status})
        log(f"  HEAD {step['asset']}: HTTP {status} OK")

    # 3. GitHub version release + full .7z / Setup.exe
    log(f"[3/4] Creating/updating GitHub release {cfg['github_repo']}@{props['tag']}...")
    gh_rel = _github_get_or_create_release(
        cfg["github_repo"], props["tag"], changelog_text, cfg["prerelease"], gh_token, http_fn,
    )
    gh_step = next(s for s in plan["ordered_steps"] if s["stage"] == "github_version_release")
    for asset in gh_step["assets"]:
        res = _github_upload_asset(gh_rel, asset["path"], gh_token, http_fn)
        executed.append({"stage": "github_version_release", **res})
        log(f"  {asset['name']}: {'skipped' if res['skipped'] else 'uploaded'}")

    # 4. LAST: Gitee metadata release + 3 .txt files (+ optional PatchN.md)
    log(f"[4/4] Creating/updating Gitee release {cfg['gitee_repo']}@{props['tag']}...")
    gt_create_url = f"https://gitee.com/api/v5/repos/{cfg['gitee_repo']}/releases"
    gt_payload = json.dumps({
        "access_token": gt_token,
        "tag_name": props["tag"],
        "name": props["tag"],
        "body": changelog_text,
        "prerelease": cfg["prerelease"],
        "target_commitish": "master",
    }).encode("utf-8")
    status, _, raw = http_fn("POST", gt_create_url, headers={"Content-Type": "application/json"}, body=gt_payload)
    if status not in (200, 201):
        raise RuntimeError(f"Gitee POST release {props['tag']} failed ({status}): {raw[:200]!r}")
    gt_rel = json.loads(raw.decode("utf-8"))
    gt_rel_id = gt_rel["id"]
    gt_step = next(s for s in plan["ordered_steps"] if s["stage"] == "gitee_metadata_release")
    for asset in gt_step["assets"]:
        attach_url = f"https://gitee.com/api/v5/repos/{cfg['gitee_repo']}/releases/{gt_rel_id}/attach_files"
        ctype, multipart_body = _encode_multipart(
            "file", asset["name"], Path(asset["path"]).read_bytes(), fields={"access_token": gt_token}
        )
        status, _, raw = http_fn("POST", attach_url, headers={"Content-Type": ctype}, body=multipart_body)
        if status not in (200, 201):
            raise RuntimeError(f"Gitee attach {asset['name']} failed ({status}): {raw[:200]!r}")
        executed.append({"stage": "gitee_metadata_release", "name": asset["name"], "uploaded": True})
        log(f"  attached {asset['name']}")

    return {"ok": True, "executed": executed}


def main(argv=None):
    parser = argparse.ArgumentParser(description="LumiTracker ordered GitHub + Gitee release publisher.")
    parser.add_argument("--channel", choices=("stable", "beta"), default="stable")
    parser.add_argument("--publish-dir", type=Path, default=REPO_ROOT / "publish")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--changelog-file", type=Path)
    parser.add_argument("--tokens-file", type=Path)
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
        plan = plan_release(
            publish_dir=args.publish_dir,
            channel=args.channel,
            changelog_text=changelog_text,
            repo_root=args.repo_root,
            patch_only=args.patch_only,
        )
        tokens = load_tokens(args.tokens_file)
        plan["dry_run"] = not args.execute
        plan["tokens_configured"] = {
            "github": bool(tokens["github_token"]),
            "gitee": bool(tokens["gitee_token"]),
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
                    print(f"  Step {s['order']} [{s['stage']}]: {s.get('asset') or s.get('target')}")
                print("Dry-run only: zero network requests sent.")
            return 0 if plan["ok"] else 1

        if not args.yes:
            confirm = input(f"Type '{plan['props']['tag']}' to publish to {args.channel} GitHub+Gitee: ").strip()
            if confirm != plan["props"]["tag"]:
                print("Release aborted by user.", file=sys.stderr)
                return 1

        result = execute_release(plan, changelog_text, tokens, log_cb=None if args.json else print)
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
