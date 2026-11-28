"""Frame sources; native capture backends are imported on demand."""


def __getattr__(name):
    if name == "BitBlt":
        from .bit_blt import BitBlt
        return BitBlt
    if name == "WindowsCapture":
        from .windows_capture import WindowsCapture
        return WindowsCapture
    if name == "SyntheticFrameSource":
        from .synthetic import SyntheticFrameSource
        return SyntheticFrameSource
    raise AttributeError(name)
