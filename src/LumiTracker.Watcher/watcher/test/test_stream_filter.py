"""Time-domain recognition evidence, cooldowns, and profile compatibility."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "src/LumiTracker.Watcher"))

from watcher.engine.clock import VirtualClock
from watcher.logic.stream_filter import CARD_FLOW_PROFILE, CARD_PLAYED_PROFILE, CHAR_IN_GAME_FALLBACK_PROFILE, DEFAULT_PROFILE, FAST_PROFILE, ROUND_PROFILE, StreamFilter


def make_filter(profile=None, **overrides):
    clock = VirtualClock()
    ctx = SimpleNamespace(clock=clock, cfg=SimpleNamespace(strict_threshold=19))
    settings = {**(DEFAULT_PROFILE if profile is None else profile), **overrides}
    return StreamFilter(-1, ctx=ctx, **settings), clock


def feed(filter, clock, at, value, dist=26, quality=None):
    clock.AdvanceTo(at)
    return filter.Filter(value, dist=dist, quality=quality)


class StreamFilterTests(unittest.TestCase):
    def TestCardFlowShortStrictBurstConfirmsWithoutDistinctPreemption(self):
        for fps in (20, 30, 50):
            with self.subTest(fps=fps):
                filter, clock = make_filter(CARD_FLOW_PROFILE)
                self.assertFalse(filter.allow_preempt_distinct)
                self.assertEqual(filter.min_frames, 2)
                self.assertEqual(filter.leave_time, 0.12)
                self.assertEqual(feed(filter, clock, 0, -1), -1)
                events = []
                for tick in range(1, int(0.35 * fps) + 1):
                    result = feed(filter, clock, tick / fps, 6, dist=0)
                    if result != -1:
                        events.append((tick / fps, result))
                self.assertEqual([value for _, value in events], [6])
                self.assertGreaterEqual(events[0][0], 0.05)
                self.assertLessEqual(events[0][0], 0.10)
                last_time = int(0.35 * fps) / fps
                for elapsed in (0.06, 0.12):
                    self.assertEqual(feed(filter, clock, last_time + elapsed, 7, dist=0), -1)
                    self.assertFalse(filter.HasPendingCandidate())
                self.assertTrue(filter.PrevSignalHasLeft())

    def TestTriggerAndCooldownAreInvariantAt20To60Fps(self):
        for profile in (DEFAULT_PROFILE, CARD_PLAYED_PROFILE, ROUND_PROFILE, FAST_PROFILE):
            for dist in (0, 26):
                triggers, releases = [], []
                weight = profile["strict_weight"] if dist == 0 else 1.0
                for fps in (20, 30, 50, 60):
                    with self.subTest(profile=profile, dist=dist, fps=fps):
                        filter, clock = make_filter(profile)
                        events = []
                        for index in range(fps + 1):
                            t = index / fps
                            result = feed(filter, clock, t, 7, dist)
                            if result != -1:
                                events.append((t, result))
                        self.assertEqual(len(events), 1)
                        self.assertEqual(events[0][1], 7)
                        triggers.append(events[0][0])
                        expected = profile["confirm_time"] / weight - 0.02
                        self.assertGreaterEqual(events[0][0] + 1e-12, expected)
                        self.assertLessEqual(events[0][0], expected + 1 / fps + 1e-12)
                        self.assertFalse(filter.PrevSignalHasLeft())
                        for index in range(1, 2 * fps):
                            elapsed = index / fps
                            self.assertEqual(feed(filter, clock, 1 + elapsed, -1, dist), -1)
                            if filter.PrevSignalHasLeft():
                                releases.append(elapsed)
                                break
                        self.assertTrue(filter.IsIdle())
                        self.assertAlmostEqual(releases[-1], profile["leave_time"], delta=1 / fps)
                self.assertLessEqual(max(triggers) - min(triggers), 0.05 + 1e-12)
                self.assertLessEqual(max(releases) - min(releases), 0.05 + 1e-12)

    def TestSingleFrameTwoSecondLagCannotConfirm(self):
        for profile in (DEFAULT_PROFILE, CARD_PLAYED_PROFILE, FAST_PROFILE):
            with self.subTest(profile=profile):
                filter, clock = make_filter(profile)
                self.assertEqual(feed(filter, clock, 0, -1), -1)
                self.assertEqual(feed(filter, clock, 2, 7, 0), -1)
                self.assertEqual(filter._records[7].hit_frames, 1)
                self.assertAlmostEqual(filter._records[7].weighted_time,
                                       profile["max_dt"] * profile["strict_weight"])
                self.assertEqual(feed(filter, clock, 4, -1), -1)
                self.assertTrue(filter.IsIdle())

    def TestClockRollbackResetsFutureEvidenceAndCooldown(self):
        filter, clock = make_filter()
        for t in (10, 10.1, 10.2):
            self.assertEqual(feed(filter, clock, t, 7), -1)
        self.assertEqual(feed(filter, clock, 1, 8), -1)
        self.assertEqual(set(filter._records), {8})
        self.assertEqual(filter._records[8].hit_frames, 1)
        self.assertAlmostEqual(filter._records[8].weighted_time, 0.02)
        for t in (1.1, 1.2, 1.3, 1.4, 1.5):
            feed(filter, clock, t, 8)
        self.assertFalse(filter.PrevSignalHasLeft())
        self.assertEqual(feed(filter, clock, 0, -1), -1)
        self.assertTrue(filter.PrevSignalHasLeft())
        self.assertTrue(filter.IsIdle())
        self.assertEqual(filter.value, -1)

    def TestExpiredStrictEvidenceDoesNotRemainSticky(self):
        filter, clock = make_filter(window_time=0.4, confirm_time=0.31, strict_weight=4)
        for t, value, dist in ((0, 7, 0), (0.1, 7, 26), (0.2, -1, 26), (0.41, 7, 26)):
            self.assertEqual(feed(filter, clock, t, value, dist), -1)
        self.assertEqual(filter._records[7].hit_frames, 2)
        self.assertAlmostEqual(filter._records[7].weighted_time, 0.2)
        self.assertEqual(feed(filter, clock, 0.51, 7), -1)
        self.assertAlmostEqual(filter._records[7].weighted_time, 0.2)
        self.assertEqual(feed(filter, clock, 1, -1), -1)
        self.assertTrue(filter.IsIdle())

    def TestDistinctHalfSecondPlaysPreemptWithoutLostEvidence(self):
        for fps in (20, 30, 50, 60):
            with self.subTest(fps=fps):
                filter, clock = make_filter(CARD_PLAYED_PROFILE)
                events = []
                for index in range(int(1.5 * fps)):
                    t = index / fps
                    card = 10 + int(t / 0.5)
                    result = feed(filter, clock, t, card)
                    if result != -1:
                        events.append((t, result))
                self.assertEqual([value for _, value in events], [10, 11, 12])
                for index, (t, _) in enumerate(events):
                    self.assertLessEqual(t - index * 0.5, 0.40)

    def TestDistinctPreemptionCanConfirmBeforeLeaveTime(self):
        filter, clock = make_filter(CARD_PLAYED_PROFILE, leave_time=0.75)
        for index in range(25):
            feed(filter, clock, index * 0.02, 7)
        self.assertEqual(filter.value, 7)
        results = [feed(filter, clock, 0.50 + index * 0.02, 8) for index in range(20)]
        self.assertEqual(results.count(8), 1)
        self.assertEqual(filter.value, 8)
        self.assertFalse(filter.PrevSignalHasLeft())

    def TestNonPreemptingProfileDiscardsFadeOutCandidates(self):
        filter, clock = make_filter()
        for index in range(26):
            feed(filter, clock, index * 0.02, 7)
        for index in range(1, 14):
            self.assertEqual(feed(filter, clock, 0.5 + index * 0.02, 8), -1)
            self.assertFalse(filter.HasPendingCandidate())
        self.assertTrue(filter.PrevSignalHasLeft())
        self.assertTrue(filter.IsIdle())
        self.assertEqual(feed(filter, clock, 0.78, 8), -1)
        self.assertEqual(filter._records[8].hit_frames, 1)

    def TestReturningHeldValueClearsReplacementAndRestartsLeave(self):
        filter, clock = make_filter(CARD_PLAYED_PROFILE)
        for index in range(25):
            feed(filter, clock, index * 0.02, 7)
        self.assertEqual(feed(filter, clock, 0.50, 8), -1)
        self.assertTrue(filter.HasPendingCandidate())
        self.assertEqual(feed(filter, clock, 0.52, 7), -1)
        self.assertFalse(filter.HasPendingCandidate())
        self.assertEqual(filter._leave_elapsed, 0)
        for index in range(1, 8):
            self.assertEqual(feed(filter, clock, 0.52 + index * 0.02, -1), -1)
            self.assertFalse(filter.PrevSignalHasLeft())
        feed(filter, clock, 0.68, -1)
        self.assertTrue(filter.PrevSignalHasLeft())

    def TestFallbackConfirmsFourOrdinaryFramesAtFiveHertzWithJitter(self):
        for times in ((0, 0.2, 0.4, 0.6), (0, 0.201, 0.411, 0.651), (0, 0.24, 0.441, 0.662)):
            with self.subTest(times=times):
                filter, clock = make_filter(CHAR_IN_GAME_FALLBACK_PROFILE)
                results = [feed(filter, clock, t, 7, quality=1.0) for t in times]
                self.assertEqual(results, [-1, -1, -1, 7])
                self.assertAlmostEqual(times[-1] + 0.02, 0.62, delta=0.07)

    def TestPredicatesTrackPendingHoldAndExpiry(self):
        filter, clock = make_filter()
        self.assertTrue(filter.IsIdle())
        self.assertTrue(filter.PrevSignalHasLeft())
        self.assertFalse(filter.HasPendingCandidate())
        feed(filter, clock, 0, 7)
        self.assertFalse(filter.IsIdle())
        self.assertTrue(filter.PrevSignalHasLeft())
        self.assertTrue(filter.HasPendingCandidate())
        feed(filter, clock, 1.01, -1)
        self.assertTrue(filter.IsIdle())
        self.assertFalse(filter.HasPendingCandidate())
        for index in range(30):
            feed(filter, clock, 1.03 + index * 0.02, 7)
        self.assertFalse(filter.IsIdle())
        self.assertFalse(filter.PrevSignalHasLeft())
        self.assertFalse(filter.HasPendingCandidate())
        filter.Reset()
        self.assertTrue(filter.IsIdle())
        self.assertTrue(filter.PrevSignalHasLeft())

    def TestQualityOverrideAndMinimumFrames(self):
        filter, clock = make_filter(confirm_time=0.04, min_frames=3)
        self.assertEqual(feed(filter, clock, 0, 7, 0, quality=2.0), -1)
        self.assertEqual(feed(filter, clock, 0, 7, 0, quality=2.0), -1)
        self.assertEqual(feed(filter, clock, 0.02, 7, 0, quality=2.0), 7)
        filter, clock = make_filter()
        feed(filter, clock, 0, 7, 0, quality=1.0)
        self.assertAlmostEqual(filter._records[7].weighted_time, 0.02)
        filter.ctx.cfg.strict_threshold = 1
        feed(filter, clock, 0.02, 7, 10)
        self.assertAlmostEqual(filter._records[7].weighted_time, 0.04)

    def TestWeightedMajorityMustBeStrictlyGreaterThanHalf(self):
        filter, clock = make_filter(confirm_time=0.3, min_frames=3, nominal_dt=0.1)
        for index, value in enumerate((7, 8, 7, 8, 7)):
            quality = 0 if index == 4 else 1.5
            self.assertEqual(feed(filter, clock, index * 0.1, value, quality=quality), -1)
        self.assertAlmostEqual(filter._records[7].weighted_time, 0.3)
        self.assertAlmostEqual(filter._records[8].weighted_time, 0.3)
        self.assertEqual(feed(filter, clock, 0.5, 8), 8)

    def TestLegacyFrameArgumentsMapAndExplicitTimesTakePrecedence(self):
        clock = VirtualClock()
        ctx = SimpleNamespace(clock=clock, cfg=SimpleNamespace(strict_threshold=19))
        filter = StreamFilter(-1, 40, 15, 10, 10, ctx)
        self.assertEqual((filter.window_time, filter.confirm_time, filter.leave_time, filter.min_frames),
                         (0.8, 0.3, 0.2, 10))
        filter = StreamFilter(-1, window_size=40, valid_count=15, cooldown=10, window_min_count=10,
                              ctx=ctx, **FAST_PROFILE)
        self.assertEqual((filter.window_time, filter.confirm_time, filter.leave_time, filter.min_frames),
                         (0.4, 0.10, 0.15, 2))

    def TestInvalidTimeAndFrameSettingsFailClearly(self):
        for settings in ({"window_time": 0}, {"confirm_time": -1}, {"max_dt": float("nan")},
                         {"strict_weight": 0}, {"leave_time": -1}, {"min_frames": 1}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                make_filter(**settings)


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
