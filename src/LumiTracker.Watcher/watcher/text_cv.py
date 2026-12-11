"""Compact, deterministic text and HUD matchers without runtime OCR."""

import math

import cv2
import numpy as np

from .enums import ECtrlType, ETurn


V2_ARRAYS = {
    "digits_glyphs": (np.float32, (20, 20, 16)),
    "ctrls_strips": (np.float32, (13, 16, 48)),
    "ctrls_meta": (np.float32, (13, 2)),
    "turn_lab": (np.uint8, (2, 16, 16, 3)),
    "tuning_chevron": (np.float32, (24, 24)),
}
ROUND_IDS = tuple(range(7, 10))
PHASE_ACTION_IDS = tuple(range(10, 13))
GAME_OVER_IDS = tuple(range(1, 7))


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


def ExtractControlStrip(bgr_crop, gray_crop=None, check_chroma=True):
    gray = cv2.cvtColor(bgr_crop[:, :, :3], cv2.COLOR_BGR2GRAY) if gray_crop is None else gray_crop
    binary, (x, y, w, h) = foreground(gray)
    if w <= 8 or h <= 6:
        return np.zeros((16, 48), np.float32), np.zeros(2, np.float32)
    strip = cv2.resize(binary[y:y+h, x:x+w], (48, 16), interpolation=cv2.INTER_AREA)
    chroma = 0.0
    if check_chroma:
        lab = cv2.cvtColor(bgr_crop[y:y+h, x:x+w, :3], cv2.COLOR_BGR2LAB)
        chroma = float(lab[:, :, 2][binary[y:y+h, x:x+w] > 0].mean()) - 128.0
    return normalize(cv2.blur(strip.astype(np.float32), (3, 3))), np.array([math.log(w / h), chroma], np.float32)


def MatchDigit(binary, templates, is_cost=False):
    query = ExtractDigitGlyph(binary)
    bank = templates["digits_glyphs"][10:20] if is_cost else templates["digits_glyphs"][:10]
    scores = bank.reshape(10, -1) @ query.ravel()
    order = np.argsort(-scores, kind="stable")
    best, margin = float(scores[order[0]]), float(scores[order[0]] - scores[order[1]])
    accepted = (best >= 0.68 and margin >= 0.05) or (best >= 0.80 and margin >= 0.02)
    return (int(order[0]) if accepted else -1), max(0.0, (1.0 - best) * 100.0)


def MatchControlBanner(bgr_crop, gray_crop, templates, allowed_ids, check_chroma=False):
    query, meta = ExtractControlStrip(bgr_crop, gray_crop, check_chroma)
    candidates = []
    for identity in allowed_ids:
        identity = identity.value if isinstance(identity, ECtrlType) else identity
        if abs(float(meta[0] - templates["ctrls_meta"][identity, 0])) > 0.45:
            continue
        if check_chroma and ((ECtrlType.IsGameWin(identity) and meta[1] <= -2.0)
                             or (ECtrlType.IsGameLose(identity) and meta[1] >= 2.0)):
            continue
        candidates.append((float(np.sum(query * templates["ctrls_strips"][identity])), identity))
    candidates.sort(reverse=True)
    if not candidates:
        return -1, 100.0
    score, identity = candidates[0]
    margin = score - candidates[1][0] if len(candidates) > 1 else 1.0
    threshold = 0.76 if len(allowed_ids) == 1 else 0.72
    return (identity if score >= threshold and margin >= 0.06 else -1), max(0.0, (1.0 - score) * 100.0)


def MatchTurn(bgr_crop, templates):
    lab = cv2.cvtColor(cv2.resize(bgr_crop[:, :, :3], (16, 16), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2LAB)
    if float(lab[:, :, 0].mean()) < 55.0:
        return ETurn.Null, 100.0
    scores = []
    for template in templates["turn_lab"]:
        luminance = float(np.sum(normalize(lab[:, :, 0]) * normalize(template[:, :, 0])))
        chroma = lab[:, :, 1:].astype(np.float32) - 128.0
        reference = template[:, :, 1:].astype(np.float32) - 128.0
        chroma_score = float(np.sum(chroma * reference) / max(np.linalg.norm(chroma) * np.linalg.norm(reference), 1e-8))
        scores.append(0.60 * luminance + 0.40 * chroma_score)
    b_signed = float(lab[:, :, 2].mean()) - 128.0
    index = int(np.argmax(scores))
    accepted = scores[index] >= 0.62 and scores[index] > scores[1-index]
    accepted = accepted and (b_signed >= 12.0 if index == 0 else b_signed <= 3.0)
    return ((ETurn.My if index == 0 else ETurn.Op) if accepted else ETurn.Null), max(0.0, (1.0 - scores[index]) * 100.0)


def MakeSyntheticChevron():
    image = np.zeros((24, 24), np.uint8)
    for x in (3, 12):
        cv2.polylines(image, [np.array([(x, 4), (x+7, 12), (x, 20)], np.int32)], False, 255, 2, cv2.LINE_AA)
    return normalize(image)


def MatchTuningChevron(gray_crop, template, width, height):
    size = (max(24, round(gray_crop.shape[1] * 24 / max(1, width))),
            max(24, round(gray_crop.shape[0] * 24 / max(1, height))))
    roi = cv2.resize(gray_crop, size, interpolation=cv2.INTER_AREA if width > 24 else cv2.INTER_LINEAR)
    return float(cv2.minMaxLoc(cv2.matchTemplate(roi.astype(np.float32), template, cv2.TM_CCOEFF_NORMED))[1])
