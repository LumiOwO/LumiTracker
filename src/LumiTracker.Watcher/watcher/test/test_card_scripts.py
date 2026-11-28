"""Offline card script checks using only disposable fixtures under agent/temp."""

import contextlib
import csv
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

REPO = Path(__file__).resolve().parents[4]
SCRIPTS = REPO / "agent/scripts"


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "path", [str(SCRIPTS)] + sys.path):
        spec.loader.exec_module(module)
    return module


updater = load_script("update_cards_db")
fetcher = load_script("fetch_cards_data")


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
            for path in root.rglob("*")}


def file_metadata(root):
    return {str(path.relative_to(root)): (path.stat().st_mode, path.stat().st_mtime_ns)
            for path in root.rglob("*") if path.is_file()}


def make_fixture(cards, updates):
    write_csv(cards / "generated/characters.csv", updater.CHAR_HEADERS,
              [{"id": 0, "zh-HANS": "Existing", "share_id": 1, "talent_id": "0"}])
    write_csv(cards / "generated/actions.csv", updater.ACTION_HEADERS,
              [{"id": 0, "zh-HANS": "Old action", "share_id": 2, "type": "Talent", "snapshot_top": 200}])
    write_csv(cards / "generated/tokens.csv", updater.TOKEN_HEADERS,
              [{"id": 0, "zh-HANS": "Old token", "type": "Token", "snapshot_top": 210}])
    write_csv(cards / "generated/share_code.csv", updater.SHARE_HEADERS,
              [{"share_id": 2, "name": "Old action", "is_character": 0, "internal_id": 0},
               {"share_id": 1, "name": "Existing", "is_character": 1, "internal_id": 0}])
    write_csv(updates / "characters.csv", ["share_id", "zh-HANS", "icon_name", "avatar_name"],
              [{"share_id": 10, "zh-HANS": "NewTen", "icon_name": "char10", "avatar_name": "avatar10"},
               {"share_id": 9, "zh-HANS": "NewNine", "icon_name": "char9", "avatar_name": "avatar9"}])
    write_csv(updates / "actions.csv",
              ["share_id", "zh-HANS", "type", "icon_name", "character_share_id", "snapshot_top"],
              [{"share_id": 13, "zh-HANS": "Artifact", "type": "Artifact", "icon_name": "artifact", "snapshot_top": 321},
               {"share_id": 12, "zh-HANS": "NewTalent", "type": "Talent", "icon_name": "talent12", "character_share_id": 10},
               {"share_id": 11, "zh-HANS": "OldTalent", "type": "Talent", "icon_name": "talent11", "character_share_id": 1}])
    write_csv(updates / "tokens.csv", ["zh-HANS", "type", "icon_name", "snapshot_top"],
              [{"zh-HANS": "TokenA", "type": "Token", "icon_name": "tokenA"},
               {"zh-HANS": "TokenB", "type": "Token", "icon_name": "tokenB", "snapshot_top": 345}])
    (updates / "images").mkdir()
    for name in ("char9", "char10", "avatar9", "avatar10", "artifact", "talent11", "talent12", "tokenA", "tokenB"):
        Image.new("RGBA", (2, 2), (20, 30, 40, 255)).save(updates / "images" / (name + ".png"))
    (cards / "actions").mkdir()
    Image.new("RGB", (1, 1), "red").save(cards / "actions/action_1_OldTalent.png")
    (cards / "sentinel.txt").write_bytes(b"unrelated\r\n")


