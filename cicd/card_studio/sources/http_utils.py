"""Stdlib HTTP helpers with proxy support, retries, and PNG verification."""

import io
import json
import os
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from PIL import Image

from ..rules import PNG_MAGIC, WEBP_MAGIC

DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def _build_opener():
    proxies = {}
    http_proxy = os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")
    https_proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    if http_proxy:
        proxies["http"] = http_proxy
    if https_proxy:
        proxies["https"] = https_proxy
    if proxies:
        return urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    return urllib.request.build_opener()


def fetch_bytes(url, headers=None, timeout=20, max_retries=3, delay_after=0.05):
    req_headers = {"User-Agent": DEFAULT_UA}
    if headers:
        req_headers.update(headers)
    opener = _build_opener()
    last_error = None
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, headers=req_headers)
            with opener.open(req, timeout=timeout) as response:
                data = response.read()
            if delay_after > 0:
                time.sleep(delay_after)
            return data
        except Exception as exc:
            last_error = exc
            if attempt < max_retries - 1:
                time.sleep(1.5)
    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts: {last_error}") from last_error


def fetch_json(url, headers=None, timeout=20, max_retries=3, delay_after=0.05):
    raw = fetch_bytes(url, headers=headers, timeout=timeout, max_retries=max_retries, delay_after=delay_after)
    return json.loads(raw.decode("utf-8"))


def download_png(url, output_path, headers=None, allow_webp_convert=True, overwrite=False, timeout=25):
    """Download an image and verify PNG bytes (optionally converting WebP to PNG)."""
    dest = Path(output_path)
    if dest.is_file() and not overwrite:
        return {"ok": True, "cached": True, "converted_webp": False, "path": str(dest)}

    data = fetch_bytes(url, headers=headers, timeout=timeout, max_retries=3, delay_after=0.02)
    magic = data[:12]
    converted_webp = False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        if magic.startswith(PNG_MAGIC):
            tmp.write_bytes(data)
        elif magic[:4] == WEBP_MAGIC and magic[8:12] == b"WEBP":
            if not allow_webp_convert:
                return {"ok": False, "error": "Source returned WebP instead of lossless PNG", "was_webp": True}
            with Image.open(io.BytesIO(data)) as img:
                img.save(tmp, "PNG")
            converted_webp = True
        else:
            return {"ok": False, "error": f"Invalid image header {magic[:4]!r}", "was_webp": False}

        # Verify temp PNG before replacing destination so failed replacements never drop good art.
        try:
            with Image.open(tmp) as img:
                img.verify()
            with Image.open(tmp) as img:
                img.load()
                size = img.size
                mode = img.mode
        except Exception as exc:
            return {"ok": False, "error": f"Corrupt PNG content: {exc}", "was_webp": converted_webp}

        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)

    return {
        "ok": True,
        "cached": False,
        "converted_webp": converted_webp,
        "size": list(size),
        "mode": mode,
        "path": str(dest),
    }
