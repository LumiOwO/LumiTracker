"""Private local acquisition settings and atomic remote video acquisition."""

import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .config import ConfigError, REPO, number, read_json, require, write_json

PROVIDERS = {"bilibili": ("bilibili.com", "b23.tv"), "youtube": ("youtube.com", "youtu.be")}


def validate_remote_spec(remote):
    require(isinstance(remote, dict) and set(remote) <= {"url", "clip", "quality"}, "Invalid remote keys")
    url = remote.get("url")
    require(isinstance(url, str) and url.startswith("https://"), "Remote URL must use HTTPS")
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        require(parsed.scheme == "https" and parsed.username is None and parsed.password is None
                and any(host == domain or host.endswith("." + domain)
                        for domains in PROVIDERS.values() for domain in domains), "Invalid remote URL")
    except ValueError:
        raise ConfigError("Invalid remote URL") from None
    require(not (any(host == domain or host.endswith("." + domain) for domain in PROVIDERS["youtube"])
                 and parsed.path.rstrip("/") == "/playlist"), "Use a video URL, not a YouTube playlist")
    clip = remote.get("clip")
    require(clip is None or isinstance(clip, dict) and set(clip) == {"start", "end"}
            and number(clip["start"]) and number(clip["end"]) and 0 <= clip["start"] < clip["end"], "Invalid remote clip")
    require(isinstance(remote.get("quality", "1080p"), str)
            and remote.get("quality", "1080p") in {"720p", "1080p", "1440p", "best"}, "Invalid remote quality")


def normalized_remote(remote):
    validate_remote_spec(remote)
    host = urlsplit(remote["url"]).hostname.lower()
    provider = next(p for p, domains in PROVIDERS.items()
                    if any(host == domain or host.endswith("." + domain) for domain in domains))
    return {"provider": provider, "url": remote["url"], "clip": remote.get("clip"),
            "quality": remote.get("quality", "1080p")}


def load_media_config(path=None):
    try:
        selected = path or os.environ.get("LUMITRACKER_TEST_CONFIG")
        config_path = Path(selected) if selected else REPO / "temp/backend_tests/local_config.json"
        loaded = bool(selected) or config_path.is_file()
        data = read_json(config_path) if loaded else {}
        require(isinstance(data, dict) and data.get("schema_version", 1) == 1, "Invalid media configuration")
        tools, providers = data.get("tools", {}), data.get("providers", {})
        require(isinstance(tools, dict) and isinstance(providers, dict), "Invalid media configuration")
        cfg = {"config_loaded": loaded, "tools": {}, "providers": {}}
        for key, executable in (("yt_dlp", "yt-dlp"), ("ffmpeg", "ffmpeg")):
            value = tools.get(key, "")
            require(isinstance(value, str), "Invalid media configuration")
            cfg["tools"][key] = shutil.which(value or os.environ.get("LUMITRACKER_" + key.upper()) or executable)
        for provider, prefix in (("bilibili", "BILI"), ("youtube", "YT")):
            settings = providers.get(provider, {})
            require(isinstance(settings, dict), "Invalid media configuration")
            resolved = {}
            for key, suffix in (("cookies_file", "COOKIES"), ("cookies_from_browser", "COOKIES_BROWSER"), ("proxy", "PROXY")):
                value = settings.get(key, "")
                require(isinstance(value, str), "Invalid media configuration")
                fallback = os.environ.get("LUMITRACKER_" + prefix + "_" + suffix, "")
                resolved[key] = value or fallback
                if key == "cookies_file" and resolved[key]:
                    resolved[key] = str(((config_path.parent if value else REPO) / resolved[key]).absolute().resolve())
            cfg["providers"][provider] = resolved
        return cfg
    except (OSError, ValueError, TypeError):
        raise ConfigError("Cannot load media configuration; check its format and accessibility") from None


def describe_media_config(cfg):
    return {"yt_dlp_available": bool(cfg["tools"]["yt_dlp"]), "ffmpeg_available": bool(cfg["tools"]["ffmpeg"]),
            "config_loaded": cfg["config_loaded"], "providers": {
                provider: {"cookies_configured": bool(settings["cookies_file"] or settings["cookies_from_browser"]),
                           "cookies_source": "file" if settings["cookies_file"] else "browser" if settings["cookies_from_browser"] else "none",
                           "proxy_configured": bool(settings["proxy"])}
                for provider, settings in cfg["providers"].items()}}


