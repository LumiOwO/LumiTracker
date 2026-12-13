"""Cached databases and passive adapters over production recognition."""

import copy
import csv
import re
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from .checks import CONTROL_GROUPS, INLINE_NAMES, semantic_payload, timing_stats
from .config import require, json_text
from .sources import VideoSource, bgra, crop_frame, load_image, prefetch_images, resize_frame


class MediaClock:
    def __init__(self, epoch="2000-01-01T00:00:00", speed=1.0):
        self.speed = speed
        self.seconds = 0.0
        self.epoch = datetime.fromisoformat(epoch)

    def PerfCounter(self):
        return self.seconds / self.speed

    def Now(self):
        return self.epoch + timedelta(seconds=self.PerfCounter())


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

    def Begin(self, index, timestamp, frame, origin, size, scale=(1.0, 1.0)):
        self.frame, self.origin, self.scale, self.search = frame, origin, scale, []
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
        sub_dx, sub_dy = 0, 0
        if buffer is not None and buffer is not self.frame:
            require(np.shares_memory(buffer, self.frame), "Untraceable overlay coordinate space")
            row, remainder = divmod(buffer.ctypes.data - self.frame.ctypes.data, self.frame.strides[0])
            sub_dx, sub_dy = remainder // self.frame.strides[1], row
        ox, oy = self.origin
        sx, sy = self.scale
        coords = [round((box.left + sub_dx) * sx + ox), round((box.top + sub_dy) * sy + oy),
                  round((box.right + sub_dx) * sx + ox), round((box.bottom + sub_dy) * sy + oy)]
        item = {"box": coords, "label": label, "role": role, **fields}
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


def enum_name_for(family, identity, control_groups=CONTROL_GROUPS):
    if not isinstance(identity, int) or identity < 0:
        return None
    from watcher.enums import EActionCard, ECharacterCard
    try:
        if family in {"action", "actions", "token"} and identity < EActionCard.NumActions.value:
            return EActionCard(identity).name
        if family in {"character", "characters"} and identity < ECharacterCard.NumCharacters.value:
            return ECharacterCard(identity).name
        if family in {"control", "controls", "game_start"} and identity < len(control_groups):
            return control_groups[identity]
        if family in {"inline_control", "inline_controls"} and identity < len(INLINE_NAMES):
            return INLINE_NAMES[identity]
    except ValueError:
        return None
    return None


def extract_catalog_names(db):
    return {family: [{"en": c.get("en-US", ""), "zh": c.get("zh-HANS", ""), "enum": enum_name_for(family, i)}
                     for i, c in enumerate(db[family])]
            for family in ("actions", "characters")}


def check_geometry(frame, manager):
    from watcher.cv.feature import CropBox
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
        for child in getattr(task, "slots", []):
            check_task(child)

    for sensor in manager.sensors._sensors:
        check_task(sensor)


def validate_handler(handler, width, height):
    from watcher.cv.feature import CropBox
    crop = handler.crop_box
    require(crop.width > 0 and crop.height > 0 and crop.Inside(CropBox(0, 0, width, height)),
            "Card crop outside input pixels")


