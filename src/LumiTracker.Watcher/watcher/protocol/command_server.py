"""Single-client loopback TCP command dispatch."""

import socket
import threading

from watcher.engine.threading_utils import BackendThreadSlot
from .framing import FramedNdjsonReader
from .schema import Envelope, ProtocolError, parse_json


class CommandServer:
    def __init__(self, session_id, writer, dispatch, port=0, reject=None,
                 single_client=True, on_disconnect=None, on_error=None, worker=None):
        self.session_id, self.writer, self.dispatch = session_id, writer, dispatch
        self.reject = reject
        self.single_client = bool(single_client)
        self.on_disconnect = on_disconnect
        self.on_error = on_error
        self.listener_closed = threading.Event()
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
        self._worker = worker if worker is not None else BackendThreadSlot("message-in")

    @property
    def thread(self):
        return self._worker.thread

    def Start(self):
        with self.lock:
            if self._worker.mounted or self.stop.is_set():
                return
            self._worker.Mount(self._ServeLoop, on_stop=self._CloseSockets, on_error=self._OnFatal)

    def _CloseSockets(self):
        self.stop.set()
        with self.lock:
            if self.conn is not None:
                try:
                    self.conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    self.conn.close()
                except OSError:
                    pass
            self._CloseListenerLocked()

    def _OnFatal(self, exc):
        if self.on_error is not None:
            self.on_error(exc)

    def _Error(self, error):
        self.writer.Write("diagnostic", {"level": "ERROR", "info": str(error)}, error=error.ToDict())

    def _Reject(self, envelope, error):
        if self.reject is not None:
            self.reject(envelope, error)
        else:
            self.writer.Write("ack", {"command": envelope.payload["name"], "stage": "rejected", "ok": False,
                                      "state": "idle", "mode": "live", "last_frame": 0, "duplicate": False},
                              request_id=envelope.request_id, error=error.ToDict())

    def _CloseListenerLocked(self):
        try:
            self.socket.close()
        except OSError:
            pass
        self.listener_closed.set()

    def _ServeLoop(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                if self.stop.is_set():
                    return
                raise
            client_disconnected = False
            try:
                with self.lock:
                    if self.stop.is_set():
                        return
                    self.conn = conn
                    if self.single_client:
                        self._CloseListenerLocked()
                conn.settimeout(0.1)
                reader = FramedNdjsonReader(self._Error)
                while not self.stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        reader.Finish()
                        client_disconnected = True
                        break
                    for line in reader.Feed(chunk):
                        if self.stop.is_set():
                            break
                        self._HandleLine(line)
            except OSError:
                if not self.stop.is_set():
                    client_disconnected = True
            finally:
                with self.lock:
                    if self.conn is conn:
                        self.conn = None
                try:
                    conn.close()
                except OSError:
                    pass
            if client_disconnected and not self.stop.is_set() and self.on_disconnect is not None:
                self.on_disconnect()
            if self.single_client:
                return

    def _HandleLine(self, line):
        try:
            envelope = Envelope.Decode(parse_json(line), self.session_id, allow_legacy=False)
            if envelope.kind != "command":
                raise ProtocolError("INVALID_FRAME", "Expected command envelope")
        except ProtocolError as exc:
            self._Error(exc)
            return
        try:
            self.dispatch(envelope)
        except ProtocolError as exc:
            self._Error(exc)
        except Exception as exc:
            try:
                self._Reject(envelope, ProtocolError("INTERNAL_ERROR", str(exc)))
            except ProtocolError as rejected:
                self._Error(rejected)

    def Close(self, timeout=0.3):
        self._CloseSockets()
        self._worker.StopAndJoin(timeout=max(0, timeout))
