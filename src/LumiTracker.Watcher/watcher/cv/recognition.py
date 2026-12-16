"""Shared deterministic Lab descriptors and exact card matching."""

from dataclasses import dataclass
from functools import lru_cache
import math

import cv2
import numpy as np


DESCRIPTOR_VERSION = 3
L1_SIZE = (16, 24)
L2_SIZE = (48, 72)
SHIFT_RADIUS = 4
SAFE_BOXES = {
    "action": (0.09, 0.07, 0.91, 0.92),
    "char": (0.10, 0.08, 0.90, 0.90),
    "char_ingame": (0.10, 0.08, 0.90, 0.90),
}


def descriptor_metadata():
    return {
        "descriptor_version": DESCRIPTOR_VERSION,
        "l1_size": list(L1_SIZE),
        "l2_size": list(L2_SIZE),
        "safe_boxes": {kind: list(box) for kind, box in SAFE_BOXES.items()},
        "overlay_exclusions": {
            "action": [[0.0, 0.0, 0.30, 0.24], [0.72, 0.0, 1.0, 0.22]],
            "char": [[0.0, 0.0, 0.30, 0.25]],
            "char_ingame": [[0.0, 0.0, 0.28, 0.68], [0.84, 0.0, 1.0, 1.0],
                            [0.0, 0.84, 1.0, 1.0]],
        },
        "luminance_weight": 0.60,
        "chroma_weight": 0.40,
        "chroma_floor": 80.0,
        "shift_radius": SHIFT_RADIUS,
    }


@lru_cache(maxsize=None)
def safe_mask(kind="action", size=L2_SIZE):
    width, height = size
    x0, y0, x1, y1 = SAFE_BOXES[kind]
    xs = x0 + (np.arange(width) + 0.5) / width * (x1 - x0)
    ys = y0 + (np.arange(height) + 0.5) / height * (y1 - y0)
    xx, yy = np.meshgrid(xs, ys)
    if kind == "action":
        mask = ~(((xx < 0.30) & (yy < 0.24)) | ((xx > 0.72) & (yy < 0.22)))
    elif kind == "char_ingame":
        mask = ~(((xx < 0.28) & (yy < 0.68)) | (xx > 0.84) | (yy > 0.84))
    else:
        mask = ~((xx < 0.30) & (yy < 0.25))
    mask.setflags(write=False)
    return mask


@lru_cache(maxsize=None)
def action_center_mask(size=L1_SIZE):
    x0, _, x1, _ = SAFE_BOXES["action"]
    xs = x0 + (np.arange(size[0]) + 0.5) / size[0] * (x1 - x0)
    mask = safe_mask("action", size) & (xs < 0.75)
    mask.setflags(write=False)
    return mask


def _image_and_bounds(image, kind):
    if image is None or image.ndim != 3 or image.shape[2] < 3 or min(image.shape[:2]) < 2:
        return None, None
    if image.dtype != np.uint8:
        if not np.isfinite(image).all():
            return None, None
        image = np.clip(image, 0, 255).astype(np.uint8)
    height, width = image.shape[:2]
    x0, y0, x1, y1 = SAFE_BOXES[kind]
    left, top = round(x0 * width), round(y0 * height)
    right, bottom = round(x1 * width), round(y1 * height)
    if right <= left or bottom <= top:
        return None, None
    return (image[:, :, :3] if image.shape[2] > 4 else image), (left, top, right, bottom)


