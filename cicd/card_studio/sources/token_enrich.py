"""Name-based reference enrichment for untriaged OBC token candidates.

Uses Yatta dictionary reverse lookup first, then falls back to Genshin Impact
Fandom MediaWiki API with silent degradation and a fast circuit breaker.
Never performs image hashing.
"""

import concurrent.futures
import inspect
import re
import threading
import urllib.parse

from ..rules import CHARACTER_ELEMENT_OPTIONS, normalize_name, parse_yatta_cost
from .http_utils import fetch_json
from . import yatta

FANDOM_API_URL = "https://genshin-impact.fandom.com/api.php"
VALID_ELEMENTS = set(CHARACTER_ELEMENT_OPTIONS)
FANDOM_TIMEOUT = 4
YATTA_BREAKER_THRESHOLD = 3


def _supports_kwarg(fn, name):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _fetch_once(json_getter, url, timeout, supports_retries):
    if supports_retries:
        return json_getter(url, timeout=timeout, max_retries=1)
    return json_getter(url, timeout=timeout)


def _split_existing_details(existing_details):
    """Normalize Yatta detail cache from real (cid, lang) tuple keys (or legacy lang-dict)."""
    by_lang = {"chs": {}, "en": {}, "jp": {}}
    if not isinstance(existing_details, dict):
        return by_lang
    for key, val in existing_details.items():
        if isinstance(key, tuple) and len(key) == 2 and key[1] in by_lang and isinstance(val, dict):
            by_lang[key[1]][str(key[0])] = val
        elif key in by_lang and isinstance(val, dict):
            for gid, payload in val.items():
                if isinstance(payload, dict):
                    by_lang[key][str(gid)] = payload
    return by_lang


def _is_tag_only_desc(text):
    s = str(text or "").strip()
    return s.startswith("[") and s.endswith("]")


def _needs_enrichment(cand):
    if cand.get("source") != "obc_ch234" or not str(cand.get("zh-HANS") or "").strip():
        return False
    cur_desc = str(cand.get("description") or "").strip()
    if not cur_desc or _is_tag_only_desc(cur_desc):
        return True
    if not str(cand.get("en-US") or "").strip() or not str(cand.get("ja-JP") or "").strip():
        return True
    if (
        not cand.get("element_verified")
        and str(cand.get("element") or "Same") == "Same"
        and str(cand.get("cost") or "0").strip() != "0"
    ):
        return True
    return False


