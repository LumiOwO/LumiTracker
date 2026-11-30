import time
from datetime import datetime

_perf_counter = time.perf_counter
_now = datetime.now


def PerfCounter():
    return _perf_counter()


def Now():
    return _now()


def SetClock(perf_counter=None, now=None):
    global _perf_counter, _now
    _perf_counter = time.perf_counter if perf_counter is None else perf_counter
    _now = datetime.now if now is None else now


def ResetClock():
    SetClock()

