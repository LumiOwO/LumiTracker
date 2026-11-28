"""Cached databases and passive adapters over production recognition."""

import copy
import csv
import re
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

from .checks import semantic_payload, timing_stats
from .config import require, json_text
from .sources import VideoSource, bgra, crop_frame, load_image, prefetch_images


class MediaClock:
    def __init__(self, epoch="2000-01-01T00:00:00"):
        self.seconds = 0.0
        self.epoch = datetime.fromisoformat(epoch)

    def Counter(self):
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
        self.frames, self.search_regions, self.patches = [], [], []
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

    def Install(self):
        from watcher.feature import CardHandler
        from watcher.tasks.base import TaskBase
        from watcher.tasks.card_flow import CenterCropTask
        original_update, original_buffer, original_center = CardHandler.Update, TaskBase.SetFrameBuffer, CenterCropTask.DetectCenterCards
        def update(handler, buffer, db, *args, **kwargs):
            result = original_update(handler, buffer, db, *args, **kwargs)
            identity, distance, _ = result
            self.Box(handler.crop_box, "character" if handler.ann_type_a.name.startswith("CHARACTERS") else "action",
                     "detected" if identity >= 0 else "rejected", buffer, identity=int(identity), distance=float(distance))
            return result
        def set_buffer(task, buffer):
            result = original_buffer(task, buffer)
            for key in ("crop_box", "history_box", "my_card_back_box", "op_card_back_box",
                        "turn_crop_box", "center_crop", "my_deck_crop", "op_deck_crop"):
                self.Box(getattr(task, key, None), type(task).__name__ + "." + key)
            return result
        def center(task):
            result = original_center(task)
            for box, cost in zip(*result):
                self.Box(box, "center card", "localized", cost=int(cost))
            return result
        for cls, name, replacement in ((CardHandler, "Update", update), (TaskBase, "SetFrameBuffer", set_buffer),
                                       (CenterCropTask, "DetectCenterCards", center)):
            hook = patch.object(cls, name, replacement)
            hook.start()
            self.patches.append(hook)

    def Close(self):
        for hook in reversed(self.patches):
            hook.stop()
        self.patches.clear()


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
    from watcher.states.base import GTasks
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

    GTasks.ForEach(check_task)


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
    from watcher.config import cfg
    from watcher.enums import EAnnType, ECtrlType, EGameEvent, ETurn
    from watcher.states.base import GTasks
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
        handler = feature.CharacterCardHandler() if adapter == "character" else feature.ActionCardHandler(event)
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
    tasks = {"game_start": GTasks.GameStart, "game_over": GTasks.GameOver, "game_phase": GTasks.GamePhase,
             "round": GTasks.Round, "card_back": GTasks.CardBack, "center_cards": GTasks.CardFlow,
             "characters": GTasks.AllCharacters,
             "card_played": GTasks.OpPlayed if context.get("side") == "op" else GTasks.MyPlayed}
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
        for child in task.tasks:
            box = child.crop_box
            buffer = frame[box.top:box.bottom, box.left:box.right]
            identity, distance, _ = child.handler.Update(buffer, manager.db)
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
        distance = feature.FeatureDistance(feature.ExtractFeature_Control_Single(buffer), task.history_feature)
        return {"history_present": bool(distance <= cfg.strict_threshold), "distance": int(distance),
                "card_back_regions_are_search_regions": True}
    box = task.crop_box if task else feature.CropBox(*context.get("crop", [0, 0, width, height]))
    require(box.Inside(feature.CropBox(0, 0, width, height)) and box.width > 0 and box.height > 0, "Invalid detector crop")
    buffer = frame[box.top:box.bottom, box.left:box.right]
    if adapter == "inline_control":
        vector = feature.ExtractFeature_Control_Single(buffer)
        distances = [int(feature.FeatureDistance(vector, feature.HashToFeature(h))) for h in manager.db["ctrls"]]
        identity = min(range(len(distances)), key=lambda i: (distances[i], i))
        present = distances[identity] <= cfg.strict_threshold
        if observer:
            observer.Box(box, "inline control {} (d={})".format(identity, distances[identity]),
                     "detected" if present else "rejected")
        resolved = int(identity) if present else -1
        return {"present": present, "identity": resolved, "identity_name": enum_name_for("inline_control", resolved),
                "distances": distances}
    vector = feature.ExtractFeature_Digit(buffer) if adapter == "digit" else feature.ExtractFeature_Control(buffer)
    ids, distances = manager.db.SearchByFeature(vector, EAnnType.DIGITS if adapter == "digit" else EAnnType.CTRLS)
    identity, distance = ids[0], distances[0]
    present = distance <= cfg.strict_threshold
    if adapter == "game_start":
        present = present and identity == ECtrlType.GAME_START.value
    if adapter == "digit":
        outlined = context.get("digit_style", "solid") == "outlined"
        present = present and (10 <= identity < 20 if outlined else 0 <= identity < 10)
    if observer:
        observer.Box(box, "{}: {} (d={:g})".format(adapter, identity, distance), "detected" if present else "rejected")
    resolved = int(identity) if present else -1
    out = {"present": bool(present), "identity": resolved, "distance": float(distance),
           "candidates": [int(i) for i in ids[:3]], "distances": [float(d) for d in distances[:3]]}
    if adapter != "digit":
        out["identity_name"] = enum_name_for(adapter, resolved)
    return out



