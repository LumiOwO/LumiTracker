"""Synthetic full-frame sensor checks at configurable client sizes."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (2, 0)]

import cv2
import numpy as np
from pipeline.backend import check_geometry
from pipeline.test_pipeline import fake_database
from watcher.cv.feature import CropBox
from watcher.cv.text import ExtractDigitGlyph
from watcher.engine.context import RuntimeContext
from watcher.engine.frame_manager import FrameManager
from watcher.enums import ERegionType, ERatioType
from watcher.logic import FrameObservation, SensorDirective


RESOLUTIONS = ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160), (1728, 1080), (2560, 1600))


def place(frame, box, gray):
    frame[box.top:box.bottom, box.left:box.right, :3] = cv2.resize(gray, (box.width, box.height))[:, :, None]


class ResolutionTests(unittest.TestCase):
    def Frames(self, all_ratios=False):
        for w, h in RESOLUTIONS:
            if not all_ratios and w * 9 != h * 16:
                continue
            manager = FrameManager(ctx=RuntimeContext(db=fake_database()))
            frame = np.full((h, w, 4), 40, np.uint8)
            frame[:, :, 3] = 255
            check_geometry(frame, manager)
            yield frame, manager.sensors

    def test_geometry(self):
        for frame, sensors in self.Frames(True):
            h, w = frame.shape[:2]
            box = sensors.game_start.crop_box
            self.assertAlmostEqual((box.left + box.right) / (2 * w), .5, delta=.02)
            self.assertTrue(box.Inside(CropBox(0, 0, w, h)))

    def test_vs_scale(self):
        for frame, sensors in self.Frames():
            sensor = sensors.game_start
            sensor.SetFrameBuffer(frame)
            box = sensor.crop_box
            with patch.object(sensor, "MatchBanner", return_value=("game_start", 1.7)) as match:
                for scale, expected in ((.38, False), (.96, True)):
                    dx, dy = round(box.width * (1-scale)/2), round(box.height * (1-scale)/2)
                    frame[:, :, :3] = 180 if expected else 65
                    frame[box.top+dy:box.bottom-dy, box.left+dx:box.right-dx, :3] = 252
                    self.assertEqual(sensor.DetectStart()[0], expected, frame.shape)
                match.assert_called_once()

    def test_buffed_deck(self):
        for frame, sensors in self.Frames():
            sensor = sensors.deck
            box = sensor.my_deck_crop
            h, w = round(box.height * .45), round(box.height * .30)
            y, x = np.mgrid[:h, :w]
            back = (((x * 8 // w + y * 12 // h) % 2) * 140 + 40).astype(np.uint8)
            sensor.card_backs.my_card_back = back
            sensor.SetFrameBuffer(frame)
            self.assertIsNone(sensor.DetectDeckPosition(False))
            buffed = back.copy()
            buffed[h//3:2*h//3, w//3:w//2] = 250
            top, left = box.top + (box.height-h)//2, box.left + box.width//5
            frame[top:top+h, left:left+w, :3] = buffed[:, :, None]
            sensors.dirty_gate.Invalidate()
            self.assertIsNotNone(sensor.DetectDeckPosition(False), frame.shape)

    def test_departure(self):
        for frame, sensors in self.Frames():
            h, w = frame.shape[:2]
            dep = sensors.departure
            dep.SetFrameBuffer(frame)
            bw, bh = w // 16, h // 6
            box = CropBox(w//2, h//2, w//2+bw, h//2+bh)
            back = np.random.default_rng(3).integers(20, 240, (9, 6), dtype=np.uint8)
            thumb = cv2.resize(back, (24, 36))
            sensors.card_backs.my_card_back = thumb
            place(frame, box, thumb)
            self.assertGreater(dep._ProbeDeparture(1, box, thumb, True, False).my_flip, .80)
            frame[:, :, :3] = 40
            top = round(h * .74)
            place(frame, CropBox(box.left, top, box.right, top+bh), thumb)
            self.assertGreater(dep._ProbeDeparture(1, box, thumb, False, True).down_glide, .65)

    def test_red_entry_origin(self):
        red = np.random.default_rng(11).integers(30, 240, (18, 12), dtype=np.uint8)
        for frame, sensors in self.Frames():
            h, w = frame.shape[:2]
            dep = sensors.departure
            anchor = dep.ResolveRegion(ERegionType.FlowAnchor, w, h, ERatioType.E16_9)
            cw, ch = anchor.width, anchor.height
            card = np.full((ch, cw, 4), (40, 40, 40, 255), np.uint8)
            card[:, :, 2] = cv2.resize(red, (cw, ch))
            thumb = cv2.resize(cv2.cvtColor(card, cv2.COLOR_BGRA2GRAY), (24, 36), interpolation=cv2.INTER_AREA)
            for expected, start in (("my", .64), ("op", .34)):
                dep.OnResize(w, h, ERatioType.E16_9)
                for ts, fraction in ((.72, start), (.80, start), (.88, .50)):
                    frame[:, :, :3] = 40
                    x, y = (w-cw)//2, round(h*fraction-ch/2)
                    frame[y:y+ch, x:x+cw] = card
                    dep.Sense(frame, ts, SensorDirective(need_center=True), FrameObservation(ts, center_count=0, board_dimmed=False))
                sensors.center.snapshots[7] = (anchor, thumb)
                self.assertEqual(dep.ResolveEntryOrigin(1., 7), expected, frame.shape)

    def test_tuning(self):
        chevron = np.zeros((24, 24), np.uint8)
        cv2.polylines(chevron, [np.int32([[4, 5], [12, 17], [20, 5]])], False, 255, 3)
        for frame, sensors in self.Frames():
            h, w = frame.shape[:2]
            sensor = sensors.tuning
            box = sensor.dice_box
            for actual, expected in zip((box.left, box.top, box.width, box.height), (.958*w, .16*h, .03*w, .36*h)):
                self.assertAlmostEqual(actual, expected, delta=1)
            sensor.chevron = chevron.astype(np.float32)
            place(frame, sensor.chev_box, chevron)
            glyphs = []
            badge = sensor.badge_box
            for digit in range(10):
                image = np.zeros((badge.height, badge.width), np.uint8)
                scale = badge.height * .015
                width = cv2.getTextSize(str(digit), cv2.FONT_HERSHEY_SIMPLEX, scale, 1)[0][0]
                cv2.putText(image, str(digit), ((badge.width-width)//2, round(.65*badge.height)),
                            cv2.FONT_HERSHEY_SIMPLEX, scale, 255, 1)
                glyphs.append(ExtractDigitGlyph(image))
                if digit == 8:
                    place(frame, badge, image)
            sensor.db.templates["digits_glyphs"] = np.array(glyphs * 2)
            obs = FrameObservation(1., board_dimmed=True)
            sensor.Sense(frame, 1., SensorDirective(eval_dice_change_token=1, need_tuning_chevron=True), obs)
            self.assertEqual(obs.post_dice_count, 8, frame.shape)
            self.assertGreater(obs.tuning_chevron_score, .80)


if __name__ == "__main__":
    unittest.main()
