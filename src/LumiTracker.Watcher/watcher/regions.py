from .enums import ERegionType, ERatioType, EGameEvent
from .config import LogInfo, LogWarning
import json
import copy

def GetRatioType(client_width, client_height):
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
        LogInfo(
            type=EGameEvent.UnsupportedRatio.name, 
            client_width=client_width, 
            client_height=client_height,
            )
        ratio_type = ERatioType.E16_9 # default

    return ratio_type

_REGIONS = None
with open("assets/regions.json", 'r', encoding='utf-8') as f:
    loaded_data = json.load(f)
    # Convert string keys to enum keys
    _REGIONS = {
        ERatioType[key]: {  # Convert outer key (ratio type)
            ERegionType[inner_key]: inner_value  # Convert inner key (region type)
            for inner_key, inner_value in value.items()
        }
        for key, value in loaded_data.items()
    }

_DEFAULT_REGIONS = copy.deepcopy(_REGIONS)

def ResetOverrides():
    global _REGIONS
    _REGIONS = copy.deepcopy(_DEFAULT_REGIONS)

def ApplyOverride(overrides):
    ResetOverrides()
    try:
        for ratio, entries in overrides.items():
            ratio = ERatioType[ratio] if isinstance(ratio, str) else ratio
            if ratio not in _DEFAULT_REGIONS:
                raise ValueError(f"Unknown ratio: {ratio}")
            for region, value in entries.items():
                region = ERegionType[region] if isinstance(region, str) else region
                if region not in _DEFAULT_REGIONS[ERatioType.E16_9]:
                    raise ValueError(f"Unknown region: {region}")
                _REGIONS[ratio][region] = copy.deepcopy(value)
    except (KeyError, ValueError) as exc:
        ResetOverrides()
        raise ValueError(f"Unknown ratio or region: {exc}") from exc

class _RegionOfRatio:
    def __init__(self, ratio_type):
        self.ratio_type = ratio_type

    def __getitem__(self, region_type):
        regions = _REGIONS[self.ratio_type]
        if region_type in regions:
            return regions[region_type]
        else:
            LogWarning(
                info=f"Region not defined in this ratio, falling back to 16:9 values",
                ratio=self.ratio_type.name,
                region=region_type.name
                )
            return _REGIONS[ERatioType.E16_9][region_type]

class REGIONS:
    @classmethod
    def __class_getitem__(cls, ratio_type):
        return _RegionOfRatio(ratio_type)