def cached_status(target_path, remote):
    metadata = normalized_remote(remote)
    try:
        if not target_path.is_file():
            return None
        sidecar = Path(str(target_path) + ".remote.json")
        if not sidecar.exists():
            return {"status": "local"}
        saved = read_json(sidecar)
        require(isinstance(saved, dict), "Invalid remote sidecar")
    except (OSError, ValueError, TypeError):
        raise ConfigError("Cannot read remote sidecar; use --refresh-media") from None
    if saved.get("complete") is not True:
        return None
    require(all(saved.get(key) == value for key, value in metadata.items()),
            "Remote recipe changed; use --refresh-media or a distinct source.path")
    return {"status": "cached"}


def ensure_remote_video(target_path, remote, media_config, offline=False, refresh=False, runner_fn=None):
    target_path = Path(target_path)
    metadata = normalized_remote(remote)
    status = None if refresh else cached_status(target_path, remote)
    if status:
        return status
    if offline:
        raise FileNotFoundError("Remote video unavailable offline; fetch it first")
    tools = media_config["tools"]
    settings = media_config["providers"][metadata["provider"]]
    clip, quality = metadata["clip"], metadata["quality"]
    require(not (clip and "://" in settings["proxy"] and settings["proxy"].lower().startswith("socks")),
            "Clipped downloads do not support SOCKS proxies; use an HTTP proxy or fetch the full video")
    if not tools["yt_dlp"]:
        raise FileNotFoundError("yt-dlp is unavailable; configure the download tool")
    if clip and not tools["ffmpeg"]:
        raise FileNotFoundError("ffmpeg is required for clipped downloads")
    height = "" if quality == "best" else quality[:-1]
    limit = "[height<=" + height + "]" if height else ""
    formats = f"bv*[vcodec^=avc1]{limit}+ba[ext=m4a]/b[vcodec^=avc1]{limit}/bv*{limit}+ba/b{limit}"
    sort = "vcodec:h264," + ("res:" + height + "," if height else "") + "ext:mp4:m4a"
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target_path.parent, prefix=".fetch_") as directory:
            tmpdir = Path(directory)
            argv = [tools["yt_dlp"], "--ignore-config", "--no-playlist", "--merge-output-format", "mp4",
                    "--remux-video", "mp4", "-S", sort, "-f", formats, "-o", str(tmpdir / "video.%(ext)s")]
            if tools["ffmpeg"]:
                argv += ["--ffmpeg-location", tools["ffmpeg"]]
            if clip:
                argv += ["--download-sections", f"*{clip['start']}-{clip['end']}", "--force-keyframes-at-cuts"]
            if settings["cookies_file"]:
                try:
                    shutil.copyfile(settings["cookies_file"], tmpdir / "cookies.txt")
                except (OSError, ValueError):
                    raise ConfigError("Cannot copy configured cookies; check file accessibility") from None
                argv += ["--cookies", str(tmpdir / "cookies.txt")]
            elif settings["cookies_from_browser"]:
                argv += ["--cookies-from-browser", settings["cookies_from_browser"]]
            if settings["proxy"]:
                argv += ["--proxy", settings["proxy"]]
            argv += ["--", metadata["url"]]
            try:
                completed = (runner_fn or subprocess.run)(argv, shell=False, capture_output=True, text=True,
                                                         encoding="utf-8", errors="replace")
            except (OSError, ValueError, subprocess.SubprocessError):
                raise ConfigError("Cannot launch remote downloader; check tool configuration") from None
            require(completed.returncode == 0, "Remote download failed; check provider access, cookies, proxy and ffmpeg")
            outputs = list(tmpdir.glob("*.mp4"))
            require(len(outputs) == 1 and outputs[0].is_file() and outputs[0].stat().st_size > 0,
                    "Remote download must produce exactly one non-empty MP4")
            import cv2
            try:
                cap = cv2.VideoCapture(str(outputs[0]))
                try:
                    require(cap.isOpened(), "Downloaded MP4 cannot be opened by OpenCV")
                    ok, frame = cap.read()
                    require(ok and frame is not None and frame.size > 0, "Downloaded MP4 has no decodable frame")
                finally:
                    cap.release()
            except cv2.error:
                raise ConfigError("Cannot decode downloaded MP4 with OpenCV") from None
            sidecar = Path(str(target_path) + ".remote.json")
            metadata.update(schema_version=1, fetched_at=datetime.now(timezone.utc).isoformat())
            for complete in (False, True):
                write_json(tmpdir / "sidecar.json", dict(metadata, complete=complete))
                os.replace(tmpdir / "sidecar.json", sidecar)
                if not complete:
                    os.replace(outputs[0], target_path)
    except OSError:
        raise ConfigError("Cannot acquire or publish remote video; check local storage access") from None
    return {"status": "downloaded"}
