"""Offline generation against isolated synthetic source art and CSV fixtures."""

import csv
import hashlib
import importlib.util
import json
import os
import struct
import subprocess
import sys
import unittest
import zipfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import cv2
import numpy as np
from watcher.db import CardDatabase
from watcher.enums import ECostType
from watcher.cv.image_io import LoadImage, SaveImage
from pipeline.test_pipeline import workspace

spec = importlib.util.spec_from_file_location("build_database", REPO / "cicd/card_studio/build_database.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


SYNTHETIC_TEXT_SPECS = {
    "groups": {
        "game_start": {"threshold": 0.76, "texts": ["VS"]},
        "game_over_win": {"threshold": 0.72, "chroma": "warm", "texts": ["Victory", "Winner", "Triumph"]},
        "game_over_lose": {"threshold": 0.72, "chroma": "cool", "texts": ["Defeat", "Failure", "Loss"]},
        "round": {"threshold": 0.72, "texts": ["Round", "Turn", "Cycle"]},
        "phase_action": {"threshold": 0.72, "texts": ["Action Phase", "Play Phase", "Move Phase"]},
    }
}
SYNTHETIC_SVGS = {
    "history": '<svg viewBox="0 0 24 24"><rect width="24" height="24" fill="#101010"/><circle cx="12" cy="12" r="8" fill="#f0ead6"/><path d="M12 7 L12 12 L16 14" stroke="#222" stroke-width="2" fill="none"/></svg>',
    "tuning_chevron": '<svg viewBox="0 0 24 24"><rect width="24" height="24" fill="#3a3022"/><polyline points="4,5 11,12 4,19" stroke="#f5f0dc" stroke-width="3" fill="none"/><polyline points="12,5 19,12 12,19" stroke="#f5f0dc" stroke-width="3" fill="none"/></svg>',
    "my_turn": '<svg viewBox="0 0 24 24"><rect width="24" height="24" fill="#dfa93b"/><polygon points="5,4 19,4 12,12" fill="#6e4812"/><polygon points="5,20 19,20 12,12" fill="#6e4812"/></svg>',
    "op_turn": '<svg viewBox="0 0 24 24"><rect width="24" height="24" fill="#75573c"/><polygon points="5,4 19,4 12,12" fill="#5d99eb"/><polygon points="5,20 19,20 12,12" fill="#5d99eb"/></svg>',
}


def find_system_font():
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    candidates = []
    if windir:
        fonts_dir = Path(windir) / "Fonts"
        candidates.extend(fonts_dir / name for name in ("arial.ttf", "segoeui.ttf", "tahoma.ttf", "calibri.ttf"))
    candidates.extend([
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/Helvetica.ttc"),
    ])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("No portable system TrueType font found for synthetic control tests")


def write_synthetic_controls(cards_root, font_path=None):
    controls = Path(cards_root) / "controls"
    icons = controls / "icons"
    icons.mkdir(parents=True, exist_ok=True)
    (controls / "text_specs.json").write_text(json.dumps(SYNTHETIC_TEXT_SPECS), encoding="utf-8")
    for name, body in SYNTHETIC_SVGS.items():
        (icons / (name + ".svg")).write_text(body, encoding="utf-8")
    (controls / "font.local.json").write_text(
        json.dumps({"font_path": str(find_system_font() if font_path is None else font_path)}), encoding="utf-8")


def make_fixture(root):
    for directory in ("generated", "actions/tokens", "actions/extras", "characters", "controls", "digits", "avatars", "costs"):
        (root / directory).mkdir(parents=True)
    rng = np.random.RandomState(42)
    image = rng.randint(0, 256, (720, 420, 4), dtype=np.uint8)
    rows = []
    for index, card_type in enumerate(("Talent", "Artifact", "ArcaneLegend")):
        row = dict(id=index, snapshot_top=250, element="Same", cost="1", type=card_type)
        row.update({"zh-HANS": "card" + str(index), "en-US": "Action " + chr(65 + index), "ja-JP": "card" + str(index)})
        rows.append(row)
        SaveImage(image, root / "actions" / ("action_{}_{}.png".format(index, row["zh-HANS"])))
    write_csv(root / "generated/actions.csv", list(rows[0]), rows)
    token = {**rows[0], "id": 0, "en-US": "Token A"}
    write_csv(root / "generated/tokens.csv", list(token), [token])
    SaveImage(image, root / "actions/tokens/token_0_card0.png")
    SaveImage(image, root / "actions/extras/extra_0_action_0.png")
    character = {"id": 0, "element": "Cryo", "is_monster": 0, "talent_id": "0", "zh-HANS": "character",
                 "en-US": "Character A", "ja-JP": "character", "zh-HANS_short": "char", "en-US_short": "char", "ja-JP_short": "char"}
    write_csv(root / "generated/characters.csv", list(character), [character])
    SaveImage(image, root / "characters/character_0_character.png")
    SaveImage(image[:100, :100], root / "avatars/avatar_0_character.png")
    shares = [{"share_id": index + 1, "internal_id": index, "is_character": 0} for index in range(3)]
    shares.append({"share_id": 4, "internal_id": 0, "is_character": 1})
    write_csv(root / "generated/share_code.csv", list(shares[0]), shares)
    write_csv(root / "generated/artifacts.csv", ["internal_id"], [{"internal_id": 1}])
    write_synthetic_controls(root)
    for name in ECostType.__members__:
        SaveImage(image[:20, :20], root / "costs" / (name + ".png"))
    SaveImage(image[:20, :20], root / "empty.png")


def fingerprints(paths):
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


class DatabaseBuilderTests(unittest.TestCase):
    def TestColdIsolatedBuildsAreByteForByteRepeatable(self):
        with workspace() as root:
            cards = root / "input"
            make_fixture(cards)
            manifests = []
            for name in ("first", "second"):
                output = root / name
                result = subprocess.run(
                    [sys.executable, "-E", "-B", str(REPO / "cicd/card_studio/build_database.py"),
                     "--cards-dir", str(cards), "--assets-dir", str(output / "assets"),
                     "--repo-root", str(output / "repo")],
                    cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                database = output / "assets/database"
                manifests.append({path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                  for path in database.iterdir() if path.is_file()})
                self.assertFalse((output / "assets/images").exists())
            self.assertEqual(set(manifests[0]), {"db.json", "templates.npz"})
            self.assertEqual(manifests[0], manifests[1])
            with zipfile.ZipFile(database / "templates.npz") as archive:
                self.assertEqual(archive.namelist(), sorted(archive.namelist()))
                for entry in archive.infolist():
                    self.assertEqual(entry.date_time, (1980, 1, 1, 0, 0, 0))
                    self.assertEqual(entry.compress_type, zipfile.ZIP_DEFLATED)
                    self.assertEqual(entry.external_attr >> 16, 0o100644)

    def TestClusterMiningCoversMinorSiblingVariation(self):
        layer1 = np.ones((4, 3), np.float32) / np.sqrt(3.0)
        templates = np.full((4, 72, 48, 3), [100, 128, 128], np.uint8)
        templates[1, 52:62, 33:43, 1:] = 173
        templates[2, 25:35, 15:25, 1:] = 178
        templates[3, 25:35, 15:25, 1:] = 78
        clusters = builder.mine_confusable_clusters(layer1, templates)
        self.assertEqual(clusters["0"]["members"], [0, 1, 2, 3])
        patches = clusters["0"]["patches"]
        self.assertEqual(len(patches), 2)
        self.assertTrue(any(x0 <= 38 < x1 and y0 <= 57 < y1 for x0, y0, x1, y1 in patches))
        first, second = patches
        self.assertTrue(first[2] <= second[0] or second[2] <= first[0]
                        or first[3] <= second[1] or second[3] <= first[1])

    def TestTonePairMiningSelectsOnlyStructuralRecolorTwins(self):
        yy, xx = np.mgrid[:72, :48].astype(np.float32)
        wave = (np.sin(xx / 3.0) * 18.0 + np.cos(yy / 4.0) * 18.0)
        base = np.zeros((72, 48, 3), dtype=np.uint8)
        base[:, :, 0] = np.clip(120 + wave, 20, 235).astype(np.uint8)
        base[:, :, 1] = 124
        base[:, :, 2] = 122
        twin_a = base.copy()
        twin_b = base.copy()
        twin_a[12:48, :, 0] = np.clip(135 + wave[12:48, :], 20, 240).astype(np.uint8)
        twin_a[12:48, :, 2] = 92
        twin_b[12:48, :, 0] = np.clip(165 + wave[12:48, :], 20, 240).astype(np.uint8)
        twin_b[12:48, :, 2] = 112
        # Third member has distinct structure in the patch region and must NOT enter tone_pairs.
        other = twin_a.copy()
        other[20:44, 12:36, 0] = np.clip(135 - wave[20:44, 12:36], 20, 240).astype(np.uint8)
        other[20:44, 12:36, 1] = 165
        layer2 = np.stack([twin_a, twin_b, other])
        clusters = {"0": {"members": [0, 1, 2], "patches": [[14, 24, 24, 34], [24, 34, 34, 44]]}}
        tone_pairs = builder.mine_tone_pairs(clusters, layer2)
        self.assertEqual(len(tone_pairs), 1)
        self.assertEqual(tone_pairs[0]["pair"], [0, 1])
        self.assertGreaterEqual(len(tone_pairs[0]["ref_blocks"]), 4)
        self.assertGreaterEqual(len(tone_pairs[0]["act_blocks"]), 6)

    def AssertIndexedPng(self, encoded, size):
        self.assertEqual(encoded[:8], b'\x89PNG\r\n\x1a\n')
        chunks = {}
        offset = 8
        while offset < len(encoded):
            length = struct.unpack_from('>I', encoded, offset)[0]
            kind = encoded[offset + 4:offset + 8]
            data = encoded[offset + 8:offset + 8 + length]
            crc = struct.unpack_from('>I', encoded, offset + 8 + length)[0]
            self.assertEqual(crc, zlib.crc32(kind + data) & 0xffffffff)
            chunks[kind] = data
            offset += length + 12
        self.assertEqual(offset, len(encoded))
        self.assertEqual(list(chunks), [b'IHDR', b'PLTE', b'tRNS', b'IDAT', b'IEND'])
        self.assertEqual(struct.unpack('>IIBBBBB', chunks[b'IHDR']), (*size, 8, 3, 0, 0, 0))
        self.assertEqual(len(chunks[b'PLTE']) % 3, 0)
        self.assertLessEqual(len(chunks[b'PLTE']), 256 * 3)
        self.assertEqual(len(chunks[b'tRNS']), len(chunks[b'PLTE']) // 3)
        return chunks, cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8), cv2.IMREAD_UNCHANGED)

    def TestAvatarExactPaletteHandlesOneColor256ColorsAndTransparency(self):
        colors = np.zeros((16, 16, 4), dtype=np.uint8)
        colors[:, :, 1] = 75
        colors[:, :, 2] = np.arange(256, dtype=np.uint8).reshape(16, 16)
        colors[:, :, 3] = 255
        transparent = np.full((5, 7, 4), 255, dtype=np.uint8)
        transparent[:, :, 3] = 0
        semi_transparent = np.array([[[255, 0, 0, 255], [0, 0, 255, 128]],
                                     [[0, 255, 0, 1], [255, 255, 255, 0]]], dtype=np.uint8)
        for source in (np.full((3, 4, 4), [3, 5, 7, 99], dtype=np.uint8),
                       colors, transparent, semi_transparent):
            with self.subTest(shape=source.shape):
                before = source.copy()
                chunks, decoded = self.AssertIndexedPng(builder.encode_avatar_png(source),
                                                        (source.shape[1], source.shape[0]))
                expected = source.copy()
                expected[source[:, :, 3] == 0] = 0
                np.testing.assert_array_equal(decoded, expected)
                np.testing.assert_array_equal(source, before)
                if np.any(source[:, :, 3] == 0):
                    self.assertEqual(chunks[b'tRNS'][0], 0)
                    indices = np.frombuffer(zlib.decompress(chunks[b'IDAT']), dtype=np.uint8)
                    indices = indices.reshape(source.shape[0], source.shape[1] + 1)[:, 1:]
                    self.assertTrue(np.all(indices[source[:, :, 3] == 0] == 0))

    def TestAvatarDownsamplingUsesPremultipliedAlpha(self):
        source = np.full((256, 256, 4), 255, dtype=np.uint8)
        source[:, :, 3] = 0
        source[110:112, 254:256] = [[[27, 23, 30, 206], [255, 255, 255, 0]],
                                   [[30, 27, 34, 241], [255, 255, 255, 0]]]
        before = source.copy()
        _, decoded = self.AssertIndexedPng(builder.encode_avatar_png(source), (128, 128))
        np.testing.assert_array_equal(decoded[55, 127], [29, 25, 32, 112])
        self.assertEqual(np.count_nonzero(decoded[:, :, 3]), 1)
        np.testing.assert_array_equal(source, before)

    def TestAvatarQuantizationIsRepeatableAndPreservesTransparentPixels(self):
        source = np.random.RandomState(42).randint(0, 256, (100, 100, 4), dtype=np.uint8)
        source[0, :, 3] = 0
        before = source.copy()
        cv2.setRNGSeed(123)
        first = builder.encode_avatar_png(source)
        cv2.setRNGSeed(456)
        self.assertEqual(first, builder.encode_avatar_png(source))
        chunks, decoded = self.AssertIndexedPng(first, (100, 100))
        self.assertEqual(len(chunks[b'PLTE']), 256 * 3)
        np.testing.assert_array_equal(decoded[source[:, :, 3] == 0], 0)
        self.assertTrue(np.all(decoded[source[:, :, 3] > 0, 3] > 0))
        np.testing.assert_array_equal(source, before)

    def TestIsolatedCliBuildEnumsTemplatesImagesAndNoConfigWrite(self):
        live = [REPO / "assets/config.json", REPO / "src/LumiTracker.Config/Enums.gen.cs",
                REPO / "src/LumiTracker.Watcher/watcher/_enums_gen.py"] + list((REPO / "assets/database").glob("*"))
        before = fingerprints(live)
        with workspace() as root:
            cards, assets, output_repo = root / "input", root / "output-assets", root / "output-repo"
            make_fixture(cards)
            source_before = fingerprints(path for path in cards.rglob('*') if path.is_file())
            assets.mkdir()
            config_path = assets / "config.json"
            config_path.write_text('{"sentinel":true}', encoding="utf-8")
            result = subprocess.run([sys.executable, "-E", "-B", str(REPO / "cicd/card_studio/build_database.py"),
                                     "--cards-dir", str(cards), "--assets-dir", str(assets),
                                     "--repo-root", str(output_repo), "--images"], cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(config_path.read_text(), '{"sentinel":true}')
            self.assertFalse((cards.parent / "src").exists())
            self.assertTrue((output_repo / "src/LumiTracker.Config/Enums.gen.cs").is_file())
            enum_file = output_repo / "src/LumiTracker.Watcher/watcher/_enums_gen.py"
            namespace = {}
            exec(compile(enum_file.read_text(), str(enum_file), "exec"), namespace)
            self.assertEqual(namespace["EActionCard"].NumActions.value, 4)
            self.assertEqual(namespace["EActionCard"].NumSharables.value, 3)
            self.assertEqual(namespace["EActionCard"].NumExtraGoldens.value, 0)
            self.assertEqual(namespace["EActionCard"].NumArcaneLegends.value, 1)
            self.assertEqual(namespace["ECharacterCard"].NumCharacters.value, 1)
            db = CardDatabase(database_dir=assets / "database")
            try:
                db.Load()
                self.assertEqual(db.data["share_to_internal"], [0, 1, 2, 3, -1])
                self.assertEqual(db.data["extras"], [2, 2])
                self.assertEqual(db.data["talent_to_character"], {"0": 0})
                self.assertEqual(db.data["artifacts_order"], {"1": 0})
                self.assertNotIn("game_version", db.data)
                self.assertEqual({key: len(value) for key, value in db.templates.items()},
                                 {"action_l1": 6, "action_l2": 6, "char_l1": 1, "char_ingame_l1": 1,
                                  "char_l2": 1, "history_icon": 24,
                                  "digits_glyphs": 20, "ctrls_strips": 13, "ctrls_meta": 13,
                                  "turn_lab": 2, "tuning_chevron": 24})
                self.assertEqual(db.templates["ctrls_meta"].shape, (13,))
                self.assertTrue(all(not value.flags.writeable for value in db.templates.values()))
            finally:
                db.Close()
            self.assertTrue((assets / "images/snapshots/3.jpg").is_file())
            self.assertTrue((assets / "images/avatars/0.png").is_file())
            self.assertTrue((assets / "images/empty.png").is_file())
            self.assertEqual(len(list((assets / "images/costs").glob("*.png"))), len(ECostType.__members__))
            self.assertEqual(LoadImage(assets / "images/snapshots/3.jpg").shape, (100, 264, 3))
            self.AssertIndexedPng((assets / "images/avatars/0.png").read_bytes(), (100, 100))
            for source in list((cards / "costs").glob('*.png')) + [cards / "empty.png"]:
                self.assertEqual((assets / "images" / source.relative_to(cards)).read_bytes(), source.read_bytes())
            image_before = fingerprints(path for path in (assets / "images").rglob('*') if path.is_file())
            expected_enums = enum_file.read_bytes()
            bootstrap = "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('watcher.database',run_name='__main__')"
            result = subprocess.run([sys.executable, "-E", "-B", "-c", bootstrap,
                                     str(REPO / "src/LumiTracker.Watcher"), "image",
                                     "--cards-dir", str(cards), "--assets-dir", str(assets),
                                     "--repo-root", str(output_repo)], cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(enum_file.read_bytes(), expected_enums)
            self.assertEqual(fingerprints(Path(path) for path in image_before), image_before)
            self.assertEqual(fingerprints(Path(path) for path in source_before), source_before)
            (cards / "metadata.json").write_text(json.dumps({"game_version": "7.2"}), encoding="utf-8")
            result = subprocess.run([sys.executable, "-E", "-B", str(REPO / "cicd/card_studio/build_database.py"),
                                     "--cards-dir", str(cards), "--assets-dir", str(assets),
                                     "--repo-root", str(output_repo)], cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            db_payload = json.loads((assets / "database/db.json").read_text(encoding="utf-8"))
            self.assertEqual(db_payload.get("game_version"), "7.2")
        self.assertEqual(fingerprints(live), before)

    def TestGuardRejectsSharedAndJunctionOutputsBeforeWrites(self):
        with workspace() as root:
            shared = root / "_shared"
            shared.mkdir()
            with self.assertRaises(PermissionError):
                builder.check_write(shared / "database/db.json")
            self.assertEqual(builder.check_write(shared / "db.json", True), shared / "db.json")
            if "_shared" in (REPO / "assets/images").resolve().parts:
                with self.assertRaises(PermissionError):
                    builder.check_write(REPO / "assets/images/empty.png")
            alias = root / "images-alias"
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(shared)], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            try:
                with self.assertRaises(PermissionError):
                    builder.check_write(alias / "snapshots/0.jpg")
                ctx = builder.DatabaseUpdateContext()
                ctx.save_image_assets = True
                generator = builder.DatabaseBuilder(root / "missing-input", alias, root / "repo")
                with self.assertRaises(PermissionError):
                    generator._Update(ctx)
                self.assertEqual(list(shared.iterdir()), [])
                self.assertFalse((root / "repo").exists())
            finally:
                alias.rmdir()

    def TestUnicodeImageIoPreservesChannelsAndFloatBehavior(self):
        with workspace() as root:
            path = root / "\u4e2d\u6587.png"
            source = np.zeros((3, 4, 4), dtype=np.uint8)
            source[:, :, 2] = 200
            source[:, :, 3] = 255
            SaveImage(source, path)
            self.assertTrue(np.array_equal(LoadImage(path), source))
            SaveImage(source, path, remove_alpha=True)
            self.assertTrue(np.array_equal(LoadImage(path), source[:, :, :3]))
            values = np.ones((3, 4), dtype=np.float32)
            SaveImage(values, path)
            self.assertTrue(np.all(values == 255))
            self.assertTrue(np.all(LoadImage(path) == 255))


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
