import copy
import json
import math
from types import MappingProxyType, SimpleNamespace

INTERNAL_DEFAULTS = MappingProxyType({
    "frame_limit": 50,
    "observer_mode": "auto",
    "dirty_roi_gating": True,
    "stable_slot_l2_reuse": True,
    "feature_crop_box0": (0.16666666666666666, 0.4444444444444444, 0.23809523809523808, 0.4166666666666667),
    "feature_crop_box1": (0.42857142857142855, 0.3055555555555556, 0.23809523809523808, 0.2777777777777778),
    "feature_crop_box2": (0.5285714285714286, 0.7055555555555556, 0.23809523809523808, 0.1388888888888889),
    "feature_image_size": (200, 300),
    "database_dir": "assets/database",
    "db_filename": "db.json",
    "hash_size": 10,
    "threshold": 26,
    "strict_threshold": 19,
    "ann_metric": "hamming",
    "LOG_INTERVAL": 10,
    "DEBUG": False,
    "DEBUG_SAVE": False,
    "debug_dir": "temp",
    "cards_dir": "cards",
})

def dict_to_simplenamespace(d):
    """
    Recursively converts a dictionary to a SimpleNamespace, including nested dictionaries.
    """
    if isinstance(d, dict):
        # Convert each dictionary value to SimpleNamespace
        return SimpleNamespace(**{k: dict_to_simplenamespace(v) for k, v in d.items()})
    elif isinstance(d, (list, tuple)):
        # If the value is a list, apply the conversion to each item in the list
        return [dict_to_simplenamespace(i) for i in d]
    else:
        # Return the value as is if it's not a dictionary or list
        return d

def LoadConfig(user_config_path=None, overrides=None, base_config_path=None):
    data = copy.deepcopy(dict(INTERNAL_DEFAULTS))
    for path in (base_config_path, user_config_path):
        if not path:
            continue
        try:
            with open(path, 'r', encoding='utf-8') as stream:
                overlay = json.load(stream)
        except OSError:
            continue
        if not isinstance(overlay, dict):
            raise ValueError("Configuration must be an object")
        data.update(overlay)
    if overrides is not None:
        data.update(copy.deepcopy({key: value for key, value in overrides.items() if value is not None}))
    for key, minimum, maximum in (("LOG_INTERVAL", 0.1, 3600), ("frame_limit", 1, 1000)):
        value = data[key]
        try:
            valid = (type(value) in (int, float) and math.isfinite(value)
                     and minimum <= value <= maximum)
        except (OverflowError, TypeError):
            valid = False
        if not valid:
            LogWarning(info="Invalid " + key + "; using internal default")
            data[key] = INTERNAL_DEFAULTS[key]
    if data["observer_mode"] not in ("auto", "self", "observer"):
        raise ValueError("observer_mode must be auto, self, or observer")
    return dict_to_simplenamespace(data)


cfg = LoadConfig()

import logging
logging.basicConfig(level=logging.DEBUG if cfg.DEBUG else logging.INFO,
                    format='{"level":"%(levelname)s", "data":%(message)s}')
logging.getLogger("PIL.PngImagePlugin").setLevel(logging.WARNING)

_log_listener = None
_suppress_logging = False

def SetLogListener(listener, suppress_logging=False):
    global _log_listener, _suppress_logging
    _log_listener = listener
    _suppress_logging = suppress_logging

def ResetLogListener():
    SetLogListener(None)

def _Log(log_func, message_dict, indent, **kwargs):
    payload = {} if message_dict is None else dict(message_dict)
    payload.update(kwargs)
    if _log_listener is not None:
        _log_listener(log_func.__name__.upper(), payload)
    if not _suppress_logging:
        log_func(json.dumps(payload, separators=(',', ':'), ensure_ascii=False))

def LogDebug(message_dict=None, indent=None, **kwargs):
    if not cfg.DEBUG:
        return
    _Log(logging.debug, message_dict, indent, **kwargs)

def LogInfo(message_dict=None, indent=None, **kwargs):
    _Log(logging.info, message_dict, indent, **kwargs)

def LogWarning(message_dict=None, indent=None, **kwargs):
    _Log(logging.warning, message_dict, indent, **kwargs)

def LogError(message_dict=None, indent=None, **kwargs):
    _Log(logging.error, message_dict, indent, **kwargs)


def _override(func):
    """@override decorator - does nothing"""
    return func

if cfg.DEBUG:
    from overrides import override
else:
    override = _override
