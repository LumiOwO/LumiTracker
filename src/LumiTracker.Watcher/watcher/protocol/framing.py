"""Bounded incremental UTF-8 NDJSON framing."""

import codecs

from .schema import MAX_FRAME_BYTES, ProtocolError


class FramedNdjsonReader:
    def __init__(self, on_error=None, max_frame_bytes=MAX_FRAME_BYTES):
        self.on_error = on_error
        self.max_frame_bytes = max_frame_bytes
        self._Reset()

    def _Reset(self):
        self.decoder = codecs.getincrementaldecoder("utf-8")("strict")
        self.parts = []
        self.byte_count = 0
        self.discarding = False

    def _Reject(self, code):
        self.parts.clear()
        self.decoder.reset()
        self.discarding = True
        if self.on_error is not None:
            self.on_error(ProtocolError(code, "Rejected NDJSON record"))

    def Feed(self, chunk):
        lines = []
        start = 0
        while start < len(chunk):
            end = chunk.find(b"\n", start)
            stop = len(chunk) if end < 0 else end
            if not self.discarding:
                length = stop - start
                # Check raw bytes before slicing, decoding or accumulating.
                if self.byte_count + length > self.max_frame_bytes:
                    self._Reject("FRAME_TOO_LARGE")
                else:
                    self.byte_count += length
                    try:
                        self.parts.append(self.decoder.decode(chunk[start:stop], final=end >= 0))
                    except UnicodeDecodeError:
                        self._Reject("INVALID_UTF8")
            if end < 0:
                break
            if not self.discarding:
                line = "".join(self.parts)
                lines.append(line[:-1] if line.endswith("\r") else line)
            self._Reset()
            start = end + 1
        return lines

    def Finish(self):
        if self.byte_count and not self.discarding:
            try:
                self.decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                self._Reject("INVALID_UTF8")
            else:
                self._Reject("INVALID_FRAME")
        self._Reset()
