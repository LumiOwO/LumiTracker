"""Atomic frame admission and single-owner session termination."""

import copy
import threading
import time
from collections import OrderedDict

from .schema import COMMANDS, Envelope, ProtocolError
from .command_server import CommandServer
from watcher.engine.clock import VirtualClock


class SessionController:
    STOP_PRIORITY = {"closed": 0, "source_closed": 1, "command": 2,
                     "writer_error": 3, "command_error": 3, "capture_error": 4, "frame_error": 5}

    def __init__(self, frame_manager, writer, mode="live", source=None):
        if mode not in {"live", "replay"}:
            raise ValueError("Invalid session mode")
        if mode == "replay" and source is not None and not all(
                callable(getattr(source, name, None)) for name in ("Pause", "Resume", "Step")):
            raise ValueError("Replay source requires Pause, Resume and Step")
        self.frame_manager, self.writer, self.mode = frame_manager, writer, mode
        self.source = source
        self.state = "running" if mode == "live" else "idle"
        self.state_version = 0
        self.last_frame = 0
        self.admitted_frames = 0
        self.lock = threading.RLock()
        self._replay_condition = threading.Condition(self.lock)
        self.frame_lock = threading.Lock()
        self.stopped = threading.Event()
        self.stop_event = threading.Event()
        self.shutdown_deadline = None
        self.capture_pending = False
        self.mailbox = None
        self.step_min_generation = 0
        self.cache = OrderedDict()
        self.step_request = None
        self.steps_remaining = 0
        self.capture_requested = False
        self.pending_size = None
        self._applied_size = None
        self.frame_active = False
        self._stopping = False
        self._pending_stops = []
        self._fatal_reported = False
        self._fatal_depth = 0
        self.stop_reason = None
        self.server = None
        self.ready = threading.Event()
        previous_failure = writer.on_failure

        def on_failure(error):
            self.ReportFatal(error, "writer_error")
            if previous_failure is not None:
                previous_failure(error)

        writer.on_failure = on_failure
        with writer.lock:
            existing_failure = writer._error if writer.state == "FAILED" else None
            already_failed = writer.state == "FAILED"
        if already_failed:
            self.ReportFatal(existing_failure or ProtocolError("INTERNAL_ERROR", "Outbound writer failed"), "writer_error")
        if mode == "replay" and source is not None:
            source.Pause()

    def _EmitControl(self, kind, payload, request_id=None, error=None):
        try:
            self.writer.Write(kind, payload, request_id, error=error)
            return True
        except ProtocolError:
            return False

    def Start(self, port=0, server_worker=None):
        with self.lock:
            if self._stopping or self.state == "stopped":
                raise ProtocolError("INVALID_STATE", "Session is stopping or stopped")
            if self.server is not None:
                return self.server.port
            self.server = CommandServer(self.writer.session_id, self.writer, self._Dispatch,
                                        port=port, reject=self.Reject, on_disconnect=self._OnClientDisconnected,
                                        on_error=lambda exc: self.ReportFatal(exc, "command_error"),
                                        worker=server_worker)
            self.server.Start()
            if not self._EmitControl("lifecycle", {"event": "ready", "port": self.server.port,
                                                   "mode": self.mode, "capabilities": list(COMMANDS)}):
                server, self.server = self.server, None
                server.Close(timeout=0.3)
                failure = self.writer._error or ProtocolError("INTERNAL_ERROR", "Failed to emit ready")
                self.ReportFatal(failure, "writer_error")
                raise failure if isinstance(failure, ProtocolError) else ProtocolError("INTERNAL_ERROR", str(failure))
            self.ready.set()
            return self.server.port

    def _OnClientDisconnected(self):
        self.Stop("closed")

    def _Dispatch(self, envelope):
        if self.ready.wait(timeout=2.0):
            self.Handle(envelope)

    def _Status(self):
        return {"state": self.state, "mode": self.mode, "last_frame": self.last_frame}

    def _Ack(self, envelope, stage, ok=True, error=None, duplicate=False, **extra):
        payload = {"command": envelope.payload["name"], "stage": stage, "ok": ok,
                   **self._Status(), "duplicate": duplicate, **extra}
        self._EmitControl("ack", payload, envelope.request_id, error=error)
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
            self._EmitControl("ack", payload, envelope.request_id, error=error)
            return True
        if any(request.request_id == envelope.request_id for request in self._pending_stops):
            self._Ack(envelope, "accepted", duplicate=True)
            return True
        if self.step_request is not None and envelope.request_id == self.step_request.request_id:
            self._Ack(envelope, "accepted", duplicate=True, replay_equivalent=self.mode == "replay")
            return True
        return False

    def _CancelStep(self, reason):
        if self.step_request is not None:
            request, self.step_request = self.step_request, None
            self.steps_remaining = 0
            error = ProtocolError("INVALID_STATE", reason)
            self._Ack(request, "completed", ok=False, error=error.ToDict(),
                      replay_equivalent=self.mode == "replay")

    def Handle(self, envelope):
        envelope = Envelope.Decode(envelope.ToDict() if isinstance(envelope, Envelope) else envelope,
                                   self.writer.session_id, allow_legacy=True)
        if envelope.kind != "command":
            raise ProtocolError("INVALID_FRAME", "Expected command envelope")
        name = envelope.payload["name"]
        if name == "status":
            self.writer.Flush(timeout=0.1)
        with self.lock:
            if self._Duplicate(envelope):
                return
            args = envelope.payload.get("args", {})
            if name not in COMMANDS:
                self.Reject(envelope, ProtocolError("UNKNOWN_COMMAND", "Unknown command: " + name))
                return
            if (self._stopping or self.state == "stopped") and name not in {"status", "stop"}:
                self.Reject(envelope, ProtocolError("INVALID_STATE", "Session is stopping or stopped"))
                return
            if name == "step":
                count = args.get("count", 1)
                if self.state != "paused" or self.step_request is not None or type(count) is not int or count <= 0:
                    self.Reject(envelope, ProtocolError("INVALID_STATE", "Step requires paused state and positive count"))
                    return
            if name == "pause" and self.mailbox is not None and self.mailbox._lossless and self.mode != "replay":
                self.Reject(envelope, ProtocolError("INVALID_STATE", "Fast-forward playback does not support pause"))
                return
            extra = {"replay_equivalent": self.mode == "replay"} if name == "step" else {}
            self._Ack(envelope, "accepted", **extra)
            if (self._stopping or self.state == "stopped") and name not in {"status", "stop"}:
                self.Reject(envelope, ProtocolError("INVALID_STATE", "Session is stopping or stopped"))
                return
            if name == "status":
                with self.writer.lock:
                    status = {**self._Status(), "last_event_seq": self.writer.last_event_seq,
                              "command_queue_depth": 0,
                              "dropped_telemetry": self.writer.dropped_telemetry,
                              "dropped_diagnostics": self.writer.dropped_diagnostics}
                self._Ack(envelope, "completed", status=status)
            elif name == "CaptureTest":
                self.capture_requested = True
                self._Ack(envelope, "applied")
            elif name in {"start", "resume"}:
                self._CancelStep("Step interrupted by " + name)
                if self._stopping or self.state == "stopped":
                    return
                self.state = "running"
                self.state_version += 1
                if self.mailbox is not None:
                    self.mailbox.SetIntervalRecording(True)
                if self.mode == "replay" and self.source is not None:
                    self.source.Resume()
                if self.mode == "replay":
                    self._replay_condition.notify_all()
                self._Ack(envelope, "applied")
            elif name == "pause":
                self._CancelStep("Step interrupted by pause")
                if self._stopping or self.state == "stopped":
                    return
                self.state = "paused"
                self.state_version += 1
                if self.mailbox is not None:
                    self.mailbox.SetIntervalRecording(False)
                if self.mode == "replay" and self.source is not None:
                    self.source.Pause()
                self._Ack(envelope, "applied")
            elif name == "step":
                if self.mode == "replay" and self.source is not None:
                    get_produced = getattr(self.source, "GetProduced", None)
                    in_flight = (get_produced() - self.admitted_frames
                                 if callable(get_produced) and self.mailbox is not None else 0)
                    needed = max(0, count - in_flight)
                    if needed > 0:
                        self.source.Step(needed)
                self.step_request = envelope
                self.steps_remaining = count
                self.step_min_generation = (self.mailbox.generation
                                            if self.mode == "live" and self.mailbox is not None else 0)
                if self.mode == "replay":
                    self._replay_condition.notify_all()
            elif name == "stop":
                self.Stop("command", envelope)

    def Resize(self, width, height):
        with self.lock:
            self.pending_size = (width, height)

    def OnFrameArrived(self, frame):
        with self.frame_lock:
            return self._ProcessFrame(frame)

    def OnPacketArrived(self, packet, on_completed=None, on_admitted=None):
        # Single-consumer mailbox path: FrameMailbox._in_flight guarantees serialization.
        return self._ProcessFrame(packet.frame, size=(packet.width, packet.height),
                                  generation=packet.generation, on_completed=on_completed, on_admitted=on_admitted,
                                  timestamp=getattr(packet, "timestamp", None))

    def WaitReplayRunnable(self):
        with self._replay_condition:
            self._replay_condition.wait_for(lambda: self._stopping or self.state == "running"
                                            or (self.state == "paused" and self.steps_remaining > 0))

    def RunIfRunning(self, action):
        with self.lock:
            if self.state != "running" or self._stopping:
                return False
            action()
            return True

    def _ProcessFrame(self, frame, size=None, generation=None, on_completed=None, timestamp=None, on_admitted=None):
        with self.lock:
            if self.frame_active:
                raise RuntimeError("Concurrent frame processing detected")
            if (self._stopping or self.state in {"idle", "stopped"}
                    or (self.state == "paused" and (self.steps_remaining == 0
                        or (generation is not None and generation <= self.step_min_generation)))):
                return False
            if on_admitted is not None:
                on_admitted(self.state_version)
            step_request = self.step_request
            if step_request is not None:
                self.steps_remaining -= 1
            explicit_resize = size is None
            if size is None:
                size = self.pending_size
            self.pending_size = None
            needs_resize = size is not None and (explicit_resize or size != self._applied_size)
            if self.capture_requested:
                self.frame_manager.need_capture = True
                self.capture_requested = False
            self.frame_active = True
            self.admitted_frames += 1
        try:
            ctx = getattr(self.frame_manager, "ctx", None)
            if timestamp is not None and ctx is not None and isinstance(ctx.clock, VirtualClock):
                ctx.clock.AdvanceTo(timestamp)
            if needs_resize:
                self.frame_manager.Resize(*size)
                with self.lock:
                    self._applied_size = size
            defer_fps_emit = on_completed is not None and hasattr(self.frame_manager, "_defer_fps_emit")
            if defer_fps_emit:
                self.frame_manager._defer_fps_emit = True
            try:
                self.frame_manager.OnFrameArrived(frame)
            finally:
                if defer_fps_emit:
                    self.frame_manager._defer_fps_emit = False
        except Exception as exc:
            with self.lock:
                self.frame_active = False
                self.ReportFatal(exc, "frame_error")
            raise
        with self.lock:
            self.last_frame += 1
            self.frame_active = False
            if step_request is not None and self.step_request is step_request and self.steps_remaining == 0:
                self.step_request = None
                self._Ack(step_request, "completed", replay_equivalent=self.mode == "replay")
            if on_completed is not None:
                on_completed(self.state == "running" and not self._stopping)
            self._CompleteStop()
        return True

    def _CompleteStop(self):
        if not self._stopping or self.frame_active or self.capture_pending or self._fatal_depth or self.state == "stopped":
            return
        self.state = "stopped"
        requests, self._pending_stops = self._pending_stops, []
        for request in requests:
            self._Ack(request, "completed")
        self._EmitControl("lifecycle", {"event": "stopped", "reason": self.stop_reason, "last_frame": self.last_frame})
        self.stopped.set()

    def ReportFatal(self, error, reason):
        with self.lock:
            self._fatal_depth += 1
            try:
                if not self._fatal_reported:
                    self._fatal_reported = True
                    error = error if isinstance(error, ProtocolError) else ProtocolError("INTERNAL_ERROR", str(error))
                    error = ProtocolError(error.code, str(error)[:1024])
                    self._EmitControl("lifecycle", {"event": "error", "fatal": True, "last_frame": self.last_frame},
                                      error=error.ToDict())
                self.Stop(reason)
            finally:
                self._fatal_depth -= 1
                self._CompleteStop()

    def Stop(self, reason="source_closed", request=None):
        with self.lock:
            if self.state == "stopped":
                if request is not None and request.request_id not in self.cache:
                    self._Ack(request, "completed")
                return
            if request is not None and not any(item.request_id == request.request_id for item in self._pending_stops):
                self._pending_stops.append(request)
            first = not self._stopping
            if first or self.STOP_PRIORITY[reason] > self.STOP_PRIORITY[self.stop_reason]:
                self.stop_reason = reason
            self._stopping = True
            if self.mode == "replay":
                self._replay_condition.notify_all()
            if first:
                self.shutdown_deadline = time.monotonic() + 1.2
                self.stop_event.set()
                if self.mailbox is not None:
                    self.mailbox.Close()
                self._EmitControl("lifecycle", {"event": "stopping", "reason": reason, "last_frame": self.last_frame})
                self._CancelStep("Session stopped")
                if self.source is not None:
                    try:
                        if hasattr(self.source, "shutdown_deadline"):
                            self.source.shutdown_deadline = self.shutdown_deadline
                        self.source.RequestStop()
                    except Exception as exc:
                        self.ReportFatal(exc, "capture_error")
            self._CompleteStop()

    def Close(self):
        self.Stop("closed")
        if self.server is not None:
            self.server.Close(timeout=min(0.3, max(0, self.shutdown_deadline - time.monotonic())))
