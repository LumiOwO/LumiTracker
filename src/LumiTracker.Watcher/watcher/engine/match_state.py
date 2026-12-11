from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from ..enums import ETurn


@dataclass
class MatchState:
    game_started: bool = False
    game_start_time: datetime = None
    round: int = 0
    my_card_back: np.ndarray = field(default_factory=lambda: np.zeros((0,)))
    op_card_back: np.ndarray = field(default_factory=lambda: np.zeros((0,)))
    my_card_back_bgr: np.ndarray = field(default_factory=lambda: np.zeros((0,)))
    op_card_back_bgr: np.ndarray = field(default_factory=lambda: np.zeros((0,)))
    mid_match_join: bool = False
    op_characters: list = field(default_factory=lambda: [-1, -1, -1])
    turn: ETurn = ETurn.Null
    first_turn: ETurn = ETurn.Null
    starting_hand: list = field(default_factory=list)
