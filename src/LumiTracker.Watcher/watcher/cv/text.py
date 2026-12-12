"""Compact, deterministic text and HUD matchers without runtime OCR."""

import math
from functools import lru_cache

import cv2
import numpy as np

from watcher.enums import ETurn


REQUIRED_CONTROL_ARRAYS = {
    "digits_glyphs": (np.float32, (20, 20, 16)),
    "ctrls_strips": (np.float32, (None, 16, 48)),
    "ctrls_meta": (np.float32, (None,)),
    "turn_lab": (np.uint8, (2, 16, 16, 3)),
    "tuning_chevron": (np.float32, (24, 24)),
    "history_icon": (np.float32, (24, 24)),
}


def ValidateControlTemplates(templates, cv_meta):
    texts = cv_meta.get("control_texts")
    groups = cv_meta.get("control_groups")
    if not isinstance(texts, list) or not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
        raise ValueError("Invalid control_texts")
    required = {"game_start", "game_over_win", "game_over_lose", "round", "phase_action"}
    if not isinstance(groups, dict) or not required.issubset(groups):
        raise ValueError("Invalid control_groups")
    ids = []
    for name, group in groups.items():
        if not name or not isinstance(group, dict):
            raise ValueError("Invalid control group")
        threshold = group.get("threshold")
        members = group.get("ids")
        if (type(threshold) not in (int, float) or not 0 < threshold <= 1
                or group.get("chroma") not in (None, "warm", "cool")
                or not isinstance(members, list) or not members or any(type(i) is not int for i in members)):
            raise ValueError("Invalid control group: " + name)
        ids.extend(members)
    if sorted(ids) != list(range(len(texts))):
        raise ValueError("Control groups must partition the catalog")
    for name, (dtype, shape) in REQUIRED_CONTROL_ARRAYS.items():
        if shape[0] is None:
            shape = (len(texts), *shape[1:])
        array = templates.get(name)
        if array is None or array.dtype != dtype or array.shape != shape or not np.isfinite(array).all():
            raise ValueError("Invalid template array: " + name)
        array.setflags(write=False)
    return set(REQUIRED_CONTROL_ARRAYS)


def ControlGroupForId(control_groups, identity):
    if identity < 0:
        return None
    for name, group in control_groups.items():
        if identity in group["ids"]:
            return name
    return None


def GroupControlIds(db, *group_names):
    groups = db.data["cv_meta"]["control_groups"]
    selected = [groups[name] for name in group_names]
    ids = tuple(i for group in selected for i in group["ids"])
    colors = {i: group["chroma"] for group in selected if group.get("chroma") for i in group["ids"]}
    thresholds = {group["threshold"] for group in selected}
    return ids, colors, thresholds.pop() if len(thresholds) == 1 else None


def normalize(values):
    values = np.asarray(values, dtype=np.float32)
    values = values - values.mean()
    return values / max(float(np.linalg.norm(values)), 1e-8)


def foreground(gray):
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return binary, cv2.boundingRect(binary)


