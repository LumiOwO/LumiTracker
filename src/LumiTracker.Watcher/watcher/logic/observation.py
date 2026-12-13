"""Pixel-free contracts between visual sampling and temporal game logic."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


# The 32 px flip patches raise background correlation by about 0.03.
FLIP_THRESHOLD = 0.61


@dataclass
class DepartureProbeObs:
    my_flip: float = 0.0
    op_flip: float = 0.0
    down_glide: float = 0.0


@dataclass
class DepartureDirective:
    snapshot_id: int
    need_flip: bool = True
    need_glide: bool = True


@dataclass
class EmittedEvent:
    event: str
    payload: dict = field(default_factory=dict)


@dataclass
class FrameObservation:
    t: float
    now_iso: str | None = None
    resized: bool = False
    board_calibrated: bool = False
    board_dimmed: bool = False
    board_v: float = 0.0
    game_start: bool = False
    game_start_dist: float = 100.0
    game_over: str = "Null"
    game_over_dist: float = 100.0
    game_phase: str = "Null"
    game_phase_dist: float = 100.0
    round_num: int = -1
    turn_raw: str = "Null"
    turn_dist: float = 100.0
    my_card_back_ready: bool = False
    op_card_back_ready: bool = False
    backs_distinguishable: bool = False
    history_detected: bool = False
    history_dist: float = 100.0
    observer_bar_detected: bool = False
    my_played: tuple = (-1, 100.0, None)
    op_played: tuple = (-1, 100.0, None)
    char_vs: list = field(default_factory=list)
    char_ingame: list = field(default_factory=list)
    center_count: int = 0
    center_slots: list = field(default_factory=list)
    center_snapshot_id: int | None = None
    my_deck_x: int | None = None
    op_deck_x: int | None = None
    deck_dst_w: int = 0
    departure_probes: dict[int, DepartureProbeObs] = field(default_factory=dict)
    tuning_chevron_score: float = 0.0
    tuning_chevron_threshold: float = 0.62
    dice_visible: bool = False
    dice_delta_frac: float | None = None
    dice_delta_mean: float | None = None
    pre_dice_count: int = -1
    post_dice_count: int = -1
    has_pre_dice: bool = False
    resolved_tuning_preview: int | None = None
    resolved_entry_origin: str | None = None
    resolved_pending_dice: tuple | None = None

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        if data.get("resolved_pending_dice") is not None:
            data["resolved_pending_dice"] = tuple(data["resolved_pending_dice"])
        for key in ("my_played", "op_played"):
            if key in data:
                data[key] = tuple(data[key])
        for key in ("char_vs", "char_ingame", "center_slots"):
            if key in data:
                data[key] = [tuple(item) for item in data[key]]
        data["departure_probes"] = {int(key): DepartureProbeObs(**value)
                                    for key, value in data.get("departure_probes", {}).items()}
        return cls(**data)


@dataclass
class SensorDirective:
    reset_epoch: int = 0
    dirty_invalidate: bool = False
    clear_card_backs: bool = False
    clear_tuning_state: bool = False
    state_name: str = "GameNotStarted"
    need_game_start: bool = True
    need_game_over: bool = False
    need_game_phase: bool = False
    need_round: bool = True
    need_turn: bool = True
    need_card_back: bool = True
    card_back_allow_calibrate: bool = False
    card_back_pre_game: bool = True
    history_capture_armed: bool = False
    history_sampling: bool = False
    need_my_played: bool = False
    need_op_played: bool = False
    need_center: bool = False
    center_respect_board_guard: bool = True
    need_deck: bool = False
    need_op_deck: bool = False
    char_mode: str = "none"
    unknown_char_slots: tuple = ()
    need_observer_bar: bool = True
    need_tuning_ring: bool = False
    need_observer_dice_ring: bool = False
    need_tuning_chevron: bool = False
    tuning_active: bool = False
    freeze_dice_baseline_before_s: float | None = None
    freeze_dice_entry_t: float | None = None
    eval_dice_change_token: int | None = None
    clear_dice_baseline: bool = False
    invalidate_preview_before_t: float | None = None
    active_center_snapshot_id: int | None = None
    center_best_dists: dict[int, float] = field(default_factory=dict)
    center_best_snapshot_ids: tuple = ()
    departure_probes: list[DepartureDirective] = field(default_factory=list)
    idle_flags: dict[str, bool] = field(default_factory=dict)

    def ResetContinuous(self):
        self.need_game_over = self.need_game_phase = False
        self.need_round = self.need_turn = self.need_card_back = True
        self.need_my_played = self.need_op_played = self.need_center = self.need_deck = self.need_op_deck = False
        self.center_respect_board_guard = True
        self.char_mode, self.unknown_char_slots = "none", ()
        self.need_observer_bar = True
        self.need_tuning_ring = self.need_observer_dice_ring = self.need_tuning_chevron = self.tuning_active = False
        self.active_center_snapshot_id = None
        self.center_best_dists, self.center_best_snapshot_ids = {}, ()
        self.departure_probes, self.idle_flags = [], {}
