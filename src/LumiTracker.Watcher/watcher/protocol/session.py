"""Session controls run independently of synchronous recognition callbacks."""

import copy
import threading
from collections import OrderedDict

from .schema import COMMANDS, Envelope, ProtocolError
from .transport import CommandServer


class SessionController:
    def __init__(self, frame_manager, writer, mode="live", source=None):
        if mode not in {"live", "replay"}:
            raise ValueError("Invalid session mode")
        self.frame_manager, self.writer, self.mode = frame_manager, writer, mode
        self.source = source
        self.state = "running" if mode == "live" else "idle"
        self.last_frame = 0
        self.lock = threading.RLock()
        self.frame_lock = threading.Lock()
        self.stopped = threading.Event()
        self.cache = OrderedDict()
        self.step_request = None
        self.steps_remaining = 0
        self.pending_size = None
        self.frame_active = False
        self.stop_request = None
        self.stop_reason = None
        self.server = None
        self.ready = threading.Event()
        if mode == "replay" and source is not None:
            source.Pause()

    def Start(self, port=0):
        with self.lock:
            if self.server is not None:
                return self.server.port
            self.server = CommandServer(self.writer.session_id, self.writer, self._Dispatch,
                                        port=port, reject=self.Reject)
            self.server.Start()
            self.writer.Write("lifecycle", {"event": "ready", "port": self.server.port,
                                           "mode": self.mode, "capabilities": list(COMMANDS)})
            self.ready.set()
            return self.server.port

    def _Dispatch(self, envelope):
        if self.ready.wait(timeout=2.0):
            self.Handle(envelope)

    def _Status(self):
        return {"state": self.state, "mode": self.mode, "last_frame": self.last_frame}

    def _Ack(self, envelope, stage, ok=True, error=None, duplicate=False, **extra):
        payload = {"command": envelope.payload["name"], "stage": stage, "ok": ok,
                   **self._Status(), "duplicate": duplicate, **extra}
        self.writer.Write("ack", payload, envelope.request_id, error=error)
        if stage in {"applied", "completed", "rejected"} and not duplicate:
            self.cache[envelope.request_id] = (copy.deepcopy(payload), copy.deepcopy(error))
            self.cache.move_to_end(envelope.request_id)
            while len(self.cache) > 256:
                self.cache.popitem(last=False)
        return payload

    def Reject(self, envelope, error):
        with self.lock:
            if not self._Duplicate(envelope):
                self._Ack(envelope, "rejected", ok=False, error=error.ToDict())

    def _Duplicate(self, envelope):
        cached = self.cache.get(envelope.request_id)
        if cached is not None:
            self.cache.move_to_end(envelope.request_id)
            payload, error = copy.deepcopy(cached)
            payload.update(stage="completed", duplicate=True)
            self.writer.Write("ack", payload, envelope.request_id, error=error)
            return True
        if self.stop_request is not None and envelope.request_id == self.stop_request.request_id:
            self._Ack(envelope, "completed", duplicate=True)
            return True
        if self.step_request is not None and envelope.request_id == self.step_request.request_id:
            self._Ack(envelope, "completed", duplicate=True, replay_equivalent=self.mode == "replay")
            return True
        return False

    def _CancelStep(self, reason):
        if self.step_request is not None:
            error = ProtocolError("INVALID_STATE", reason)
            self._Ack(self.step_request, "completed", ok=False, error=error.ToDict(),
                      replay_equivalent=self.mode == "replay")
            self.step_request = None
            self.steps_remaining = 0

    def Handle(self, envelope):
        envelope = Envelope.Decode(envelope.ToDict() if isinstance(envelope, Envelope) else envelope,
                                   self.writer.session_id, allow_legacy=True)
        if envelope.kind != "command":
            raise ProtocolError("INVALID_FRAME", "Expected command envelope")
        with self.lock:
            if self._Duplicate(envelope):
                return
            name = envelope.payload["name"]
            args = envelope.payload.get("args", {})
            if name not in COMMANDS:
                self.Reject(envelope, ProtocolError("UNKNOWN_COMMAND", "Unknown command: " + name))
                return
            if self.state == "stopped" and name not in {"status", "stop"}:
                self.Reject(envelope, ProtocolError("INVALID_STATE", "Session is stopped"))
                return
            if name == "step":
                count = args.get("count", 1)
                if self.state != "paused" or self.step_request is not None or type(count) is not int or count <= 0:
                    self.Reject(envelope, ProtocolError("INVALID_STATE", "Step requires paused state and positive count"))
                    return
            extra = {"replay_equivalent": self.mode == "replay"} if name == "step" else {}
            self._Ack(envelope, "accepted", **extra)
            if name == "status":
                status = {**self._Status(), "last_event_seq": self.writer.last_event_seq,
                          "command_queue_depth": self.server.queue.Depth() if self.server is not None else 0,
                          "dropped_telemetry": self.writer.dropped_telemetry,
                          "dropped_diagnostics": self.writer.dropped_diagnostics}
                self._Ack(envelope, "completed", status=status)
            elif name == "CaptureTest":
                self.frame_manager.need_capture = True
                self._Ack(envelope, "applied")
            elif name in {"start", "resume"}:
                self._CancelStep("Step interrupted by " + name)
                self.state = "running"
                if self.mode == "replay" and self.source is not None:
                    self.source.Resume()
                self._Ack(envelope, "applied")
            elif name == "pause":
                self.state = "paused"
                self._CancelStep("Step interrupted by pause")
                if self.mode == "replay" and self.source is not None:
                    self.source.Pause()
                self._Ack(envelope, "applied")
            elif name == "step":
                self.step_request = envelope
                self.steps_remaining = count
                if self.mode == "replay" and self.source is not None:
                    self.source.Step(count)
            elif name == "stop":
                if self.state != "stopped":
                    self.stop_request = envelope
                    self.Stop("command")
                else:
                    self._Ack(envelope, "completed")

    def Resize(self, width, height):
        with self.lock:
            self.pending_size = (width, height)

    def OnFrameArrived(self, frame):
        with self.frame_lock:
            with self.lock:
                if self.state in {"idle", "stopped"} or (self.state == "paused" and self.steps_remaining == 0):
                    return False
                step_request = self.step_request
                if step_request is not None:
                    self.steps_remaining -= 1
                size, self.pending_size = self.pending_size, None
                self.frame_active = True
            try:
                if size is not None:
                    self.frame_manager.Resize(*size)
                self.frame_manager.OnFrameArrived(frame)
            except Exception as exc:
                with self.lock:
                    self.frame_active = False
                    self._CancelStep("Frame processing failed")
                self.writer.Write("lifecycle", {"event": "error", "fatal": True, "last_frame": self.last_frame},
                                  error=ProtocolError("INTERNAL_ERROR", str(exc)).ToDict())
                self.Stop("frame_error")
                with self.lock:
                    self._CompleteStop()
                raise
            with self.lock:
                self.last_frame += 1
                self.frame_active = False
                if step_request is not None and self.step_request is step_request and self.steps_remaining == 0:
                    self._Ack(step_request, "completed", replay_equivalent=self.mode == "replay")
                    self.step_request = None
                self._CompleteStop()
            return True

    def _CompleteStop(self):
        if self.frame_active or self.stop_reason is None:
            return
        if self.stop_request is not None:
            self._Ack(self.stop_request, "completed")
            self.stop_request = None
        self.writer.Write("lifecycle", {"event": "stopped", "reason": self.stop_reason, "last_frame": self.last_frame})
        self.stop_reason = None
        self.stopped.set()

    def Stop(self, reason="source_closed"):
        with self.lock:
            if self.state == "stopped":
                return
            self.writer.Write("lifecycle", {"event": "stopping", "reason": reason, "last_frame": self.last_frame})
            self._CancelStep("Session stopped")
            self.state = "stopped"
            self.stop_reason = reason
            if self.source is not None:
                self.source.RequestStop()
            self._CompleteStop()

    def Close(self):
        self.Stop("closed")
        if self.server is not None:
            self.server.Close()
