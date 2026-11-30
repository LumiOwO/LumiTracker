"""Single-client loopback TCP command dispatch."""

import socket
import threading

from ..threading_utils import SetCurrentThreadName
from .framing import FramedNdjsonReader
from .schema import Envelope, ProtocolError, parse_json


class CommandServer:
    def __init__(self, session_id, writer, dispatch, port=0, reject=None,
                 single_client=True, on_disconnect=None):
        self.session_id, self.writer, self.dispatch = session_id, writer, dispatch
        self.reject = reject
        self.single_client = bool(single_client)
        self.on_disconnect = on_disconnect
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
        self.thread = None

    def Start(self):
        if self.thread is not None:
            return
        self.thread = threading.Thread(target=self._Run, name="message-in", daemon=True)
        self.thread.start()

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

    def _Run(self):
        SetCurrentThreadName("message-in")
        while not self.stop.is_set():
            try:
                conn, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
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
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=max(0, timeout))
