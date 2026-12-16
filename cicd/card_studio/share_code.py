"""Offline Genshin Impact TCG deck share-code codec and batch mapping helpers."""

import base64
import random

from .rules import ACTION_TYPE_OPTIONS, is_unknown_placeholder, talent_character_yatta_id

CODE_BYTE_LENGTH = 51
PAYLOAD_BYTES = 50
NUM_DECK_CARDS = 33
NUM_CHARACTERS = 3
NUM_ACTIONS = 30


def decode_share_code(share_code):
    """Decode a 51-byte Base64 deck code into 33 raw share_ids (3 chars + 30 actions)."""
    cleaned = "".join(str(share_code or "").split())
    if not cleaned:
        raise ValueError("分享码不能为空。")
    try:
        raw = bytearray(base64.b64decode(cleaned, validate=True))
    except Exception as exc:
        raise ValueError(f"无效的 Base64 分享码：{exc}") from exc
    if len(raw) != CODE_BYTE_LENGTH:
        raise ValueError(f"分享码解码长度为 {len(raw)} 字节，应为 {CODE_BYTE_LENGTH} 字节。")

    key = raw[PAYLOAD_BYTES]
    for i in range(PAYLOAD_BYTES):
        raw[i] = (raw[i] - key) & 0xFF

    swapped = bytearray(PAYLOAD_BYTES)
    half = PAYLOAD_BYTES // 2
    for i in range(PAYLOAD_BYTES):
        idx = (i // 2) + (half if (i & 1) else 0)
        swapped[idx] = raw[i]

    share_ids = []
    bit_index = 0
    for _ in range(NUM_DECK_CARDS):
        byte_index = bit_index >> 3
        bit_offset = bit_index & 7
        cur_byte = swapped[byte_index]
        next_byte = swapped[byte_index + 1]
        if bit_offset == 0:
            sid = ((cur_byte << 4) | (next_byte >> 4)) & 0xFFF
        else:
            sid = (((cur_byte & 0x0F) << 8) | next_byte) & 0xFFF
        share_ids.append(sid)
        bit_index += 12
    return share_ids


def encode_share_code(share_ids, key=None):
    """Encode 33 raw share_ids into a Base64 deck code with an explicit or random key."""
    if len(share_ids) != NUM_DECK_CARDS:
        raise ValueError(f"Expected {NUM_DECK_CARDS} share_ids, got {len(share_ids)}.")
    if key is None:
        key = random.randint(0, 255)
    key = int(key) & 0xFF

    packed = bytearray(PAYLOAD_BYTES)
    for i, sid in enumerate(share_ids):
        val = int(sid)
        if val < 0 or val > 0xFFF:
            raise ValueError(f"share_id out of 12-bit range: {val}")
        offset = (i * 12) // 8
        if (i & 1) == 0:
            packed[offset] = (val >> 4) & 0xFF
            packed[offset + 1] = ((val & 0x0F) << 4) & 0xFF
        else:
            packed[offset] |= (val >> 8) & 0x0F
            packed[offset + 1] = val & 0xFF

    encoded = bytearray(CODE_BYTE_LENGTH)
    half = PAYLOAD_BYTES // 2
    for i in range(PAYLOAD_BYTES):
        src_idx = (i // 2) + (half if (i & 1) else 0)
        encoded[i] = (packed[src_idx] + key) & 0xFF
    encoded[PAYLOAD_BYTES] = key
    return base64.b64encode(bytes(encoded)).decode("ascii"), key


def _index_existing_meta(rows):
    by_sid = {}
    by_id = {}
    for row in rows or []:
        raw_sid = str(row.get("share_id", "")).strip()
        if raw_sid.isdigit():
            by_sid[int(raw_sid)] = row
        raw_id = str(row.get("id", "")).strip()
        if raw_id.isdigit():
            by_id[int(raw_id)] = row
    return by_sid, by_id


def enrich_decoded_decks(decoded_decks, existing_share_rows, existing_characters=None, existing_actions=None):
    """Hydrate known entries in decoded_decks with internal_id, element, cost and type."""
    existing_by_sid = {}
    for row in existing_share_rows or []:
        raw_sid = str(row.get("share_id", "")).strip()
        if raw_sid.isdigit():
            existing_by_sid[int(raw_sid)] = row
    char_by_sid, char_by_id = _index_existing_meta(existing_characters)
    action_by_sid, action_by_id = _index_existing_meta(existing_actions)

    for deck in decoded_decks or []:
        for group, is_character in (("characters", True), ("actions", False)):
            meta_by_sid = char_by_sid if is_character else action_by_sid
            meta_by_id = char_by_id if is_character else action_by_id
            for entry in deck.get(group) or []:
                if entry.get("kind") != "known":
                    continue
                sid = int(entry.get("share_id") or 0)
                if sid <= 0:
                    continue
                share_row = existing_by_sid.get(sid, {})
                if not entry.get("known_name") and share_row.get("name"):
                    entry["known_name"] = share_row.get("name", "")
                raw_iid = entry.get("internal_id")
                internal_id = int(raw_iid) if str(raw_iid if raw_iid is not None else "").strip().isdigit() else None
                if internal_id is None:
                    row_iid = str(share_row.get("internal_id", "")).strip()
                    if row_iid.isdigit():
                        internal_id = int(row_iid)
                meta = meta_by_sid.get(sid) or (meta_by_id.get(internal_id) if internal_id is not None else None)
                if internal_id is None and meta is not None:
                    meta_id = str(meta.get("id", "")).strip()
                    if meta_id.isdigit():
                        internal_id = int(meta_id)
                if internal_id is not None:
                    entry["internal_id"] = internal_id
                if meta is not None:
                    if meta.get("element") is not None:
                        entry["element"] = meta.get("element", "")
                    if not is_character:
                        if meta.get("cost") is not None:
                            entry["cost"] = str(meta.get("cost", ""))
                        if meta.get("type") is not None:
                            entry["type"] = meta.get("type", "")
    return decoded_decks


def _detect_order_conflicts(decoded_decks):
    """Detect pairwise relative-order contradictions of new share_ids across decks."""
    conflicts = []
    for group in ("characters", "actions"):
        seqs = [
            [
                int(entry["share_id"])
                for entry in (deck.get(group) or [])
                if entry.get("kind") != "known" and int(entry.get("share_id") or 0) > 0
            ]
            for deck in (decoded_decks or [])
        ]
        for i in range(len(seqs)):
            for j in range(i + 1, len(seqs)):
                pos_b = {sid: pos for pos, sid in enumerate(seqs[j])}
                common = [sid for sid in seqs[i] if sid in pos_b]
                for a_idx in range(len(common)):
                    for b_idx in range(a_idx + 1, len(common)):
                        sid_a, sid_b = common[a_idx], common[b_idx]
                        if pos_b[sid_a] > pos_b[sid_b]:
                            conflicts.append({
                                "group": group,
                                "deck_a": i + 1,
                                "deck_b": j + 1,
                                "share_ids": [sid_a, sid_b],
                                "message": f"分享码 #{i + 1} 与 #{j + 1} 中 #{sid_a} / #{sid_b} 顺序相反",
                            })
    return conflicts


def analyze_share_codes(
    codes,
    existing_share_rows,
    batch_characters,
    batch_actions,
    existing_characters=None,
    existing_actions=None,
):
    """Decode pasted deck codes, isolate new/placeholder share_ids, and flag gaps/shortfalls."""
    existing_by_sid = {}
    placeholder_sids = set()
    max_existing_sid = 0
    for row in existing_share_rows:
        sid = int(row["share_id"])
        max_existing_sid = max(max_existing_sid, sid)
        existing_by_sid[sid] = row
        if is_unknown_placeholder(row.get("name", "")) is not None:
            placeholder_sids.add(sid)

    def deck_entries(share_ids):
        entries = {}
        for sid in share_ids:
            if sid <= 0:
                continue
            if sid not in entries:
                kind = "placeholder" if sid in placeholder_sids else ("known" if sid in existing_by_sid else "new")
                share_row = existing_by_sid.get(sid, {})
                entries[sid] = {
                    "share_id": sid,
                    "count": 0,
                    "kind": kind,
                    "known_name": share_row.get("name", ""),
                }
            entries[sid]["count"] += 1
        return list(entries.values())

    decoded_codes = []
    decoded_decks = []
    errors = []
    new_char_sids = []
    new_action_sids = []
    seen_char = set()
    seen_action = set()

    for idx, raw_code in enumerate(codes):
        code = "".join(str(raw_code or "").split())
        if not code:
            continue
        try:
            sids = decode_share_code(code)
        except ValueError as exc:
            errors.append(f"第 {idx + 1} 条分享码：{exc}")
            continue
        char_slice = sids[:NUM_CHARACTERS]
        action_slice = sids[NUM_CHARACTERS:]
        decoded_codes.append({"index": idx, "code": code, "characters": char_slice, "actions": action_slice})
        decoded_decks.append({
            "index": idx,
            "code": code,
            "characters": deck_entries(char_slice),
            "actions": deck_entries(action_slice),
        })
        for sid in char_slice:
            if sid > 0 and (sid not in existing_by_sid or sid in placeholder_sids) and sid not in seen_char:
                seen_char.add(sid)
                new_char_sids.append(sid)
        for sid in action_slice:
            if sid > 0 and (sid not in existing_by_sid or sid in placeholder_sids) and sid not in seen_action:
                seen_action.add(sid)
                new_action_sids.append(sid)

    enrich_decoded_decks(decoded_decks, existing_share_rows, existing_characters, existing_actions)
    order_conflicts = _detect_order_conflicts(decoded_decks)

    ordered_new_char_sids = list(new_char_sids)
    ordered_new_action_sids = list(new_action_sids)
    new_char_sids.sort()
    new_action_sids.sort()
    all_new_sids = sorted(set(new_char_sids) | set(new_action_sids))
    placeholder_fills = sorted(sid for sid in all_new_sids if sid in placeholder_sids)
    appended_sids = [sid for sid in all_new_sids if sid > max_existing_sid]
    gaps = []
    if appended_sids:
        expected_range = range(max_existing_sid + 1, max(appended_sids) + 1)
        appended_set = set(appended_sids)
        gaps = [sid for sid in expected_range if sid not in appended_set]

    warnings = []
    expected_chars = len(batch_characters)
    expected_actions = len(batch_actions)
    if len(new_char_sids) != expected_chars:
        warnings.append(
            f"角色牌数量不匹配：分享码解出 {len(new_char_sids)} 张新角色，当前批次为 {expected_chars} 张。"
        )
    if len(new_action_sids) != expected_actions:
        warnings.append(
            f"行动牌数量不匹配：分享码解出 {len(new_action_sids)} 张新行动卡，当前批次为 {expected_actions} 张。"
        )
    if gaps:
        warnings.append(
            f"检测到不连续的断号 share_id：{gaps}，建议补齐 Unknown<id> 占位卡。"
        )
    if placeholder_fills:
        warnings.append(
            f"解码出的 share_id {placeholder_fills} 命中了现有 Unknown 占位卡，将原地回填。"
        )
    for conflict in order_conflicts:
        warnings.append(conflict["message"])

    default_ids = compute_default_share_ids(
        batch_characters,
        batch_actions,
        {
            "ordered_new_char_sids": ordered_new_char_sids,
            "ordered_new_action_sids": ordered_new_action_sids,
            "new_char_sids": new_char_sids,
            "new_action_sids": new_action_sids,
        },
    )
    blocked_conflicts = detect_share_conflicts(
        batch_characters,
        batch_actions,
        {
            "order_conflicts": order_conflicts,
            "ordered_new_char_sids": ordered_new_char_sids,
            "ordered_new_action_sids": ordered_new_action_sids,
            "new_char_sids": new_char_sids,
            "new_action_sids": new_action_sids,
        },
    )

    return {
        "decoded_codes": decoded_codes,
        "decoded_decks": decoded_decks,
        "errors": errors,
        "order_conflicts": order_conflicts,
        "blocked_conflicts": blocked_conflicts,
        "default_ids": default_ids,
        "ordered_new_char_sids": ordered_new_char_sids,
        "ordered_new_action_sids": ordered_new_action_sids,
        "new_char_sids": new_char_sids,
        "new_action_sids": new_action_sids,
        "placeholder_fills": placeholder_fills,
        "gaps": gaps,
        "warnings": warnings,
        "max_existing_sid": max_existing_sid,
    }


def compute_default_share_ids(batch_characters, batch_actions, analysis):
    """Single source of truth for default share_id assignment across CLI, API, and UI."""
    chars = list(batch_characters or [])
    actions = list(batch_actions or [])
    ordered_char_sids = analysis.get("ordered_new_char_sids") or analysis.get("new_char_sids") or []
    ordered_action_sids = analysis.get("ordered_new_action_sids") or analysis.get("new_action_sids") or []

    type_rank = {t: idx for idx, t in enumerate(ACTION_TYPE_OPTIONS)}
    sorted_action_indices = sorted(
        range(len(actions)),
        key=lambda idx: (type_rank.get(actions[idx].get("type"), len(ACTION_TYPE_OPTIONS)), idx),
    )
    assigned_char_count = min(len(ordered_char_sids), len(chars))
    assigned_action_positions = set(sorted_action_indices[:len(ordered_action_sids)])
    used_sids = (
        {str(s) for s in ordered_char_sids[:assigned_char_count]}
        | {str(s) for s in ordered_action_sids[:len(sorted_action_indices)]}
    )

    char_ids = [""] * len(chars)
    for i in range(assigned_char_count):
        char_ids[i] = str(ordered_char_sids[i])
    for i in range(assigned_char_count, len(chars)):
        prev = str(chars[i].get("share_id") or "").strip()
        if prev and prev not in used_sids:
            char_ids[i] = prev
            used_sids.add(prev)

    action_ids = [""] * len(actions)
    for pos, sid in enumerate(ordered_action_sids):
        if pos < len(sorted_action_indices):
            action_ids[sorted_action_indices[pos]] = str(sid)
    for idx, card in enumerate(actions):
        if idx in assigned_action_positions:
            continue
        prev = str(card.get("share_id") or "").strip()
        if prev and prev not in used_sids:
            action_ids[idx] = prev
            used_sids.add(prev)
    return {"characters": char_ids, "actions": action_ids}


def detect_share_conflicts(batch_characters, batch_actions, analysis):
    """Detect cross-deck order contradictions and excess new share_ids."""
    conflicts = []
    for item in analysis.get("order_conflicts") or []:
        conflicts.append(item.get("message") or f"分享码 #{item.get('deck_a')} 与 #{item.get('deck_b')} 存在顺序冲突")
    ordered_char_sids = analysis.get("ordered_new_char_sids") or analysis.get("new_char_sids") or []
    ordered_action_sids = analysis.get("ordered_new_action_sids") or analysis.get("new_action_sids") or []
    char_count = len(batch_characters or [])
    action_count = len(batch_actions or [])
    if len(ordered_char_sids) > char_count:
        conflicts.append(f"解码出 {len(ordered_char_sids)} 个新角色编号，超出本批次 {char_count} 张新角色")
    if len(ordered_action_sids) > action_count:
        conflicts.append(f"解码出 {len(ordered_action_sids)} 个新行动卡编号，超出本批次 {action_count} 张新行动卡")
    return conflicts


def sync_talent_character_share_ids(characters, actions, old_char_sids):
    """Atomically remap Talent character_share_id when batch character share_ids change."""
    chars = list(characters or [])
    old_to_new = {}
    ambiguous = set()
    yatta_to_new = {}
    for idx, char in enumerate(chars):
        new_sid = str(char.get("share_id") or "").strip()
        yid = str(char.get("yatta_id") or "").strip()
        if yid and new_sid:
            yatta_to_new[yid] = new_sid
        if idx < len(old_char_sids):
            old_sid = str(old_char_sids[idx] or "").strip()
            if old_sid:
                if old_sid in old_to_new and old_to_new[old_sid] != new_sid:
                    ambiguous.add(old_sid)
                else:
                    old_to_new[old_sid] = new_sid
    for sid in ambiguous:
        old_to_new.pop(sid, None)

    for action in actions or []:
        if action.get("type") != "Talent":
            continue
        cur_csid = str(action.get("character_share_id") or "").strip()
        if cur_csid and cur_csid in old_to_new:
            action["character_share_id"] = old_to_new[cur_csid]
        elif not cur_csid:
            yid = str(action.get("character_yatta_id") or "").strip() or talent_character_yatta_id(action.get("yatta_id"))
            if yid and yid in yatta_to_new:
                action["character_share_id"] = yatta_to_new[yid]
                action["character_yatta_id"] = yid


def apply_share_code_analysis(batch, input_codes, analysis):
    """Apply clean share-code analysis to a batch or preserve existing IDs on conflict."""
    chars = batch.get("characters") or []
    actions = batch.get("actions") or []
    conflicts = analysis.get("blocked_conflicts")
    if conflicts is None:
        conflicts = detect_share_conflicts(chars, actions, analysis)
    if conflicts:
        batch["share_codes"] = {
            "input_codes": list(input_codes),
            "analysis": analysis,
            "blocked_conflicts": list(conflicts),
        }
        return {"applied": False, "blocked_conflicts": list(conflicts)}

    default_ids = analysis.get("default_ids") or compute_default_share_ids(chars, actions, analysis)
    old_char_sids = [str(c.get("share_id") or "").strip() for c in chars]
    for idx, char in enumerate(chars):
        if idx < len(default_ids["characters"]):
            char["share_id"] = str(default_ids["characters"][idx])
    for idx, action in enumerate(actions):
        if idx < len(default_ids["actions"]):
            action["share_id"] = str(default_ids["actions"][idx])
    sync_talent_character_share_ids(chars, actions, old_char_sids)
    batch["share_codes"] = {
        "input_codes": list(input_codes),
        "analysis": analysis,
        "initial_ids": default_ids,
    }
    wf = batch.setdefault("workflow_state", {})
    all_assigned = [str(c.get("share_id") or "").strip() for c in chars] + [
        str(a.get("share_id") or "").strip() for a in actions
    ]
    wf["share_ids_reviewed"] = bool(all_assigned) and all(all_assigned) and len(all_assigned) == len(set(all_assigned))
    if not wf.get("applied"):
        wf["dry_run_ok"] = False
    return {"applied": True, "blocked_conflicts": [], "initial_ids": default_ids}


def generate_test_deck_codes(
    new_char_sids,
    new_action_sids,
    fallback_char_sids,
    fallback_action_sids,
    key=None,
    allow_fallback_only=False,
):
    """Build 1..N valid 33-card test share codes covering all new characters and actions."""
    chars = [int(s) for s in new_char_sids if str(s).strip()]
    actions = [int(s) for s in new_action_sids if str(s).strip()]
    fb_chars = list(dict.fromkeys(int(s) for s in fallback_char_sids if int(s) not in chars))
    fb_actions = list(dict.fromkeys(int(s) for s in fallback_action_sids if int(s) not in actions))
    is_fallback = False
    if not chars and not actions:
        if not allow_fallback_only:
            return []
        is_fallback = True
    if len(chars) + len(fb_chars) < NUM_CHARACTERS:
        raise ValueError("Need at least 3 character share_ids to encode a test deck.")
    if not actions and not fb_actions:
        raise ValueError("Need at least 1 action share_id to encode a test deck.")

    if is_fallback:
        chosen_chars = random.sample(fb_chars, NUM_CHARACTERS)
        chosen_actions = random.sample(fb_actions, min(15, len(fb_actions)))
        deck_actions = []
        counts = {}
        for sid in chosen_actions + fb_actions:
            while counts.get(sid, 0) < 2 and len(deck_actions) < NUM_ACTIONS:
                deck_actions.append(sid)
                counts[sid] = counts.get(sid, 0) + 1
            if len(deck_actions) >= NUM_ACTIONS:
                break
        if len(deck_actions) < NUM_ACTIONS:
            raise ValueError("Not enough action cards available to pad 30 deck slots.")
        used_key = None if key is None else (int(key) & 0xFF)
        code, actual_key = encode_share_code(chosen_chars + deck_actions[:NUM_ACTIONS], key=used_key)
        return [{
            "deck_index": 1,
            "code": code,
            "key": actual_key,
            "character_share_ids": chosen_chars,
            "new_action_share_ids": [],
            "is_fallback": True,
        }]

    # Split characters in groups of 3 and actions in groups of 15 (2 copies each = 30 slots).
    char_chunks = [chars[i:i + NUM_CHARACTERS] for i in range(0, len(chars), NUM_CHARACTERS)] or [[]]
    action_chunks = [actions[i:i + 15] for i in range(0, len(actions), 15)] or [[]]
    deck_count = max(len(char_chunks), len(action_chunks))
    results = []
    for idx in range(deck_count):
        c_part = list(char_chunks[idx] if idx < len(char_chunks) else [])
        for pad in fb_chars:
            if len(c_part) >= NUM_CHARACTERS:
                break
            if pad not in c_part:
                c_part.append(pad)
        a_part = list(action_chunks[idx] if idx < len(action_chunks) else [])
        deck_actions = []
        for sid in a_part:
            deck_actions.append(sid)
        # Pad remaining action slots (max 2 copies per card).
        pool = list(a_part) + list(fb_actions)
        counts = {}
        for sid in deck_actions:
            counts[sid] = counts.get(sid, 0) + 1
        for sid in pool:
            while counts.get(sid, 0) < 2 and len(deck_actions) < NUM_ACTIONS:
                deck_actions.append(sid)
                counts[sid] = counts.get(sid, 0) + 1
            if len(deck_actions) >= NUM_ACTIONS:
                break
        if len(deck_actions) < NUM_ACTIONS:
            raise ValueError("Not enough action cards available to pad 30 deck slots.")
        used_key = None if key is None else ((int(key) + idx) & 0xFF)
        code, actual_key = encode_share_code(c_part[:NUM_CHARACTERS] + deck_actions[:NUM_ACTIONS], key=used_key)
        results.append({
            "deck_index": idx + 1,
            "code": code,
            "key": actual_key,
            "character_share_ids": c_part[:NUM_CHARACTERS],
            "new_action_share_ids": a_part,
        })
    return results