def load_catalog(db):
    from watcher.config import cfg
    from watcher.enums import EAnnType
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
    features = {}
    dimensions = cfg.hash_size * cfg.hash_size
    for ann_type in EAnnType:
        if ann_type == EAnnType.ANN_COUNT:
            continue
        index = db.anns[ann_type.value]
        values = np.array([index.get_item_vector(i) for i in range(index.get_n_items())], dtype=np.float32)
        require(values.ndim == 2 and values.shape[1] == dimensions and np.isfinite(values).all(), "Invalid ANN dimensions/vectors")
        require(np.isin(values, [0, 1]).all(), "Expected binary descriptors")
        features[ann_type.name.lower()] = values.astype(bool)
    require(len(features["actions_a"]) == len(features["actions_d"]) == actions + len(extras), "Action template mapping/count mismatch")
    require(len(features["characters_a"]) == len(features["characters_d"]) == characters, "Character mapping/count mismatch")
    require(len(features["ctrls"]) == 13 and len(features["digits"]) == 20, "Control/digit template contract mismatch")
    require(len(data["ctrls"]) == 4 and all(isinstance(h, str) and len(h) * 4 == dimensions for h in data["ctrls"]),
            "Inline control hash contract mismatch")
    from watcher.feature import HashToFeature
    features["inline_controls"] = np.array([HashToFeature(h) for h in data["ctrls"]])
    return data, features, len(share_actions)


def audit_database(plan, db, catalog):
    data, features, sharables = catalog
    audit = {"integrity_valid": True, "families": {}, "counts": {k: len(data[k]) for k in ("actions", "characters", "extras")}}
    for family in plan["case"]["audit"]["families"]:
        paired = family in {"actions", "characters"}
        a = features[family + "_a" if paired else "ctrls" if family == "controls" else family]
        d = features[family + "_d"] if paired else a
        ids = list(range(len(data[family]))) if paired else list(range(len(a)))
        if family == "actions":
            ids += data["extras"]
        pairs, minima = [], dict.fromkeys(("a", "d", "joint_max", "joint_sum"))
        for left in range(len(a) - 1):
            da = np.count_nonzero(a[left + 1:] != a[left], axis=1)
            dd = np.count_nonzero(d[left + 1:] != d[left], axis=1)
            for right, (va, vd) in enumerate(zip(da, dd), left + 1):
                metrics = {"a": int(va), "d": int(vd), "joint_max": int(max(va, vd)), "joint_sum": int(va + vd)}
                for key, value in metrics.items():
                    minima[key] = min(minima[key], value) if minima[key] is not None else value
                if min(va, vd) <= plan["case"]["audit"]["cutoff"]:
                    pairs.append({"templates": [left, right], "identities": [ids[left], ids[right]],
                                  "same_identity": ids[left] == ids[right], **metrics})
        audit["families"][family] = {"count": len(a), "pair_count": len(a) * (len(a) - 1) // 2,
                                     "minimum": minima, "close_pairs": sorted(pairs, key=lambda p: (p["joint_max"], p["templates"]))}
    if plan["case"]["audit"].get("source_art_check"):
        audit["source_art"] = check_source_art(plan, catalog)
    return audit


