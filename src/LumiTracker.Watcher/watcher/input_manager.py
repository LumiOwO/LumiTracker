"""Compatibility adapters over the bounded v1 command transport."""

import uuid

from .protocol.session import SessionController
from .protocol.transport import BoundedCommandQueue, CommandServer, ProtocolWriter
from .protocol.schema import ProtocolError, json_text


class AsyncInput:
    def __init__(self, port):
        self.writer = ProtocolWriter(str(uuid.uuid4()))
        self.queue = BoundedCommandQueue()
        self.server = CommandServer(self.writer.session_id, self.writer, self._Receive, port)
        self.port = self.server.port
        self.server.Start()

    def _Receive(self, envelope):
        size = len(envelope.Encode().encode("utf-8"))
        if not self.queue.Put(envelope, size):
            self.server._Error(ProtocolError("QUEUE_OVERFLOW", "Compatibility input queue is full"))

    def Read(self):
        with self.queue.condition:
            if not self.queue.items:
                return ""
            envelope, size = self.queue.items.popleft()
            self.queue.byte_count -= size
            return json_text({"input_type": envelope.payload["name"], **envelope.payload.get("args", {})})

    def Close(self):
        self.server.Close()
        self.queue.Close()


class InputManager:
    def __init__(self, port, frame_manager):
        self.writer = ProtocolWriter(str(uuid.uuid4()))
        self.frame_manager = frame_manager
        self.session = SessionController(frame_manager, self.writer)
        self.session.Start(port)
        self.ainput = self.session.server

    def Tick(self):
        # Commands are dispatched independently of arriving frames.
        pass

    def Close(self):
        self.session.Close()
