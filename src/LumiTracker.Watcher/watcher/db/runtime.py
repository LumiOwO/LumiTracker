"""Read-only runtime catalog and CV templates."""

import json
from pathlib import Path

import numpy as np

from watcher.config import cfg
from watcher.cv.recognition import CardRecognizer, DESCRIPTOR_VERSION, L1_SIZE, L2_SIZE, safe_mask
from watcher.cv.text import ValidateControlTemplates


class CardDatabase:
    def __init__(self, database_dir=None, db_filename=None, ctx=None):
        self.config = ctx.cfg if ctx is not None else cfg
        self.database_dir = Path(self.config.database_dir if database_dir is None else database_dir)
        self.db_filename = self.config.db_filename if db_filename is None else db_filename
        self.data = {}
        self.templates = {}
        self.recognizer = None

    def Close(self):
        self.templates = {}
        self.recognizer = None

    def __getitem__(self, key):
        return self.data[key]

    def Load(self):
        with (self.database_dir / self.db_filename).open(encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            raise ValueError("Database must contain a JSON object")
        for name in ("actions", "characters", "extras", "share_to_internal"):
            if not isinstance(data.get(name), list):
                raise ValueError("Invalid database list: " + name)
        for name in ("talent_to_character", "artifacts_order"):
            if not isinstance(data.get(name), dict):
                raise ValueError("Invalid database mapping: " + name)
        if "game_version" in data and not isinstance(data["game_version"], str):
            raise ValueError("Invalid game version")
        if not isinstance(data.get("cv_meta"), dict):
            raise ValueError("Missing CV descriptor metadata")
        if data["cv_meta"].get("descriptor_version") != DESCRIPTOR_VERSION:
            raise ValueError("Unsupported CV descriptor version")
        clusters = data["cv_meta"].get("confusable_clusters")
        if not isinstance(clusters, dict):
            raise ValueError("Invalid confusable cluster metadata")
        seen_members = set()
        for cluster in clusters.values():
            if not isinstance(cluster, dict) or not isinstance(cluster.get("members"), list) or not isinstance(cluster.get("patches"), list):
                raise ValueError("Invalid confusable cluster")
            members = cluster["members"]
            if len(members) < 2 or any(type(member) is not int or member < 0 or member >= len(data["actions"]) or member in seen_members for member in members) or len(set(members)) != len(members):
                raise ValueError("Invalid confusable cluster members")
            seen_members.update(members)
            if not cluster["patches"]:
                raise ValueError("Confusable clusters require discriminative patches")
            for patch in cluster["patches"]:
                if not isinstance(patch, list) or len(patch) != 4 or any(type(value) is not int for value in patch) or not (0 <= patch[0] < patch[2] <= 48 and 0 <= patch[1] < patch[3] <= 72):
                    raise ValueError("Invalid discriminative patch coordinates")
        tone_pairs = data["cv_meta"].get("tone_pairs", [])
        if not isinstance(tone_pairs, list):
            raise ValueError("Invalid tone pair metadata")
        for entry in tone_pairs:
            if not isinstance(entry, dict):
                raise ValueError("Invalid tone pair entry")
            pair = entry.get("pair")
            if (not isinstance(pair, list) or len(pair) != 2
                    or any(type(member) is not int or member < 0 or member >= len(data["actions"]) for member in pair)
                    or pair[0] >= pair[1]):
                raise ValueError("Invalid tone pair members")
            for key in ("ref_blocks", "act_blocks"):
                blocks = entry.get(key)
                if (not isinstance(blocks, list) or not blocks
                        or any(type(index) is not int or not (0 <= index < 24) for index in blocks)
                        or len(set(blocks)) != len(blocks)):
                    raise ValueError("Invalid tone pair blocks: " + key)
        with np.load(self.database_dir / "templates.npz", allow_pickle=False) as archive:
            templates = {name: archive[name] for name in archive.files}
        expected = {
            "action_l1": (np.float32, (int(safe_mask("action", L1_SIZE).sum()) * 3,)),
            "action_l2": (np.uint8, (L2_SIZE[1], L2_SIZE[0], 3)),
            "char_l1": (np.float32, (int(safe_mask("char", L1_SIZE).sum()) * 3,)),
            "char_ingame_l1": (np.float32, (int(safe_mask("char_ingame", L1_SIZE).sum()) * 3,)),
            "char_l2": (np.uint8, (L2_SIZE[1], L2_SIZE[0], 3)),
        }
        controls = ValidateControlTemplates(templates, data["cv_meta"])
        if set(templates) != set(expected) | controls or len(templates) != len(archive.files):
            raise ValueError("Expected exactly eleven v3 CV arrays")
        for name, (dtype, shape) in expected.items():
            array = templates[name]
            if array.dtype != dtype or array.ndim != len(shape) + 1 or array.shape[1:] != shape or not np.isfinite(array).all():
                raise ValueError("Invalid template array: " + name)
            array.setflags(write=False)
        if len(templates["action_l1"]) != len(templates["action_l2"]) or len({len(templates[name]) for name in ("char_l1", "char_ingame_l1", "char_l2")}) != 1:
            raise ValueError("Template array counts must agree")
        self.templates = templates
        if len(self.templates["action_l1"]) != len(data["actions"]) + len(data["extras"]) or len(self.templates["char_l1"]) != len(data["characters"]):
            self.Close()
            raise ValueError("Template counts do not match the catalog")
        self.data = data
        self.recognizer = CardRecognizer(data, self.templates, self.config)

    def RecognizeCards(self, images, kinds, events=None, observed_costs=None, precomputed_l1=None, cost_readers=None):
        if self.recognizer is None:
            raise RuntimeError("Card database is not loaded")
        return self.recognizer.RecognizeBatch(images, kinds, events, observed_costs, precomputed_l1, cost_readers)