def extract_l1_lab(image, kind="action"):
    image, bounds = _image_and_bounds(image, kind)
    if bounds is None:
        return None
    left, top, right, bottom = bounds
    roi = image[top:bottom, left:right]
    sy, sx = max(1, roi.shape[0] // 48), max(1, roi.shape[1] // 32)
    bgr = cv2.resize(roi[::sy, ::sx], L1_SIZE, interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(bgr[:, :, :3], cv2.COLOR_BGR2LAB)


def extract_l1_labs_batch(images, kind="action"):
    labs = [None] * len(images)
    indices, bgrs = [], []
    for index, image in enumerate(images):
        image, bounds = _image_and_bounds(image, kind)
        if bounds is None:
            continue
        left, top, right, bottom = bounds
        roi = image[top:bottom, left:right]
        sy, sx = max(1, roi.shape[0] // 48), max(1, roi.shape[1] // 32)
        bgrs.append(cv2.resize(roi[::sy, ::sx], L1_SIZE, interpolation=cv2.INTER_AREA)[:, :, :3])
        indices.append(index)
    if bgrs:
        tiles = cv2.cvtColor(np.concatenate(bgrs, axis=0), cv2.COLOR_BGR2LAB)
        tiles = tiles.reshape(len(bgrs), L1_SIZE[1], L1_SIZE[0], 3)
        if len(bgrs) == len(images):
            return tiles
        for index, lab in zip(indices, tiles):
            labs[index] = lab
    return labs


def vectors_from_labs_batch(labs, mask, flat_indices=None):
    flat_indices = np.flatnonzero(mask) if flat_indices is None else flat_indices
    count = len(flat_indices)
    result = np.zeros((len(labs), count * 3), dtype=np.float32)
    indices = None if isinstance(labs, np.ndarray) else [i for i, lab in enumerate(labs) if lab is not None]
    if not len(labs) or indices == []:
        return result
    tiles = labs if indices is None else np.stack([labs[i] for i in indices])
    pixels = tiles.reshape(len(tiles), -1, 3)[:, flat_indices].astype(np.float32)
    vectors = result if indices is None else np.empty((len(indices), count * 3), np.float32)
    luminance = vectors[:, :count]
    luminance[:] = pixels[:, :, 0]
    luminance -= luminance.sum(axis=1, keepdims=True) * (1.0 / count)
    luminance_norm = np.sqrt(np.einsum("ij,ij->i", luminance, luminance))
    luminance /= luminance_norm[:, None] + 1e-4
    luminance[luminance_norm <= 1e-2] = 0
    luminance *= math.sqrt(0.60)
    chroma = vectors[:, count:]
    chroma[:] = pixels[:, :, 1:].reshape(len(tiles), -1)
    chroma -= 128.0
    chroma /= np.sqrt(np.einsum("ij,ij->i", chroma, chroma))[:, None] + 80.0
    chroma *= math.sqrt(0.40)
    norms = np.sqrt(np.einsum("ij,ij->i", vectors, vectors))
    valid = np.isfinite(norms) & (norms >= 1e-3)
    vectors /= np.where(valid, norms, 1.0)[:, None]
    vectors[~valid] = 0
    if indices is not None:
        result[indices] = vectors
    return result


def vector_from_lab(lab, mask):
    result = np.zeros(int(mask.sum()) * 3, dtype=np.float32)
    if lab is None:
        return result
    lab = lab[mask].astype(np.float32)
    luminance = lab[:, 0] - lab[:, 0].mean()
    luminance_norm = np.linalg.norm(luminance)
    if luminance_norm > 1e-2:
        luminance /= luminance_norm + 1e-4
    else:
        luminance.fill(0)
    chroma = (lab[:, 1:] - 128.0).ravel()
    chroma /= np.linalg.norm(chroma) + 80.0
    count = len(luminance)
    result[:count] = math.sqrt(0.60) * luminance
    result[count:] = math.sqrt(0.40) * chroma
    norm = np.linalg.norm(result)
    if not np.isfinite(norm) or norm < 1e-3:
        result.fill(0)
    else:
        result /= norm
    return result


def extract_l1(image, kind="action"):
    return vector_from_lab(extract_l1_lab(image, kind), safe_mask(kind, L1_SIZE))


def extract_l2(image, kind="action"):
    image, bounds = _image_and_bounds(image, kind)
    if bounds is None:
        return np.zeros((L2_SIZE[1], L2_SIZE[0], 3), dtype=np.uint8)
    left, top, right, bottom = bounds
    bgr = cv2.resize(image[top:bottom, left:right], L2_SIZE, interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(bgr[:, :, :3], cv2.COLOR_BGR2LAB)


def extract_search(image, kind="action"):
    image, bounds = _image_and_bounds(image, kind)
    if bounds is None:
        return None
    left, top, right, bottom = bounds
    pad_x = max(1, round((right - left) * SHIFT_RADIUS / L2_SIZE[0]))
    pad_y = max(1, round((bottom - top) * SHIFT_RADIUS / L2_SIZE[1]))
    height, width = image.shape[:2]
    x0, y0 = left - pad_x, top - pad_y
    x1, y1 = right + pad_x, bottom + pad_y
    roi = image[max(y0, 0):min(y1, height), max(x0, 0):min(x1, width)]
    if y0 < 0 or x0 < 0 or y1 > height or x1 > width:
        roi = cv2.copyMakeBorder(roi, max(-y0, 0), max(y1 - height, 0),
                                 max(-x0, 0), max(x1 - width, 0), cv2.BORDER_REPLICATE)
    bgr = cv2.resize(roi, (L2_SIZE[0] + 2 * SHIFT_RADIUS, L2_SIZE[1] + 2 * SHIFT_RADIUS),
                     interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(bgr[:, :, :3], cv2.COLOR_BGR2LAB)


def score_patch(aligned_lab, template_lab, patch, mask=None):
    x0, y0, x1, y1 = patch
    if mask is None:
        mask = np.ones(template_lab.shape[:2], dtype=bool)
    valid = mask[y0:y1, x0:x1]
    query = aligned_lab[y0:y1, x0:x1][valid].astype(np.float32)
    template = template_lab[y0:y1, x0:x1][valid].astype(np.float32)
    if not len(query) or not np.isfinite(query).all() or not np.isfinite(template).all():
        return -1.0
    ql = query[:, 0] - query[:, 0].mean()
    tl = template[:, 0] - template[:, 0].mean()
    luminance = 0.0
    if np.std(ql) >= 2.0 and np.std(tl) >= 2.0:
        luminance = float(np.dot(ql, tl) / (np.linalg.norm(ql) * np.linalg.norm(tl)))
    qa = query[:, 1:].mean(axis=0) - 128.0
    ta = template[:, 1:].mean(axis=0) - 128.0
    chroma = float(np.dot(qa, ta) / (np.linalg.norm(qa) * np.linalg.norm(ta) + 1.0))
    return float(np.clip(0.60 * luminance + 0.40 * chroma, -1.0, 1.0))


def block_lab_means(lab, mask=None):
    mask = safe_mask("action", L2_SIZE) if mask is None else mask
    valid = mask.reshape(6, 12, 4, 12).transpose(0, 2, 1, 3).reshape(24, 144).astype(np.float32)
    counts = valid.sum(axis=1)
    safe_counts = np.maximum(counts, 1.0)
    blocks = lab.reshape(6, 12, 4, 12, 3).transpose(0, 2, 1, 3, 4).reshape(24, 144, 3).astype(np.float32)
    means = (blocks * valid[:, :, None]).sum(axis=1) / safe_counts[:, None]
    return means, counts


def score_tone_pair(aligned_lab, mask, ref_idx, act_idx, ref_tpl, ma_act, mb_act, sep):
    if aligned_lab is None:
        return 0.0
    qm, counts = block_lab_means(aligned_lab, mask)
    ref_keep = counts[ref_idx] >= 48.0
    act_keep = counts[act_idx] >= 48.0
    if int(ref_keep.sum()) < 2 or int(act_keep.sum()) < 3:
        return 0.0
    # Estimate global illumination/white-balance shift from the tightest half of unchanged anchor blocks.
    ref_deltas = qm[ref_idx[ref_keep]] - ref_tpl[ref_keep]
    pdist = np.linalg.norm(ref_deltas[:, None, :] - ref_deltas[None, :, :], axis=2)
    k_keep = max(2, len(ref_deltas) // 2)
    center = int(np.argmin(np.sort(pdist, axis=1)[:, :k_keep].sum(axis=1)))
    global_shift = np.median(ref_deltas[np.argsort(pdist[center])[:k_keep]], axis=0)
    q_corr = qm[act_idx[act_keep]] - global_shift
    da = np.linalg.norm(q_corr - ma_act[act_keep], axis=1)
    db = np.linalg.norm(q_corr - mb_act[act_keep], axis=1)
    # Trim localized shimmer outliers by keeping the best-fitting 60% of active blocks.
    k_act = max(3, (len(da) * 3) // 5)
    keep_act = np.argsort(np.minimum(da, db))[:k_act]
    return float(np.clip(np.median(((db - da) / sep[act_keep])[keep_act]), -1.0, 1.0))


@lru_cache(maxsize=None)
def _alignment_mask(kind):
    mask = cv2.erode(safe_mask(kind).astype(np.uint8),
                     np.ones((2 * SHIFT_RADIUS + 1, 2 * SHIFT_RADIUS + 1), np.uint8),
                     borderType=cv2.BORDER_CONSTANT, borderValue=0)
    mask.setflags(write=False)
    return mask


@lru_cache(maxsize=None)
def _alignment_weights(kind, scale=None):
    mask = _alignment_mask(kind) if scale is None else _scaled_mask(scale)[1]
    weights = mask.astype(np.float32)
    weights.setflags(write=False)
    return weights, max(float(weights.sum()), 1.0)


@lru_cache(maxsize=None)
def _block_mask_stats(kind, dx, dy, scale=None):
    base = safe_mask(kind) if scale is None else _scaled_mask(scale)[0]
    mask = base & _query_mask(kind, dx, dy)
    valid = mask.reshape(6, 12, 4, 12).transpose(0, 2, 1, 3).reshape(24, 144).astype(np.float32)
    counts = valid.sum(axis=1)
    safe_counts = np.maximum(counts, 1)
    usable = counts >= 72
    valid.setflags(write=False)
    usable.setflags(write=False)
    safe_counts.setflags(write=False)
    return valid, usable, safe_counts


@lru_cache(maxsize=16)
def _scaled_mask(scale):
    transform = cv2.getRotationMatrix2D((L2_SIZE[0] / 2, L2_SIZE[1] / 2), 0, scale)
    valid = cv2.erode(safe_mask("action").astype(np.uint8), np.ones((3, 3), np.uint8),
                      borderType=cv2.BORDER_CONSTANT, borderValue=0)
    mask = cv2.warpAffine(valid, transform, L2_SIZE,
                          flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT) != 0
    align_mask = cv2.erode((mask & safe_mask("action")).astype(np.uint8), np.ones((9, 9), np.uint8),
                           borderType=cv2.BORDER_CONSTANT, borderValue=0)
    mask.setflags(write=False)
    align_mask.setflags(write=False)
    return mask, align_mask


class PreparedTemplate:
    def __init__(self, template, kind, template_mask=None, align_mask=None, scale=None):
        self.kind = kind
        self._mask_scale = scale if scale is not None and scale != 1.0 else None
        self._cached_mask = template_mask is None or self._mask_scale is not None
        self.mask = safe_mask(kind) if template_mask is None else template_mask
        if self._mask_scale is not None:
            self.align_mask = _scaled_mask(self._mask_scale)[1]
            self.align_weights, self.align_count = _alignment_weights(kind, self._mask_scale)
        elif align_mask is not None:
            self.align_mask = align_mask
            self.align_weights = self.align_mask.astype(np.float32)
            self.align_count = max(float(self.align_weights.sum()), 1.0)
        elif template_mask is None:
            self.align_mask = _alignment_mask(kind)
            self.align_weights, self.align_count = _alignment_weights(kind)
        else:
            self.align_mask = cv2.erode(
                (self.mask & safe_mask(kind)).astype(np.uint8), np.ones((9, 9), np.uint8),
                borderType=cv2.BORDER_CONSTANT, borderValue=0)
            self.align_weights = self.align_mask.astype(np.float32)
            self.align_count = max(float(self.align_weights.sum()), 1.0)
        self.luminance = np.ascontiguousarray(template[:, :, 0], dtype=np.float32)
        mean_l = float((self.luminance * self.align_weights).sum()) / self.align_count
        centered = (self.luminance - mean_l) * self.align_weights
        energy = float(np.einsum("ij,ij->", centered, centered))
        self.nonflat = (energy / self.align_count) >= 4.0
        self.align_template = centered / max(math.sqrt(energy), 1e-6)
        blocks = template.reshape(6, 12, 4, 12, 3).transpose(0, 2, 1, 3, 4).reshape(24, 144, 3)
        self.block_l = np.ascontiguousarray(blocks[:, :, 0], dtype=np.float32)
        self.block_ab = np.ascontiguousarray(blocks[:, :, 1:], dtype=np.float32) - 128.0
        self.statistics = {}
        self.statistics_flat = {}

    def Statistics(self, dx, dy):
        key = (dx, dy)
        if key not in self.statistics:
            if self._cached_mask:
                valid, usable, safe_counts = _block_mask_stats(self.kind, dx, dy, self._mask_scale)
            else:
                mask = self.mask & _query_mask(self.kind, dx, dy)
                valid = mask.reshape(6, 12, 4, 12).transpose(0, 2, 1, 3).reshape(24, 144).astype(np.float32)
                counts = valid.sum(axis=1)
                usable = counts >= 72
                safe_counts = np.maximum(counts, 1)
            tl = self.block_l
            tl = (tl - (tl * valid).sum(axis=1)[:, None] / safe_counts[:, None]) * valid
            ta = self.block_ab * valid[:, :, None]
            if len(self.statistics) >= 9:
                oldest = next(iter(self.statistics))
                self.statistics.pop(oldest)
                self.statistics_flat.pop(oldest, None)
            self.statistics[key] = (valid, usable, safe_counts, tl,
                                     (tl * tl).sum(axis=1), ta, (ta * ta).sum(axis=(1, 2)))
        value = self.statistics.pop(key)
        self.statistics[key] = value
        return value

    def StatisticsFlat(self, dx, dy):
        key = (dx, dy)
        cached = self.statistics_flat.get(key)
        if cached is not None:
            return cached
        valid, usable, counts, tl, tl_energy, ta, ta_energy = self.Statistics(dx, dy)
        self.statistics_flat[key] = (valid, usable, counts, tl, tl_energy, ta.reshape(24, 288), ta_energy)
        return self.statistics_flat[key]


@lru_cache(maxsize=None)
def _query_mask(kind, dx, dy):
    mask = np.pad(safe_mask(kind), SHIFT_RADIUS, constant_values=False)
    mask = mask[SHIFT_RADIUS + dy:SHIFT_RADIUS + dy + 72,
                SHIFT_RADIUS + dx:SHIFT_RADIUS + dx + 48]
    mask.setflags(write=False)
    return mask


def _align_l2(search_lab, template_lab, kind="action", template_mask=None, prepared=None, alignment_cache=None):
    if (search_lab is None or (search_lab.dtype != np.uint8 and not np.isfinite(search_lab).all())
            or (template_lab.dtype != np.uint8 and not np.isfinite(template_lab).all())):
        return None, (0, 0), prepared
    height, width = template_lab.shape[:2]
    if search_lab.shape[0] < height or search_lab.shape[1] < width:
        return None, (0, 0), prepared
    prepared = PreparedTemplate(template_lab, kind, template_mask) if prepared is None else prepared
    if not prepared.nonflat:
        return None, (0, 0), prepared
    alignment_cache = {} if alignment_cache is None else alignment_cache
    key = id(prepared.align_mask)
    if key not in alignment_cache:
        search_l = search_lab[:, :, 0].astype(np.float32)
        search_l -= float(search_l.mean())
        sums = cv2.matchTemplate(search_l, prepared.align_weights, cv2.TM_CCORR)
        squares = cv2.matchTemplate(search_l * search_l, prepared.align_weights, cv2.TM_CCORR)
        norms = np.sqrt(np.maximum(squares - sums * sums / prepared.align_count, 0.0))
        alignment_cache[key] = (search_l, norms)
    search_l, norms = alignment_cache[key]
    if not np.any(norms > 0):
        return None, (0, 0), prepared
    numerator = cv2.matchTemplate(search_l, prepared.align_template, cv2.TM_CCORR)
    scores = np.divide(numerator, norms, out=np.full_like(numerator, -1.0), where=norms > 0)
    scores = np.where(np.isfinite(scores), scores, -1.0)
    y, x = np.unravel_index(int(np.argmax(scores)), scores.shape)
    if scores[y, x] <= -1.0:
        return None, (0, 0), prepared
    tied = scores >= scores[y, x] - 1e-4
    if np.count_nonzero(tied) > 1:
        mask = prepared.align_mask != 0
        template = template_lab[:, :, 0][mask].astype(np.float64)
        template -= template.mean()
        template_norm = np.linalg.norm(template)
        best = -float("inf")
        for ty, tx in np.argwhere(tied):
            query = search_lab[ty:ty + height, tx:tx + width, 0][mask].astype(np.float64)
            query -= query.mean()
            denominator = np.linalg.norm(query) * template_norm
            score = float(np.dot(query, template) / denominator) if denominator > 0 else -1.0
            if score > best:
                best, y, x = score, int(ty), int(tx)
    aligned = search_lab[y:y + height, x:x + width]
    offset_x = x - (search_lab.shape[1] - width) // 2
    offset_y = y - (search_lab.shape[0] - height) // 2
    return aligned, (int(offset_x), int(offset_y)), prepared


def score_l2(search_lab, template_lab, kind="action", template_mask=None, prepared=None, alignment_cache=None):
    aligned, (offset_x, offset_y), prepared = _align_l2(
        search_lab, template_lab, kind, template_mask, prepared, alignment_cache)
    if aligned is None:
        return -1.0, None, (0, 0)
    valid, usable, safe_counts, tl, tl_energy, ta, ta_energy = prepared.Statistics(int(offset_x), int(offset_y))
    if not np.any(usable):
        return -1.0, aligned, (int(offset_x), int(offset_y))
    query_blocks = aligned.reshape(6, 12, 4, 12, 3).transpose(0, 2, 1, 3, 4).reshape(24, 144, 3).astype(np.float32)
    ql = query_blocks[:, :, 0]
    ql = (ql - (ql * valid).sum(axis=1)[:, None] / safe_counts[:, None]) * valid
    ql_energy = (ql * ql).sum(axis=1)
    nonflat = (ql_energy >= 4.0 * safe_counts) & (tl_energy >= 4.0 * safe_counts)
    luminance = np.divide((ql * tl).sum(axis=1), np.sqrt(ql_energy * tl_energy),
                          out=np.zeros(24, np.float32), where=nonflat)
    qa = (query_blocks[:, :, 1:] - 128.0) * valid[:, :, None]
    chroma = (qa * ta).sum(axis=(1, 2)) / (np.sqrt((qa * qa).sum(axis=(1, 2)) * ta_energy) + 80.0)
    block_scores = np.sort(np.clip(0.60 * luminance + 0.40 * chroma, -1.0, 1.0)[usable])
    score = float(np.mean(block_scores[len(block_scores) // 4:]))
    return score, aligned, (int(offset_x), int(offset_y))


def score_l2_batch(search_lab, templates, kind="action", masks=None, prepared=None, alignment_cache=None):
    """Batch shared-mask alignment and reuse query planes across candidates."""
    count = len(templates)
    masks = [None] * count if masks is None else masks
    prepared = [None] * count if prepared is None else prepared
    alignment_cache = {} if alignment_cache is None else alignment_cache
    if search_lab is not None and "search_planes" not in alignment_cache:
        sl_f = search_lab[:, :, 0].astype(np.float32)
        sab_f = search_lab[:, :, 1:].astype(np.float32) - 128.0
        alignment_cache["search_planes"] = (sl_f, sab_f,
                                             sab_f[:, :, 0] ** 2 + sab_f[:, :, 1] ** 2)
    aligned = [_align_l2(search_lab, template, kind, mask, cached, alignment_cache)
               for template, mask, cached in zip(templates, masks, prepared)]
    results = []
    blocks_by_offset = alignment_cache.setdefault("blocks_by_offset", {})
    for image, (dx, dy), p in aligned:
        if image is None:
            results.append((-1.0, None, (0, 0)))
            continue
        rx = dx + (search_lab.shape[1] - 48) // 2
        ry = dy + (search_lab.shape[0] - 72) // 2
        if (rx, ry) not in blocks_by_offset:
            blocks = []
            for plane in alignment_cache["search_planes"]:
                crop = plane[ry:ry + 72, rx:rx + 48]
                if plane.ndim == 3:
                    blocks.append(crop.reshape(6, 12, 4, 12, 2).transpose(0, 2, 1, 3, 4).reshape(24, 288))
                else:
                    blocks.append(crop.reshape(6, 12, 4, 12).transpose(0, 2, 1, 3).reshape(24, 144))
            blocks_by_offset[rx, ry] = blocks
        ql, qab, qab2 = blocks_by_offset[rx, ry]
        valid, usable, sc, tl, tl_e, ta_288, ta_e = p.StatisticsFlat(dx, dy)
        qm = np.einsum("ij,ij->i", ql, valid) / sc
        ql_c = (ql - qm[:, None]) * valid
        ql_e = np.einsum("ij,ij->i", ql_c, ql_c)
        nonflat = (ql_e >= 4.0 * sc) & (tl_e >= 4.0 * sc)
        lum = np.divide(np.einsum("ij,ij->i", ql_c, tl), np.sqrt(ql_e * tl_e),
                        out=np.zeros(24, np.float32), where=nonflat)
        qa_e = np.einsum("ij,ij->i", qab2, valid)
        chr_s = np.einsum("ij,ij->i", qab, ta_288) / (np.sqrt(qa_e * ta_e) + 80.0)
        block_scores = np.sort(np.clip(0.60 * lum + 0.40 * chr_s, -1.0, 1.0)[usable])
        score = float(block_scores[len(block_scores) // 4:].mean()) if len(block_scores) else -1.0
        results.append((score, image, (dx, dy)))
    return results


@dataclass(frozen=True)
class RecognitionResult:
    card_id: int
    distance: float
    quality: float
    details: dict


class CardRecognizer:
    def __init__(self, data, templates, config=None):
        cv2.cvtColor(np.zeros((1, 1, 3), np.uint8), cv2.COLOR_BGR2LAB)
        self.data = data
        self.templates = templates
        self.templates_l1_T = {kind: np.ascontiguousarray(templates[kind + "_l1"].T)
                               for kind in ("action", "char", "char_ingame") if kind + "_l1" in templates}
        self.l1_mask_indices = {kind: np.flatnonzero(safe_mask(kind, L1_SIZE))
                                for kind in self.templates_l1_T}
        count = len(data["actions"])
        mask = action_center_mask()
        self.action_center_l1 = np.asarray([
            vector_from_lab(cv2.resize(lab, L1_SIZE, interpolation=cv2.INTER_AREA), mask)
            for lab in templates["action_l2"][:count]
        ], dtype=np.float32).reshape(count, int(mask.sum()) * 3)
        self.action_center_l1_T = np.ascontiguousarray(self.action_center_l1.T)
        self.action_center_mask_indices = np.flatnonzero(mask)
        self.l1_gate = getattr(config, "cv_l1_gate", 0.50)
        self.action_l1_gate = getattr(config, "cv_l1_gate", 0.62)
        self.l2_threshold = getattr(config, "cv_l2_threshold", 0.72)
        self.l2_strict = getattr(config, "cv_l2_strict", 0.88)
        self.margin_min = getattr(config, "cv_margin_min", 0.025)
        self.cluster_margin = getattr(config, "cv_cluster_margin", 0.02)
        self.char_ingame_l2_threshold = getattr(config, "cv_char_ingame_l2_threshold", 0.62)
        self.char_ingame_margin = getattr(config, "cv_char_ingame_margin", 0.10)
        self.clusters = data.get("cv_meta", {}).get("confusable_clusters", {})
        self.member_clusters = {}
        self.tone_pairs = {}
        self.scaled_templates = {}
        self.prepared_templates = {}
        for cluster in self.clusters.values():
            for member in cluster["members"]:
                self.member_clusters[int(member)] = cluster
        action_l2 = templates.get("action_l2")
        if action_l2 is not None:
            action_mask = safe_mask("action", L2_SIZE)
            for entry in data.get("cv_meta", {}).get("tone_pairs", []):
                a, b = int(entry["pair"][0]), int(entry["pair"][1])
                if a > b:
                    a, b = b, a
                ref_idx = np.asarray(entry["ref_blocks"], dtype=np.intp)
                act_idx = np.asarray(entry["act_blocks"], dtype=np.intp)
                ma, _ = block_lab_means(action_l2[a], action_mask)
                mb, _ = block_lab_means(action_l2[b], action_mask)
                ref_tpl = 0.5 * (ma[ref_idx] + mb[ref_idx])
                ma_act, mb_act = ma[act_idx], mb[act_idx]
                sep = np.maximum(np.linalg.norm(mb_act - ma_act, axis=1), 1.0)
                self.tone_pairs[(a, b)] = (ref_idx, act_idx, ref_tpl, ma_act, mb_act, sep)

    def _CanonicalId(self, index, kind, event):
        count = len(self.data["actions"])
        if kind != "action" or index < count:
            return index
        extra = index - count
        extras = self.data["extras"]
        expected = "MyPlayed" if extra < len(extras) // 2 else "OpPlayed"
        if getattr(event, "name", event) != expected:
            return -1
        return int(extras[extra])

    def RecognizeBatch(self, images, kinds, events=None, observed_costs=None, precomputed_l1=None, cost_readers=None):
        count = len(images)
        if len(kinds) != count:
            raise ValueError("Each image requires a recognition kind")
        events = [None] * count if events is None else events
        observed_costs = [None] * count if observed_costs is None else observed_costs
        if len(events) != count or len(observed_costs) != count:
            raise ValueError("Recognition metadata must align with images")
        if precomputed_l1 is not None and len(precomputed_l1) != count:
            raise ValueError("Precomputed descriptors must align with images")
        if cost_readers is not None and len(cost_readers) != count:
            raise ValueError("Cost readers must align with images")
        costs = {}

        def read_cost(index):
            if index not in costs:
                value = cost_readers[index]() if cost_readers[index] is not None else None
                costs[index] = value if value is not None and value >= 0 else None
            return costs[index]

        readers = [None if cost_readers is None else lambda i=i: read_cost(i) for i in range(count)]
        results = [RecognitionResult(-1, 100.0, 0.0, {"reason": "zero_energy"}) for _ in images]
        for kind in dict.fromkeys(kinds):
            indices = []
            rows = {}
            for index, image in enumerate(images):
                if kinds[index] != kind:
                    continue
                entry = None if precomputed_l1 is None else precomputed_l1[index]
                if entry is not None:
                    vector, sims = entry
                    vector, sims = np.asarray(vector), np.asarray(sims)
                    if (vector.ndim == 1 and np.isfinite(vector).all()
                            and np.linalg.norm(vector) >= 1e-3
                            and sims.ndim == 1 and sims.size > 0
                            and sims.size <= len(self.templates[kind + "_l1"])
                            and np.isfinite(sims).all()):
                        rows[index] = sims
                        continue
                indices.append(index)
            if indices:
                labs = extract_l1_labs_batch([images[i] for i in indices], kind)
                vectors = vectors_from_labs_batch(labs, safe_mask(kind, L1_SIZE), self.l1_mask_indices[kind])
                valid = np.isfinite(vectors).all(axis=1) & (np.linalg.norm(vectors, axis=1) >= 1e-3)
                selected = [i for i, keep in zip(indices, valid) if keep]
                if selected:
                    similarities = vectors[valid] @ self.templates_l1_T[kind]
                    rows.update(zip(selected, similarities))
            for index, similarities_row in rows.items():
                alignment_cache = {}
                results[index] = self._Recognize(images[index], kind, similarities_row,
                                                 events[index], observed_costs[index], cost_reader=readers[index],
                                                 alignment_cache=alignment_cache)
                details = results[index].details
                if (kind == "action" and results[index].card_id < 0
                        and details.get("reason") in ("l2_gate", "margin")
                        and details.get("l1", -1.0) >= 0.62 and details.get("l2", -1.0) >= 0.50):
                    retry = self._Recognize(images[index], kind, similarities_row,
                                            events[index], observed_costs[index], scale=1.20, cost_reader=readers[index],
                                            alignment_cache=alignment_cache)
                    if retry.card_id >= 0 or retry.details.get("l2", -1.0) > results[index].details.get("l2", -1.0):
                        results[index] = retry
        return results

    def _ScaledTemplate(self, index, scale):
        key = (index, scale)
        if key not in self.scaled_templates:
            transform = cv2.getRotationMatrix2D((L2_SIZE[0] / 2, L2_SIZE[1] / 2), 0, scale)
            template = cv2.warpAffine(self.templates["action_l2"][index], transform, L2_SIZE,
                                      flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            mask, _ = _scaled_mask(scale)
            self.scaled_templates[key] = (template, mask)
        return self.scaled_templates[key]

    def _Recognize(self, image, kind, similarities, event, observed_cost, scale=1.0, cost_reader=None, alignment_cache=None):
        if observed_cost is not None and observed_cost < 0:
            observed_cost = None
        l1_gate = self.action_l1_gate if kind == "action" else self.l1_gate
        l2_threshold = self.char_ingame_l2_threshold if kind == "char_ingame" else self.l2_threshold
        margin_min = self.char_ingame_margin if kind == "char_ingame" else self.margin_min
        details = {"l1": -1.0, "l2": -1.0, "margin": 0.0, "scale": scale, "candidates": []}
        partial = len(similarities) > 24
        if partial:
            k = min(24, len(similarities))
            top = np.argpartition(-similarities, k - 1)[:k]
            boundary = np.min(similarities[top])
            partial = np.count_nonzero(similarities >= boundary) == k
            if partial:
                order = top[np.lexsort((top, -similarities[top]))]
        if not partial:
            order = np.argsort(-similarities, kind="stable")
        candidates = {}
        while True:
            for index in order:
                canonical = self._CanonicalId(int(index), kind, event)
                if canonical >= 0 and canonical not in candidates:
                    candidates[canonical] = int(index)
                    if len(candidates) == 5:
                        break
            if len(candidates) == 5 or not partial:
                break
            order = np.argsort(-similarities, kind="stable")
            partial = False
        if not candidates:
            return RecognitionResult(-1, 100.0, 0.0, details)
        details["l1"] = float(similarities[next(iter(candidates.values()))])
        if not np.isfinite(details["l1"]) or details["l1"] < l1_gate:
            details["reason"] = "l1_gate"
            return RecognitionResult(-1, 100.0, 0.0, details)
        top_candidates = list(candidates.items())
        if (kind in ("action", "char", "char_ingame") and len(top_candidates) > 2
                and details["l1"] >= 0.85
                and details["l1"] - float(similarities[top_candidates[1][1]]) >= 0.12
                and top_candidates[0][0] not in self.member_clusters):
            candidates = dict(top_candidates[:2])
        alignment_cache = {} if alignment_cache is None else alignment_cache
        if "search" not in alignment_cache:
            alignment_cache["search"] = extract_search(image, kind)
        search = alignment_cache["search"]
        templates = self.templates["action_l2" if kind == "action" else "char_l2"]
        evaluated = {}

        def evaluate(pairs):
            pairs = list(pairs)
            batch, masks, prepared = [], [], []
            for canonical, index in pairs:
                template, mask = self._ScaledTemplate(index, scale) if scale != 1.0 else (templates[index], None)
                key = (kind, index, scale)
                if key not in self.prepared_templates:
                    if len(self.prepared_templates) >= 768:
                        self.prepared_templates.pop(next(iter(self.prepared_templates)))
                    align_mask = _scaled_mask(scale)[1] if scale != 1.0 else None
                    self.prepared_templates[key] = PreparedTemplate(template, kind, mask, align_mask, scale=scale)
                batch.append(template)
                masks.append(mask)
                prepared.append(self.prepared_templates[key])
            results = score_l2_batch(search, batch, kind, masks, prepared, alignment_cache)
            for (canonical, index), (score, aligned, offset) in zip(pairs, results):
                evaluated[canonical] = {"card_id": canonical, "template_id": index, "l2": score,
                                        "aligned": aligned, "offset": offset, "final": score}

        items = list(candidates.items())
        if scale != 1.0 and len(items) > 2:
            evaluate(items[:2])
            top_two = sorted(evaluated.values(), key=lambda item: (-item["l2"], item["card_id"]))
            if not (top_two[0]["l2"] >= 0.86 and top_two[0]["l2"] - top_two[1]["l2"] >= 0.08
                    and top_two[0]["card_id"] not in self.member_clusters):
                evaluate(items[2:])
        else:
            evaluate(items)
        ranked = sorted(evaluated.values(), key=lambda item: (-item["l2"], item["card_id"]))
        cluster = self.member_clusters.get(ranked[0]["card_id"]) if kind == "action" else None
        first_margin = ranked[0]["l2"] - ranked[1]["l2"] if len(ranked) > 1 else 1.0
        shared_cluster = cluster is not None and len(ranked) > 1 and ranked[1]["card_id"] in cluster["members"]
        first_margin_ok = first_margin >= margin_min or shared_cluster
        # Zoom templates have a different coordinate system from canonical patches.
        if (cluster and ranked[0]["l2"] >= l2_threshold - 0.12
                and ranked[0]["template_id"] < len(self.data["actions"])):
            for canonical in cluster["members"]:
                canonical = int(canonical)
                if canonical not in evaluated or evaluated[canonical]["template_id"] != canonical:
                    evaluate([(canonical, canonical)])
            for canonical in cluster["members"]:
                item = evaluated[int(canonical)]
                template, mask = self._ScaledTemplate(item["template_id"], scale) if scale != 1.0 else (templates[item["template_id"]], safe_mask(kind))
                patches = cluster["patches"]
                if scale != 1.0:
                    patches = [[max(0, round(24 + (patch[0] - 24) * scale)),
                                max(0, round(36 + (patch[1] - 36) * scale)),
                                min(48, round(24 + (patch[2] - 24) * scale)),
                                min(72, round(36 + (patch[3] - 36) * scale))] for patch in patches]
                dx, dy = item["offset"]
                mask = mask & _query_mask(kind, dx, dy)
                scores = [score_patch(item["aligned"], template, patch, mask)
                          for patch in patches] if item["aligned"] is not None else [-1.0]
                item["patch"] = float(np.mean(scores)) if scores else -1.0
                item["final"] = 0.35 * item["l2"] + 0.65 * item["patch"]
            ranked = sorted((evaluated[int(member)] for member in cluster["members"]),
                            key=lambda item: (-item["final"], item["card_id"]))
            if len(ranked) > 1 and scale == 1.0 and self.tone_pairs:
                pair_key = tuple(sorted((ranked[0]["card_id"], ranked[1]["card_id"])))
                tone_spec = self.tone_pairs.get(pair_key)
                if tone_spec is not None and ranked[0]["aligned"] is not None:
                    a, b = pair_key
                    dx, dy = ranked[0]["offset"]
                    tone_mask = safe_mask(kind) & _query_mask(kind, dx, dy)
                    adv_a = score_tone_pair(ranked[0]["aligned"], tone_mask, *tone_spec)
                    bonus = 0.06 * adv_a
                    evaluated[a]["final"] += bonus
                    evaluated[b]["final"] -= bonus
                    evaluated[a]["tone_bonus"] = bonus
                    evaluated[b]["tone_bonus"] = -bonus
                    ranked.sort(key=lambda item: (-item["final"], item["card_id"]))
            if len(ranked) > 1 and ranked[0]["final"] - ranked[1]["final"] < 0.015:
                costs = [self.data["actions"][item["card_id"]]["cost"][0] for item in ranked[:2]]
                if costs[0] != costs[1]:
                    if observed_cost is None and cost_reader is not None:
                        observed_cost = cost_reader()
                        if observed_cost is not None and observed_cost < 0:
                            observed_cost = None
                    for item, cost in zip(ranked[:2], costs):
                        if cost == observed_cost:
                            item["final"] += 0.02
                            item["cost_bonus"] = 0.02
                    ranked.sort(key=lambda item: (-item["final"], item["card_id"]))
            required_margin = self.cluster_margin
        else:
            required_margin = margin_min
        winner = ranked[0]
        margin = winner["final"] - ranked[1]["final"] if len(ranked) > 1 else 1.0
        details.update(l2=winner["l2"], margin=float(margin), alignment=winner["offset"])
        details["candidates"] = [{key: value for key, value in item.items() if key != "aligned"}
                                 for item in evaluated.values()]
        distance = round((1.0 - winner["l2"]) * 100.0, 2)
        if not np.isfinite(winner["l2"]) or winner["l2"] < l2_threshold or margin < required_margin or not first_margin_ok:
            details["reason"] = "l2_gate" if winner["l2"] < l2_threshold else "margin"
            return RecognitionResult(-1, distance, 0.0, details)
        quality = 1.25 if winner["l2"] >= self.l2_strict and margin >= 2 * required_margin else 1.0
        return RecognitionResult(winner["card_id"], distance, quality, details)
