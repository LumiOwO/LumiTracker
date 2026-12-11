from __future__ import annotations
from .base import TaskBase

from ..enums import EAnnType, ECtrlType, EGameEvent, ERegionType
from ..config import override
from ..feature import CropBox, CharacterCardHandler, ChracterName
from ..image_io import SaveImage
from ..stream_filter import CHAR_IN_GAME_FALLBACK_PROFILE, DEFAULT_PROFILE, FAST_PROFILE, StreamFilter

import numpy as np
import os
import cv2

class SingleCharacterTask(TaskBase):
    def __init__(self, frame_manager, parent : AllCharactersTask, index, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.parent        = parent
        self.index         = index
        self.handler       = CharacterCardHandler(ctx=self.ctx)
        self.fallback_handlers = [CharacterCardHandler(ctx=self.ctx, kind="char_ingame") for _ in range(2)]
        # init when parent resize
        self.crop_box      = None   
        self.border_box    = None
        self.active_deltaY = 0
        self.Reset()

    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        # VS
        self.card_id = -1
        self.filter  = StreamFilter(ctx=self.ctx, null_val=-1, **DEFAULT_PROFILE)
        self.fallback_filter = StreamFilter(ctx=self.ctx, null_val=-1, **CHAR_IN_GAME_FALLBACK_PROFILE)

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        # Should resized by parent
        raise NotImplementedError()

    @override
    def Tick(self):
        # Should Tick by parent
        raise NotImplementedError()

    def TickVS(self):
        card_id, dist, dists = self.handler.Update(self.frame_buffer, self.db)
        card_id = self.filter.Filter(card_id, dist=dist, quality=self.handler.quality)
        if card_id >= 0:
            self.card_id = card_id

    def TickInGame(self):
        self.active_dist = 1000 # should be updated every frame

        border = self.frame_buffer[
            self.border_box.top  : self.border_box.bottom, 
            self.border_box.left : self.border_box.right
        ]
        if len(border) > 0:
            gray = cv2.cvtColor(border, cv2.COLOR_BGRA2GRAY)
            pixels_gray = gray.ravel() # Flatten the grayscale image into a 1D array of pixel intensities
            mean = np.mean(pixels_gray)
            variance = np.var(pixels_gray)
            if mean > 180 and variance <= 600:
                self.active_dist = self.ctx.cfg.threshold
            # if self.index == 3:
            #     self.ctx.LogDebug(index=self.index, mean=mean, variance=variance)
                # SaveImage(border, os.path.join(self.ctx.cfg.debug_dir, "save", f"border{self.index}_InGame.png"))

                # buffer = self.frame_buffer[
                #     self.border_box.top - self.active_deltaY  : self.border_box.bottom - self.active_deltaY, 
                #     self.border_box.left : self.border_box.right
                # ]
                # SaveImage(buffer, os.path.join(self.ctx.cfg.debug_dir, "save", f"Char{self.index}_InGame.png"))


class AllCharactersTask(TaskBase):
    def __init__(self, frame_manager=None, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.tasks = [SingleCharacterTask(frame_manager, self, i, ctx=self.ctx) for i in range(6)]
        self.Reset()

    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        self.my_active = -1
        self.op_active = -1
        self.my_emitted = False
        self.op_emitted = False
        self._last_fallback_scan = None
        self._fallback_cursor = 0
        self.my_active_filter = StreamFilter(ctx=self.ctx, null_val=-1, **FAST_PROFILE)
        self.op_active_filter = StreamFilter(ctx=self.ctx, null_val=-1, **FAST_PROFILE)
        for i in range(6):
            self.tasks[i].Reset()
        self.SetRegionType(ERegionType.CharVS)

    def SetRegionType(self, region):
        self.InvalidateDirtyCache()
        self.region = region
        if hasattr(self, "_resize_size"):
            width, height = self._resize_size
            self.OnResize(width, height, self.ctx.regions.GetRatioType(width, height))
        elif self.frame_buffer is not None:
            height, width = self.frame_buffer.shape[:2]
            self.OnResize(width, height, self.ctx.regions.GetRatioType(width, height))

    @override
    def SetFrameBuffer(self, frame_buffer):
        super().SetFrameBuffer(frame_buffer)
        for i in range(6):
            self.tasks[i].SetFrameBuffer(frame_buffer)

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        self._resize_size = (client_width, client_height)
        box          = self.ctx.regions[ratio_type][self.region]
        left         = round(client_width  * box[0])
        top          = round(client_height * box[1])
        width        = round(client_width  * box[2])
        height       = round(client_height * box[3])

        box          = self.ctx.regions[ratio_type][ERegionType.CharMargin]
        marginVS     = round(client_width  * box[0])
        marginInGame = round(client_width  * box[1])
        deltaY       = round(client_height * box[2])
        for i in range(6):
            offsetX = 0
            offsetY = 0
            border_offsetY = 0
            if self.region == ERegionType.CharVS:
                if i < 3:
                    offsetX = i * (width + marginVS)
                else:
                    op_left = client_width  - (left + width + 2 * (width + marginVS))
                    offsetX = op_left - left
                    offsetX += (i - 3) * (width + marginVS)

            elif self.region == ERegionType.CharInGame:
                offsetX = (i % 3) * (width + marginInGame)
                if i >= 3:
                    op_top = client_height - (top + height)
                    offsetY = op_top - top
                border_offsetY = -deltaY if i < 3 else deltaY
                self.tasks[i].active_deltaY = border_offsetY
            else:
                raise NotImplementedError()

            crop_box = CropBox(
                left + offsetX, 
                top  + offsetY, 
                left + offsetX + width, 
                top  + offsetY + height
                )

            box           = self.ctx.regions[ratio_type][ERegionType.CharBorder]
            border_left   = round(crop_box.width  * (1.0 - box[0]) * 0.5)
            border_width  = round(crop_box.width  * box[0])
            border_height = round(crop_box.height * box[1])
            border_box = CropBox(
                crop_box.left  + border_left, 
                crop_box.top   + border_offsetY,
                crop_box.left  + border_left   + border_width, 
                crop_box.top   + border_height + border_offsetY,
                )

            self.tasks[i].crop_box = crop_box
            self.tasks[i].handler.OnResize(crop_box)
            self.tasks[i].border_box = border_box

    @override
    def Tick(self):
        if self.region == ERegionType.CharVS:
            self.TickVS()
        elif self.region == ERegionType.CharInGame:
            self.TickFallback()
        else:
            raise NotImplementedError()

    def TickVS(self):
        unknown = [task for task in self.tasks if task.card_id < 0]
        handlers = [task.handler for task in unknown]
        results = CharacterCardHandler.UpdateBatch(handlers, self.frame_buffer, self.db) if handlers else []
        for task, (card_id, dist, _) in zip(unknown, results):
            signal = task.filter.Filter(card_id, dist=dist, quality=task.handler.quality)
            if signal >= 0:
                task.card_id = signal
        self._EmitCompletedCharacters()

    def _EmitCompletedCharacters(self):
        cards = [task.card_id for task in self.tasks]
        my_sum = sum(card >= 0 for card in cards[:3])
        op_sum = sum(card >= 0 for card in cards[3:])
        if op_sum == 3:
            self.fm.op_characters = cards[3:]
        if not self.my_emitted and my_sum == 3:
            self.ctx.EmitEvent(EGameEvent.MyCharacters,
                cards=cards[:3],
                names=[ChracterName(card_id, self.db) for card_id in cards[:3]],
                )
            self.my_emitted = True

        if not self.op_emitted and my_sum == 3 and op_sum == 3:
            self.ctx.EmitEvent(EGameEvent.OpCharacters,
                cards=cards,
                names=[ChracterName(card_id, self.db) for card_id in cards[3:]],
                )
            self.op_emitted = True

    def TickFallback(self):
        unknown = [task for task in self.tasks if task.card_id < 0]
        if not unknown or not self.fm.game_started:
            return
        now = self.ctx.clock.PerfCounter()
        if self._last_fallback_scan is not None:
            elapsed = now - self._last_fallback_scan
            if 0 <= elapsed < 0.06 - 1e-12:
                return
            if elapsed < 0:
                for task in unknown:
                    task.fallback_filter.Reset()
        self._last_fallback_scan = now
        selected = next((task for task in unknown if task.index >= self._fallback_cursor), unknown[0])
        self._fallback_cursor = (selected.index + 1) % 6
        best = self.SenseInGame([selected.index])
        unknown = [selected]
        for task in unknown:
            card_id, dist, quality = best.get(task, (-1, 100, None))
            signal = task.fallback_filter.Filter(card_id, dist=dist, quality=quality)
            if signal >= 0:
                task.card_id = signal
        self._EmitCompletedCharacters()

    def _IsDefeated(self, box):
        pixels = self.frame_buffer[box.top:box.bottom:4, box.left:box.right:4, :3].astype(np.float32)
        blue, green, red = pixels[:, :, 0], pixels[:, :, 1], pixels[:, :, 2]
        washed = (red > 110) & (red > 1.4 * green) & (red > 1.4 * blue)
        return np.mean(washed) > 0.80

    def TickInGameForPlayer(self, active_filter : StreamFilter):
        is_op = (active_filter == self.op_active_filter)
        tasks = self.tasks[3:] if is_op else self.tasks[:3]

        flag = 0
        dist = 1000
        for i in range(3):
            task = tasks[i]
            task.TickInGame()
            if task.active_dist <= self.ctx.cfg.threshold:
                dist = min(dist, task.active_dist)
                flag |= (1 << i)

        active = -1
        for i in range(3):
            if flag == (1 << i):
                active = i
                break
        if is_op and active >= 0:
            active += 3

        active = active_filter.Filter(active, dist=dist)
        return active

    def TickInGame(self):
        should_trigger = False
        my_active = self.TickInGameForPlayer(self.my_active_filter)
        if my_active >= 0 and self.my_active != my_active:
            self.my_active = my_active
            should_trigger = True
        op_active = self.TickInGameForPlayer(self.op_active_filter)
        if op_active >= 0 and self.op_active != op_active:
            self.op_active = op_active
            should_trigger = True

        if should_trigger:
            my_card_id = self.tasks[self.my_active].card_id if self.my_active >= 0 else -1
            op_card_id = self.tasks[self.op_active].card_id if self.op_active >= 0 else -1
            self.ctx.EmitEvent(EGameEvent.ActiveIndices,
                my=self.my_active,
                op=self.op_active,
                names=[ChracterName(my_card_id, self.db), ChracterName(op_card_id, self.db)]
                )

    def SenseInGame(self, indices):
        selected = [self.tasks[i] for i in indices]
        height, width = self.frame_buffer.shape[:2]
        frame_box = CropBox(0, 0, width, height)
        handlers, owners = [], []
        for task in selected:
            for handler, dy in zip(task.fallback_handlers, (0, task.active_deltaY)):
                box = task.crop_box
                shifted = CropBox(box.left, box.top + dy, box.right, box.bottom + dy)
                if not shifted.Inside(frame_box) or self._IsDefeated(shifted):
                    continue
                handler.OnResize(shifted)
                handlers.append(handler)
                owners.append(task)
        results = CharacterCardHandler.UpdateBatch(handlers, self.frame_buffer, self.db) if handlers else []
        best = {}
        for task, handler, result in zip(owners, handlers, results):
            card_id, dist, _ = result
            if card_id >= 0 and (task not in best or dist < best[task][1]):
                best[task] = (card_id, dist, handler.quality)
        return best
