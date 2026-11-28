"""Offline generation against isolated synthetic source art and CSV fixtures."""

import csv
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import numpy as np
from watcher.db import CardDatabase
from watcher.enums import EAnnType, ECostType, ECtrlType
from watcher.image_io import LoadImage, SaveImage
from pipeline.test_pipeline import workspace

spec = importlib.util.spec_from_file_location("build_database", REPO / "agent/scripts/build_database.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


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
    for index in list(range(ECtrlType.NUM_CTRLS_ANN.value)) + list(range(ECtrlType.CTRL_SINGLE_FIRST.value, ECtrlType.CTRL_SINGLE_LAST.value + 1)):
        SaveImage(image[index:index + 80, :120], root / "controls" / ("control_" + ECtrlType(index).name.lower() + ".png"))
    for index in range(20):
        SaveImage(image[index:index + 80, :80, 0], root / "digits" / (str(index) + ".png"))
    for name in ECostType.__members__:
        SaveImage(image[:20, :20], root / "costs" / (name + ".png"))
    SaveImage(image[:20, :20], root / "empty.png")


def fingerprints(paths):
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


class DatabaseBuilderTests(unittest.TestCase):
    def TestIsolatedCliBuildEnumsIndexesImagesAndNoConfigWrite(self):
        live = [REPO / "assets/config.json", REPO / "src/LumiTracker.Config/Enums.gen.cs",
                REPO / "src/LumiTracker.Watcher/watcher/_enums_gen.py"] + list((REPO / "assets/database").glob("*"))
        before = fingerprints(live)
        with workspace() as root:
            cards, assets, output_repo = root / "input", root / "output-assets", root / "output-repo"
            make_fixture(cards)
            assets.mkdir()
            config_path = assets / "config.json"
            config_path.write_text('{"sentinel":true}', encoding="utf-8")
            result = subprocess.run([sys.executable, "-E", "-B", str(REPO / "agent/scripts/build_database.py"),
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
            self.assertEqual(namespace["EActionCard"].NumExtraGoldens.value, 1)
            self.assertEqual(namespace["EActionCard"].NumArcaneLegends.value, 1)
            self.assertEqual(namespace["ECharacterCard"].NumCharacters.value, 1)
            db = CardDatabase(database_dir=assets / "database")
            try:
                db.Load()
                self.assertEqual(db.data["share_to_internal"], [0, 1, 2, 3, -1])
                self.assertEqual(db.data["extras"], [0, 2, 2])
                self.assertEqual(db.data["talent_to_character"], {"0": 0})
                self.assertEqual(db.data["artifacts_order"], {"1": 0})
                self.assertEqual([ann.get_n_items() for ann in db.anns], [7, 7, 13, 20, 1, 1])
                for ann_type in EAnnType:
                    if ann_type == EAnnType.ANN_COUNT:
                        continue
                    feature = db.GetFeatureById(0, ann_type)
                    ids, distances = db.SearchByFeature(feature, ann_type)
                    self.assertEqual(distances[0], 0)
            finally:
                db.Close()
            self.assertTrue((assets / "images/snapshots/3.jpg").is_file())
            self.assertTrue((assets / "images/avatars/0.png").is_file())
            self.assertTrue((assets / "images/empty.png").is_file())
            self.assertEqual(len(list((assets / "images/costs").glob("*.png"))), len(ECostType.__members__))
            expected_enums = enum_file.read_bytes()
            bootstrap = "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('watcher.database',run_name='__main__')"
            result = subprocess.run([sys.executable, "-E", "-B", "-c", bootstrap,
                                     str(REPO / "src/LumiTracker.Watcher"), "image",
                                     "--cards-dir", str(cards), "--assets-dir", str(assets),
                                     "--repo-root", str(output_repo)], cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(enum_file.read_bytes(), expected_enums)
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
