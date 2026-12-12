"""Read-only runtime catalog and deterministic exact descriptor indexes."""

import json
from pathlib import Path

import numpy as np

from watcher.config import cfg
from watcher.cv.recognition import CardRecognizer, DESCRIPTOR_VERSION, L1_SIZE, L2_SIZE, safe_mask
from watcher.enums import EAnnType
from watcher.cv.text import V2_ARRAYS


class ExactIndex:
    def __init__(self, vectors, hamming=False):
        self.vectors = vectors
        self.hamming = hamming

    def GetItemCount(self):
        return len(self.vectors)

    def GetItemVector(self, index):
        return self.vectors[index].tolist()

    def GetDistance(self, left, right):
        return float(self._Distances(self.vectors[left])[right])

    def _Distances(self, vector):
        vector = np.asarray(vector, dtype=self.vectors.dtype)
        if vector.shape != self.vectors.shape[1:]:
            raise ValueError("Descriptor shape does not match the exact index")
        if self.hamming:
            return np.add.reduce(np.bitwise_xor(self.vectors, vector), axis=1, dtype=np.uint8)
        return np.maximum(0.0, (1.0 - self.vectors @ vector) * 100.0)

    def GetNearestByVector(self, vector, n, include_distances=False, search_k=-1):
        distances = self._Distances(vector)
        indices = distances.argsort(kind="stable")[:n]
        result = indices.tolist()
        return (result, distances[indices].tolist()) if include_distances else result

    def GetNearestByItem(self, index, n, include_distances=False, search_k=-1):
        return self.GetNearestByVector(self.vectors[index], n, include_distances, search_k)

    # Preserve the existing diagnostic index API without an Annoy dependency.
    get_n_items = GetItemCount
    get_item_vector = GetItemVector
    get_distance = GetDistance
    get_nns_by_vector = GetNearestByVector
    get_nns_by_item = GetNearestByItem


class AnnIndexStore:
    def __init__(self, database_dir=None, ann_metric=None, hash_size=None, ctx=None):
        self.config = ctx.cfg if ctx is not None else cfg
        self.database_dir = Path(self.config.database_dir if database_dir is None else database_dir)
        self.ann_metric = self.config.ann_metric if ann_metric is None else ann_metric
        self.hash_size = self.config.hash_size if hash_size is None else hash_size
        self.anns = [None] * EAnnType.ANN_COUNT.value
        self.templates = {}
        self.recognizer = None

    def Load(self):
        with np.load(self.database_dir / "templates.npz", allow_pickle=False) as archive:
            templates = {name: archive[name] for name in archive.files}
        expected = {
            "action_l1": (np.float32, (int(safe_mask("action", L1_SIZE).sum()) * 3,)),
            "action_l2": (np.uint8, (L2_SIZE[1], L2_SIZE[0], 3)),
            "char_l1": (np.float32, (int(safe_mask("char", L1_SIZE).sum()) * 3,)),
            "char_ingame_l1": (np.float32, (int(safe_mask("char_ingame", L1_SIZE).sum()) * 3,)),
            "char_l2": (np.uint8, (L2_SIZE[1], L2_SIZE[0], 3)),
            "ctrls_bits": (np.uint8, (100,)), "digits_bits": (np.uint8, (100,)),
        }
        if set(templates) != set(expected) | set(V2_ARRAYS):
            raise ValueError("Template archive must contain the twelve v2 CV arrays")
        for name, (dtype, shape) in V2_ARRAYS.items():
            array = templates[name]
            if array.dtype != dtype or array.shape != shape or not np.isfinite(array).all():
                raise ValueError("Invalid template array: " + name)
            array.setflags(write=False)
        for name, (dtype, shape) in expected.items():
            array = templates[name]
            if array.dtype != dtype or array.ndim != len(shape) + 1 or array.shape[1:] != shape or not np.isfinite(array).all():
                raise ValueError("Invalid template array: " + name)
            if name.endswith("_bits") and np.any(array > 1):
                raise ValueError("Invalid binary descriptor: " + name)
            array.setflags(write=False)
        if len(templates["action_l1"]) != len(templates["action_l2"]) or len({len(templates[name]) for name in ("char_l1", "char_ingame_l1", "char_l2")}) != 1:
            raise ValueError("Template array counts must agree")
        if len(templates["ctrls_bits"]) != 13 or len(templates["digits_bits"]) != 20:
            raise ValueError("Control and digit template counts do not match the protocol")
        arrays = ("action_l1", "action_l1", "ctrls_bits", "digits_bits", "char_l1", "char_l1")
        indexes = [ExactIndex(templates[name], name.endswith("_bits")) for name in arrays]
        self.Close()
        self.templates = templates
        self.anns = indexes

    def Close(self):
        self.anns = [None] * EAnnType.ANN_COUNT.value
        self.templates = {}
        self.recognizer = None

    def SearchByFeature(self, feature, ann_type):
        return self.anns[ann_type.value].get_nns_by_vector(feature, n=20, include_distances=True)

    def GetFeatureById(self, target_id, ann_type):
        return np.array(self.anns[ann_type.value].get_item_vector(target_id))


class CardDatabase(AnnIndexStore):
    def __init__(self, database_dir=None, db_filename=None, ann_metric=None, hash_size=None, ctx=None):
        super().__init__(database_dir, ann_metric, hash_size, ctx)
        self.db_filename = self.config.db_filename if db_filename is None else db_filename
        self.data = {}
        self.rounds_ann = None

    def __getitem__(self, key):
        return self.data[key]

    def Load(self):
        with (self.database_dir / self.db_filename).open(encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            raise ValueError("Database must contain a JSON object")
        for name in ("actions", "characters", "extras", "ctrls", "share_to_internal"):
            if not isinstance(data.get(name), list):
                raise ValueError("Invalid database list: " + name)
        for name in ("talent_to_character", "artifacts_order"):
            if not isinstance(data.get(name), dict):
                raise ValueError("Invalid database mapping: " + name)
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
        super().Load()
        if len(self.templates["action_l1"]) != len(data["actions"]) + len(data["extras"]) or len(self.templates["char_l1"]) != len(data["characters"]):
            self.Close()
            raise ValueError("Template counts do not match the catalog")
        self.data = data
        self.recognizer = CardRecognizer(data, self.templates, self.config)

    def RecognizeCards(self, images, kinds, events=None, observed_costs=None, precomputed_l1=None, cost_readers=None):
        if self.recognizer is None:
            raise RuntimeError("Card database is not loaded")
        return self.recognizer.RecognizeBatch(images, kinds, events, observed_costs, precomputed_l1, cost_readers)
