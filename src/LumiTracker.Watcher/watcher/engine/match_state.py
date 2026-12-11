"""Compatibility view over logic state and sensor-owned image storage."""


def _forward(owner, name):
    def get_value(self):
        return getattr(getattr(self, owner), name)

    def set_value(self, value):
        setattr(getattr(self, owner), name, value)

    return property(get_value, set_value)


class MatchState:
    def __init__(self, logic, sensors):
        self.logic = logic
        self.sensors = sensors

    game_started = _forward("logic", "game_started")
    game_start_time = _forward("logic", "game_start_time")
    round = _forward("logic", "round")
    mid_match_join = _forward("logic", "mid_match_join")
    op_characters = _forward("logic", "op_characters")
    turn = _forward("logic", "turn")
    first_turn = _forward("logic", "first_turn")
    starting_hand = _forward("logic", "starting_hand")

    my_card_back = _forward("sensors", "my_card_back")
    op_card_back = _forward("sensors", "op_card_back")
    my_card_back_bgr = _forward("sensors", "my_card_back_bgr")
    op_card_back_bgr = _forward("sensors", "op_card_back_bgr")
