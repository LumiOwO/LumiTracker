import time
from datetime import datetime, timedelta


class RealClock:
    def PerfCounter(self):
        return time.perf_counter()

    def Now(self):
        return datetime.now()


class VirtualClock:
    def __init__(self, start_seconds=0.0, epoch="2000-01-01T00:00:00"):
        self._seconds = float(start_seconds)
        self._epoch = datetime.fromisoformat(epoch)

    def AdvanceTo(self, seconds):
        self._seconds = float(seconds)

    def PerfCounter(self):
        return self._seconds

    def Now(self):
        return self._epoch + timedelta(seconds=self._seconds)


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

