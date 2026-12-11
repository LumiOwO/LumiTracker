"""Cached databases and passive adapters over production recognition."""

import copy
import csv
import re
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from .checks import semantic_payload, timing_stats
from .config import require, json_text
from .sources import VideoSource, bgra, crop_frame, load_image, prefetch_images


class MediaClock:
    def __init__(self, epoch="2000-01-01T00:00:00"):
        self.seconds = 0.0
        self.epoch = datetime.fromisoformat(epoch)

    def PerfCounter(self):
        return self.seconds

    def Now(self):
        return self.epoch + timedelta(seconds=self.seconds)


class LogSink:
    def __init__(self, clock):
        self.clock, self.frame = clock, -1
        self.events, self.transitions, self.diagnostics = [], [], []

    def Receive(self, level, data):
        from watcher.enums import EGameEvent
        item = {"frame": self.frame, "time": self.clock.seconds, "level": level, "data": copy.deepcopy(data)}
        event_type = data.get("type")
        if event_type in EGameEvent.__members__ and event_type not in {"LogFps", "UnsupportedRatio", "CaptureTest"}:
            self.events.append({"frame": self.frame, "time": self.clock.seconds, "type": event_type,
                                "payload": semantic_payload(item["data"])})
        elif str(data.get("info", "")).startswith("[GameState]"):
            self.transitions.append(item)
        elif level in {"WARNING", "ERROR", "CRITICAL"} or event_type == "UnsupportedRatio":
            self.diagnostics.append(item)


class Observer:
    def __init__(self):
        self.frames, self.search_regions = [], []
        self.region_indices = {}
        self.current = None

    def Begin(self, index, timestamp, frame, origin, size):
        self.frame, self.origin, self.search = frame, origin, []
        self.current = {"frame": index, "time": timestamp, "width": size[0], "height": size[1], "boxes": []}
        self.frames.append(self.current)

    def End(self):
        frozen = json_text(self.search)
        if frozen not in self.region_indices:
            self.region_indices[frozen] = len(self.search_regions)
            self.search_regions.append(self.search)
        self.current["r"] = self.region_indices[frozen]

    def Box(self, box, label, role="search", buffer=None, **fields):
        if self.current is None or box is None:
            return
        dx, dy = self.origin
        if buffer is not None and buffer is not self.frame:
            require(np.shares_memory(buffer, self.frame), "Untraceable overlay coordinate space")
            row, remainder = divmod(buffer.ctypes.data - self.frame.ctypes.data, self.frame.strides[0])
            dx, dy = dx + remainder // self.frame.strides[1], dy + row
        item = {"box": [int(box.left + dx), int(box.top + dy), int(box.right + dx), int(box.bottom + dy)],
                "label": label, "role": role, **fields}
        target = self.search if role == "search" else self.current["boxes"]
        if role != "search" or item not in target:
            target.append(item)

    def OnCardUpdated(self, handler, buffer, result):
        identity, distance, _ = result
        self.Box(handler.crop_box, "action" if handler.kind == "action" else "character",
                 "detected" if identity >= 0 else "rejected", buffer, identity=int(identity), distance=float(distance))

    def OnTaskFrame(self, task, buffer):
        for key in ("crop_box", "history_box", "my_card_back_box", "op_card_back_box",
                    "turn_crop_box", "center_crop", "my_deck_crop", "op_deck_crop"):
            self.Box(getattr(task, key, None), type(task).__name__ + "." + key)

    def OnCenterCards(self, task, result):
        for box, cost in zip(*result):
            self.Box(box, "center card", "localized", cost=int(cost))

    def Close(self):
        self.current = None
        self.frame = None



def enum_name_for(family, identity):
    if not isinstance(identity, int) or identity < 0:
        return None
    from watcher.enums import EActionCard, ECharacterCard, ECtrlType
    try:
        if family in {"action", "actions", "token"} and identity < EActionCard.NumActions.value:
            return EActionCard(identity).name
        if family in {"character", "characters"} and identity < ECharacterCard.NumCharacters.value:
            return ECharacterCard(identity).name
        if family in {"control", "controls", "game_start"} and identity < ECtrlType.NUM_CTRLS_ANN.value:
            return ECtrlType(identity).name
        if family in {"inline_control", "inline_controls"} and identity < ECtrlType.NUM_CTRLS_SINGLE.value:
            return ECtrlType(identity + ECtrlType.CTRL_SINGLE_FIRST.value).name
    except ValueError:
        return None
    return None


