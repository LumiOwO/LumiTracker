import json
from types import SimpleNamespace
from pathlib import Path

def dict_to_simplenamespace(d):
    """
    Recursively converts a dictionary to a SimpleNamespace, including nested dictionaries.
    """
    if isinstance(d, dict):
        # Convert each dictionary value to SimpleNamespace
        return SimpleNamespace(**{k: dict_to_simplenamespace(v) for k, v in d.items()})
    elif isinstance(d, list):
        # If the value is a list, apply the conversion to each item in the list
        return [dict_to_simplenamespace(i) for i in d]
    else:
        # Return the value as is if it's not a dictionary or list
        return d

def LoadConfig(assets_config_path="assets/config.json", user_config_path=None):
    with open(assets_config_path, 'r', encoding='utf-8') as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("Public configuration must be an object")
    if user_config_path:
        try:
            with open(user_config_path, 'r', encoding='utf-8') as stream:
                overrides = json.load(stream)
        except OSError:
            overrides = {}
        if not isinstance(overrides, dict):
            raise ValueError("User configuration must be an object")
        data.update(overrides)
    for key, value in {"DEBUG": False, "DEBUG_SAVE": False, "debug_dir": "temp", "cards_dir": "cards"}.items():
        data.setdefault(key, value)
    return dict_to_simplenamespace(data)


def _public_config_path():
    path = Path("assets/config.json")
    if path.is_file():
        return path
    module_path = Path(__file__).resolve()
    for parent in module_path.parents:
        candidate = parent / "assets/config.json"
        if candidate.is_file():
            return candidate
    return path


cfg = LoadConfig(_public_config_path())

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