def ExtractDigitGlyph(binary):
    x, y, w, h = cv2.boundingRect(binary)
    canvas = np.zeros((20, 16), dtype=np.float32)
    if w < 2 or h < 4:
        return canvas
    scale = min(14.0 / w, 18.0 / h)
    width, height = max(1, round(w * scale)), max(1, round(h * scale))
    glyph = cv2.resize(binary[y:y+h, x:x+w], (width, height),
                       interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    left, top = (16 - width) // 2, (20 - height) // 2
    canvas[top:top+height, left:left+width] = glyph
    return normalize(cv2.blur(canvas, (3, 3)))


def ExtractControlStrip(gray):
    binary, (x, y, w, h) = foreground(gray)
    if w <= 8 or h <= 6:
        raise ValueError("Empty control glyph")
    strip = cv2.resize(binary[y:y+h, x:x+w], (48, 16), interpolation=cv2.INTER_AREA)
    return normalize(cv2.blur(strip.astype(np.float32), (3, 3))), math.log(w / h)


def MatchDigit(binary, templates, is_cost=False):
    query = ExtractDigitGlyph(binary)
    bank = templates["digits_glyphs"][10:20] if is_cost else templates["digits_glyphs"][:10]
    scores = bank.reshape(10, -1) @ query.ravel()
    order = np.argsort(-scores, kind="stable")
    best, margin = float(scores[order[0]]), float(scores[order[0]] - scores[order[1]])
    accepted = (best >= 0.68 and margin >= 0.05) or (best >= 0.80 and margin >= 0.02)
    return (int(order[0]) if accepted else -1), max(0.0, (1.0 - best) * 100.0)


def MatchControlBanner(bgr_crop, gray_crop, templates, allowed_ids, control_groups=None, chroma_by_id=None,
                       threshold=None, check_chroma=False, precomputed_binary=None):
    if precomputed_binary is None:
        gray = cv2.cvtColor(bgr_crop, cv2.COLOR_BGR2GRAY) if gray_crop is None else gray_crop
        binary, (x, y, w, h) = foreground(gray)
    else:
        binary = precomputed_binary
        x, y, w, h = cv2.boundingRect(binary)
    if w <= 8 or h <= 6:
        return -1, 100.0
    ids = np.asarray(allowed_ids, dtype=np.intp)
    ids = ids[np.abs(math.log(w / h) - templates["ctrls_meta"][ids]) <= 0.45]
    if not len(ids):
        return -1, 100.0
    strip = cv2.resize(binary[y:y+h, x:x+w], (48, 16), interpolation=cv2.INTER_AREA)
    query = normalize(cv2.blur(strip.astype(np.float32), (3, 3)))
    scores = templates["ctrls_strips"][ids].reshape(len(ids), -1) @ query.ravel()
    groups = (control_groups or {}).values()
    thresholds = {i: g["threshold"] for g in groups for i in g["ids"]} if threshold is None else {}
    default = 0.72 if threshold is None else threshold
    best = float(np.max(scores))
    if best < (min(thresholds.get(i, default) for i in ids) if thresholds else default):
        return -1, max(0.0, (1.0 - best) * 100.0)
    if check_chroma:
        lab = cv2.cvtColor(bgr_crop[y:y+h, x:x+w, :3], cv2.COLOR_BGR2LAB)
        chroma = float(lab[:, :, 2][binary[y:y+h, x:x+w] > 0].mean()) - 128.0
        colors = chroma_by_id or {i: g.get("chroma") for g in groups for i in g["ids"]}
        eligible = np.asarray([not ((colors.get(i) == "warm" and chroma <= -2.0)
                                   or (colors.get(i) == "cool" and chroma >= 2.0)) for i in ids])
        ids, scores = ids[eligible], scores[eligible]
    if not len(ids):
        return -1, 100.0
    order = np.lexsort((-ids, -scores))
    score, identity = float(scores[order[0]]), int(ids[order[0]])
    margin = score - float(scores[order[1]]) if len(order) > 1 else 1.0
    return (identity if score >= thresholds.get(identity, default) and margin >= 0.06 else -1), max(0.0, (1.0 - score) * 100.0)


_turn_cache = None


def _turn_templates(bank):
    global _turn_cache
    key = (id(bank), bank.shape, bank.dtype.str, bank.tobytes())
    if _turn_cache is None or _turn_cache[0] != key:
        # Double accumulation keeps dot-product rounding within scalar tolerance.
        luminance = np.stack([normalize(template[:, :, 0]).ravel() for template in bank]).astype(np.float64)
        chroma = (bank[:, :, :, 1:].astype(np.float32) - 128.0).reshape(2, -1)
        _turn_cache = (key, luminance, chroma, np.linalg.norm(chroma, axis=1))
    return _turn_cache[1:]


def MatchTurn(bgr_crop, templates):
    bgr = bgr_crop
    if bgr.shape[:2] != (16, 16):
        bgr = cv2.resize(bgr, (16, 16), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(bgr[:, :, :3], cv2.COLOR_BGR2LAB)
    light_mean = float(lab[:, :, 0].sum()) * (1.0 / 256.0)
    if light_mean < 55.0:
        return ETurn.Null, 100.0
    luminance, reference, reference_norm = _turn_templates(templates["turn_lab"])
    query_l = lab[:, :, 0].astype(np.float32).ravel() - light_mean
    query_l /= max(math.sqrt(float(query_l @ query_l)), 1e-8)
    chroma = (lab[:, :, 1:].astype(np.float32) - 128.0).ravel()
    light_scores = luminance @ query_l
    chroma_scores = (reference @ chroma) / np.maximum(math.sqrt(float(chroma @ chroma)) * reference_norm, 1e-8)
    scores = [0.60 * float(light) + 0.40 * float(color) for light, color in zip(light_scores, chroma_scores)]
    b_signed = float(lab[:, :, 2].sum()) * (1.0 / 256.0) - 128.0
    index = int(np.argmax(scores))
    accepted = scores[index] >= 0.62 and scores[index] > scores[1-index]
    accepted = accepted and (b_signed >= 12.0 if index == 0 else b_signed <= 3.0)
    return ((ETurn.My if index == 0 else ETurn.Op) if accepted else ETurn.Null), max(0.0, (1.0 - scores[index]) * 100.0)


def MatchIconTemplate(gray_crop, template, target_size=(24, 24), template_box_size=None, search=False):
    width, height = template_box_size or (gray_crop.shape[1], gray_crop.shape[0])
    size = target_size
    if search:
        tw, th = target_size
        size = (max(tw, round(gray_crop.shape[1] * tw / width)),
                max(th, round(gray_crop.shape[0] * th / height)))
    roi = cv2.resize(gray_crop, size, interpolation=cv2.INTER_AREA if width >= target_size[0] else cv2.INTER_LINEAR)
    if not search:
        score = float(normalize(roi).ravel() @ template.ravel())
        return max(-1.0, min(1.0, score))
    return float(cv2.minMaxLoc(cv2.matchTemplate(roi.astype(np.float32), template, cv2.TM_CCOEFF_NORMED))[1])


def MatchTuningChevron(gray_crop, template, width, height):
    return MatchIconTemplate(gray_crop, template, template_box_size=(width, height), search=True)


@lru_cache(maxsize=1)
def _replay_templates():
    templates = []
    for scale in (0.88, 0.96, 1.04, 1.12):
        w, h = round(42 * scale), round(20 * scale)
        y, x = np.mgrid[:h, :w].astype(np.float32)
        x, y = (x + 0.5) / scale, (y + 0.5) / scale
        left = np.hypot(x - 10.5, y - 10)
        right = np.hypot(x - 31.5, y - 10)
        capsule = np.hypot(x - np.clip(x, 10, 32), y - 10) < 9.5
        mask = capsule & (left >= 2.8) & (right >= 2.8)
        rings = [(r >= 2.8) & (r <= 6.4) for r in (left, right)]
        background = mask & (left > 7.2) & (right > 7.2)
        target = (rings[0] | rings[1]).astype(np.float32)
        weights = mask.astype(np.float32)
        target = (target - target[mask].mean()) * weights
        templates.append((target, weights, rings, background, float(np.sum(target * target))))
    return templates


def MatchReplayControlBar(bgr_crop):
    if bgr_crop is None or not bgr_crop.size:
        return False, 0.0, 0.0
    resized = cv2.resize(bgr_crop, (68, 31), interpolation=cv2.INTER_LINEAR)
    gray = resized if resized.ndim == 2 else cv2.cvtColor(
        resized, cv2.COLOR_BGRA2GRAY if resized.shape[2] == 4 else cv2.COLOR_BGR2GRAY)
    gray = gray.astype(np.float32)
    best = (False, 0.0, 0.0)
    gray_sq = gray * gray
    for target, mask, rings, background, energy in _replay_templates():
        count = float(mask.sum())
        total = cv2.matchTemplate(gray, mask, cv2.TM_CCORR)
        squared = cv2.matchTemplate(gray_sq, mask, cv2.TM_CCORR)
        numerator = cv2.matchTemplate(gray, target, cv2.TM_CCORR)
        variance = np.maximum(squared - total * total / count, 0.0)
        scores = np.divide(numerator, np.sqrt(np.maximum(variance * energy, 1e-6)),
                           out=np.zeros_like(numerator), where=variance >= count)
        np.clip(scores, -1.0, 1.0, out=scores)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        patch = gray[y:y+mask.shape[0], x:x+mask.shape[1]]
        contrast = min(float(patch[ring].mean() - patch[background].mean()) for ring in rings)
        accepted = score >= 0.70 and contrast >= 45.0
        if (accepted, score) > best[:2]:
            best = (accepted, float(score), contrast)
    return best


def ReadDiceCount(bgr_or_gray_crop, digits_glyphs):
    if bgr_or_gray_crop is None or not bgr_or_gray_crop.size:
        return -1
    gray = (bgr_or_gray_crop if bgr_or_gray_crop.ndim == 2 else
            cv2.cvtColor(bgr_or_gray_crop[:, :, :3], cv2.COLOR_BGR2GRAY))
    h, w = gray.shape
    y, x = np.ogrid[:h, :w]
    inside = ((x - (w - 1) / 2) / (0.30 * w)) ** 2 + ((y - (h - 1) / 2) / (0.30 * h)) ** 2 <= 1
    binary = ((gray >= 185) & inside).astype(np.uint8) * 255
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = sorted(cv2.boundingRect(contour) for contour in contours)
    boxes = [(x, y, cw, ch) for x, y, cw, ch in boxes if ch >= 0.22 * h and cw >= 3]
    if not 1 <= len(boxes) <= 2:
        return -1
    templates = digits_glyphs if isinstance(digits_glyphs, dict) else {"digits_glyphs": digits_glyphs}
    value = 0
    for x, y, cw, ch in boxes:
        digit, _ = MatchDigit(binary[y:y+ch, x:x+cw], templates, is_cost=False)
        if digit < 0:
            return -1
        value = value * 10 + digit
    return value if value <= 16 else -1
