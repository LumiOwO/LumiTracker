"""Bounded command admission and loopback TCP dispatch."""

import socket
import threading
import time
from collections import deque

from .framing import FramedNdjsonReader
from .schema import Envelope, ProtocolError, parse_json


class BoundedCommandQueue:
    def __init__(self, max_items=256, max_bytes=1024 * 1024):
        self.max_items, self.max_bytes = max_items, max_bytes
        self.items = deque()
        self.byte_count = 0
        self.condition = threading.Condition()
        self.closed = False

    def Put(self, envelope, size):
        with self.condition:
            if self.closed or len(self.items) >= self.max_items or self.byte_count + size > self.max_bytes:
                return False
            self.items.append((envelope, size))
            self.byte_count += size
            self.condition.notify()
            return True

    def Get(self):
        with self.condition:
            self.condition.wait_for(lambda: self.closed or self.items)
            if not self.items:
                return None
            envelope, size = self.items.popleft()
            self.byte_count -= size
            return envelope

    def Depth(self):
        with self.condition:
            return len(self.items)

    def Close(self):
        with self.condition:
            self.closed = True
            self.items.clear()
            self.byte_count = 0
            self.condition.notify_all()


class CommandServer:
    def __init__(self, session_id, writer, dispatch, port=0, reject=None, command_queue=None):
        self.session_id, self.writer, self.dispatch = session_id, writer, dispatch
        self.reject = reject
        self.queue = BoundedCommandQueue() if command_queue is None else command_queue
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.conn = None
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.socket.bind(("127.0.0.1", port))
            self.port = self.socket.getsockname()[1]
            self.socket.listen(1)
            self.socket.settimeout(0.1)
        except Exception:
            self.socket.close()
            raise
        self.reader_thread = None
        self.dispatch_thread = None

    def Start(self):
        if self.reader_thread is not None:
            return
        self.dispatch_thread = threading.Thread(target=self._Dispatch, name="backend-commands", daemon=True)
        self.reader_thread = threading.Thread(target=self._Read, name="backend-command-reader", daemon=True)
        self.dispatch_thread.start()
        self.reader_thread.start()

    def _Error(self, error):
        self.writer.Write("diagnostic", {"level": "ERROR", "info": str(error)}, error=error.ToDict())

    def _Reject(self, envelope, error):
        if self.reject is not None:
            self.reject(envelope, error)
        else:
            self.writer.Write("ack", {"command": envelope.payload["name"], "stage": "rejected", "ok": False,
                                      "state": "idle", "mode": "live", "last_frame": 0, "duplicate": False},
                              request_id=envelope.request_id, error=error.ToDict())

    def Enqueue(self, envelope, size):
        if self.queue.Put(envelope, size):
            return True
        error = ProtocolError("QUEUE_OVERFLOW", "Command queue capacity exceeded")
        self._Reject(envelope, error)
        return False

    def _Read(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self.lock:
                if self.stop.is_set():
                    conn.close()
                    return
                self.conn = conn
            conn.settimeout(0.1)
            reader = FramedNdjsonReader(self._Error)
            try:
                while not self.stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        reader.Finish()
                        break
                    for line in reader.Feed(chunk):
                        try:
                            envelope = Envelope.Decode(parse_json(line), self.session_id, allow_legacy=True)
                            if envelope.kind != "command":
                                raise ProtocolError("INVALID_FRAME", "Expected command envelope")
                            self.Enqueue(envelope, len(line.encode("utf-8")))
                        except ProtocolError as exc:
                            self._Error(exc)
            except OSError:
                pass
            finally:
                with self.lock:
                    self.conn = None
                conn.close()

    def _Dispatch(self):
        while not self.stop.is_set():
            envelope = self.queue.Get()
            if envelope is None:
                return
            try:
                self.dispatch(envelope)
            except Exception as exc:
                error = ProtocolError("INTERNAL_ERROR", str(exc))
                try:
                    self._Reject(envelope, error)
                except ProtocolError as rejected:
                    self._Error(rejected)

    def Close(self, timeout=0.3):
        deadline = time.monotonic() + max(0, timeout)
        self.stop.set()
        self.queue.Close()
        with self.lock:
            if self.conn is not None:
                try:
                    self.conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.conn.close()
        self.socket.close()
        for thread in (self.reader_thread, self.dispatch_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=max(0, deadline - time.monotonic()))
