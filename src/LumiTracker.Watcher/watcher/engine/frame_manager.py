import os
import time

from watcher.enums import EGameEvent, EClientType
from watcher.cv.image_io import SaveImage
from watcher.engine.context import RuntimeContext
from watcher.cv.preprocess import WeMeetContentCropper

from types import SimpleNamespace
from watcher.logic import EGameState, SensorDirective
from watcher.logic import GameStateMachine
from watcher.sensors import VisualSensorPipeline
from watcher.cv.feature import CardName, ChracterName

class FrameManager:
    def __init__(self, client_type=EClientType.YuanShen, log_dir="", test_on_resize=False, db=None, ctx=None,
                 observer_mode=None, observation_sink=None):
        self.ctx = RuntimeContext(db=db) if ctx is None else ctx
        if db is not None:
            self.ctx.db = db
        self.db = self.ctx.db
        if db is None and not self.db.data:
            self.db.Load()
        resolved_mode = getattr(self.ctx.cfg, "observer_mode", "auto") if observer_mode is None else observer_mode
        self.logic = GameStateMachine(observer_mode=resolved_mode, cfg=self.ctx.cfg,
                                      logger=self.ctx.LogDebug, error_logger=self.ctx.LogError)
        self.logic.game_start_time = self.ctx.clock.Now()
        self.cropper = WeMeetContentCropper(self.ctx)
        self.sensors = VisualSensorPipeline(self.ctx)
        self.observation_sink = observation_sink
        self._directive = self.logic.directive
        self._directive_signature = self._DirectiveSignature()
        self._directive_dirty = False

        # logs
        self.prev_log_time   = self.ctx.clock.PerfCounter()
        self.prev_frame_time = self.prev_log_time
        self.frame_count     = 0
        self.fps_interval    = self.ctx.cfg.LOG_INTERVAL / 10
        self._live_metrics_provider = None
        self._on_live_fps_window = None
        self._defer_fps_emit = False
        self._wall_perf_counter = time.perf_counter
        self._last_logic_wall_t = None
        self._logic_dts = []
        self._logic_compute_ms = []
        self.test_on_resize  = test_on_resize
        self.need_capture    = False
        self.log_dir         = log_dir

        # For WeMeet, there are margins in the captured frame
        # This box is used to crop the margins
        self.client_type     = client_type
        self.content_box     = ()
        self.content_not_found_warned = False
        self._last_card_back_size = None

    def StartNewGame(self):
        self._directive_dirty = True
        self.logic.clock.t = self.ctx.clock.PerfCounter()
        self.logic.clock.now = self.ctx.clock.Now()
        self.logic.StartNewGame()
        self.sensors.Reset("match")
        self.sensors.card_backs.Clear()

    def SetTurn(self, turn):
        self._directive_dirty = True
        self.logic.clock.t = self.ctx.clock.PerfCounter()
        self.logic.SetTurn(turn)

    def Resize(self, client_width, client_height):
        self._directive_dirty = True
        if client_width == 0 or client_height == 0:
            return
        # Update ratio
        ratio_type = self.ctx.regions.GetRatioType(client_width, client_height)

        self.content_box = ()
        self.content_not_found_warned = False


        self.sensors.OnResize(client_width, client_height, ratio_type)
        self.logic.Resize()

        if self.client_type != EClientType.WeMeet.name:
            self._ResizeCardBacks(client_width, client_height, ratio_type)

        if self.test_on_resize:
            self.need_capture = True

    def _ResizeCardBacks(self, width, height, ratio_type):
        self.sensors.card_backs.Resize(width, height, ratio_type, self.ctx.regions)
        self._last_card_back_size = (width, height)

    def CaptureTest(self, image):
        if self.log_dir == "":
            self.ctx.LogError(info="[CaptureTest] Capture save directory is not given!")
            return

        filename = self.ctx.clock.Now().strftime("%Y-%m-%d_%H-%M-%S") + ".png"
        path = os.path.join(self.log_dir, filename)

        SaveImage(image, path, remove_alpha=True)
        self.ctx.EmitEvent(EGameEvent.CaptureTest,
            filename=filename,
            width=image.shape[1],
            height=image.shape[0],
            )

    def _DirectiveSignature(self):
        logic = self.logic
        return (logic.state_name, logic.round, logic.turn, logic.is_observer, logic.my_card_back_ready,
                logic.op_card_back_ready, logic.reset_epoch, logic.game_started)

    def OnFrameArrived(self, frame_buffer):
        t_start = self._wall_perf_counter() if self._on_live_fps_window is not None else None
        # skip invalid frames
        if frame_buffer.size == 0:
            return

        # Crop margins for WeMeet
        if self.client_type == EClientType.WeMeet.name:
            if len(self.content_box) == 0:
                self.FindContentBox(frame_buffer)
                # In case of content box not found
                if len(self.content_box) == 0:
                    return
                # Resize sensors to the cropped content.
                left, top, right, bottom = self.content_box
                width, height = right - left, bottom - top
                ratio_type = self.ctx.regions.GetRatioType(width, height)


                self.sensors.OnResize(width, height, ratio_type)
                self.logic.Resize()
                if (width, height) != self._last_card_back_size:
                    self._ResizeCardBacks(width, height, ratio_type)

            left, top, right, bottom = self.content_box
            frame_buffer = frame_buffer[top:bottom, left:right]

        # capture test
        if self.need_capture:
            self.CaptureTest(frame_buffer)
            self.need_capture = False

        if self._directive is None or self._directive_dirty or self._directive_signature != self._DirectiveSignature():
            self._directive = self.logic._Directive(self._directive or SensorDirective())
            self._directive_dirty = False
        obs = self.sensors.Sense(frame_buffer, self.ctx.clock.PerfCounter(), self.ctx.clock.Now(), self._directive)

        def resolve_preview(valid_after, enter_t, lookback_s=1.80):
            card = self.sensors.ResolveTuningPreview(valid_after, enter_t, lookback_s=lookback_s)
            obs.resolved_tuning_preview = card
            return card

        events, self._directive = self.logic.Step(obs, resolve_preview=resolve_preview)
        self._directive_signature = self._DirectiveSignature()
        if self.observation_sink is not None:
            self.observation_sink(obs)

        self.EmitEvents(events)
        if t_start is not None:
            t_end = self._wall_perf_counter()
            self._logic_compute_ms.append((t_end - t_start) * 1000.0)
            if self._last_logic_wall_t is not None:
                self._logic_dts.append(t_end - self._last_logic_wall_t)
            self._last_logic_wall_t = t_end
        self.frame_count += 1
        if not self._defer_fps_emit:
            self.EmitFpsIfDue()

    def EmitEvents(self, events):
        for event in events:
            payload = dict(event.payload)
            if "card_id" in payload:
                payload["name"] = CardName(payload["card_id"], self.db)
            if "cards" in payload:
                cards = payload["cards"]
                if event.event in ("MyCharacters", "OpCharacters"):
                    named = cards[3:] if event.event == "OpCharacters" else cards
                    payload["names"] = [ChracterName(card, self.db) for card in named]
                else:
                    payload["names"] = [CardName(card, self.db) for card in cards]
            self.ctx.EmitEvent(EGameEvent[event.event], **payload)

    def ResetLiveWallTiming(self):
        self._last_logic_wall_t = None
        self._logic_dts.clear()
        self._logic_compute_ms.clear()
        self.frame_count = 0
        self.prev_log_time = self.ctx.clock.PerfCounter()

    def SetLiveFpsHooks(self, metrics_provider, on_window_emitted=None, wall_perf_counter=time.perf_counter):
        self._live_metrics_provider = metrics_provider
        self._on_live_fps_window = on_window_emitted
        self._wall_perf_counter = wall_perf_counter
        self._last_logic_wall_t = None
        self._logic_dts, self._logic_compute_ms = [], []

    def EmitFpsIfDue(self):
        cur_time = self.ctx.clock.PerfCounter()
        elapsed = cur_time - self.prev_log_time
        if elapsed < self.fps_interval:
            return None
        processed_frames = self.frame_count
        logic_fps = processed_frames / elapsed
        if self._live_metrics_provider is None:
            self.ctx.EmitTelemetry(EGameEvent.LogFps, fps=f"{logic_fps}")
            self.frame_count = 0
            self.prev_log_time = cur_time
            return None

        published, dropped, publish_dts = self._live_metrics_provider()
        logic_dts, compute_ms = self._logic_dts, self._logic_compute_ms
        self._logic_dts, self._logic_compute_ms = [], []
        self.ctx.EmitTelemetry(EGameEvent.LogFps, fps=f"{logic_fps}",
                               capture_fps=f"{published / elapsed}", dropped=dropped)
        self.frame_count = 0
        self.prev_log_time = cur_time
        if self._on_live_fps_window is not None:
            self._on_live_fps_window(elapsed, processed_frames, published, dropped,
                                     publish_dts, logic_dts, compute_ms)

    def FindContentBox(self, frame_buffer):
        self.cropper.FindContentBox(frame_buffer)

    @property
    def content_box(self):
        return self.cropper.content_box

    @content_box.setter
    def content_box(self, value):
        self.cropper.content_box = value

    @property
    def content_not_found_warned(self):
        return self.cropper.content_not_found_warned

    @content_not_found_warned.setter
    def content_not_found_warned(self, value):
        self.cropper.content_not_found_warned = value

    @property
    def game_started(self):
        return self.logic.game_started

    @game_started.setter
    def game_started(self, value):
        self._directive_dirty = True
        self.logic.game_started = value

    @property
    def game_start_time(self):
        return self.logic.game_start_time

    @game_start_time.setter
    def game_start_time(self, value):
        self.logic.game_start_time = value

    @property
    def round(self):
        return self.logic.round

    @round.setter
    def round(self, value):
        self._directive_dirty = True
        self.logic.round = value

    @property
    def my_card_back(self):
        return self.sensors.card_backs.my_card_back

    @my_card_back.setter
    def my_card_back(self, value):
        self.sensors.card_backs.my_card_back = value

    @property
    def op_card_back(self):
        return self.sensors.card_backs.op_card_back

    @op_card_back.setter
    def op_card_back(self, value):
        self.sensors.card_backs.op_card_back = value

    @property
    def my_card_back_bgr(self):
        return self.sensors.card_backs.my_card_back_bgr

    @my_card_back_bgr.setter
    def my_card_back_bgr(self, value):
        self.sensors.card_backs.my_card_back_bgr = value

    @property
    def op_card_back_bgr(self):
        return self.sensors.card_backs.op_card_back_bgr

    @op_card_back_bgr.setter
    def op_card_back_bgr(self, value):
        self.sensors.card_backs.op_card_back_bgr = value

    @property
    def op_characters(self):
        return self.logic.op_characters

    @op_characters.setter
    def op_characters(self, value):
        self.logic.op_characters = value

    @property
    def turn(self):
        return self.logic.turn

    @turn.setter
    def turn(self, value):
        self._directive_dirty = True
        self.logic.turn = value

    @property
    def first_turn(self):
        return self.logic.first_turn

    @first_turn.setter
    def first_turn(self, value):
        self.logic.first_turn = value

    @property
    def starting_hand(self):
        return self.logic.starting_hand

    @starting_hand.setter
    def starting_hand(self, value):
        self.logic.starting_hand = value

    @property
    def state(self):
        return SimpleNamespace(GetState=lambda: EGameState.__members__.get(self.logic.state_name, EGameState.ActionPhase))

    @state.setter
    def state(self, value):
        self._directive_dirty = True
        raw = value.GetState() if hasattr(value, "GetState") else value
        self.logic.state_name = raw.name if hasattr(raw, "name") else EGameState(raw).name

    @property
    def turn_changed_at(self):
        return self.logic.turn_changed_at

    @turn_changed_at.setter
    def turn_changed_at(self, value):
        self.logic.turn_changed_at = value

    @property
    def turn_epoch(self):
        return self.logic.turn_epoch

    @turn_epoch.setter
    def turn_epoch(self, value):
        self.logic.turn_epoch = value

    @property
    def my_card_back_ready(self):
        return bool(self.my_card_back.size)

    @property
    def mid_match_join(self):
        return self.logic.mid_match_join

    @mid_match_join.setter
    def mid_match_join(self, value):
        self.logic.mid_match_join = value

    @property
    def dirty_gate(self):
        return self.sensors.dirty_gate

    @property
    def board_guard(self):
        return self.sensors.board_guard