def extract_catalog_names(db):
    return {family: [{"en": c.get("en-US", ""), "zh": c.get("zh-HANS", ""), "enum": enum_name_for(family, i)}
                     for i, c in enumerate(db[family])]
            for family in ("actions", "characters")}


def check_geometry(frame, manager):
    from watcher.feature import CropBox
    height, width = frame.shape[:2]
    require(any(abs(width / height - ratio) < .005 for ratio in (16 / 9, 16 / 10, 64 / 27, 43 / 18, 12 / 5)),
            "Unsupported frame ratio; supply an explicit content ROI")
    manager.Resize(width, height)
    outer = CropBox(0, 0, width, height)

    def check_task(task):
        for key, value in vars(task).items():
            if isinstance(value, CropBox) and key != "flow_anchor":
                require(value.width > 0 and value.height > 0 and value.Inside(outer),
                        "Invalid resized geometry: " + type(task).__name__ + "." + key)
        if hasattr(task, "card_handler"):
            validate_handler(task.card_handler, width, height)
        for child in getattr(task, "tasks", []):
            check_task(child)

    manager.task_registry.ForEach(check_task)


def validate_handler(handler, width, height):
    from watcher.feature import CropBox
    crop = handler.crop_box
    require(crop.width > 0 and crop.height > 0 and crop.Inside(CropBox(0, 0, width, height)),
            "Card crop outside input pixels")
    for region in handler.feature_crops:
        require(region.width > 0 and region.height > 0 and region.Inside(CropBox(0, 0, crop.width, crop.height)),
                "Feature crop too small or outside card")