class CardScriptTests(unittest.TestCase):
    def setUp(self):
        temp_root = REPO / "agent/temp"
        temp_root.mkdir(parents=True, exist_ok=True)
        self.workspace = tempfile.TemporaryDirectory(prefix="card-scripts-", dir=temp_root)
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        self.cards = self.root / "cards"
        self.updates = self.root / "batch"
        make_fixture(self.cards, self.updates)

    def RunUpdater(self, *options, cards=None):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "update_cards_db.py"), "unused-version",
             "--cards-dir", str(cards or self.cards), "--updates-dir", str(self.updates), *options],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})

    def Plan(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return updater.plan_update(self.cards, self.updates)

    def TestDryRunPlansEveryWriteWithoutMutations(self):
        before = snapshot(self.root)
        metadata = file_metadata(self.cards)
        plan = self.Plan()
        result = self.RunUpdater("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(file_metadata(self.cards), metadata)
        self.assertIn("4 CSV edits, 9 PNG writes", result.stdout)
        self.assertIn("WARNING: Artifact card(s) detected", result.stdout)
        self.assertIn("overwrite PNG", result.stdout)
        for write in plan.writes:
            self.assertIn(str(write.destination), result.stdout)

    def TestApplyPreservesIdsCsvFormattingAndImages(self):
        plan = self.Plan()
        old_action_bytes = (self.cards / "generated/actions.csv").read_bytes()
        old_share_bytes = (self.cards / "generated/share_code.csv").read_bytes()
        result = self.RunUpdater()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WARNING: Artifact card(s) detected", result.stdout)
        generated = self.cards / "generated"
        characters = read_csv(generated / "characters.csv")
        self.assertEqual([row["share_id"] for row in characters], ["1", "9", "10"])
        self.assertEqual([row["id"] for row in characters], ["0", "1", "2"])
        self.assertEqual([row["talent_id"] for row in characters], ["0,1", "", "2"])
        actions = read_csv(generated / "actions.csv")
        self.assertEqual([row["share_id"] for row in actions], ["2", "11", "12", "13"])
        self.assertEqual([row["snapshot_top"] for row in actions], ["200", "250", "250", "321"])
        self.assertTrue((generated / "actions.csv").read_bytes().startswith(old_action_bytes))
        tokens = read_csv(generated / "tokens.csv")
        self.assertEqual([row["id"] for row in tokens], ["0", "1", "2"])
        self.assertEqual([row["snapshot_top"] for row in tokens], ["210", "250", "345"])
        shares = read_csv(generated / "share_code.csv")
        self.assertEqual([row["share_id"] for row in shares], ["2", "1", "9", "10", "11", "12", "13"])
        self.assertEqual([row["internal_id"] for row in shares], ["0", "0", "1", "2", "1", "2", "3"])
        self.assertTrue((generated / "share_code.csv").read_bytes().startswith(old_share_bytes))
        for write in plan.writes:
            expected = write.source.read_bytes() if write.source else write.content
            self.assertEqual(write.destination.read_bytes(), expected)
        self.assertTrue((self.cards / "characters/character_1_NewNine.png").is_file())
        self.assertTrue((self.cards / "avatars/avatar_2_NewTen.png").is_file())
        self.assertTrue((self.cards / "actions/tokens/token_2_TokenB.png").is_file())
        for name, fields in (("characters", updater.CHAR_HEADERS), ("actions", updater.ACTION_HEADERS),
                             ("tokens", updater.TOKEN_HEADERS), ("share_code", updater.SHARE_HEADERS)):
            content = (generated / (name + ".csv")).read_bytes()
            self.assertTrue(content.startswith((",".join(fields) + "\r\n").encode("utf-8")))
            self.assertNotIn(b"\n", content.replace(b"\r\n", b""))

    def TestRollbackRestoresOverwrittenAndRemovesNewFilesAndDirectories(self):
        (self.cards / "generated/tokens.csv").unlink()
        before = snapshot(self.root)
        metadata = file_metadata(self.cards)
        plan = self.Plan()
        reached = []

        def fail_before_final_csv(write):
            if write.destination.name == "share_code.csv":
                self.assertTrue((self.cards / "actions/tokens/token_0_TokenA.png").exists())
                self.assertTrue((self.cards / "generated/tokens.csv").exists())
                self.assertNotEqual((self.cards / "generated/characters.csv").read_bytes(), before["cards/generated/characters.csv"])
                self.assertNotEqual((self.cards / "actions/action_1_OldTalent.png").read_bytes(), before["cards/actions/action_1_OldTalent.png"])
                reached.append(True)
                raise RuntimeError("injected after images and CSVs")

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, "injected"):
            updater.apply_planned_writes(plan, on_before_write=fail_before_final_csv)
        self.assertEqual(reached, [True])
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(file_metadata(self.cards), metadata)

    def TestDryRunAndRollbackWithEntirelyNewCardsDirectory(self):
        cards = self.root / "new-parent/new-cards"
        actions = read_csv(self.updates / "actions.csv")
        actions[-1]["character_share_id"] = "9"
        write_csv(self.updates / "actions.csv", list(actions[0]), actions)
        before = snapshot(self.root)
        result = self.RunUpdater("--dry-run", cards=cards)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(snapshot(self.root), before)
        with contextlib.redirect_stdout(io.StringIO()):
            plan = updater.plan_update(cards, self.updates)

        def fail_before_final_csv(write):
            if write.destination.name == "share_code.csv":
                self.assertTrue((cards / "generated/tokens.csv").is_file())
                raise OSError("injected new directory failure")

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(OSError, "new directory"):
            updater.apply_planned_writes(plan, on_before_write=fail_before_final_csv)
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse(cards.parent.exists())

    def TestPartialImageCopyFailureRollsBack(self):
        before = snapshot(self.root)
        plan = self.Plan()
        original = shutil.copy2

        def broken_copy(source, destination):
            if destination.name == "action_1_OldTalent.png":
                destination.write_bytes(b"partial PNG")
                raise OSError("injected image failure")
            return original(source, destination)

        with mock.patch.object(updater.shutil, "copy2", side_effect=broken_copy):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(OSError, "image failure"):
                updater.apply_planned_writes(plan)
        self.assertEqual(snapshot(self.root), before)

    def TestPartialCsvWriteFailureRollsBack(self):
        before = snapshot(self.root)
        original = Path.write_bytes
        failed = []

        def broken_write(path, content):
            if path.name == "share_code.csv" and not failed:
                failed.append(True)
                original(path, b"partial CSV")
                raise OSError("injected CSV failure")
            return original(path, content)

        with mock.patch.object(Path, "write_bytes", broken_write):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(OSError, "CSV failure"):
                updater.apply_planned_writes(self.Plan())
        self.assertEqual(failed, [True])
        self.assertEqual(snapshot(self.root), before)

    def TestInvalidInputsFailBeforeWrites(self):
        cases = [("actions.csv", 0, "share_id", "15"),
                 ("actions.csv", 0, "share_id", "12"),
                 ("actions.csv", 0, "share_id", "invalid"),
                 ("actions.csv", 1, "character_share_id", ""),
                 ("actions.csv", 1, "character_share_id", "999"),
                 ("characters.csv", 0, "zh-HANS", "")]
        for filename, index, field, value in cases:
            with self.subTest(field=field, value=value):
                path = self.updates / filename
                original = path.read_bytes()
                rows = read_csv(path)
                rows[index][field] = value
                write_csv(path, list(rows[0]), rows)
                before = snapshot(self.root)
                result = self.RunUpdater()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(snapshot(self.root), before)
                path.write_bytes(original)
        for payload in (None, b"not a PNG"):
            path = self.updates / "images/char9.png"
            if payload is None:
                path.unlink()
            else:
                path.write_bytes(payload)
            before = snapshot(self.root)
            self.assertNotEqual(self.RunUpdater().returncode, 0)
            self.assertEqual(snapshot(self.root), before)

    def TestNumericExistingShareIdConflict(self):
        path = self.cards / "generated/share_code.csv"
        rows = read_csv(path)
        rows.append({"share_id": "009", "name": "Conflict", "is_character": "0", "internal_id": "7"})
        write_csv(path, updater.SHARE_HEADERS, rows)
        before = snapshot(self.root)
        result = self.RunUpdater()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Duplicate share_id", result.stdout)
        self.assertEqual(snapshot(self.root), before)

    def TestOptionalTokensAndMissingSnapshotColumn(self):
        (self.updates / "tokens.csv").unlink()
        without_tokens = self.Plan()
        write_csv(self.updates / "tokens.csv", ["zh-HANS", "type", "icon_name"], [])
        self.assertEqual(self.Plan(), without_tokens)
        (self.updates / "tokens.csv").unlink()
        actions = read_csv(self.updates / "actions.csv")
        for row in actions:
            del row["snapshot_top"]
        write_csv(self.updates / "actions.csv", list(actions[0]), actions)
        token_before = (self.cards / "generated/tokens.csv").read_bytes()
        self.assertEqual(self.RunUpdater().returncode, 0)
        self.assertEqual((self.cards / "generated/tokens.csv").read_bytes(), token_before)
        self.assertEqual([row["snapshot_top"] for row in read_csv(self.cards / "generated/actions.csv")][1:], ["250"] * 3)

    def Junction(self, alias, target):
        if os.name != "nt":
            self.skipTest("NTFS junction test requires Windows")
        self.assertTrue(alias.parent.resolve().is_relative_to(self.root.resolve()))
        self.assertTrue(target.resolve().is_relative_to(self.root.resolve()))
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(target)], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.addCleanup(alias.rmdir)
        self.assertEqual(alias.resolve(), target.resolve())

    def TestSharedDirectAndJunctionGuardAndExplicitOverride(self):
        shared = self.root / "_ShArEd/cards"
        shared.parent.mkdir()
        shutil.copytree(self.cards, shared)
        alias = self.root / "cards-alias"
        self.Junction(alias, shared)
        for cards in (shared, alias):
            with self.subTest(cards=cards.name):
                before = snapshot(shared)
                result = self.RunUpdater(cards=cards)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--allow-shared-write", result.stderr)
                self.assertEqual(snapshot(shared), before)
                result = self.RunUpdater("--dry-run", cards=cards)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("applying this plan requires --allow-shared-write", result.stdout)
                self.assertEqual(snapshot(shared), before)
        result = self.RunUpdater("--allow-shared-write", cards=alias)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((shared / "actions/tokens/token_1_TokenA.png").exists())

    def TestNestedDestinationJunctionGuardChecksWholePlanBeforeWrites(self):
        target = self.root / "_shared/token-output"
        target.mkdir(parents=True)
        self.Junction(self.cards / "actions/tokens", target)
        before = snapshot(self.root)
        result = self.RunUpdater()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--allow-shared-write", result.stderr)
        self.assertEqual(snapshot(self.root), before)

    def TestFetchOverridesReadSharedInputsAndExportsWithoutNetwork(self):
        shared = self.root / "_shared/input"
        shared.parent.mkdir()
        shutil.copytree(self.cards, shared)
        output = self.root / "fetch-output"
        items = {"1": {"name": "Existing", "type": "Character", "icon": "Char_Existing"},
                 "20": {"name": "New...", "type": "Character", "icon": "Char_New"},
                 "21": {"name": "New action", "type": "Action", "icon": "Action_New"}}

        def fetch_json(url):
            if url.endswith("/gcg"):
                return {"data": {"items": items}}
            return {"data": {"dictionary": {"C1": {"name": "Sub token", "tags": {"GCG_TAG_NON_DISCOVERABLE": True}}}}}

        def download_image(url, destination):
            Image.new("RGB", (1, 1), "blue").save(destination)
            return True

        with mock.patch.object(fetcher, "fetch_json", side_effect=fetch_json), \
                mock.patch.object(fetcher, "download_image", side_effect=download_image) as download, \
                mock.patch.object(fetcher.urllib.request, "urlopen", side_effect=AssertionError("network forbidden")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            before = snapshot(shared)
            fetcher.main(["unused-version", "--cards-dir", str(shared), "--updates-dir", str(output)])
        self.assertEqual(snapshot(shared), before)
        self.assertEqual(download.call_count, 2)
        self.assertEqual(read_csv(output / "characters.csv")[0]["share_id"], "3")
        self.assertEqual(read_csv(output / "actions.csv")[0]["share_id"], "4")
        self.assertEqual(read_csv(output / "tokens.csv")[0]["zh-HANS"], "Sub token")
        self.assertTrue((output / "new_cards_api_data.json").exists())
        self.assertIn("Add avatar images", (output / "TODO-list.md").read_text(encoding="utf-8"))
        self.assertFalse((output / "unused-version").exists())

    def TestFetchRejectsSharedDirectAndJunctionOutputsBeforeMkdirOrNetwork(self):
        target = self.root / "_shared/output"
        target.mkdir(parents=True)
        alias = self.root / "output-alias"
        self.Junction(alias, target)
        with mock.patch.object(fetcher, "fetch_json", return_value={"data": {"items": {}}}) as fetch, \
                mock.patch.object(fetcher, "download_image") as download, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            for output in (target / "batch", alias / "batch"):
                with self.assertRaises(SystemExit) as error:
                    fetcher.main(["v-test", "--cards-dir", str(self.cards), "--updates-dir", str(output)])
                self.assertNotEqual(error.exception.code, 0)
                self.assertEqual(list(target.iterdir()), [])
            fetch.assert_not_called()
            download.assert_not_called()
            fetcher.main(["v-test", "--cards-dir", str(self.cards), "--updates-dir", str(alias / "batch"), "--allow-shared-write"])
            self.assertTrue((target / "batch/images").is_dir())


def load_tests(loader, tests, pattern):
    loader.testMethodPrefix = "Test"
    return loader.loadTestsFromTestCase(CardScriptTests)


if __name__ == "__main__":
    unittest.main(verbosity=2)
