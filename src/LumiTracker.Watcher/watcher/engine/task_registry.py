from ..tasks import *
from ..tasks.elemental_tuning import ElementalTuningTask

class TaskRegistry:
    def __init__(self, frame_manager):
        self.GameStart     = GameStartTask(frame_manager)
        self.GameOver      = GameOverTask(frame_manager)
        self.Round         = RoundTask(frame_manager)
        self.StartingHand  = CardSelectTask(frame_manager, 5, is_starting_hand=True)
        self.MyPlayed      = CardPlayedTask(frame_manager, is_op=False)
        self.OpPlayed      = CardPlayedTask(frame_manager, is_op=True)
        self.CardFlow      = CardFlowTask(frame_manager)
        self.GamePhase     = GamePhaseTask(frame_manager)
        self.CardBack      = CardBackTask(frame_manager)
        self.AllCharacters = AllCharactersTask(frame_manager)
        self.ElementalTuning = ElementalTuningTask(frame_manager)

        self.NatureAndWisdom_Draw   = CardSelectTask(frame_manager, 1)
        self.NatureAndWisdom_Count  = CardFlowTask(frame_manager, need_deck=False, need_dump=False, respect_board_guard=False)
        self.NatureAndWisdom_Select = CardSelectTask(frame_manager)

    def ForEach(self, func):
        for var_name, value in self.__dict__.items():
            if (not var_name.startswith('__')) and (not callable(value)) and isinstance(value, TaskBase):
                # LogDebug(info=f"{var_name=}")
                task = value
                func(task)

    def OnResize(self, client_width, client_height, ratio_type):
        # LogDebug(info=f"****** OnResize All Tasks ******")
        self.ForEach(lambda task: task.OnResize(client_width, client_height, ratio_type))

    def Reset(self):
        # LogDebug(info=f"****** Reset All Tasks ******")
        self.ForEach(lambda task: task.Reset() if task != self.GameStart else None)