def observe_image(plan, manager, frame, observer, geometry_ready=False):
    from watcher import feature
    cfg = manager.ctx.cfg
    from watcher.enums import EAnnType, ECtrlType, EGameEvent, ETurn
    case = plan["case"]
    adapter = case["adapter"]
    context = case.get("context", {})
    height, width = frame.shape[:2]
    if adapter == "frame_all":
        check_geometry(frame, manager)
        observations = {}
        for name in ("game_start", "game_over", "game_phase", "round", "card_back", "center_cards", "characters", "my_played", "op_played"):
            part = {**plan, "case": {**case, "adapter": "card_played" if name.endswith("_played") else name}}
            if name.endswith("_played"):
                part["case"]["context"] = {"side": name[:2], "turn": "My" if name == "my_played" else "Op"}
            observations[name] = observe_image(part, manager, frame, observer, geometry_ready=True)
        return observations
    if case["kind"] == "card_crop":
        event = {"my": EGameEvent.MyPlayed, "op": EGameEvent.OpPlayed}.get(context.get("side"), EGameEvent.Invalid)
        handler = feature.CharacterCardHandler(ctx=manager.ctx) if adapter == "character" else feature.ActionCardHandler(event, ctx=manager.ctx)
        handler.OnResize(feature.CropBox(*context.get("crop", [0, 0, width, height])))
        validate_handler(handler, width, height)
        kwargs = {"threshold": 40, "check_next_dist": False} if context.get("call_context") == "center" else {}
        identity, distance, distances = handler.Update(frame, manager.db, **kwargs)
        from watcher.enums import EActionCard
        namespace = "character" if adapter == "character" else "token" if identity >= EActionCard.NumSharables.value else "action"
        return {"identity": int(identity), "identity_name": enum_name_for(adapter, int(identity)),
                "namespace": namespace if identity >= 0 else None,
                "present": identity >= 0, "distance": float(distance), "distances": distances}
    crop_mode = context.get("input_mode") == "crop"
    if not crop_mode and not geometry_ready and adapter not in {"control", "inline_control", "digit"}:
        check_geometry(frame, manager)
    elif crop_mode and adapter not in {"game_start", "game_over", "game_phase", "round", "control", "inline_control", "digit"}:
        require(False, "This detector requires a full frame, not a control crop")
    tasks = {"game_start": manager.task_registry.GameStart, "game_over": manager.task_registry.GameOver, "game_phase": manager.task_registry.GamePhase,
             "round": manager.task_registry.Round, "card_back": manager.task_registry.CardBack, "center_cards": manager.task_registry.CardFlow,
             "characters": manager.task_registry.AllCharacters,
             "card_played": manager.task_registry.OpPlayed if context.get("side") == "op" else manager.task_registry.MyPlayed}
    task = tasks.get(adapter)
    if task:
        if crop_mode:
            task.crop_box = feature.CropBox(0, 0, width, height)
        task.SetFrameBuffer(frame)
    if adapter == "card_played":
        manager.turn = ETurn[context.get("turn", "Null")]
        identity, distance = task.DetectCard()
        return {"identity": int(identity), "identity_name": enum_name_for("action", int(identity)),
                "distance": float(distance), "present": identity >= 0}
    if adapter == "center_cards":
        boxes, costs = task.DetectCenterCards()
        return {"boxes": [[int(b.left), int(b.top), int(b.right), int(b.bottom)] for b in boxes],
                "costs": [int(c) for c in costs], "count": len(boxes)}
    if adapter == "characters":
        identities = []
        handlers = [child.handler for child in task.tasks]
        for identity, distance, _ in feature.CharacterCardHandler.UpdateBatch(handlers, frame, manager.db):
            identities.append({"identity": int(identity), "identity_name": enum_name_for("character", int(identity)),
                               "distance": float(distance)})
        return {"slots": identities}
    if adapter in {"game_over", "game_phase"}:
        result, distance = task.DetectGameResult() if adapter == "game_over" else task.DetectGamePhase()
        if observer:
            observer.Box(task.crop_box, "{}: {} (d={:g})".format(adapter, result.name, distance),
                     "detected" if result.name != "Null" else "rejected")
        return {"value": result.name, "distance": float(distance)}
    if adapter == "round":
        box = task.crop_box
        value = task.DetectCurrentRound(frame[box.top:box.bottom, box.left:box.right])
        if observer:
            observer.Box(box, "round: {}".format(value), "detected" if value >= 0 else "rejected")
        return {"round": int(value)}
    if adapter == "card_back":
        box = task.history_box
        buffer = frame[box.top:box.bottom, box.left:box.right]
        distance = feature.FeatureDistance(feature.ExtractFeature_Control_Single(buffer, ctx=manager.ctx), task.history_feature)
        return {"history_present": bool(distance <= cfg.strict_threshold), "distance": int(distance),
                "card_back_regions_are_search_regions": True}
    box = task.crop_box if task else feature.CropBox(*context.get("crop", [0, 0, width, height]))
    require(box.Inside(feature.CropBox(0, 0, width, height)) and box.width > 0 and box.height > 0, "Invalid detector crop")
    buffer = frame[box.top:box.bottom, box.left:box.right]
    if adapter == "inline_control":
        vector = feature.ExtractFeature_Control_Single(buffer, ctx=manager.ctx)
        distances = [int(feature.FeatureDistance(vector, feature.HashToFeature(h))) for h in manager.db["ctrls"]]
        identity = min(range(len(distances)), key=lambda i: (distances[i], i))
        present = distances[identity] <= cfg.strict_threshold
        if observer:
            observer.Box(box, "inline control {} (d={})".format(identity, distances[identity]),
                     "detected" if present else "rejected")
        resolved = int(identity) if present else -1
        return {"present": present, "identity": resolved, "identity_name": enum_name_for("inline_control", resolved),
                "distances": distances}
    import cv2
    from watcher.text_cv import MatchDigit, MatchControlBanner
    gray = cv2.cvtColor(buffer, cv2.COLOR_BGR2GRAY)
    if adapter == "digit":
        outlined = context.get("digit_style", "solid") == "outlined"
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        identity, distance = MatchDigit(binary, manager.db.templates, is_cost=outlined)
        if outlined and identity >= 0:
            identity += 10
    else:
        identity, distance = MatchControlBanner(buffer, gray, manager.db.templates,
                                                [0] if adapter == "game_start" else list(range(13)),
                                                check_chroma=True)
    present = identity >= 0
    ids, distances = [identity], [distance]
    if observer:
        observer.Box(box, "{}: {} (d={:g})".format(adapter, identity, distance), "detected" if present else "rejected")
    resolved = int(identity) if present else -1
    out = {"present": bool(present), "identity": resolved, "distance": float(distance),
           "candidates": [int(i) for i in ids[:3]], "distances": [float(d) for d in distances[:3]]}
    if adapter != "digit":
        out["identity_name"] = enum_name_for(adapter, resolved)
    return out