def observe_image(plan, manager, frame, observer, geometry_ready=False):
    from watcher.cv import feature as feature
    from watcher.enums import EGameEvent, ETurn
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
        identity, distance, distances = handler.Update(frame, manager.db)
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
    tasks = {"game_start": manager.sensors.game_start, "game_over": manager.sensors.game_over, "game_phase": manager.sensors.game_phase,
             "round": manager.sensors.round_turn, "card_back": manager.sensors.card_back, "center_cards": manager.sensors.center,
             "characters": manager.sensors.characters,
             "card_played": manager.sensors.op_played if context.get("side") == "op" else manager.sensors.my_played}
    task = tasks.get(adapter)
    if task:
        if crop_mode:
            task.crop_box = feature.CropBox(0, 0, width, height)
        task.SetFrameBuffer(frame)
    if adapter == "card_played":
        manager.logic.turn = ETurn[context.get("turn", "Null")]
        identity, distance = task.SenseCard()
        return {"identity": int(identity), "identity_name": enum_name_for("action", int(identity)),
                "distance": float(distance), "present": identity >= 0}
    if adapter == "center_cards":
        boxes, costs = task.DetectCenterCards()
        return {"boxes": [[int(b.left), int(b.top), int(b.right), int(b.bottom)] for b in boxes],
                "costs": [int(c) for c in costs], "count": len(boxes)}
    if adapter == "characters":
        identities = []
        handlers = [child.handler for child in task.slots]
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
        present, distance = task.DetectHistory()
        return {"history_present": present, "distance": distance,
                "card_back_regions_are_search_regions": True}
    box = task.crop_box if task else feature.CropBox(*context.get("crop", [0, 0, width, height]))
    require(box.Inside(feature.CropBox(0, 0, width, height)) and box.width > 0 and box.height > 0, "Invalid detector crop")
    buffer = frame[box.top:box.bottom, box.left:box.right]
    import cv2
    from watcher.cv.text import ControlGroupForId, MatchDigit, MatchControlBanner, MatchIconTemplate, MatchTurn
    from watcher.sensors.card_back import HISTORY_THRESHOLD
    gray = cv2.cvtColor(buffer, cv2.COLOR_BGR2GRAY)
    if adapter == "inline_control":
        score = MatchIconTemplate(gray, manager.db.templates["history_icon"])
        turn, distance = MatchTurn(buffer, manager.db.templates)
        identity = 1 if score >= HISTORY_THRESHOLD else {ETurn.My: 2, ETurn.Op: 3}.get(turn, -1)
        return {"present": identity >= 0, "identity": identity, "identity_name": enum_name_for(adapter, identity),
                "distances": [100 * (1 - score), distance]}
    if adapter == "digit":
        outlined = context.get("digit_style", "solid") == "outlined"
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        identity, distance = MatchDigit(binary, manager.db.templates, is_cost=outlined)
        if outlined and identity >= 0:
            identity += 10
    else:
        meta = manager.db.data["cv_meta"]
        groups = meta["control_groups"]
        group_names = list(groups)
        allowed = groups["game_start"]["ids"] if adapter == "game_start" else range(len(meta["control_texts"]))
        row_id, distance = MatchControlBanner(buffer, gray, manager.db.templates, allowed,
                                              control_groups=groups, check_chroma=True)
        group = ControlGroupForId(groups, row_id)
        identity = group_names.index(group) if group is not None else -1
    present = identity >= 0
    ids, distances = [identity], [distance]
    if observer:
        observer.Box(box, "{}: {} (d={:g})".format(adapter, identity, distance), "detected" if present else "rejected")
    resolved = int(identity) if present else -1
    out = {"present": bool(present), "identity": resolved, "distance": float(distance),
           "candidates": [int(i) for i in ids[:3]], "distances": [float(d) for d in distances[:3]]}
    if adapter != "digit":
        out["identity_name"] = enum_name_for(adapter, resolved, group_names)
        out["matched_text"] = meta["control_texts"][row_id] if row_id >= 0 else None
    return out


def load_catalog(db):
    from watcher.cv.recognition import L1_SIZE, safe_mask
    data = db.data
    for key in ("actions", "characters", "extras", "share_to_internal"):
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
    from watcher.cv.text import ValidateControlTemplates
    features = dict(db.templates)
    controls = ValidateControlTemplates(features, data["cv_meta"])
    require(set(features) == {"action_l1", "action_l2", "char_l1", "char_ingame_l1", "char_l2"} | controls,
            "Unexpected template archive members")
    for kind, count in (("action", actions + len(extras)), ("char", characters), ("char_ingame", characters)):
        values = features[kind + "_l1"]
        require(values.dtype == np.float32 and values.shape == (count, int(safe_mask(kind, L1_SIZE).sum()) * 3)
                and np.isfinite(values).all(), "Invalid L1 descriptor dimensions/type: " + kind)
        require(np.allclose(np.linalg.norm(values, axis=1), 1.0, atol=1e-4), "Non-unit L1 descriptors: " + kind)
    for kind, count in (("action", actions + len(extras)), ("char", characters)):
        values = features[kind + "_l2"]
        require(values.dtype == np.uint8 and values.shape == (count, 72, 48, 3), "Invalid L2 templates: " + kind)
    return data, features, len(share_actions)


