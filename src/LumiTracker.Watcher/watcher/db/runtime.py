"""Read-only runtime catalog and ANN indexes."""

import json
from pathlib import Path

import numpy as np
from annoy import AnnoyIndex

from ..config import cfg
from ..enums import EAnnType


class AnnIndexStore:
    def __init__(self, database_dir=None, ann_metric=None, hash_size=None, ctx=None):
        config = ctx.cfg if ctx is not None else cfg
        self.database_dir = Path(config.database_dir if database_dir is None else database_dir)
        self.ann_metric = config.ann_metric if ann_metric is None else ann_metric
        self.hash_size = config.hash_size if hash_size is None else hash_size
        self.anns = [None] * EAnnType.ANN_COUNT.value

    def Load(self):
        loaded = []
        try:
            for i in range(EAnnType.ANN_COUNT.value):
                path = self.database_dir / (EAnnType(i).name.lower() + ".ann")
                if not path.is_file():
                    raise FileNotFoundError(path)
                ann = AnnoyIndex(self.hash_size * self.hash_size, self.ann_metric)
                loaded.append(ann)
                if not ann.load(str(path)):
                    raise ValueError("Cannot load ANN index: " + str(path))
        except Exception:
            for ann in loaded:
                ann.unload()
            raise
        self.Close()
        self.anns = loaded

    def Close(self):
        for ann in self.anns:
            if ann is not None:
                ann.unload()
        self.anns = [None] * EAnnType.ANN_COUNT.value

    def SearchByFeature(self, feature, ann_type):
        ann = self.anns[ann_type.value]
        # Preserve the candidate count required by recognition.
        return ann.get_nns_by_vector(feature, n=20, include_distances=True)

    def GetFeatureById(self, target_id, ann_type):
        return np.array(self.anns[ann_type.value].get_item_vector(target_id))


class CardDatabase(AnnIndexStore):
    def __init__(self, database_dir=None, db_filename=None, ann_metric=None, hash_size=None, ctx=None):
        super().__init__(database_dir, ann_metric, hash_size, ctx)
        config = ctx.cfg if ctx is not None else cfg
        self.db_filename = config.db_filename if db_filename is None else db_filename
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
        super().Load()
        self.data = data