def load_catalog(db):
    from watcher.cv_recognition import L1_SIZE, safe_mask
    data = db.data
    for key in ("actions", "characters", "extras", "ctrls", "share_to_internal"):
        require(isinstance(data.get(key), list), "Invalid database mapping: " + key)
    actions, characters, extras = len(data["actions"]), len(data["characters"]), data["extras"]
    shares = data["share_to_internal"]
    require(shares and shares[0] == 0 and shares.count(0) == 1 and all(type(i) is int for i in shares),
            "Invalid share-code sentinel or value type")
    require(all(isinstance(item, dict) for item in data["actions"] + data["characters"]),
            "Invalid canonical catalog entry")
    for name in ("talent_to_character", "artifacts_order"):
        mapping = data.get(name)
        require(isinstance(mapping, dict), "Missing or invalid mapping: " + name)
        require(all(key.isdecimal() and key == str(int(key)) and 0 <= int(key) < actions and type(value) is int
                    and 0 <= value < (characters if name == "talent_to_character" else len(mapping))
                    for key, value in mapping.items()), "Out-of-range mapping: " + name)
        if name == "artifacts_order":
            require(set(mapping.values()) == set(range(len(mapping))), "Artifact ordering is not a permutation")
    require(all(type(i) is int and 0 <= i < actions for i in extras), "Invalid extra-to-canonical mapping")
    share_actions = [i - 1 for i in data["share_to_internal"] if type(i) is int and i > 0]
    share_chars = [-i - 1 for i in data["share_to_internal"] if type(i) is int and i < 0]
    require(len(set(share_actions)) == len(share_actions) and set(share_actions) == set(range(len(share_actions))),
            "Action share mapping must cover a contiguous unique prefix")
    require(len(set(share_chars)) == len(share_chars) and set(share_chars) == set(range(characters)),
            "Character share mapping is incomplete or duplicated")
    require(len(share_actions) <= actions, "Shareable actions exceed catalog size")
    from watcher.text_cv import V2_ARRAYS
    features = dict(db.templates)
    for name, (dtype, shape) in V2_ARRAYS.items():
        values = features[name]
        require(values.dtype == dtype and values.shape == shape and np.isfinite(values).all(),
                "Invalid v2 template: " + name)
    dimensions = db.hash_size * db.hash_size
    require(set(features) == {"action_l1", "action_l2", "char_l1", "char_ingame_l1", "char_l2",
                              "ctrls_bits", "digits_bits", *V2_ARRAYS}, "Unexpected template archive members")
    for kind, count in (("action", actions + len(extras)), ("char", characters), ("char_ingame", characters)):
        values = features[kind + "_l1"]
        require(values.dtype == np.float32 and values.shape == (count, int(safe_mask(kind, L1_SIZE).sum()) * 3)
                and np.isfinite(values).all(), "Invalid L1 descriptor dimensions/type: " + kind)
        require(np.allclose(np.linalg.norm(values, axis=1), 1.0, atol=1e-4), "Non-unit L1 descriptors: " + kind)
    for kind, count in (("action", actions + len(extras)), ("char", characters)):
        values = features[kind + "_l2"]
        require(values.dtype == np.uint8 and values.shape == (count, 72, 48, 3), "Invalid L2 templates: " + kind)
    for kind, count in (("ctrls", 13), ("digits", 20)):
        values = features[kind + "_bits"]
        require(values.dtype == np.uint8 and values.shape == (count, dimensions)
                and np.isin(values, [0, 1]).all(), "Invalid binary descriptors: " + kind)
    require(len(data["ctrls"]) == 4 and all(isinstance(h, str) and len(h) * 4 == dimensions for h in data["ctrls"]),
            "Inline control hash contract mismatch")
    from watcher.feature import HashToFeature
    features["inline_controls"] = np.array([HashToFeature(h) for h in data["ctrls"]])
    return data, features, len(share_actions)