def audit_database(plan, db, catalog):
    data, features, sharables = catalog
    audit = {"integrity_valid": True, "families": {}, "counts": {k: len(data[k]) for k in ("actions", "characters", "extras")}}
    for family in plan["case"]["audit"]["families"]:
        cards = family in {"actions", "characters"}
        kind = "action" if family == "actions" else "char"
        if family == "inline_controls":
            from watcher.cv.text import normalize as _norm
            pairs, minima = [], {}
            h_dot = float(np.dot(features["history_icon"].ravel(), features["tuning_chevron"].ravel()))
            h_dist = max(0.0, 100.0 * (1.0 - h_dot))
            turn_lab = features["turn_lab"]
            l0, l1 = _norm(turn_lab[0, :, :, 0]).ravel(), _norm(turn_lab[1, :, :, 0]).ravel()
            c0 = (turn_lab[0, :, :, 1:].astype(np.float32) - 128.0).ravel()
            c1 = (turn_lab[1, :, :, 1:].astype(np.float32) - 128.0).ravel()
            c_cos = float(np.dot(c0, c1)) / max(float(np.linalg.norm(c0) * np.linalg.norm(c1)), 1e-8)
            t_dist = max(0.0, 100.0 * (1.0 - (0.60 * float(np.dot(l0, l1)) + 0.40 * c_cos)))
            for left_i, right_i, left_id, right_id, distance in ((0, 3, 1, 4, h_dist), (1, 2, 2, 3, t_dist)):
                minima["cosine_distance"] = min(minima.get("cosine_distance", distance), distance)
                if distance <= plan["case"]["audit"]["cutoff"]:
                    pairs.append({"templates": [left_i, right_i], "identities": [left_id, right_id],
                                  "same_identity": False, "cosine_distance": float(distance)})
            audit["families"][family] = {"count": 4, "pair_count": 2, "metric": "ZNCC/Lab",
                                         "separation_scope": "Comparable icon and turn template pairs",
                                         "minimum": minima, "close_pairs": sorted(pairs, key=lambda p: p["cosine_distance"])}
            continue
        name = kind + "_l1" if cards else {"controls": "ctrls_strips", "digits": "digits_glyphs"}[family]
        matrix = features[name].reshape(len(features[name]), -1)
        if family == "controls":
            from watcher.cv.text import ControlGroupForId
            groups = data["cv_meta"]["control_groups"]
            group_names = list(groups)
            ids = [group_names.index(ControlGroupForId(groups, i)) for i in range(len(matrix))]
        elif cards:
            ids = list(range(len(data[family])))
        else:
            ids = list(range(len(matrix)))
        if family == "actions":
            ids += data["extras"]
        pairs, minima = [], {}
        for left in range(len(matrix) - 1):
            distances = np.maximum(0, 100 * (1 - matrix[left + 1:] @ matrix[left]))
            for right, distance in enumerate(distances, left + 1):
                metrics = {"l1_distance": float(distance)} if cards else {"cosine_distance": float(distance)}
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
                                     "metric": "L1/L2/L3" if cards else "Cosine",
                                     "separation_scope": "L1 all pairs; L2/L3 close pairs, stored crops without shift" if cards else "All pairs",
                                     "minimum": minima, "close_pairs": sorted(pairs, key=lambda p: (p.get("l1_distance", p.get("cosine_distance")), p["templates"]))}
    if plan["case"]["audit"].get("source_art_check"):
        audit["source_art"] = check_source_art(plan, db, catalog)
    return audit


