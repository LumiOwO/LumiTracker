"""Miyoushe official Genshin announcement auto-discovery and TCG section extraction."""

import html
import re

from .http_utils import fetch_json

NEWS_LIST_URL = (
    "https://bbs-api-static.miyoushe.com/painter/wapi/getNewsList"
    "?gids=2&type=1&page_size=25"
)
OFFICIAL_UID = "75276539"
USER_POST_FALLBACK_URL = f"https://bbs-api.miyoushe.com/post/wapi/userPost?uid={OFFICIAL_UID}&size=30"
POST_FULL_URL = "https://bbs-api.miyoushe.com/post/wapi/getPostFull?post_id={post_id}"
ARTICLE_WEB_URL = "https://www.miyoushe.com/ys/article/{post_id}"
MIYOUSHE_HEADERS = {"Referer": "https://www.miyoushe.com/"}

POST_ID_RE = re.compile(r"(?:article/|post_id=|^)(\d{6,12})(?:[^\d]|$)")
MAJOR_HEADING_RE = re.compile(r"^(?:[一二三四五六七八九十]+、|〓.+〓|●\s*\S+|◆\s*\S+|【.+】)")


def parse_post_id(raw_input):
    """Extract numeric Miyoushe article post_id from a full URL or bare ID string."""
    text = str(raw_input or "").strip()
    if not text:
        return ""
    match = POST_ID_RE.search(text)
    return match.group(1) if match else ""


def article_url(post_id):
    return ARTICLE_WEB_URL.format(post_id=post_id) if post_id else ""


def list_recent_announcements(json_getter=fetch_json):
    """Fetch recent official Genshin announcements (type=1 channel, fallback official uid)."""
    posts = []
    source_used = "news_list"
    try:
        payload = json_getter(NEWS_LIST_URL, headers=MIYOUSHE_HEADERS)
        if payload and payload.get("retcode") == 0:
            posts = (payload.get("data") or {}).get("list") or []
    except Exception:
        posts = []

    if not posts:
        source_used = "official_user_post"
        payload = json_getter(USER_POST_FALLBACK_URL, headers=MIYOUSHE_HEADERS)
        if payload and payload.get("retcode") == 0:
            posts = (payload.get("data") or {}).get("list") or []

    normalized = []
    for item in posts:
        post = item.get("post") or {}
        pid = str(post.get("post_id") or "").strip()
        subject = str(post.get("subject") or "").strip()
        if pid and subject:
            normalized.append({
                "post_id": pid,
                "title": subject,
                "url": article_url(pid),
                "is_patch_note": ("版本更新说明" in subject) or ("更新说明" in subject),
            })
    return normalized, source_used


def extract_tcg_excerpts(raw_html):
    """Extract resilient paragraph blocks around every '七圣召唤' mention in post HTML."""
    text = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", str(raw_html or ""), flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    excerpts = []
    consumed_until = -1
    for idx, line in enumerate(lines):
        if idx <= consumed_until or "七圣召唤" not in line:
            continue
        start = idx
        end = idx + 1
        # Collect lines until the next unrelated top-level section heading.
        while end < len(lines) and (end - start) < 40:
            nxt = lines[end]
            if MAJOR_HEADING_RE.match(nxt) and "七圣召唤" not in nxt:
                break
            end += 1
        consumed_until = end - 1
        excerpts.append({
            "heading": line[:80],
            "text": "\n".join(lines[start:end]),
        })
    return excerpts


def fetch_announcement(post_id_or_url="", json_getter=fetch_json):
    """Auto-discover or fetch explicit Miyoushe patch note and extract TCG excerpts."""
    recent, list_source = list_recent_announcements(json_getter=json_getter)
    explicit_id = parse_post_id(post_id_or_url)
    selected_id = explicit_id
    if not selected_id:
        patch_post = next((item for item in recent if item["is_patch_note"]), None)
        selected_id = patch_post["post_id"] if patch_post else (recent[0]["post_id"] if recent else "")

    result = {
        "post_id": selected_id,
        "title": "",
        "url": article_url(selected_id),
        "list_source": list_source,
        "recent_posts": recent[:12],
        "tcg_excerpts": [],
    }
    if not selected_id:
        return result

    payload = json_getter(POST_FULL_URL.format(post_id=selected_id), headers=MIYOUSHE_HEADERS)
    if not payload or payload.get("retcode") != 0:
        raise RuntimeError(f"Failed to load Miyoushe post {selected_id}: {(payload or {}).get('retcode')}")
    post = ((payload.get("data") or {}).get("post") or {}).get("post") or {}
    result["title"] = str(post.get("subject") or "")
    result["tcg_excerpts"] = extract_tcg_excerpts(post.get("content", ""))
    return result