def audit_database(plan, db, catalog):
    data, features, sharables = catalog
    audit = {"integrity_valid": True, "families": {}, "counts": {k: len(data[k]) for k in ("actions", "characters", "extras")}}
    for family in plan["case"]["audit"]["families"]:
        cards = family in {"actions", "characters"}
        kind = "action" if family == "actions" else "char"
        name = kind + "_l1" if cards else {"controls": "ctrls_bits", "digits": "digits_bits"}.get(family, family)
        matrix = features[name]
        ids = list(range(len(data[family]))) if cards else list(range(len(matrix)))
        if family == "actions":
            ids += data["extras"]
        pairs, minima = [], {}
        for left in range(len(matrix) - 1):
            distances = np.maximum(0, 100 * (1 - matrix[left + 1:] @ matrix[left])) if cards else np.count_nonzero(matrix[left + 1:] != matrix[left], axis=1)
            for right, distance in enumerate(distances, left + 1):
                metrics = {"l1_distance": float(distance)} if cards else {"hamming": int(distance)}
                for key, value in metrics.items():
                    minima[key] = min(minima.get(key, value), value)
                if distance <= plan["case"]["audit"]["cutoff"]:
                    if cards:
                        metrics.update(card_pair_separation(data, features, kind, left, right, ids))
                        for key in ("l2_separation", "l3_final_separation"):
                            if key in metrics:
                                minima[key] = min(minima.get(key, metrics[key]), metrics[key])
                    pairs.append({"templates": [left, right], "identities": [ids[left], ids[right]],
                                  "same_identity": ids[left] == ids[right], **metrics})
        audit["families"][family] = {"count": len(matrix), "pair_count": len(matrix) * (len(matrix) - 1) // 2,
                                     "metric": "L1/L2/L3" if cards else "Hamming",
                                     "separation_scope": "L1 all pairs; L2/L3 close pairs, stored crops without shift" if cards else "All pairs",
                                     "minimum": minima, "close_pairs": sorted(pairs, key=lambda p: (p.get("l1_distance", p.get("hamming")), p["templates"]))}
    if plan["case"]["audit"].get("source_art_check"):
        audit["source_art"] = check_source_art(plan, db, catalog)
    return audit


def card_pair_separation(data, features, kind, left, right, identities):
    from watcher.cv_recognition import safe_mask, score_l2, score_patch
    a, b = features[kind + "_l2"][[left, right]]
    mask = safe_mask(kind)
    similarity, aligned, _ = score_l2(a, b, kind)
    metrics = {"l2_similarity": float(similarity), "l2_separation": float(1.0 - similarity)}
    if kind == "action" and left < len(data["actions"]) and right < len(data["actions"]):
        for cluster in data.get("cv_meta", {}).get("confusable_clusters", {}).values():
            if identities[left] in cluster["members"] and identities[right] in cluster["members"]:
                patches = [score_patch(aligned, b, patch, mask) for patch in cluster["patches"]]
                patch_similarity = float(np.mean(patches)) if patches else -1.0
                metrics.update(l3_patch_similarity=patch_similarity,
                               l3_final_separation=float(1.0 - (0.35 * similarity + 0.65 * patch_similarity)))
                break
    return metrics