def card_pair_separation(data, features, kind, left, right, identities):
    from watcher.cv.recognition import safe_mask, score_l2, score_patch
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
    from watcher.engine.context import RuntimeContext
    ctx = RuntimeContext(cfg=LoadConfig())
    from watcher.cv.feature import ActionCardHandler, CropBox
    from watcher.cv.recognition import extract_l1, extract_l2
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
    mismatches = []
    rendered_count = 0
    if set(families) & {"controls", "digits", "inline_controls"}:
        from cicd.card_studio.build_database import build_controls
        arrays, metadata = build_controls(root)
        for family, keys in (("controls", ("ctrls_strips", "ctrls_meta")), ("digits", ("digits_glyphs",)),
                             ("inline_controls", ("turn_lab", "history_icon", "tuning_chevron"))):
            if family not in families:
                continue
            if family == "controls" and any(data["cv_meta"][k] != v for k, v in metadata.items()):
                mismatches.append({"family": family, "reason": "Control catalog mismatch"})
            if family == "inline_controls":
                rendered_count += 4
                for key in keys:
                    if not np.array_equal(arrays[key], features[key]):
                        mismatches.append({"family": family, "template": key})
                continue
            rendered_count += len(arrays[keys[0]])
            for index in range(len(arrays[keys[0]])):
                if any(index >= len(features[k]) or not np.array_equal(arrays[k][index], features[k][index])
                       for k in keys):
                    mismatches.append({"family": family, "expected": index})
    checked = len(assets) + rendered_count
    require(checked, "No source art discovered")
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
        except (OSError, ValueError) as exc:
            mismatches.append({"path": str(path), "family": family, "expected": identity, "reason": str(exc)})
    counts = {"canonical": rendered_count + sum(family != "golden_extras" for family, _, _ in assets),
              "retired_golden": sum(family == "golden_extras" for family, _, _ in assets)}
    return {"checked": checked, "matched": checked - len(mismatches), "mismatched": len(mismatches), "counts": counts,
            "mismatches": mismatches, "timing": timing_stats([time.perf_counter() - begin]),
            "rule": "Canonical L1 cosine >= 0.9999, exact L2 and rendered control agreement; retired Golden art must recognize its canonical identity"}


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
        from watcher.engine.context import RuntimeContext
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

    def Execute(self, plan, collect_overlays=False, observation_sink=None):
        return self._Execute(plan, (1,), collect_overlays, observation_sink)[1]

    def ExecuteMultiSpeed(self, plan, speeds=(1, 2)):
        require(plan["case"]["kind"] == "video", "Multi-speed replay requires video")
        return self._Execute(plan, speeds, False, None)

    def _Execute(self, plan, speeds, collect_overlays, observation_sink):
        from watcher.config import LoadConfig
        from watcher.engine.context import RuntimeContext
        from watcher.cv.regions import RegionTable
        from watcher.engine.frame_manager import FrameManager
        case = plan["case"]
        runs, managers = {}, {}
        observer = None
        try:
            for speed in speeds:
                result = {"id": plan["id"], "kind": case["kind"], "adapter": case["adapter"], "description": case["description"],
                          "status": "OBSERVED", "source_path": plan.get("source_path"), "profile": plan.get("profile"),
                          "database": str(Path(plan["database"]).resolve()), "collect_overlays": collect_overlays}
                if "source_path" in plan:
                    result["source_uri"] = Path(plan["source_path"]).resolve().as_uri()
                media_clock = MediaClock(case.get("replay", {}).get("epoch", "2000-01-01T00:00:00"), speed=speed)
                sink, observer = LogSink(media_clock), Observer() if collect_overlays else None
                timings = {"decode": [], "conversion": [], "backend": []}
                states = {name: [] for name in ("GameNotStarted", "StartingHand", "ActionPhase", "NatureAndWisdom")}
                runs[speed] = (result, media_clock, sink, timings, states)
                config = LoadConfig()
                config.DEBUG, config.DEBUG_SAVE, config.debug_dir = True, False, ""
                config.database_dir = result["database"]
                region_table = RegionTable(sink=sink.Receive)
                region_table.ApplyOverride((plan.get("profile") or {}).get("regions", {}))
                begin = time.perf_counter()
                db, catalog = self.GetDatabase(plan["database"])
                if case["adapter"] in {"control", "game_start", "frame_all"}:
                    result["control_groups"] = list(db.data["cv_meta"]["control_groups"])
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
                    manager = FrameManager(client_type="Video", ctx=ctx, observation_sink=observation_sink)
                    result["setup_ms"] = (time.perf_counter() - begin) * 1000
                    managers[speed] = manager
            if managers:
                source = VideoSource(plan) if case["kind"] == "video" else None
                if source:
                    frames = source.Frames()
                    media = source.info
                else:
                    begin = time.perf_counter()
                    original = load_image(plan["source_path"])
                    timings["decode"].append(time.perf_counter() - begin)
                    frames = iter([(0, 0, original)])
                    media = {"width": original.shape[1], "height": original.shape[0], "selected": 1}
                resize = case["source"].get("resize")
                if resize:
                    media["resized_to"] = list(resize)
                for result, *_ in runs.values():
                    result["media"] = media
                shape = None
                try:
                    for index, timestamp, original in frames:
                        for _, media_clock, sink, _, _ in runs.values():
                            media_clock.seconds, sink.frame = timestamp, index
                        begin = time.perf_counter()
                        cropped, origin = crop_frame(bgra(original), case["source"].get("roi"))
                        frame = resize_frame(cropped, resize)
                        scale = (cropped.shape[1] / frame.shape[1], cropped.shape[0] / frame.shape[0])
                        conversion = time.perf_counter() - begin
                        for speed, (result, media_clock, sink, timings, states) in runs.items():
                            manager = managers[speed]
                            timings["conversion"].append(conversion)
                            if source and frame.shape != shape:
                                check_geometry(frame, manager)
                            if observer:
                                observer.Begin(index, timestamp, frame, origin, (original.shape[1], original.shape[0]), scale)
                            state = manager.logic.state_name
                            begin = time.perf_counter()
                            if source:
                                manager.OnFrameArrived(frame)
                            else:
                                result["observation"] = observe_image(plan, manager, frame, observer)
                            elapsed = time.perf_counter() - begin
                            timings["backend"].append(elapsed)
                            states.setdefault(state, []).append(elapsed)
                            if observer:
                                observer.current["ms"] = round(elapsed * 1000, 3)
                                observer.current.update(state=manager.logic.state_name, turn=manager.logic.turn.name, round=manager.logic.round)
                                observer.End()
                        shape = frame.shape
                finally:
                    if source:
                        frames.close()
                        for _, _, _, timings, _ in runs.values():
                            timings["decode"] = source.decode_times
        except Exception as exc:
            if not runs:
                raise
            for result, media_clock, sink, _, _ in runs.values():
                result.update(status="ERROR", reason=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc(),
                          last_frame=sink.frame, last_time=media_clock.seconds)
        finally:
            if observer:
                observer.Close()
        for result, _, sink, timings, states in runs.values():
            result.update(events=sink.events, transitions=sink.transitions, diagnostics=sink.diagnostics,
                          frames=observer.frames if observer else [], search_regions=observer.search_regions if observer else [],
                          timing={k: timing_stats(v) for k, v in timings.items()})
            result["timing"]["backend_by_state"] = {k: timing_stats(v) for k, v in states.items()}
        return {speed: run[0] for speed, run in runs.items()}
