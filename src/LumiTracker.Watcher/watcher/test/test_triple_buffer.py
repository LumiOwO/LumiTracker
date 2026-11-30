"""Triple-buffer ownership, native capture and live diagnostics regressions."""

import ctypes
import os
import sys
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import numpy as np
import win32gui
from watcher import config, threading_utils
from watcher.capture import bit_blt
from watcher.capture.bit_blt import BitBlt
from watcher.capture.windows_capture import WindowsCapture
from watcher.context import RuntimeContext
from watcher.engine.frame_manager import FrameManager
from watcher.enums import EClientType, ETurn
from watcher.mailbox import FrameMailbox, FrameSlot
from watcher.main_loop import CapturePipeline
from watcher.pacer import FramePacer
from watcher.protocol.mailer import ProtocolWriter
from watcher.protocol.session import SessionController
from watcher.tasks.card_played import CardPlayedTask
from pipeline.test_pipeline import fake_database
from test_protocol import FakeManager, RecordingStream, SID, command
from test_m5_threading import ControlledSource


class MailboxTests(unittest.TestCase):
    def TestSteadyStateReusesAllThreeBuffersAndWrappers(self):
        for dtype in (np.uint8, np.float64):
            with self.subTest(dtype=dtype):
                mailbox = FrameMailbox()
                pixels = np.zeros((4, 6, 4), dtype=dtype)[:, ::2]
                mailbox.PublishFrame(pixels)
                slots = (mailbox._write_slot, mailbox._ready_slot, mailbox._read_slot)
                identities = {id(slot): id(slot.frame) for slot in slots}
                seen = set()
                with patch("watcher.mailbox.FrameSlot", side_effect=AssertionError("New wrapper")), \
                        patch("watcher.mailbox.np.empty", side_effect=AssertionError("New pixel buffer")), \
                        patch("watcher.mailbox.np.copyto", wraps=np.copyto) as copies:
                    for index in range(300):
                        packet = mailbox.Pop(timeout=0)
                        self.assertEqual(id(packet.frame), identities[id(packet)])
                        self.assertTrue(packet.frame.flags.c_contiguous)
                        seen.add(id(packet))
                        previous = packet.frame.copy()
                        pixels[:] = index % 255
                        self.assertTrue(mailbox.PublishFrame(pixels))
                        if index % 2:
                            self.assertTrue(mailbox.PublishFrame(pixels))
                        np.testing.assert_array_equal(packet.frame, previous)
                        mailbox.Complete(packet)
                    self.assertEqual(copies.call_count, 450)
                self.assertEqual(seen, set(identities))
                self.assertEqual(mailbox.ConsumeMetrics(), (451, 150))
                self.assertEqual(mailbox.ConsumeMetrics(), (0, 0))
                mailbox.CloseAndReleaseOwnedSlots()

    def TestLatestDeliveryResizeDropsAndDtypeCompatibility(self):
        mailbox = FrameMailbox()
        a = np.ones((2, 3, 4), np.uint8)
        b = np.full((2, 3, 4), 2.5, np.float64)
        mailbox.PublishFrame(a)
        mailbox.PublishFrame(a * 2)
        self.assertEqual(mailbox.ConsumeMetrics(), (2, 1))
        mailbox.PublishFrame(b)
        self.assertEqual(mailbox.ConsumeMetrics(), (1, 1))
        packet = mailbox.Pop(timeout=0)
        self.assertEqual(packet.frame.dtype, np.float64)
        np.testing.assert_array_equal(packet.frame, b)
        mailbox.Complete(packet)
        mailbox.PublishFrame(a)
        mailbox.CloseAndReleaseOwnedSlots()
        self.assertEqual(mailbox.ConsumeMetrics(), (1, 0))

    def TestAllocationRollbackPreservesActiveTriplet(self):
        for failure in (1, 2, 3):
            created, released = [], []
            def allocate(shape, dtype):
                self.assertFalse(mailbox._cond._lock.locked())
                if len(created) == failure - 1:
                    raise MemoryError("Allocation failed")
                slot = FrameSlot(np.empty(shape, dtype))
                created.append(slot)
                return slot
            mailbox = FrameMailbox(slot_releaser=released.append)
            mailbox.PublishFrame(np.ones((2, 3)))
            old = mailbox._ready_slot
            mailbox._slot_allocator = allocate
            with self.assertRaises(MemoryError):
                mailbox.AcquireWriteSlot((4, 5))
            self.assertEqual(released, created)
            self.assertIs(mailbox.Pop(0), old)
            mailbox.Complete(old)
            mailbox.CloseAndReleaseOwnedSlots()

    def TestResizeRetirementAndCloseReleaseOnlyOnOwner(self):
        allocated, released = [], []
        ready, resized, completed = threading.Event(), threading.Event(), threading.Event()
        errors = []
        def allocate(shape, dtype):
            slot = FrameSlot(np.ones(shape, dtype))
            allocated.append(slot)
            return slot
        def release(slot):
            self.assertFalse(mailbox._cond._lock.locked())
            released.append((slot, threading.current_thread().name))
        mailbox = FrameMailbox(allocate, release)
        def produce():
            try:
                mailbox.PublishFrame(np.ones((2, 3)))
                ready.set()
                self.assertTrue(resized.wait(1))
                mailbox.PublishFrame(np.full((4, 5), 2))
                mailbox.PublishFrame(np.full((6, 7), 3))
                self.assertNotIn(packet, [slot for slot, _ in released])
                completed.set()
                self.assertTrue(reader_done.wait(1))
                mailbox.AcquireWriteSlot((6, 7), np.int32)
                mailbox.CloseAndReleaseOwnedSlots()
            except Exception as exc:
                errors.append(exc)
                completed.set()
        reader_done = threading.Event()
        producer = threading.Thread(target=produce, name="owner")
        producer.start()
        self.assertTrue(ready.wait(1))
        packet = mailbox.Pop(0)
        resized.set()
        self.assertTrue(completed.wait(1))
        np.testing.assert_array_equal(packet.frame, 1)
        mailbox.Complete(packet)
        reader_done.set()
        producer.join(2)
        self.assertFalse(producer.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual({id(slot) for slot in allocated}, {id(slot) for slot, _ in released})
        self.assertEqual(len(allocated), len(released))
        self.assertTrue(all(name == "owner" for _, name in released))

    def TestTimeoutRetainsReaderIdentityAndLateCompletion(self):
        released = []
        mailbox = FrameMailbox(slot_releaser=released.append)
        mailbox.PublishFrame(np.ones((2, 3)))
        packet = mailbox.Pop(0)
        mailbox.CloseAndReleaseOwnedSlots(timeout=0)
        self.assertTrue(mailbox.closed)
        self.assertIs(mailbox._read_slot, packet)
        self.assertNotIn(packet, released)
        self.assertEqual(len(released), 2)
        mailbox.Complete(packet)
        mailbox.CloseAndReleaseOwnedSlots()
        mailbox.CloseAndReleaseOwnedSlots()
        self.assertEqual(len(released), 3)
        self.assertIn(packet, released)

    def TestConcurrentRetirementCannotReleaseSharedQueueTwice(self):
        released = []
        mailbox = FrameMailbox(slot_releaser=released.append)
        mailbox.PublishFrame(np.ones((2, 3)))
        packet = mailbox.Pop(0)
        mailbox.PublishFrame(np.ones((4, 5)))
        original_release = mailbox._ReleaseSlots
        def release(slots):
            if mailbox._in_flight:
                mailbox.Complete(packet)
            original_release(slots)
        with patch.object(mailbox, "_ReleaseSlots", side_effect=release):
            mailbox.AcquireWriteSlot((6, 7))
            mailbox.AcquireWriteSlot((6, 7))
        mailbox.CloseAndReleaseOwnedSlots()
        self.assertEqual(released.count(packet), 1)

    def TestTimeoutBoundaryDoesNotLoseCommittedFrame(self):
        mailbox = FrameMailbox()
        pixels = np.zeros((2, 3))
        for _ in range(100):
            barrier = threading.Barrier(2)
            def produce():
                barrier.wait()
                mailbox.PublishFrame(pixels)
            producer = threading.Thread(target=produce)
            producer.start()
            barrier.wait()
            packet = mailbox.Pop(timeout=0)
            producer.join(1)
            if packet is None:
                packet = mailbox.Pop(timeout=0)
            self.assertIsNotNone(packet)
            mailbox.Complete(packet)
        self.assertEqual(mailbox.ConsumeMetrics(), (100, 0))
        mailbox.CloseAndReleaseOwnedSlots()

    def TestCloseDuringAllocationReleasesNewBatchOutsideLock(self):
        released = []
        def allocate(shape, dtype):
            mailbox.Close()
            return FrameSlot(np.empty(shape, dtype))
        def release(slot):
            self.assertFalse(mailbox._cond._lock.locked())
            released.append(slot)
        mailbox = FrameMailbox(allocate, release)
        self.assertIsNone(mailbox.AcquireWriteSlot((2, 3)))
        self.assertEqual(len(released), 3)


class NativeCaptureTests(unittest.TestCase):
    def TestNativeTripletReusesDibsAndProtectsActiveReader(self):
        source = BitBlt()
        source.hdc = win32gui.CreateCompatibleDC(0)
        source.memdc = win32gui.CreateCompatibleDC(0)
        original = source.AllocateSlot((2, 3, 4), np.uint8)
        original.frame[:] = 7
        old = win32gui.SelectObject(source.hdc, original.resource)
        source.GetClientRect = lambda: ((0, 0, 3, 2), (0, 0))
        source._mailbox = FrameMailbox(source.AllocateSlot, source.ReleaseSlot)
        try:
            with patch.object(bit_blt.gdi32, "CreateDIBSection", wraps=bit_blt.gdi32.CreateDIBSection) as create, \
                    patch.object(np.ctypeslib, "as_array", wraps=np.ctypeslib.as_array) as views:
                source.CaptureWindow()
                packet = source._mailbox.Pop(0)
                original.frame[:] = 99
                for _ in range(30):
                    self.assertEqual(source.CaptureWindow()[1], BitBlt.SUCCESS)
                    np.testing.assert_array_equal(packet.frame, 7)
                self.assertEqual((create.call_count, views.call_count), (3, 3))
                source._mailbox.Complete(packet)
                packet = source._mailbox.Pop(0)
                np.testing.assert_array_equal(packet.frame, 99)
                source._mailbox.Complete(packet)
                self.assertEqual(source._mailbox.ConsumeMetrics(), (31, 29))
        finally:
            win32gui.SelectObject(source.hdc, old)
            source.ReleaseSlot(original)
            win32gui.DeleteDC(source.hdc)
            source.hdc = None
            source.Close()

    def TestDibTopDownBgraParityAndStandaloneReuse(self):
        source = BitBlt()
        source.hdc = win32gui.CreateCompatibleDC(0)
        source.memdc = win32gui.CreateCompatibleDC(0)
        original = source.AllocateSlot((2, 3, 4), np.uint8)
        original.frame[:] = np.arange(24, dtype=np.uint8).reshape(2, 3, 4)
        old = win32gui.SelectObject(source.hdc, original.resource)
        source.GetClientRect = lambda: ((0, 0, 3, 2), (0, 0))
        headers = []
        native_create = bit_blt.gdi32.CreateDIBSection
        def create(hdc, info, *args):
            header = ctypes.cast(info, ctypes.POINTER(bit_blt.BitmapInfo)).contents.bmiHeader
            headers.append((header.biSize, header.biHeight, header.biBitCount, header.biCompression))
            return native_create(hdc, info, *args)
        try:
            with patch.object(bit_blt.gdi32, "CreateDIBSection", side_effect=create) as allocation:
                frame, status = source.CaptureWindow()
                self.assertEqual(status, BitBlt.SUCCESS)
                np.testing.assert_array_equal(frame, original.frame)
                for _ in range(10):
                    self.assertIs(source.CaptureWindow()[0], frame)
                self.assertEqual(allocation.call_count, 1)
                self.assertEqual(headers, [(40, -2, 32, 0)])
        finally:
            win32gui.SelectObject(source.hdc, old)
            source.ReleaseSlot(original)
            win32gui.DeleteDC(source.hdc)
            source.hdc = None
            source.Close()

    def TestDibValidationAndViewFailureDeleteHandle(self):
        source = BitBlt()
        for null_handle, null_bits in ((True, True), (False, True), (False, False)):
            pixels = (ctypes.c_uint8 * 24)()
            def create(hdc, info, colors, bits, section, offset):
                if not null_bits:
                    ctypes.cast(bits, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(pixels)
                return 0 if null_handle else 123
            with patch.object(bit_blt.gdi32, "CreateDIBSection", side_effect=create), \
                    patch.object(bit_blt.win32gui, "DeleteObject") as delete, \
                    patch.object(np.ctypeslib, "as_array", side_effect=ValueError("View failed")):
                with self.assertRaises((OSError, ValueError)):
                    source.AllocateSlot((2, 3, 4), np.uint8)
                self.assertEqual(delete.call_count, int(not null_handle))
        source.Close()

    def TestBitBltFailureRestoresDefaultAndNeverCommits(self):
        source = BitBlt()
        source.memdc, source.hdc = 1, 2
        source.GetClientRect = lambda: ((0, 0, 3, 2), (0, 0))
        source._mailbox = FrameMailbox(lambda shape, dtype: FrameSlot(np.empty(shape, dtype), 42))
        with patch.object(bit_blt.win32gui, "SelectObject", return_value=99) as select, \
                patch.object(bit_blt.win32gui, "BitBlt", side_effect=win32gui.error(6, "BitBlt", "failed")):
            self.assertEqual(source.CaptureWindow(), (None, BitBlt.FAILED))
            self.assertEqual([call.args for call in select.call_args_list], [(1, 42), (1, 99)])
        self.assertEqual(source._mailbox.ConsumeMetrics(), (0, 0))
        source.memdc = source.hdc = None
        source.Close()

    def TestNaturalExitClosesBeforeReleaseAndWaitsForReader(self):
        source = BitBlt()
        source.memdc, source.hdc = 1, 2
        released, operations = [], []
        entered = threading.Event()
        def release(slot):
            self.assertTrue(mailbox.closed)
            self.assertFalse(mailbox._in_flight)
            released.append((slot, threading.current_thread().name))
            operations.append("slot")
        mailbox = source._mailbox = FrameMailbox(slot_releaser=release)
        mailbox.PublishFrame(np.ones((2, 3)))
        packet = mailbox.Pop(0)
        original_close = mailbox.Close
        def close():
            original_close()
            entered.set()
        with patch.object(mailbox, "Close", side_effect=close), \
                patch.object(bit_blt.win32gui, "DeleteDC", side_effect=lambda dc: operations.append("dc")), \
                patch.object(bit_blt.win32gui, "ReleaseDC", side_effect=lambda *args: operations.append("window")):
            producer = threading.Thread(target=source.Close, name="capture")
            producer.start()
            self.assertTrue(entered.wait(1))
            self.assertIsNone(mailbox.Pop(0))
            self.assertEqual(operations, [])
            mailbox.Complete(packet)
            producer.join(1)
            self.assertFalse(producer.is_alive())
        self.assertEqual(operations, ["slot", "slot", "slot", "dc", "window"])
        self.assertTrue(all(name == "capture" for _, name in released))

    def TestWgcCopiesThenWaitsAndStopInterruptsRateCap(self):
        source = WindowsCapture(False)
        source.frame_interval = 10
        source.GetClientRect = lambda: ((0, 0, 3, 2), (0, 0))
        mailbox = FrameMailbox()
        source.on_frame = mailbox.PublishFrame
        pixels = np.ones((2, 5, 4), np.uint8)
        frame = SimpleNamespace(width=3, height=2,
                                crop=lambda *args: SimpleNamespace(frame_buffer=pixels[:, :3]))
        entered = threading.Event()
        stopped = threading.Event()
        wait = source._stop.wait
        def paced(timeout):
            self.assertEqual(mailbox.generation, 1)
            entered.set()
            return wait(timeout)
        with patch.object(source._stop, "wait", side_effect=paced):
            worker = threading.Thread(target=source.on_frame_arrived,
                                      args=(frame, SimpleNamespace(stop=stopped.set)))
            worker.start()
            self.assertTrue(entered.wait(1))
            packet = mailbox.Pop(0)
            pixels[:] = 9
            np.testing.assert_array_equal(packet.frame, 1)
            self.assertTrue(worker.is_alive())
            source.RequestStop()
            worker.join(.2)
            self.assertFalse(worker.is_alive())
        self.assertTrue(stopped.is_set())
        mailbox.Complete(packet)
        mailbox.CloseAndReleaseOwnedSlots()
        source.Close()

    def TestAbandonedWgcClosesSinglePipelineTimerLease(self):
        source = WindowsCapture(False)
        entered, release = threading.Event(), threading.Event()
        source.OnStart = lambda hwnd: None
        source.capture = SimpleNamespace(start=lambda: (entered.set(), release.wait(3)))
        writer = ProtocolWriter(SID, RecordingStream())
        manager = FrameManager(ctx=RuntimeContext(db=fake_database()))
        session = SessionController(manager, writer, source=source)
        with patch("watcher.pacer.winmm.timeBeginPeriod", return_value=0) as begin, \
                patch("watcher.pacer.winmm.timeEndPeriod", return_value=0) as end:
            pipeline = CapturePipeline(source, session)
            errors = []
            def run():
                try:
                    pipeline.Run()
                except Exception as exc:
                    errors.append(exc)
            worker = threading.Thread(target=run)
            worker.start()
            self.assertTrue(entered.wait(1))
            session.Stop("command")
            worker.join(1.5)
            try:
                self.assertFalse(worker.is_alive())
                self.assertTrue(pipeline.thread.is_alive())
                self.assertEqual(errors, [])
                pipeline.Close()
                self.assertEqual((begin.call_count, end.call_count), (1, 1))
            finally:
                release.set()
                pipeline.thread.join(1)
        session.Close()
        writer.Close()


class LiveFpsTests(unittest.TestCase):
    def CreatePipeline(self, interval=10):
        self.now = 0.0
        self.messages = []
        clock = SimpleNamespace(PerfCounter=lambda: self.now, Now=lambda: datetime(2020, 1, 1))
        ctx = RuntimeContext(cfg=config.LoadConfig(overrides={"LOG_INTERVAL": interval}), clock=clock,
                             event_sink=lambda level, data: self.messages.append((level, data)), db=fake_database())
        manager = FrameManager(ctx=ctx)
        state = SimpleNamespace(GetState=lambda: 0, Next=lambda: 0, CollectTasks=lambda: [])
        manager.state = state
        manager.states[0] = state
        manager.tasks = []
        writer = ProtocolWriter(SID, RecordingStream())
        session = SessionController(manager, writer)
        pipeline = CapturePipeline(ControlledSource(), session)
        self.addCleanup(writer.Close)
        self.addCleanup(pipeline.Close)
        return pipeline, session, manager

    def TestSustainedWeMeetEarlyReturnsEmitFpsWithoutTimeouts(self):
        pipeline, session, manager = self.CreatePipeline()
        manager.client_type = EClientType.WeMeet.name
        pixels = np.zeros((360, 640, 4), np.uint8)
        ticks = iter(range(1, 42))
        original_pop = pipeline.mailbox.Pop
        def pop(timeout):
            tick = next(ticks)
            self.now = tick / 2
            if tick == 41:
                pipeline.mailbox.Close()
                return None
            pipeline.mailbox.PublishFrame(pixels)
            return original_pop(0)
        with patch.object(pipeline.mailbox, "Pop", side_effect=pop), \
                patch.object(manager, "FindContentBox", return_value=None) as find, \
                patch.object(pipeline, "_OnIdle", side_effect=AssertionError("Unexpected timeout")):
            pipeline.MainLoop()
        fps = [data for _, data in self.messages if data.get("type") == "LogFps"]
        summaries = [data for _, data in self.messages if data.get("info") == "PipelineFps"]
        self.assertEqual((session.last_frame, find.call_count), (40, 40))
        self.assertEqual(len(fps), 20)
        self.assertTrue(all(data["fps"] == "0.0" and data["capture_fps"] == "2.0" for data in fps))
        self.assertEqual(len(summaries), 2)
        self.assertTrue(all(data["logic_fps"] == 0 and data["capture_fps"] == 2 for data in summaries))
        self.assertFalse(pipeline._stall_warned)

    def TestLightweightManagerRunsWithoutContextOrFpsHooks(self):
        source = ControlledSource()
        manager = FakeManager()
        writer = ProtocolWriter(SID, RecordingStream())
        session = SessionController(manager, writer, source=source)
        pipeline = CapturePipeline(source, session)
        self.addCleanup(writer.Close)
        self.addCleanup(pipeline.Close)
        pixels = np.zeros((2, 3, 4), np.uint8)
        calls = []
        original_pop = pipeline.mailbox.Pop
        def pop(timeout):
            calls.append(timeout)
            if len(calls) == 1:
                return None
            if len(calls) == 2:
                pipeline.mailbox.PublishFrame(pixels)
                return original_pop(0)
            pipeline.mailbox.Close()
            return None
        with patch.object(pipeline.mailbox, "Pop", side_effect=pop):
            pipeline.Run()
        self.assertEqual(calls, [config.cfg.LOG_INTERVAL / 10] * 3)
        self.assertEqual(session.last_frame, 1)
        np.testing.assert_array_equal(manager.frames[0], pixels)
        self.assertEqual(source.closed_thread, "capture")
        self.assertFalse(pipeline.thread.is_alive())
        self.assertIsNone(pipeline.error)

    def TestPauseResumeBetweenPopsResetsStallTimerAndLatch(self):
        for latched in (False, True):
            for packet_arrives in (False, True):
                with self.subTest(latched=latched, packet_arrives=packet_arrives):
                    pipeline, session, manager = self.CreatePipeline()
                    pipeline._stall_warned = latched
                    self.now = 4.8
                    session.Handle(command("pause"))
                    self.now = 4.9
                    session.Handle(command("resume"))
                    self.now = 5.0
                    action = (lambda: pipeline._OnPacketArrived(self.now)) if packet_arrives else pipeline._OnIdle
                    self.assertTrue(session.RunIfRunning(action))
                    self.assertEqual(session.state_version, 2)
                    self.assertEqual(pipeline._seen_state_version, session.state_version)
                    self.assertEqual(pipeline._last_arrival_time, 5.0)
                    self.assertFalse(pipeline._stall_warned)
                    self.assertFalse(any(data.get("info") in {
                        "Capture stream idle: no frames received", "Capture stream resumed"
                    } for _, data in self.messages))
                    self.now = 10.0
                    session.RunIfRunning(pipeline._OnIdle)
                    self.assertTrue(pipeline._stall_warned)

    def TestLowRateSharesWindowAndOfflineReturnsNone(self):
        pipeline, session, manager = self.CreatePipeline(interval=20)
        pixels = np.zeros((2, 3, 4), np.uint8)
        self.now = .5
        pipeline.mailbox.PublishFrame(pixels)
        manager.OnFrameArrived(pixels)
        self.now = 2
        pipeline._OnIdle()
        fps = [data for _, data in self.messages if data.get("type") == "LogFps"]
        self.assertEqual([(data["fps"], data["capture_fps"], data["dropped"]) for data in fps], [("0.5", "0.5", 0)])
        self.now = 4
        pipeline._OnIdle()
        self.assertEqual(self.messages[-1][1]["fps"], "0.0")
        manager.SetLiveFpsHooks(None)
        self.now = 6
        self.assertIsNone(manager.EmitFpsIfDue())
        self.assertEqual(self.messages[-1][1], {"type": "LogFps", "fps": "0.0"})

    def TestSummaryRunsOnSustainedFrameArrivalAndIdleWindows(self):
        pipeline, session, manager = self.CreatePipeline()
        pixels = np.zeros((2, 3, 4), np.uint8)
        for index in range(1, 1001):
            self.now = index / 50
            pipeline.mailbox.PublishFrame(pixels)
            packet = pipeline.mailbox.Pop(0)
            manager.OnFrameArrived(packet.frame)
            pipeline.mailbox.Complete(packet)
        summaries = [data for _, data in self.messages if data.get("info") == "PipelineFps"]
        self.assertEqual(len(summaries), 2)
        self.assertTrue(all(data["logic_fps"] == data["capture_fps"] == 50 for data in summaries))
        self.assertTrue(all(data["dropped"] == 0 for data in summaries))
        for second in range(21, 31):
            self.now = second
            pipeline._OnIdle()
        summaries = [data for _, data in self.messages if data.get("info") == "PipelineFps"]
        self.assertEqual(len(summaries), 3)
        self.assertEqual(summaries[-1]["logic_fps"], 0)

    def TestLatchedStallEarlyReturnResumeAndPausedReset(self):
        pipeline, session, manager = self.CreatePipeline()
        pixels = np.zeros((2, 3, 4), np.uint8)
        ticks = iter(range(1, 19))
        def pop(timeout):
            self.now = next(ticks)
            if self.now == 7:
                pipeline.mailbox.PublishFrame(pixels)
                return original_pop(0)
            if self.now == 9:
                session.Handle(command("pause"))
            if self.now == 12:
                session.Handle(command("resume"))
            if self.now == 18:
                pipeline.mailbox.Close()
            return None
        original_pop = pipeline.mailbox.Pop
        with patch.object(pipeline.mailbox, "Pop", side_effect=pop), \
                patch.object(manager, "OnFrameArrived", return_value=None):
            pipeline.MainLoop()
        warnings = [data for _, data in self.messages if data.get("info") == "Capture stream idle: no frames received"]
        resumed = [data for _, data in self.messages if data.get("info") == "Capture stream resumed"]
        self.assertEqual(len(warnings), 2)
        self.assertEqual([data["idle_seconds"] for data in warnings], [5, 5])
        self.assertEqual(len(resumed), 1)
        self.assertEqual(resumed[0]["idle_seconds"], 7)
        self.assertEqual(manager.frame_count, 0)

    def TestIdleEmissionIsSerializedWithPauseAcknowledgement(self):
        pipeline, session, manager = self.CreatePipeline()
        entered, release, paused = threading.Event(), threading.Event(), threading.Event()
        calls = []
        def action():
            entered.set()
            self.assertTrue(release.wait(1))
            calls.append("idle")
        idle = threading.Thread(target=lambda: session.RunIfRunning(action))
        def pause():
            session.Handle(command("pause"))
            calls.append("pause")
            paused.set()
        idle.start()
        self.assertTrue(entered.wait(1))
        controller = threading.Thread(target=pause)
        controller.start()
        self.assertFalse(paused.wait(.02))
        release.set()
        idle.join(1)
        controller.join(1)
        self.assertEqual(calls, ["idle", "pause"])
        self.assertFalse(session.RunIfRunning(lambda: calls.append("late")))
        self.assertEqual(calls, ["idle", "pause"])

    def TestDebugSaveNeverReadsTurnGatedRetiredCrop(self):
        pipeline, session, manager = self.CreatePipeline()
        task = CardPlayedTask(manager)
        task.ctx.cfg.DEBUG_SAVE = True
        task.filter.Filter = lambda card_id, **kwargs: -1
        calls = []
        def update(frame, db):
            task.card_handler.region_buffer = frame[:1, :1]
            calls.append(frame.shape)
            return -1, 100, []
        with patch.object(task.card_handler, "Update", side_effect=update), \
                patch("watcher.tasks.card_played.SaveImage") as save:
            manager.turn = ETurn.My
            task.SetFrameBuffer(np.zeros((2, 3, 4), np.uint8))
            task.Tick()
            manager.turn = ETurn.Op
            task.SetFrameBuffer(np.zeros((4, 5, 4), np.uint8))
            task.Tick()
            self.assertIsNone(task.card_handler.region_buffer)
            manager.turn = ETurn.My
            task.Tick()
        self.assertEqual(calls, [(2, 3, 4), (4, 5, 4)])
        self.assertEqual(save.call_count, 2)


class ThreadNameTests(unittest.TestCase):
    def TestScopedNamesRestoreNativeEmptyAndNonemptyDescriptions(self):
        for initial in ("", "previous"):
            names, frees = [], []
            buffer = ctypes.create_unicode_buffer(initial)
            def get(handle, result):
                ctypes.cast(result, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(buffer)
                return 0
            api = SimpleNamespace(GetCurrentThread=lambda: 123, GetThreadDescription=get,
                                  SetThreadDescription=lambda handle, name: names.append(name),
                                  LocalFree=lambda value: frees.append(value.value))
            previous = threading.current_thread().name
            with patch.object(threading_utils, "_kernel32", api):
                with self.assertRaisesRegex(ValueError, "unwind"):
                    with threading_utils.ScopedThreadName("logic"):
                        self.assertEqual(threading.current_thread().name, "logic")
                        raise ValueError("unwind")
            self.assertEqual(threading.current_thread().name, previous)
            self.assertEqual(names, ["logic", initial])
            self.assertEqual(frees, [initial])

    def TestFailedNativeGetLeavesCallerDescriptionUntouched(self):
        names = []
        api = SimpleNamespace(GetCurrentThread=lambda: 123, GetThreadDescription=lambda *args: -1,
                              SetThreadDescription=lambda handle, name: names.append(name))
        previous = threading.current_thread().name
        with patch.object(threading_utils, "_kernel32", api):
            with threading_utils.ScopedThreadName("logic"):
                self.assertEqual(threading.current_thread().name, "logic")
            self.assertEqual(names, [])
            saved = threading_utils.SetCurrentThreadName("capture")
            threading_utils.RestoreCurrentThreadName(saved)
        self.assertEqual(names, ["capture"])
        self.assertEqual(threading.current_thread().name, previous)

    def TestRealNativeDescriptionAndWriterThread(self):
        api = threading_utils._kernel32
        def read_name():
            value = ctypes.c_wchar_p()
            self.assertGreaterEqual(api.GetThreadDescription(api.GetCurrentThread(), ctypes.byref(value)), 0)
            try:
                return value.value or ""
            finally:
                api.LocalFree(value)
        previous = read_name()
        with threading_utils.ScopedThreadName("logic"):
            self.assertEqual(read_name(), "logic")
        self.assertEqual(read_name(), previous)
        observed = []
        class Stream(RecordingStream):
            def write(self, value):
                observed.append((threading.current_thread().name, read_name()))
                return super().write(value)
        writer = ProtocolWriter(SID, Stream(), async_writer=True)
        writer.Write("event", {"type": "Round"})
        self.assertTrue(writer.Flush())
        self.assertTrue(writer.Close())
        self.assertEqual(observed, [("message-out", "message-out")])


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