def check_source_art(plan, db, catalog):
    from watcher.config import LoadConfig
    from watcher.context import RuntimeContext
    ctx = RuntimeContext(cfg=LoadConfig())
    from watcher.feature import (ActionCardHandler, CharacterCardHandler, CropBox,
                                 ExtractFeature_Control, ExtractFeature_Control_Single, ExtractFeature_Digit)
    from watcher.enums import ECtrlType
    from watcher.cv_recognition import extract_l1, extract_l2
    begin = time.perf_counter()
    data, features, sharables = catalog
    root, assets = Path(plan["cards_root"]), []
    require(root.is_dir(), "Missing cards root: " + str(root))
    families = plan["case"]["audit"]["families"]
    for table, family, folder, prefix, offset in (("actions", "actions", "actions", "action", 0),
            ("tokens", "actions", "actions/tokens", "token", sharables),
            ("characters", "characters", "characters", "character", 0)):
        if family not in families:
            continue
        csv_path = root / "generated" / (table + ".csv")
        if csv_path.is_file():
            with csv_path.open(encoding="utf-8-sig", newline="") as stream:
                for row in csv.DictReader(stream):
                    assets.append((family, int(row["id"]) + offset, root / folder / f"{prefix}_{row['id']}_{row['zh-HANS']}.png"))
        else:
            for path in sorted((root / folder).glob(prefix + "_*.png")):
                assets.append((family, int(path.name.split("_", 2)[1]) + offset, path))
    if "actions" in families:
        for path in sorted((root / "actions/extras").glob("extra_*.png")):
            match = re.fullmatch(r"extra_(\d+)_(action|token)_(\d+)\.png", path.name)
            require(match is not None, "Invalid extra filename: " + path.name)
            assets.append(("golden_extras", int(match[3]) + (sharables if match[2] == "token" else 0), path))
    for family in ("controls", "inline_controls", "digits"):
        if family not in families:
            continue
        count = 20 if family == "digits" else ECtrlType.NUM_CTRLS_ANN.value if family == "controls" else ECtrlType.NUM_CTRLS_SINGLE.value
        for i in range(count):
            path = root / "digits" / f"{i}.png" if family == "digits" else root / "controls" / (
                "control_" + ECtrlType(i + (ECtrlType.CTRL_SINGLE_FIRST.value if family == "inline_controls" else 0)).name.lower() + ".png")
            assets.append((family, i, path))
    require(assets, "No source art discovered")
    mismatches = []
    for (family, identity, path), pending in zip(assets, prefetch_images(asset[2] for asset in assets)):
        try:
            frame = bgra(pending.result())
            if family == "golden_extras":
                handler = ActionCardHandler(ctx=ctx)
                handler.OnResize(CropBox(0, 0, frame.shape[1], frame.shape[0]))
                actual, distance, details = handler.Update(frame, db)
                if actual != identity:
                    mismatches.append({"path": str(path), "family": family, "expected": identity,
                                       "actual": int(actual), "distance": float(distance), "details": details})
                continue
            if family in {"actions", "characters"}:
                kind = "action" if family == "actions" else "char"
                l1 = extract_l1(frame, kind)
                cosine = float(np.dot(l1, features[kind + "_l1"][identity]))
                l2_equal = np.array_equal(extract_l2(frame, kind), features[kind + "_l2"][identity])
                ingame_cosine = float(np.dot(extract_l1(frame, "char_ingame"), features["char_ingame_l1"][identity])) if kind == "char" else 1.0
                if cosine < .9999 or not l2_equal or ingame_cosine < .9999:
                    mismatches.append({"path": str(path), "family": family, "expected": identity,
                                       "l1_cosine": cosine, "l2_equal": bool(l2_equal), "char_ingame_cosine": ingame_cosine})
                continue
            else:
                extractor = {"controls": ExtractFeature_Control, "inline_controls": ExtractFeature_Control_Single,
                             "digits": ExtractFeature_Digit}[family]
                vectors, matrices = (extractor(frame, ctx=ctx),), (features[{"controls": "ctrls_bits", "digits": "digits_bits"}.get(family, family)],)
                identities = list(range(len(matrices[0])))
            distances = [np.count_nonzero(matrix != vector, axis=1) for matrix, vector in zip(matrices, vectors)]
            candidates = [i for i, canonical in enumerate(identities) if canonical == identity]
            matched = any(all(int(d[i]) == 0 for d in distances) for i in candidates)
            if not matched:
                mismatches.append({"path": str(path), "family": family, "expected": identity,
                                   "nearest": [identities[int(d.argmin())] for d in distances],
                                   "distances": [int(d.min()) for d in distances]})
        except (OSError, ValueError) as exc:
            mismatches.append({"path": str(path), "family": family, "expected": identity, "reason": str(exc)})
    counts = {"canonical": sum(family != "golden_extras" for family, _, _ in assets),
              "retired_golden": sum(family == "golden_extras" for family, _, _ in assets)}
    return {"checked": len(assets), "matched": len(assets) - len(mismatches), "mismatched": len(mismatches), "counts": counts,
            "mismatches": mismatches, "timing": timing_stats([time.perf_counter() - begin]),
            "rule": "Canonical L1 cosine >= 0.9999, exact L2 and Hamming agreement; retired Golden art must recognize its canonical identity"}