def check_source_art(plan, catalog):
    from watcher.feature import (ActionCardHandler, CharacterCardHandler, CropBox,
                                 ExtractFeature_Control, ExtractFeature_Control_Single, ExtractFeature_Digit)
    from watcher.enums import ECtrlType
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
            assets.append(("actions", int(match[3]) + (sharables if match[2] == "token" else 0), path))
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
            if family in {"actions", "characters"}:
                handler = ActionCardHandler() if family == "actions" else CharacterCardHandler()
                handler.OnResize(CropBox(0, 0, frame.shape[1], frame.shape[0]))
                handler.frame_buffer = frame
                vectors = handler.ExtractCardFeatures()
                matrices = (features[family + "_a"], features[family + "_d"])
                identities = list(range(len(data[family]))) + (data["extras"] if family == "actions" else [])
            else:
                extractor = {"controls": ExtractFeature_Control, "inline_controls": ExtractFeature_Control_Single,
                             "digits": ExtractFeature_Digit}[family]
                vectors, matrices = (extractor(frame),), (features["ctrls" if family == "controls" else family],)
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
    return {"checked": len(assets), "matched": len(assets) - len(mismatches), "mismatched": len(mismatches),
            "mismatches": mismatches, "timing": timing_stats([time.perf_counter() - begin]),
            "rule": "Current production descriptors must exactly match a template of the expected canonical identity"}


class BackendSession:
    def __init__(self):
        self.databases, self.catalogs, self.names_sent = {}, {}, set()

    def GetDatabase(self, directory):
        from watcher.config import cfg
        from watcher.database import Database
        key = str(Path(directory).resolve())
        if key not in self.databases:
            require(Path(key).is_dir(), "Missing database: " + key)
            cfg.database_dir = key
            db = Database()
            try:
                db.Load()
                self.catalogs[key] = load_catalog(db)
            except Exception:
                for ann in db.anns:
                    if ann is not None:
                        ann.unload()
                raise
            self.databases[key] = db
        return self.databases[key], self.catalogs[key]

    def Execute(self, plan, collect_overlays=False):
        from watcher import clock, config, regions
        from watcher.frame_manager import FrameManager
        from watcher.states.base import EGameState
        case = plan["case"]
        result = {"id": plan["id"], "kind": case["kind"], "adapter": case["adapter"], "description": case["description"],
                  "status": "OBSERVED", "source_path": plan.get("source_path"), "profile": plan.get("profile"),
                  "database": str(Path(plan["database"]).resolve()), "collect_overlays": collect_overlays}
        if "source_path" in plan:
            result["source_uri"] = Path(plan["source_path"]).resolve().as_uri()
        saved_cfg = {key: getattr(config.cfg, key) for key in ("DEBUG", "DEBUG_SAVE", "debug_dir", "database_dir")}
        media_clock = MediaClock(case.get("replay", {}).get("epoch", "2000-01-01T00:00:00"))
        sink, observer = LogSink(media_clock), Observer() if collect_overlays else None
        timings = {"decode": [], "conversion": [], "backend": []}
        states = {s.name: [] for s in EGameState}
        try:
            config.cfg.DEBUG, config.cfg.DEBUG_SAVE, config.cfg.debug_dir = True, False, ""
            config.cfg.database_dir = result["database"]
            clock.SetClock(media_clock.Counter, media_clock.Now)
            config.SetLogListener(sink.Receive, suppress_logging=True)
            regions.ApplyOverride((plan.get("profile") or {}).get("regions", {}))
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
                manager = FrameManager(client_type="Video", db=db)
                result["setup_ms"] = (time.perf_counter() - begin) * 1000
                if observer:
                    observer.Install()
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
            clock.ResetClock()
            regions.ResetOverrides()
            config.ResetLogListener()
            for key, value in saved_cfg.items():
                setattr(config.cfg, key, value)
        result.update(events=sink.events, transitions=sink.transitions, diagnostics=sink.diagnostics,
                      frames=observer.frames if observer else [], search_regions=observer.search_regions if observer else [],
                      timing={k: timing_stats(v) for k, v in timings.items()})
        result["timing"]["backend_by_state"] = {k: timing_stats(v) for k, v in states.items()}
        return result
