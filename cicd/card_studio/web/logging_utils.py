"""Thread-safe UTF-8 session logs with bounded startup archives."""

from collections import deque
from datetime import datetime, timezone
from pathlib import Path
import threading

MAX_ARCHIVED_LOGS = 200


class StudioLogger:
    def __init__(self, logs_dir):
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = self.logs_dir / "studio.log"
        self._lock = threading.Lock()
        self._lines = deque(maxlen=1000)
        self._seq = 0
        if self.log_file.exists():
            stamp = datetime.fromtimestamp(self.log_file.stat().st_mtime).strftime("%Y-%m-%d_%H-%M-%S")
            archive = self.logs_dir / f"studio_{stamp}.log"
            suffix = 0
            while archive.exists():
                suffix += 1
                archive = self.logs_dir / f"studio_{stamp}_{suffix}.log"
            self.log_file.rename(archive)
        archives = sorted(self.logs_dir.glob("studio_*.log"), key=lambda p: (p.stat().st_mtime_ns, p.name))
        for path in archives[:-MAX_ARCHIVED_LOGS]:
            path.unlink()
        self._stream = self.log_file.open("a", encoding="utf-8")

    def write(self, message):
        with self._lock:
            if self._stream.closed:
                return
            for line in str(message).splitlines():
                formatted = f"{datetime.now(timezone.utc).isoformat(timespec='milliseconds')} {line}"
                self._stream.write(formatted + "\n")
                self._stream.flush()
                self._seq += 1
                self._lines.append((self._seq, formatted))

    def tail(self, since=0, limit=500):
        limit = max(1, min(1000, limit))
        with self._lock:
            if since <= 0:
                entries = list(self._lines)[-limit:]
                truncated = self._seq > len(entries)
            else:
                entries = [(seq, line) for seq, line in self._lines if seq > since][:limit]
                truncated = bool(self._lines and since < self._lines[0][0] - 1)
            return {
                "lines": [line for _, line in entries],
                "next_seq": entries[-1][0] if entries else self._seq,
                "truncated": truncated,
            }

    def close(self):
        with self._lock:
            self._stream.close()