class BackendSession:
    def __init__(self):
        self.databases, self.catalogs, self.names_sent = {}, {}, set()

    def Close(self):
        for db in self.databases.values():
            db.Close()
        self.databases.clear()
        self.catalogs.clear()
        self.names_sent.clear()

    def GetDatabase(self, directory):
        from watcher.config import LoadConfig
        from watcher.context import RuntimeContext
        from watcher.db import CardDatabase
        key = str(Path(directory).resolve())
        if key not in self.databases:
            require(Path(key).is_dir(), "Missing database: " + key)
            config = LoadConfig()
            config.database_dir = key
            db = CardDatabase(ctx=RuntimeContext(cfg=config))
            try:
                db.Load()
                self.catalogs[key] = load_catalog(db)
            except Exception:
                db.Close()
                raise
            self.databases[key] = db
        return self.databases[key], self.catalogs[key]

    def Execute(self, plan, collect_overlays=False):
        from watcher.config import LoadConfig
        from watcher.context import RuntimeContext
        from watcher.regions import RegionTable
        from watcher.engine.frame_manager import FrameManager
        from watcher.states.base import EGameState
        case = plan["case"]
        result = {"id": plan["id"], "kind": case["kind"], "adapter": case["adapter"], "description": case["description"],
                  "status": "OBSERVED", "source_path": plan.get("source_path"), "profile": plan.get("profile"),
                  "database": str(Path(plan["database"]).resolve()), "collect_overlays": collect_overlays}
        if "source_path" in plan:
            result["source_uri"] = Path(plan["source_path"]).resolve().as_uri()
        media_clock = MediaClock(case.get("replay", {}).get("epoch", "2000-01-01T00:00:00"))
        sink, observer = LogSink(media_clock), Observer() if collect_overlays else None
        timings = {"decode": [], "conversion": [], "backend": []}
        states = {s.name: [] for s in EGameState}
        try:
            config = LoadConfig()
            config.DEBUG, config.DEBUG_SAVE, config.debug_dir = True, False, ""
            config.database_dir = result["database"]
            region_table = RegionTable(sink=sink.Receive)
            region_table.ApplyOverride((plan.get("profile") or {}).get("regions", {}))
            begin = time.perf_counter()
            db, catalog = self.GetDatabase(plan["database"])
            if result["database"] not in self.names_sent:
                result["_catalog"] = extract_catalog_names(db)
                self.names_sent.add(result["database"])
            if case["kind"] == "database_audit":
                result["setup_ms"] = (time.perf_counter() - begin) * 1000
                begin = time.perf_counter()
                result["audit"] = audit_database(plan, db, catalog)
                timings["backend"].append(time.perf_counter() - begin)
            else:
                from watcher.enums import EActionCard, ECharacterCard
                require(len(db["actions"]) == EActionCard.NumActions.value and catalog[2] == EActionCard.NumSharables.value
                        and len(db["characters"]) == ECharacterCard.NumCharacters.value, "Catalog differs from generated enum boundaries")
                ctx = RuntimeContext(cfg=config, regions=region_table, clock=media_clock,
                                     event_sink=sink.Receive, db=db, observer=observer)
                manager = FrameManager(client_type="Video", ctx=ctx)
                result["setup_ms"] = (time.perf_counter() - begin) * 1000
                source = VideoSource(plan) if case["kind"] == "video" else None
                if source:
                    frames = source.Frames()
                    result["media"] = source.info
                else:
                    begin = time.perf_counter()
                    original = load_image(plan["source_path"])
                    timings["decode"].append(time.perf_counter() - begin)
                    frames = iter([(0, 0, original)])
                    result["media"] = {"width": original.shape[1], "height": original.shape[0], "selected": 1}
                shape = None
                try:
                    for index, timestamp, original in frames:
                        media_clock.seconds, sink.frame = timestamp, index
                        begin = time.perf_counter()
                        frame, origin = crop_frame(bgra(original), case["source"].get("roi"))
                        conversion = time.perf_counter() - begin
                        timings["conversion"].append(conversion)
                        if source and frame.shape != shape:
                            check_geometry(frame, manager)
                            shape = frame.shape
                        if observer:
                            observer.Begin(index, timestamp, frame, origin, (original.shape[1], original.shape[0]))
                        state = manager.state.GetState().name
                        begin = time.perf_counter()
                        if source:
                            manager.OnFrameArrived(frame)
                        else:
                            result["observation"] = observe_image(plan, manager, frame, observer)
                        elapsed = time.perf_counter() - begin
                        timings["backend"].append(elapsed)
                        states[state].append(elapsed)
                        if observer:
                            observer.current["ms"] = round(elapsed * 1000, 3)
                            observer.current.update(state=manager.state.GetState().name, turn=manager.turn.name, round=manager.round)
                            observer.End()
                finally:
                    if source:
                        frames.close()
                        timings["decode"] = source.decode_times
        except Exception as exc:
            result.update(status="ERROR", reason=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc(),
                          last_frame=sink.frame, last_time=media_clock.seconds)
        finally:
            if observer:
                observer.Close()
        result.update(events=sink.events, transitions=sink.transitions, diagnostics=sink.diagnostics,
                      frames=observer.frames if observer else [], search_regions=observer.search_regions if observer else [],
                      timing={k: timing_stats(v) for k, v in timings.items()})
        result["timing"]["backend_by_state"] = {k: timing_stats(v) for k, v in states.items()}
        return result
