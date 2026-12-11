from .enums import ERegionType, ERatioType, EGameEvent
from .config import LogInfo, LogWarning
import json
import copy


def AuxiliaryRegion(ratio_type, name, client_width, client_height):
    from .feature import CropBox
    boxes = {
        "PreviewCard": (0.026, 0.095, 0.114, 0.344),
        "TuningChevron": (0.486, 0.752, 0.028, 0.048),
        "TuningChevronSearch": (0.476, 0.740, 0.048, 0.072),
        "RightDice": (0.958, 0.160, 0.030, 0.360),
        "ReplayControlBar": (0.790, 0.840, 0.205, 0.150),
        "DiceCount": (0.954, 0.102, 0.036, 0.046),
        "BoardLuminance": (0.660, 0.180, 0.070, 0.145),
    }
    if ratio_type == ERatioType.E16_10:
        boxes.update(PreviewCard=(0.026, 0.086, 0.114, 0.310),
                     ReplayControlBar=(0.790, 0.855, 0.205, 0.135),
                     DiceCount=(0.954, 0.095, 0.036, 0.044),
                     RightDice=(0.958, 0.144, 0.030, 0.324),
                     TuningChevron=(0.486, 0.777, 0.028, 0.043),
                     TuningChevronSearch=(0.476, 0.730, 0.048, 0.105),
                     BoardLuminance=(0.660, 0.180, 0.060, 0.130))
    x, y, w, h = boxes[name]
    aspects = {ERatioType.E64_27: 64/27, ERatioType.E43_18: 43/18, ERatioType.E12_5: 12/5}
    if ratio_type in aspects:
        scale = (16/9) / aspects[ratio_type]
        x, w = (1.0 - scale) / 2.0 + x * scale, w * scale
    left, top = round(x * client_width), round(y * client_height)
    return CropBox(left, top, left + round(w * client_width), top + round(h * client_height))

def GetRatioType(client_width, client_height, sink=None, event_sink=None):
    ratio = client_width / client_height
    EPSILON = 0.005
    if   abs( ratio - 16 / 9 ) < EPSILON:
        ratio_type = ERatioType.E16_9
    elif abs( ratio - 16 / 10) < EPSILON:
        ratio_type = ERatioType.E16_10
    elif abs( ratio - 64 / 27) < EPSILON:
        ratio_type = ERatioType.E64_27
    elif abs( ratio - 43 / 18) < EPSILON:
        ratio_type = ERatioType.E43_18
    elif abs( ratio - 12 / 5 ) < EPSILON:
        ratio_type = ERatioType.E12_5
    else:
        payload = dict(type=EGameEvent.UnsupportedRatio.name,
                       client_width=client_width, client_height=client_height)
        if event_sink is not None:
            event_sink(EGameEvent.UnsupportedRatio, client_width=client_width, client_height=client_height)
        elif sink is None:
            LogInfo(payload)
        else:
            sink("INFO", payload)
        ratio_type = ERatioType.E16_9 # default

    return ratio_type


class RegionTable:
    def __init__(self, path="assets/regions.json", sink=None, event_sink=None):
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
        self.defaults = {ERatioType[ratio]: {ERegionType[key]: value for key, value in entries.items()}
                         for ratio, entries in data.items()}
        self.sink = sink
        self.event_sink = event_sink
        self.ResetOverrides()

    def ResetOverrides(self):
        self.regions = copy.deepcopy(self.defaults)

    def ApplyOverride(self, overrides):
        self.ResetOverrides()
        try:
            for ratio, entries in overrides.items():
                ratio = ERatioType[ratio] if isinstance(ratio, str) else ratio
                if ratio not in self.defaults:
                    raise ValueError("Unknown ratio: " + str(ratio))
                for region, value in entries.items():
                    region = ERegionType[region] if isinstance(region, str) else region
                    if region not in self.defaults[ERatioType.E16_9]:
                        raise ValueError("Unknown region: " + str(region))
                    self.regions[ratio][region] = copy.deepcopy(value)
        except (KeyError, ValueError) as exc:
            self.ResetOverrides()
            raise ValueError("Unknown ratio or region: " + str(exc)) from exc

    def GetRatioType(self, client_width, client_height, sink=None):
        return GetRatioType(client_width, client_height, sink,
                            self.event_sink if sink is None else None)

    def __getitem__(self, ratio_type):
        return _RegionOfRatio(self, ratio_type)


class _RegionOfRatio:
    def __init__(self, table, ratio_type):
        self.table = table
        self.ratio_type = ratio_type

    def __getitem__(self, region_type):
        regions = self.table.regions[self.ratio_type]
        if region_type in regions:
            return regions[region_type]
        payload = dict(info="Region not defined in this ratio, falling back to 16:9 values",
                       ratio=self.ratio_type.name, region=region_type.name)
        if self.table.sink is None:
            LogWarning(payload)
        else:
            self.table.sink("WARNING", payload)
        return self.table.regions[ERatioType.E16_9][region_type]


_default_table = RegionTable()
_REGIONS = _default_table.regions
_DEFAULT_REGIONS = _default_table.defaults


def ResetOverrides():
    global _REGIONS
    _default_table.ResetOverrides()
    _REGIONS = _default_table.regions


def ApplyOverride(overrides):
    global _REGIONS
    try:
        _default_table.ApplyOverride(overrides)
    finally:
        _REGIONS = _default_table.regions


class REGIONS:
    @classmethod
    def __class_getitem__(cls, ratio_type):
        return _default_table[ratio_type]
