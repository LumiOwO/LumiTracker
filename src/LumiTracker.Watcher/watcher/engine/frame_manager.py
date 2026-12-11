import cv2
import numpy as np
import os

from ..enums import EGameEvent, EClientType, ERegionType, ETurn
from ..image_io import SaveImage
from ..context import RuntimeContext
from ..capture.preprocess import WeMeetContentCropper
from .task_registry import TaskRegistry
from .match_state import MatchState
from .dirty_gate import DirtyGate
from .board_guard import BoardGuard

from ..states import *
from ..logic import GameLogicEngine
from ..sensors import VisualSensorPipeline
from ..feature import CardName, ChracterName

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
        self.logic = GameLogicEngine(observer_mode=resolved_mode, cfg=self.ctx.cfg, logger=self.ctx.LogDebug)
        self.logic.game_start_time = self.ctx.clock.Now()
        self.cropper = WeMeetContentCropper(self.ctx)
        self.dirty_gate = DirtyGate(self.ctx.clock)
        self.turn_changed_at = self.ctx.clock.PerfCounter()
        self.turn_epoch = 0
        self.board_guard = BoardGuard(self.ctx)
        self.task_registry = TaskRegistry(self)

        self.sensors = VisualSensorPipeline(self)
        self.match_state = MatchState(self.logic, self.sensors)
        self.observation_sink = observation_sink
        self._directive = self.logic.directive

        # game states for state machine
        self.states = [
            GameStateGameNotStarted(self),
            GameStateStartingHand(self),
            GameStateActionPhase(self),
            GameStateNatureAndWisdom(self),
        ]
        self.state = self.states[EGameState.GameNotStarted.value]
        self.tasks = self.state.CollectTasks()

        # logs
        self.prev_log_time   = self.ctx.clock.PerfCounter()
        self.prev_frame_time = self.prev_log_time
        self.frame_count     = 0
        self.fps_interval    = self.ctx.cfg.LOG_INTERVAL / 10
        self._live_metrics_provider = None
        self._on_live_fps_window = None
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
        self.board_guard.Reset()
        self.game_start_time = self.ctx.clock.Now()
        self.round           = 0
        self.my_card_back    = np.zeros((0,))
        self.op_card_back    = np.zeros((0,))
        self.my_card_back_bgr = np.zeros((0,))
        self.op_card_back_bgr = np.zeros((0,))
        self.match_state.mid_match_join = False
        self.op_characters   = [-1, -1, -1]
        self.turn            = ETurn.Null
        self.turn_changed_at = self.ctx.clock.PerfCounter()
        self.turn_epoch += 1
        self.first_turn      = ETurn.Null
        self.starting_hand   = []

    def SetTurn(self, turn):
        if turn == ETurn.Null or turn == self.turn:
            return

        self.turn = turn
        self.turn_changed_at = self.ctx.clock.PerfCounter()
        self.turn_epoch += 1
        if self.first_turn == ETurn.Null and not self.match_state.mid_match_join:
            self.first_turn = turn

    def Resize(self, client_width, client_height):
        if client_width == 0 or client_height == 0:
            return
        # Update ratio
        ratio_type = self.ctx.regions.GetRatioType(client_width, client_height)

        self.content_box = ()
        self.content_not_found_warned = False
        self.board_guard.OnResize(client_width, client_height, ratio_type)
        self.task_registry.OnResize(client_width, client_height, ratio_type)
        self.sensors.OnResize(client_width, client_height, ratio_type)
        self.logic.Resize()

        if self.client_type != EClientType.WeMeet.name:
            self._ResizeCardBacks(client_width, client_height, ratio_type)

        if self.test_on_resize:
            self.need_capture = True

    def _ResizeCardBacks(self, width, height, ratio_type):
        box = self.ctx.regions[ratio_type][ERegionType.CardBack]
        size = (round(width * box[2]), round(height * box[3]))
        if self.my_card_back.size > 0:
            self.my_card_back = cv2.resize(self.my_card_back, size, interpolation=cv2.INTER_LANCZOS4)
        if self.op_card_back.size > 0:
            self.op_card_back = cv2.resize(self.op_card_back, size, interpolation=cv2.INTER_LANCZOS4)
        if self.my_card_back_bgr.size > 0:
            self.my_card_back_bgr = cv2.resize(self.my_card_back_bgr, size, interpolation=cv2.INTER_LANCZOS4)
        if self.op_card_back_bgr.size > 0:
            self.op_card_back_bgr = cv2.resize(self.op_card_back_bgr, size, interpolation=cv2.INTER_LANCZOS4)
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

    def OnFrameArrived(self, frame_buffer):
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
                # Remember to resize tasks!
                left, top, right, bottom = self.content_box
                width, height = right - left, bottom - top
                ratio_type = self.ctx.regions.GetRatioType(width, height)
                self.board_guard.OnResize(width, height, ratio_type)
                self.task_registry.OnResize(width, height, ratio_type)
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

        self._directive = self.logic._Directive(self._directive)
        obs = self.sensors.Sense(frame_buffer, self.ctx.clock.PerfCounter(), self.ctx.clock.Now(), self._directive)

        def resolve_preview(valid_after, enter_t, lookback_s=1.80):
            card = self.sensors.ResolveTuningPreview(valid_after, enter_t, lookback_s=lookback_s)
            obs.resolved_tuning_preview = card
            return card

        events, self._directive = self.logic.Step(obs, resolve_preview=resolve_preview)
        if self.observation_sink is not None:
            self.observation_sink(obs)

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

        # Logs
        self.frame_count += 1
        self.EmitFpsIfDue()

    def SetLiveFpsHooks(self, metrics_provider, on_window_emitted=None):
        self._live_metrics_provider = metrics_provider
        self._on_live_fps_window = on_window_emitted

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

        published, dropped = self._live_metrics_provider()
        self.ctx.EmitTelemetry(EGameEvent.LogFps, fps=f"{logic_fps}",
                               capture_fps=f"{published / elapsed}", dropped=dropped)
        self.frame_count = 0
        self.prev_log_time = cur_time
        if self._on_live_fps_window is not None:
            self._on_live_fps_window(elapsed, processed_frames, published, dropped)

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
        return self.match_state.game_started

    @game_started.setter
    def game_started(self, value):
        self.match_state.game_started = value

    @property
    def game_start_time(self):
        return self.match_state.game_start_time

    @game_start_time.setter
    def game_start_time(self, value):
        self.match_state.game_start_time = value

    @property
    def round(self):
        return self.match_state.round

    @round.setter
    def round(self, value):
        self.match_state.round = value

    @property
    def my_card_back(self):
        return self.sensors.my_card_back

    @my_card_back.setter
    def my_card_back(self, value):
        self.sensors.my_card_back = value

    @property
    def op_card_back(self):
        return self.sensors.op_card_back

    @op_card_back.setter
    def op_card_back(self, value):
        self.sensors.op_card_back = value

    @property
    def my_card_back_bgr(self):
        return self.sensors.my_card_back_bgr

    @my_card_back_bgr.setter
    def my_card_back_bgr(self, value):
        self.sensors.my_card_back_bgr = value

    @property
    def op_card_back_bgr(self):
        return self.sensors.op_card_back_bgr

    @op_card_back_bgr.setter
    def op_card_back_bgr(self, value):
        self.sensors.op_card_back_bgr = value

    @property
    def op_characters(self):
        return self.match_state.op_characters

    @op_characters.setter
    def op_characters(self, value):
        self.match_state.op_characters = value

    @property
    def turn(self):
        return self.match_state.turn

    @turn.setter
    def turn(self, value):
        self.match_state.turn = value

    @property
    def first_turn(self):
        return self.match_state.first_turn

    @first_turn.setter
    def first_turn(self, value):
        self.match_state.first_turn = value

    @property
    def starting_hand(self):
        return self.match_state.starting_hand

    @starting_hand.setter
    def starting_hand(self, value):
        self.match_state.starting_hand = value

    @property
    def state(self):
        return self.states[EGameState[self.logic.state_name].value]

    @state.setter
    def state(self, value):
        raw = value.GetState()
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
        return self.match_state.mid_match_join

    @mid_match_join.setter
    def mid_match_join(self, value):
        self.match_state.mid_match_join = value
