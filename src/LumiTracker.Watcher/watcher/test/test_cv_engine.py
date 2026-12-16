"""Masked Lab recognition gates, batching, and cluster safety."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "src/LumiTracker.Watcher"))

from watcher.cv.recognition import CardRecognizer, PreparedTemplate, RecognitionResult, extract_l1, extract_l2, extract_search, safe_mask, score_l2, score_patch
from watcher.enums import EGameEvent
from watcher.cv.feature import ActionCardHandler, CharacterCardHandler, CropBox


def make_art(seed=1):
    rng = np.random.default_rng(seed)
    art = rng.integers(0, 256, (216, 144, 3), dtype=np.uint8)
    art = cv2.GaussianBlur(art, (11, 11), 0)
    for _ in range(12):
        center = tuple(rng.integers([0, 0], [144, 216]).tolist())
        color = tuple(rng.integers(0, 256, 3).tolist())
        cv2.circle(art, center, int(rng.integers(8, 35)), color, -1)
    return art


def make_recognizer(images, clusters=None, extras=None, tone_pairs=None, **config):
    extras = [] if extras is None else extras
    cv_meta = {"confusable_clusters": {} if clusters is None else clusters}
    if tone_pairs is not None:
        cv_meta["tone_pairs"] = tone_pairs
    data = {"actions": [{"cost": [index % 4]} for index in range(len(images) - len(extras))],
            "characters": [], "extras": extras, "cv_meta": cv_meta}
    templates = {"action_l1": np.stack([extract_l1(image) for image in images]),
                 "action_l2": np.stack([extract_l2(image) for image in images])}
    return CardRecognizer(data, templates, SimpleNamespace(**config))


class CvEngineTests(unittest.TestCase):
    def TestZeroEnergyAndNanRejectBeforeSearch(self):
        engine = make_recognizer([make_art()])
        for image in (np.zeros((216, 144, 3), np.uint8),
                      np.full((216, 144, 3), 128, np.uint8),
                      np.full((216, 144, 3), np.nan, np.float32), None):
            with patch.object(engine, "_Recognize", side_effect=AssertionError("Search on invalid vector")):
                result = engine.RecognizeBatch([image], ["action"])[0]
            self.assertEqual(result.card_id, -1)
            self.assertTrue(np.isfinite(result.distance))

    def TestDescriptorKindsHaveFiniteUnitVectors(self):
        for kind, dimension in (("action", 1044), ("char", 1092), ("char_ingame", 774)):
            vector = extract_l1(make_art(), kind)
            self.assertEqual(vector.shape, (dimension,))
            self.assertEqual(vector.dtype, np.float32)
            self.assertAlmostEqual(float(np.linalg.norm(vector)), 1.0, places=5)
            self.assertEqual(extract_l2(make_art(), kind).shape, (72, 48, 3))

    def TestFlatBlocksNeverGetPerfectLuminance(self):
        template = extract_l2(make_art())
        query = np.full((80, 56, 3), (100, 128, 128), np.uint8)
        score, _, _ = score_l2(query, template)
        self.assertTrue(np.isfinite(score))
        self.assertLess(score, 0.5)
        flat = np.full((72, 48, 3), (100, 160, 150), np.uint8)
        self.assertEqual(score_l2(flat, flat)[0], -1.0)
        self.assertLess(score_patch(flat, flat, [10, 20, 20, 30]), 0.41)

    def TestAlignmentExcludesOverlaysAcrossAllShifts(self):
        rng = np.random.default_rng(5)
        for kind in ("action", "char", "char_ingame"):
            template = extract_l2(make_art(), kind)
            valid = safe_mask(kind)
            for dx, dy in ((0, 0), (-4, -4), (4, 4), (-4, 4), (4, -4)):
                search = np.pad(template, ((4, 4), (4, 4), (0, 0)), mode="edge")
                search[4 + dy:76 + dy, 4 + dx:52 + dx] = template
                baseline = score_l2(search, template, kind)
                altered = search.copy()
                query_valid = np.pad(valid, 4, constant_values=False)
                altered[~query_valid] = rng.integers(0, 256, (int((~query_valid).sum()), 3), dtype=np.uint8)
                observed = score_l2(altered, template, kind)
                self.assertEqual(observed[2], baseline[2], (kind, dx, dy))
                self.assertAlmostEqual(observed[0], baseline[0], places=6)

    def TestGoldenBorderAndLocalizedShimmerRemainRecognizable(self):
        images = [make_art(seed) for seed in range(1, 8)]
        engine = make_recognizer(images)
        golden = images[0].copy()
        golden[:14] = (0, 220, 255)
        golden[-15:] = (0, 220, 255)
        golden[:, :12] = (0, 220, 255)
        golden[:, -12:] = (0, 220, 255)
        cv2.line(golden, (45, 90), (60, 110), (255, 255, 255), 4)
        result = engine.RecognizeBatch([golden], ["action"])[0]
        self.assertEqual(result.card_id, 0, result.details)
        self.assertGreater(result.quality, 0)
        self.assertEqual(result.distance, round((1 - result.details["l2"]) * 100, 2))

    def TestNoiseAndColoredFlatBackgroundReject(self):
        engine = make_recognizer([make_art(seed) for seed in range(1, 8)])
        rng = np.random.default_rng(3)
        images = [rng.integers(0, 256, (216, 144, 3), dtype=np.uint8),
                  np.full((216, 144, 3), (20, 80, 220), np.uint8)]
        self.assertEqual([r.card_id for r in engine.RecognizeBatch(images, ["action"] * 2)], [-1, -1])

    def TestBoundedScaleRetryNormalizesEnlargedArt(self):
        images = [make_art(seed) for seed in range(2, 9)]
        engine = make_recognizer(images)
        transform = cv2.getRotationMatrix2D((72, 107), 0, 1.20)
        enlarged = cv2.warpAffine(images[0], transform, (144, 216), borderMode=cv2.BORDER_REPLICATE)
        similarities = engine.templates["action_l1"] @ extract_l1(enlarged)
        original = engine._Recognize(enlarged, "action", similarities, None, None)
        result = engine.RecognizeBatch([enlarged], ["action"])[0]
        self.assertEqual(original.card_id, -1)
        self.assertEqual(result.card_id, 0, result.details)
        self.assertEqual(result.details["scale"], 1.20)
        self.assertGreaterEqual(result.details["l2"], engine.l2_threshold)
        self.assertGreaterEqual(result.details["margin"], engine.margin_min)
        self.assertGreaterEqual(original.details["l1"], 0.62)
        self.assertGreaterEqual(original.details["l2"], 0.50)

        images = [make_art(seed) for seed in range(1, 8)]
        engine = make_recognizer(images)
        enlarged = cv2.warpAffine(images[0], transform, (144, 216), borderMode=cv2.BORDER_REPLICATE)
        with patch.object(engine, "_ScaledTemplate", side_effect=AssertionError("Retry below the L2 gate")):
            rejected = engine.RecognizeBatch([enlarged], ["action"])[0]
        self.assertEqual(rejected.card_id, -1)
        self.assertLess(rejected.details["l2"], 0.50)

    def TestScaledMaskPreservesOverlayAndNegativeRejection(self):
        engine = make_recognizer([make_art(seed) for seed in range(1, 8)])
        template, mask = engine._ScaledTemplate(0, 1.20)
        search = np.pad(template, ((4, 4), (4, 4), (0, 0)), mode="edge")
        valid = np.pad(safe_mask("action"), 4, constant_values=False)
        altered = search.copy()
        altered[~valid] = np.random.default_rng(22).integers(0, 256, (int((~valid).sum()), 3), dtype=np.uint8)
        baseline = score_l2(search, template, template_mask=mask)
        observed = score_l2(altered, template, template_mask=mask)
        self.assertEqual(baseline[2], observed[2])
        self.assertAlmostEqual(baseline[0], observed[0], places=6)
        rng = np.random.default_rng(17)
        for _ in range(10):
            noise = rng.integers(0, 256, (216, 144, 3), dtype=np.uint8)
            similarities = engine.templates["action_l1"] @ extract_l1(noise)
            self.assertEqual(engine._Recognize(noise, "action", similarities, None, None, scale=1.20).card_id, -1)

    def TestPreparedTemplateAlwaysScoresFreshQueryPixels(self):
        template = extract_l2(make_art(1))
        prepared = PreparedTemplate(template, "action")
        for seed in (1, 2, 1, 3):
            search = extract_search(make_art(seed))
            reference = score_l2(search, template)
            cached = score_l2(search, template, prepared=prepared)
            self.assertEqual(reference[2], cached[2])
            self.assertAlmostEqual(reference[0], cached[0], places=6)
            if seed == 1:
                self.assertGreater(cached[0], .90)
            else:
                self.assertLess(cached[0], .72)

    def TestSingleAndHomogeneousBatchHaveIdenticalRecognition(self):
        images = [make_art(seed) for seed in range(1, 8)]
        engine = make_recognizer(images)
        single = [engine.RecognizeBatch([image], ["action"])[0] for image in images[:3]]
        batch = engine.RecognizeBatch(images[:3], ["action"] * 3)
        for one, many in zip(single, batch):
            self.assertEqual((one.card_id, one.distance, one.quality),
                             (many.card_id, many.distance, many.quality))
            self.assertAlmostEqual(one.details["l1"], many.details["l1"], places=5)

    def TestScaledTemplateCannotInterpolateExcludedOverlayPixels(self):
        first = make_recognizer([make_art(1)])
        second = make_recognizer([make_art(1)])
        mask = safe_mask("action")
        second.templates["action_l2"][0][~mask] = (255, 0, 255)
        original, valid = first._ScaledTemplate(0, 1.20)
        altered, other_valid = second._ScaledTemplate(0, 1.20)
        np.testing.assert_array_equal(valid, other_valid)
        np.testing.assert_array_equal(original[valid], altered[valid])

    def TestMoreThanFiveSiblingsCompleteBeforeRanking(self):
        images = [make_art(seed) for seed in range(1, 8)]
        clusters = {"0": {"members": list(range(7)), "patches": [[20, 30, 30, 40]]}}
        engine = make_recognizer(images, clusters)
        similarities = np.array([1, .99, .98, .97, .96, .95, .94])
        for index, template in enumerate(engine.templates["action_l2"]):
            template[0, 0, 0] = index
        seen = []

        def fake_l2(search, template, kind, *args):
            index = int(template[0, 0, 0])
            seen.append(index)
            return .90 - index * .005, template, (0, 0)

        def fake_patch(aligned, template, bounds, mask):
            return .99 if template[0, 0, 0] == 6 else .80

        with patch("watcher.cv.recognition.score_l2_batch", side_effect=lambda search, templates, kind, *args: [fake_l2(search, template, kind) for template in templates]), patch("watcher.cv.recognition.score_patch", side_effect=fake_patch):
            result = engine._Recognize(images[0], "action", similarities, None, None)
        self.assertEqual(set(seen), set(range(7)))
        self.assertEqual(result.card_id, 6)
        self.assertEqual(len(result.details["candidates"]), 7)

    def TestWinningPatchCannotBypassItsAbsoluteL2Gate(self):
        images = [make_art(1), make_art(2)]
        clusters = {"0": {"members": [0, 1], "patches": [[20, 30, 30, 40]]}}
        engine = make_recognizer(images, clusters)
        engine.templates["action_l2"][0, 0, 0, 0] = 0
        engine.templates["action_l2"][1, 0, 0, 0] = 1
        with patch("watcher.cv.recognition.score_l2_batch", side_effect=lambda search, templates, kind, *args: [(.9 if template[0, 0, 0] == 0 else .6, template, (0, 0)) for template in templates]), patch("watcher.cv.recognition.score_patch", side_effect=lambda aligned, template, bounds, mask: .1 if template[0, 0, 0] == 0 else 1.0):
            result = engine._Recognize(images[0], "action", np.array([1, .99]), None, None)
        self.assertEqual(result.card_id, -1)
        self.assertEqual(result.details["reason"], "l2_gate")

    def TestCostIsOnlySmallAmbiguousSiblingBonus(self):
        images = [make_art(1), make_art(2)]
        clusters = {"0": {"members": [0, 1], "patches": [[20, 30, 30, 40]]}}
        engine = make_recognizer(images, clusters, cv_cluster_margin=.015)
        with patch("watcher.cv.recognition.score_l2_batch", side_effect=lambda search, templates, kind, *args: [(.90, template, (0, 0)) for template in templates]), patch("watcher.cv.recognition.score_patch", return_value=.90):
            ambiguous = engine._Recognize(images[0], "action", np.array([1, .99]), None, None)
            result = engine._Recognize(images[0], "action", np.array([1, .99]), None, 1)
        self.assertEqual(ambiguous.card_id, -1)
        self.assertEqual(result.card_id, 1)
        self.assertAlmostEqual(result.details["margin"], .02)

    def TestArcaneTemplatesRequireCorrectSide(self):
        images = [make_art(1), make_art(2), make_art(3)]
        engine = make_recognizer(images, extras=[0, 0])
        self.assertEqual(engine._CanonicalId(1, "action", EGameEvent.MyPlayed), 0)
        self.assertEqual(engine._CanonicalId(1, "action", EGameEvent.OpPlayed), -1)
        self.assertEqual(engine._CanonicalId(2, "action", EGameEvent.OpPlayed), 0)
        self.assertEqual(engine._CanonicalId(2, "action", None), -1)

    def TestBatchPreservesObserverAndAlignedResults(self):
        observer_calls = []
        ctx = SimpleNamespace(cfg=SimpleNamespace(), observer=SimpleNamespace(OnCardUpdated=lambda *args: observer_calls.append(args)))
        handlers = [ActionCardHandler(ctx=ctx), CharacterCardHandler(ctx=ctx, kind="char_ingame")]
        for handler in handlers:
            handler.OnResize(CropBox(0, 0, 144, 216))
        captured = []

        def recognize(images, kinds, events, costs):
            captured.append((images, kinds, events, costs))
            return [RecognitionResult(7, 3.0, 1.25, {"l2": .97}), RecognitionResult(-1, 100.0, 0.0, {})]

        result = ActionCardHandler.UpdateBatch(handlers, make_art(), SimpleNamespace(RecognizeCards=recognize), [2, None])
        self.assertEqual(result, [(7, 3.0, {"l2": .97}), (-1, 100.0, {})])
        self.assertEqual(captured[0][1], ["action", "char_ingame"])
        self.assertEqual(len(observer_calls), 2)
        self.assertEqual([handler.quality for handler in handlers], [1.25, 0.0])

    def TestSelfReferencedTonePairResolvesRecolorUnderIlluminationAndShimmer(self):
        # Build two structurally identical cards differing only in middle-band luminance/saturation.
        base = np.full((216, 144, 3), (120, 120, 120), dtype=np.uint8)
        yy, xx = np.mgrid[:216, :144].astype(np.float32)
        wave = (np.sin(xx / 7.0) * 18.0 + np.cos(yy / 9.0) * 18.0)
        for c in range(3):
            base[:, :, c] = np.clip(115 + wave, 30, 230).astype(np.uint8)
        dark_blue = base.copy()
        light_blue = base.copy()
        dark_blue[52:144, 16:128] = np.clip(
            np.stack((195 + wave[52:144, 16:128], 125 + wave[52:144, 16:128], 65 + wave[52:144, 16:128]), axis=2),
            0, 255).astype(np.uint8)
        light_blue[52:144, 16:128] = np.clip(
            np.stack((235 + wave[52:144, 16:128], 195 + wave[52:144, 16:128], 145 + wave[52:144, 16:128]), axis=2),
            0, 255).astype(np.uint8)
        clusters = {"0": {"members": [0, 1], "patches": [[18, 24, 28, 34], [20, 38, 30, 48]]}}
        tone_pairs = [{"pair": [0, 1],
                       "ref_blocks": [1, 2, 16, 17, 18, 19, 20, 21, 22, 23],
                       "act_blocks": [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]}]
        engine = make_recognizer([dark_blue, light_blue], clusters=clusters, tone_pairs=tone_pairs)
        for expected, card in ((0, dark_blue), (1, light_blue)):
            bright = np.clip(card.astype(np.float32) * 1.15 + 10, 0, 255).astype(np.uint8)
            warm = card.astype(np.float32)
            warm[:, :, 0] *= 0.85
            warm[:, :, 2] = np.clip(warm[:, :, 2] * 1.06, 0, 255)
            warm = np.clip(warm, 0, 255).astype(np.uint8)
            shimmer = card.copy()
            shimmer[70:100, 16:128] = np.clip(shimmer[70:100, 16:128].astype(np.float32) * 0.45 + np.array([150, 225, 255]) * 0.55, 0, 255).astype(np.uint8)
            for probe in (card, bright, warm, shimmer):
                res = engine.RecognizeBatch([probe], ["action"])[0]
                self.assertEqual(res.card_id, expected)
                self.assertGreater(res.details["margin"], 0.04)


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