def _clean_wikitext(raw):
    text = str(raw or "")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{TCG\s+Cost\|([^|}]+)\|([^}]+)\}\}", r"\1 \2", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{TCG\s+Summon\|([^|}]+)[^}]*\}\}", r"[\1]", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{Color\|[^|}]+\|([^}]+)\}\}", r"\1", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{([A-Za-z ]+DMG)\}\}", r"\1", text)
    text = re.sub(r"\{\{[^}]+\}\}", "", text)
    text = re.sub(r"\[\[(?:[^|\]]+\|)?([^\]]+)\]\]", r"\1", text)
    text = text.replace("'''", "").replace("''", "")
    text = re.sub(r"<[^>]+>", "", text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _extract_infobox_field(wikitext, field_name):
    pattern = r"(?mi)^\|\s*" + re.escape(field_name) + r"\s*=\s*(.+?)(?=\n\||\n\}\}|\Z)"
    match = re.search(pattern, wikitext, flags=re.DOTALL)
    return match.group(1).strip() if match else ""


def _parse_fandom_page(wikitext):
    if not wikitext or "Genius Invokation TCG Infobox" not in wikitext:
        return None
    effect = _clean_wikitext(_extract_infobox_field(wikitext, "effect"))
    createdby = _clean_wikitext(_extract_infobox_field(wikitext, "createdby"))
    element_raw = _clean_wikitext(_extract_infobox_field(wikitext, "element")).strip()
    element = element_raw if element_raw in VALID_ELEMENTS else ""
    en_name = _clean_wikitext(_extract_infobox_field(wikitext, "en"))
    ja_name = normalize_name(_clean_wikitext(_extract_infobox_field(wikitext, "ja")))
    zhs_name = normalize_name(_clean_wikitext(_extract_infobox_field(wikitext, "zhs")))
    if not effect and not createdby and not en_name:
        return None
    return {
        "effect": effect,
        "createdby": createdby,
        "element": element,
        "en-US": en_name,
        "ja-JP": ja_name,
        "zh-HANS": zhs_name,
    }


def _extract_yatta_matches_from_detail(gid, detail, target_names, chs_catalog):
    """Inspect a single Yatta CHS card detail for dictionary entries matching target_names."""
    if not isinstance(detail, dict):
        return {}
    parent_name = normalize_name(detail.get("name", ""))
    lookup = yatta.detail_lookup(detail, chs_catalog, gid)
    hits = {}
    dictionaries = detail.get("dictionary") or {}
    talents = detail.get("talent") or {}

    def _parent_skill_context(key, norm_target):
        parts = []
        for tnode in talents.values():
            if not isinstance(tnode, dict):
                continue
            raw_desc = str(tnode.get("description") or tnode.get("desc") or "")
            if (key and key in raw_desc) or (norm_target and norm_target in normalize_name(raw_desc)):
                nlookup = yatta.node_lookup(tnode, lookup)
                tnm = yatta.strip_markup(tnode.get("name", ""), nlookup)
                tdesc = yatta.node_description(tnode, nlookup, preserve_newlines=True)
                if tdesc:
                    parts.append(f"{tnm}：{tdesc}" if tnm else tdesc)
        for dk, dnode in dictionaries.items():
            if dk == key or not isinstance(dnode, dict):
                continue
            raw_desc = str(dnode.get("description") or dnode.get("desc") or "")
            if (key and key in raw_desc) or (norm_target and norm_target in normalize_name(raw_desc)):
                nlookup = yatta.node_lookup(dnode, lookup)
                dnm = yatta.strip_markup(dnode.get("name", ""), nlookup)
                ddesc = yatta.node_description(dnode, nlookup, preserve_newlines=True)
                if ddesc and len(ddesc) <= 280:
                    parts.append(f"{dnm}：{ddesc}" if dnm else ddesc)
        return "\n".join(parts[:2])[:400]

    for dk, dnode in dictionaries.items():
        if not isinstance(dnode, dict):
            continue
        nlookup = yatta.node_lookup(dnode, lookup)
        dname = normalize_name(yatta.strip_markup(dnode.get("name", ""), nlookup))
        if not dname or dname not in target_names:
            continue
        desc = yatta.node_description(dnode, nlookup, preserve_newlines=True)
        tags = dnode.get("tags") or {}
        tag_labels = [str(v).strip() for v in tags.values() if str(v).strip()]
        if "GCG_TAG_VEHICLE" in tags:
            tag_labels.append("直接装备特技(不入手牌)")
        if tag_labels:
            tag_prefix = "[" + " / ".join(dict.fromkeys(tag_labels)) + "] "
            desc = (tag_prefix + desc).strip() if desc else tag_prefix.strip()
        pctx = _parent_skill_context(dk, dname)
        raw_cost = dnode.get("cost")
        cost_verified = isinstance(raw_cost, dict) and bool(raw_cost)
        cost_elem, cost_val = parse_yatta_cost(raw_cost) if cost_verified else ("", "")
        score = (2 if desc else 0) + (2 if pctx else 0) + (1 if cost_verified else 0) + (1 if str(dk).startswith("C") else 0)
        prev = hits.get(dname)
        if prev is None or score > prev["score"]:
            hits[dname] = {
                "score": score,
                "parent_id": str(gid),
                "parent_name": parent_name,
                "dict_key": str(dk),
                "description": desc[:350],
                "parent_context": pctx,
                "element": cost_elem,
                "cost": cost_val,
                "cost_verified": cost_verified,
            }
    return hits


def _lookup_fandom_card(zh_name, en_hint="", json_getter=None, breaker=None, supports_retries=None):
    """Best-effort Fandom MediaWiki API lookup for a derived card by name."""
    json_getter = json_getter or fetch_json
    if supports_retries is None:
        supports_retries = _supports_kwarg(json_getter, "max_retries")
    if breaker is not None and breaker.is_set():
        return None

    def _call(params):
        url = FANDOM_API_URL + "?" + urllib.parse.urlencode(params)
        try:
            return _fetch_once(json_getter, url, FANDOM_TIMEOUT, supports_retries)
        except Exception:
            if breaker is not None:
                breaker.set()
            return None

    def _fetch_page_text(title):
        data = _call({
            "action": "query",
            "prop": "revisions",
            "rvprop": "content",
            "rvslots": "main",
            "titles": title,
            "format": "json",
        })
        pages = (data or {}).get("query", {}).get("pages") or {}
        for pid, page in pages.items():
            if str(pid) == "-1":
                continue
            revs = page.get("revisions") or []
            if revs:
                return revs[0].get("slots", {}).get("main", {}).get("*") or ""
        return ""

    if en_hint:
        for title in (f"{en_hint} (Event Card)", en_hint):
            if breaker is not None and breaker.is_set():
                return None
            parsed = _parse_fandom_page(_fetch_page_text(title))
            if parsed:
                return parsed

    if breaker is not None and breaker.is_set():
        return None
    res = _call({
        "action": "query",
        "list": "search",
        "srsearch": f'"{zh_name}" "Genius Invokation TCG"',
        "srlimit": 5,
        "format": "json",
    })
    hits = (res or {}).get("query", {}).get("search") or []
    norm_target = normalize_name(zh_name)
    for hit in hits[:3]:
        if breaker is not None and breaker.is_set():
            return None
        title = hit.get("title") or ""
        if not title:
            continue
        parsed = _parse_fandom_page(_fetch_page_text(title))
        if parsed and (not parsed["zh-HANS"] or parsed["zh-HANS"] == norm_target):
            return parsed
    return None


def enrich_obc_token_candidates(
    candidates,
    yatta_bulk=None,
    existing_details=None,
    json_getter=None,
    log_cb=None,
    enable_fandom=True,
):
    """Enrich untriaged obc_ch234 token candidates by name via Yatta + Fandom fallback."""
    json_getter = json_getter or fetch_json
    supports_retries = _supports_kwarg(json_getter, "max_retries")
    log = log_cb or (lambda msg: None)
    targets = [c for c in (candidates or []) if _needs_enrichment(c)]
    if not targets:
        return 0

    target_names = {normalize_name(c["zh-HANS"]) for c in targets}
    chs_catalog = (yatta_bulk or {}).get("chs") or {}
    cached_by_lang = _split_existing_details(existing_details)
    yatta_hits = {}

    def _merge_hits(new_hits):
        for name, info in new_hits.items():
            prev = yatta_hits.get(name)
            if prev is None or info["score"] > prev["score"]:
                yatta_hits[name] = info

    # 1. Scan already-fetched details first (zero extra HTTP, supports real (cid, lang) cache).
    for gid, detail in cached_by_lang["chs"].items():
        _merge_hits(_extract_yatta_matches_from_detail(gid, detail, target_names, chs_catalog))

    # 2. Scan Yatta character dictionaries for remaining unmatched names with source circuit breaker.
    remaining = target_names - set(yatta_hits.keys())
    yatta_breaker = threading.Event()
    yatta_fail_lock = threading.Lock()
    yatta_consec_fails = [0]
    if remaining and chs_catalog:
        already = set(cached_by_lang["chs"].keys())
        char_ids = [
            str(gid) for gid, info in chs_catalog.items()
            if str(gid) not in already and "character" in str((info or {}).get("type", "")).lower()
        ]
        if char_ids:
            log(f"Enriching {len(remaining)} OBC token candidate(s) via Yatta dictionaries...")

            def _fetch_chs(gid):
                if yatta_breaker.is_set():
                    return gid, None
                try:
                    data = _fetch_once(
                        json_getter, f"{yatta.YATTA_API_BASE}/chs/gcg/{gid}", 10, supports_retries
                    )
                    with yatta_fail_lock:
                        yatta_consec_fails[0] = 0
                    return gid, (data or {}).get("data")
                except Exception:
                    with yatta_fail_lock:
                        yatta_consec_fails[0] += 1
                        if yatta_consec_fails[0] >= YATTA_BREAKER_THRESHOLD:
                            yatta_breaker.set()
                    return gid, None

            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                for gid, detail in pool.map(_fetch_chs, char_ids):
                    if detail:
                        _merge_hits(_extract_yatta_matches_from_detail(gid, detail, remaining, chs_catalog))
            if yatta_breaker.is_set():
                log("[warn] Yatta dictionary scan tripped circuit breaker after consecutive network failures.")

    # Reuse cached EN/JP details and fetch only missing matched parent IDs.
    parent_langs = {}
    matched_parent_ids = sorted({h["parent_id"] for h in yatta_hits.values() if h.get("parent_id")})
    lang_jobs = []
    for lang in ("en", "jp"):
        for gid in matched_parent_ids:
            if gid in cached_by_lang[lang]:
                parent_langs.setdefault(gid, {})[lang] = cached_by_lang[lang][gid]
            elif not yatta_breaker.is_set():
                lang_jobs.append((lang, gid))
    if lang_jobs:
        def _fetch_lang(pair):
            lang, gid = pair
            if yatta_breaker.is_set():
                return lang, gid, None
            try:
                data = _fetch_once(
                    json_getter, f"{yatta.YATTA_API_BASE}/{lang}/gcg/{gid}", 10, supports_retries
                )
                return lang, gid, (data or {}).get("data")
            except Exception:
                return lang, gid, None

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            for lang, gid, detail in pool.map(_fetch_lang, lang_jobs):
                if detail:
                    parent_langs.setdefault(gid, {})[lang] = detail

    fandom_queue = []
    sources_map = {}
    changed_flags = {}
    for idx, cand in enumerate(targets):
        norm = normalize_name(cand["zh-HANS"])
        existing_sources = [s.strip() for s in str(cand.get("enrichment_source") or "").split("+") if s.strip()]
        sources_used = list(existing_sources)
        changed = False
        yhit = yatta_hits.get(norm)
        if yhit:
            if "Yatta" not in sources_used:
                sources_used.append("Yatta")
            if not str(cand.get("parent_name") or "").strip() and yhit.get("parent_name"):
                cand["parent_name"] = yhit["parent_name"]
                changed = True
            cur_desc = str(cand.get("description") or "").strip()
            if yhit.get("description") and (not cur_desc or (_is_tag_only_desc(cur_desc) and not _is_tag_only_desc(yhit["description"]))):
                cand["description"] = yhit["description"]
                changed = True
            if not str(cand.get("parent_context") or "").strip() and yhit.get("parent_context"):
                cand["parent_context"] = yhit["parent_context"]
                changed = True
            if (
                yhit.get("cost_verified")
                and yhit.get("element")
                and not cand.get("element_verified")
                and str(cand.get("element") or "Same") == "Same"
            ):
                cand["element"] = yhit["element"]
                cand["element_verified"] = True
                changed = True
                if not str(cand.get("cost") or "").strip() and yhit.get("cost") != "":
                    cand["cost"] = yhit["cost"]
            pid = yhit.get("parent_id")
            dk = yhit.get("dict_key")
            if pid and dk and pid in parent_langs:
                for ylang, col in (("en", "en-US"), ("jp", "ja-JP")):
                    if not str(cand.get(col) or "").strip():
                        pdetail = parent_langs[pid].get(ylang) or {}
                        dnode = (pdetail.get("dictionary") or {}).get(dk) or {}
                        dnm = yatta.strip_markup(dnode.get("name", ""), yatta.node_lookup(dnode))
                        if col == "ja-JP":
                            dnm = normalize_name(dnm)
                        if dnm:
                            cand[col] = dnm
                            changed = True
        sources_map[idx] = sources_used
        changed_flags[idx] = changed

        cur_desc = str(cand.get("description") or "").strip()
        need_fandom = (
            enable_fandom
            and (
                not cur_desc
                or _is_tag_only_desc(cur_desc)
                or (
                    not cand.get("element_verified")
                    and str(cand.get("element") or "Same") == "Same"
                    and str(cand.get("cost") or "0").strip() != "0"
                )
                or not str(cand.get("en-US") or "").strip()
                or not str(cand.get("ja-JP") or "").strip()
            )
        )
        if need_fandom:
            fandom_queue.append((idx, cand))

    # 3. Parallel Fandom fallback with fast circuit breaker on first network failure.
    if fandom_queue:
        breaker = threading.Event()
        first_idx, first_cand = fandom_queue[0]
        fandom_results = {
            first_idx: _lookup_fandom_card(
                first_cand["zh-HANS"], en_hint=first_cand.get("en-US", ""),
                json_getter=json_getter, breaker=breaker, supports_retries=supports_retries,
            )
        }
        if not breaker.is_set() and len(fandom_queue) > 1:
            def _run_fandom(item):
                i, c = item
                return i, _lookup_fandom_card(
                    c["zh-HANS"], en_hint=c.get("en-US", ""),
                    json_getter=json_getter, breaker=breaker, supports_retries=supports_retries,
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                for i, fhit in pool.map(_run_fandom, fandom_queue[1:]):
                    fandom_results[i] = fhit

        for i, fhit in fandom_results.items():
            if not fhit:
                continue
            cand = targets[i]
            if "Fandom" not in sources_map[i]:
                sources_map[i].append("Fandom")
            if not str(cand.get("parent_name") or "").strip() and fhit.get("createdby"):
                cand["parent_name"] = fhit["createdby"]
                changed_flags[i] = True
            cur_desc = str(cand.get("description") or "").strip()
            if not cur_desc and fhit.get("effect"):
                cand["description"] = fhit["effect"][:350]
                changed_flags[i] = True
            elif fhit.get("effect") and _is_tag_only_desc(cur_desc):
                cand["description"] = f"{cur_desc} {fhit['effect']}"[:350]
                changed_flags[i] = True
            if not cand.get("element_verified") and str(cand.get("element") or "Same") == "Same" and fhit.get("element"):
                cand["element"] = fhit["element"]
                cand["element_verified"] = True
                changed_flags[i] = True
            if not str(cand.get("en-US") or "").strip() and fhit.get("en-US"):
                cand["en-US"] = fhit["en-US"]
                changed_flags[i] = True
            if not str(cand.get("ja-JP") or "").strip() and fhit.get("ja-JP"):
                cand["ja-JP"] = fhit["ja-JP"]
                changed_flags[i] = True

    enriched_count = 0
    for idx, cand in enumerate(targets):
        if changed_flags.get(idx):
            if sources_map.get(idx):
                cand["enrichment_source"] = " + ".join(sources_map[idx])
            enriched_count += 1

    if enriched_count:
        log(f"Enriched {enriched_count}/{len(targets)} OBC token candidate(s) with reference effects.")
    return enriched_count
