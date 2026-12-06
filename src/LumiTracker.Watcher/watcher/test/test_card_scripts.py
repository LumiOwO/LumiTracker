"""Offline card script checks using only disposable fixtures under agent/temp."""

import contextlib
import csv
import io
import json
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
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from cicd.card_studio import apply as updater
from cicd.card_studio import batch as batch_mod
from cicd.card_studio import cli as cards_cli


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
              [{"id": 0, "zh-HANS": "Existing", "en-US": "Existing Char", "share_id": 1, "talent_id": "0"}])
    write_csv(cards / "generated/actions.csv", updater.ACTION_HEADERS,
              [{"id": 0, "zh-HANS": "Old action", "en-US": "Old Action", "share_id": 2, "type": "Talent", "snapshot_top": 200}])
    write_csv(cards / "generated/tokens.csv", updater.TOKEN_HEADERS,
              [{"id": 0, "zh-HANS": "Old token", "en-US": "Old Token", "type": "Token", "snapshot_top": 210}])
    write_csv(cards / "generated/share_code.csv", updater.SHARE_HEADERS,
              [{"share_id": 2, "name": "Old action", "is_character": 0, "internal_id": 0},
               {"share_id": 1, "name": "Existing", "is_character": 1, "internal_id": 0}])
    write_csv(updates / "characters.csv", ["share_id", "zh-HANS", "en-US", "icon_name", "avatar_name"],
              [{"share_id": 4, "zh-HANS": "NewFour", "en-US": "New Four", "icon_name": "char4", "avatar_name": "avatar4"},
               {"share_id": 3, "zh-HANS": "NewThree", "en-US": "New Three", "icon_name": "char3", "avatar_name": "avatar3"}])
    write_csv(updates / "actions.csv",
              ["share_id", "zh-HANS", "en-US", "type", "icon_name", "character_share_id", "snapshot_top"],
              [{"share_id": 7, "zh-HANS": "Artifact", "en-US": "New Artifact", "type": "Artifact", "icon_name": "artifact", "snapshot_top": 321},
               {"share_id": 6, "zh-HANS": "NewTalent", "en-US": "New Talent", "type": "Talent", "icon_name": "talent6", "character_share_id": 4},
               {"share_id": 5, "zh-HANS": "OldTalent", "en-US": "Old Talent", "type": "Talent", "icon_name": "talent5", "character_share_id": 1}])
    write_csv(updates / "tokens.csv", ["zh-HANS", "en-US", "type", "icon_name", "snapshot_top"],
              [{"zh-HANS": "TokenA", "en-US": "Token Alpha", "type": "Token", "icon_name": "tokenA"},
               {"zh-HANS": "TokenB", "en-US": "Token Beta", "type": "Token", "icon_name": "tokenB", "snapshot_top": 345}])
    (updates / "images").mkdir()
    for name in ("char3", "char4", "avatar3", "avatar4", "artifact", "talent5", "talent6", "tokenA", "tokenB"):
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
        subcmd = "dry-run" if "--dry-run" in options else "apply"
        filtered = [opt for opt in options if opt != "--dry-run"]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(REPO)}
        return subprocess.run(
            [sys.executable, "-B", "-m", "cicd.card_studio.cli", subcmd, "unused-version",
             "--cards-dir", str(cards or self.cards), "--updates-dir", str(self.updates), *filtered],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8", env=env)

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
        self.assertIn("4 data/CSV edits, 9 PNG writes", result.stdout)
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
        self.assertEqual([row["share_id"] for row in characters], ["1", "3", "4"])
        self.assertEqual([row["id"] for row in characters], ["0", "1", "2"])
        self.assertEqual([row["talent_id"] for row in characters], ["0,1", "", "2"])
        actions = read_csv(generated / "actions.csv")
        self.assertEqual([row["share_id"] for row in actions], ["2", "5", "6", "7"])
        self.assertEqual([row["snapshot_top"] for row in actions], ["200", "250", "250", "321"])
        self.assertTrue((generated / "actions.csv").read_bytes().startswith(old_action_bytes))
        tokens = read_csv(generated / "tokens.csv")
        self.assertEqual([row["id"] for row in tokens], ["0", "1", "2"])
        self.assertEqual([row["snapshot_top"] for row in tokens], ["210", "250", "345"])
        shares = read_csv(generated / "share_code.csv")
        self.assertEqual([row["share_id"] for row in shares], ["2", "1", "3", "4", "5", "6", "7"])
        self.assertEqual([row["internal_id"] for row in shares], ["0", "0", "1", "2", "1", "2", "3"])
        self.assertTrue((generated / "share_code.csv").read_bytes().startswith(old_share_bytes))
        for write in plan.writes:
            expected = write.source.read_bytes() if write.source else write.content
            self.assertEqual(write.destination.read_bytes(), expected)
        self.assertTrue((self.cards / "characters/character_1_NewThree.png").is_file())
        self.assertTrue((self.cards / "avatars/avatar_2_NewFour.png").is_file())
        self.assertTrue((self.cards / "actions/tokens/token_2_TokenB.png").is_file())
        self.assertTrue((self.updates / "qq_doc_paste.json").is_file())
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

    def TestCliSnapshotRollbackPreservesDraftAndUnrelatedFiles(self):
        (self.cards / "generated/tokens.csv").unlink()
        batch = {
            "version": "v7.9", "game_version": "7.9",
            **{name: read_csv(self.updates / f"{name}.csv") for name in ("characters", "actions", "tokens")},
            "token_candidates": [{"zh-HANS": "Deferred", "decision": "pending"}],
            "patches": [{"accepted": False, "new_value": "keep edit"}],
            "artifacts_plan": {}, "share_codes": {"input_codes": ["draft code"]},
            "announcement": {"title": "draft announcement"}, "changelog_draft": "draft changelog",
            "workflow_state": {"fetched": True, "snapshots_reviewed": True},
        }
        batch_mod.save_batch(self.updates, batch)
        before = snapshot(self.cards)
        metadata = file_metadata(self.cards)
        result = self.RunUpdater()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        snapshot_dir = self.updates / updater.ROLLBACK_DIR_NAME
        manifest = json.loads((snapshot_dir / updater.ROLLBACK_MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        info = updater.has_rollback_snapshot(self.updates)
        self.assertTrue(info["available"])
        self.assertEqual(info["overwritten_count"], len(manifest["overwritten"]))
        self.assertEqual(info["created_count"], len(manifest["created"]))
        for path in manifest["created"]:
            self.assertTrue(Path(path).is_file())
        (self.cards / "after-apply-sentinel.txt").write_bytes(b"keep later work")
        before["after-apply-sentinel.txt"] = b"keep later work"
        edited = batch_mod.load_batch(self.updates)
        edited["actions"][0]["snapshot_top"] = 317
        edited["changelog_draft"] = "edited after apply"
        for key in ("db_built", "fast_verified", "workbook_verified"):
            edited["workflow_state"][key] = True
        batch_mod.save_batch(self.updates, edited)
        with contextlib.redirect_stdout(io.StringIO()):
            code = cards_cli.main(["rollback", "v7.9", "--updates-dir", str(self.updates),
                                   "--cards-dir", str(self.cards), "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(self.cards), before)
        for path, meta in metadata.items():
            self.assertEqual(file_metadata(self.cards)[path], meta)
        restored_batch = batch_mod.load_batch(self.updates)
        for key in batch:
            if key != "workflow_state":
                self.assertEqual(restored_batch[key], edited[key])
        for key in ("applied", "db_built", "dry_run_ok", "fast_verified", "workbook_verified"):
            self.assertFalse(restored_batch["workflow_state"][key])
        self.assertTrue(restored_batch["workflow_state"]["snapshots_reviewed"])
        self.assertFalse(snapshot_dir.exists())
        self.assertEqual(updater.has_rollback_snapshot(self.updates), {"available": False})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cards_cli.main(["rollback", "v7.9", "--updates-dir", str(self.updates), "--json"]), 1)
        self.assertFalse(json.loads(output.getvalue())["ok"])
        self.assertEqual(snapshot(self.cards), before)

    def TestSnapshotRollbackPrevalidatesBackupsAndSharedDestinations(self):
        plan = self.Plan()
        updater.save_rollback_snapshot(self.updates, plan)
        updater.apply_planned_writes(plan)
        snapshot_dir = self.updates / updater.ROLLBACK_DIR_NAME
        manifest_path = snapshot_dir / updater.ROLLBACK_MANIFEST_NAME
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        before = snapshot(self.cards)
        with self.assertRaises(ValueError):
            updater.rollback_last_apply(self.updates, expected_cards_dir=self.root / "wrong-cards")
        backup = snapshot_dir / manifest["overwritten"][-1]["backup"]
        content = backup.read_bytes()
        backup.unlink()
        with self.assertRaises(FileNotFoundError):
            updater.rollback_last_apply(self.updates)
        self.assertEqual(snapshot(self.cards), before)
        backup.write_bytes(content)
        shared = self.root / "_shared/protected.txt"
        shared.parent.mkdir()
        shared.write_bytes(b"protected")
        for key in ("cards_dir", "overwritten", "created"):
            changed = json.loads(json.dumps(manifest))
            if key == "cards_dir":
                changed[key] = str(shared.parent)
            elif key == "overwritten":
                changed[key][-1]["destination"] = str(shared)
            else:
                changed[key].append(str(shared))
            batch_mod.save_json_atomic(manifest_path, changed)
            with self.assertRaises(PermissionError):
                updater.rollback_last_apply(self.updates)
            self.assertEqual(snapshot(self.cards), before)
            self.assertEqual(shared.read_bytes(), b"protected")
        batch_mod.save_json_atomic(manifest_path, manifest)
        with self.assertRaises(PermissionError):
            updater.save_rollback_snapshot(shared.parent / "batch", plan)
        with self.assertRaises(PermissionError):
            updater.reset_batch_draft(shared.parent)
        self.assertFalse((shared.parent / "batch").exists())

    def TestCliFailedApplyRemovesUnusedSnapshot(self):
        before = snapshot(self.root)
        with mock.patch.object(cards_cli, "apply_planned_writes", side_effect=OSError("injected failure")):
            with contextlib.redirect_stdout(io.StringIO()):
                code = cards_cli.main(["apply", "v7.9", "--cards-dir", str(self.cards),
                                       "--updates-dir", str(self.updates), "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(snapshot(self.root), before)

    def TestDryRunAndRollbackWithEntirelyNewCardsDirectory(self):
        cards = self.root / "new-parent/new-cards"
        actions = read_csv(self.updates / "actions.csv")
        actions[-1]["character_share_id"] = "3"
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
        cases = [("actions.csv", 0, "share_id", "9"),
                 ("actions.csv", 0, "share_id", "6"),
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
            path = self.updates / "images/char3.png"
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
        rows.append({"share_id": "003", "name": "Conflict", "is_character": "0", "internal_id": "7"})
        write_csv(path, updater.SHARE_HEADERS, rows)
        before = snapshot(self.root)
        result = self.RunUpdater()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Duplicate share_id", result.stderr)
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

    def TestBatchJsonSupportsNameShortPatchesUnknownFillArtifactsTriageAndMetadata(self):
        # Seed existing Unknown517 placeholder and artifacts anchor 104.
        write_csv(self.cards / "generated/actions.csv", updater.ACTION_HEADERS, [
            {"id": 0, "zh-HANS": "Old action", "en-US": "Old Action", "ja-JP": "旧", "share_id": 2,
             "type": "Event", "element": "Same", "cost": "2", "snapshot_top": 200},
            {"id": 1, "zh-HANS": "Unknown517", "en-US": "Unknown517", "ja-JP": "Unknown517", "share_id": 517,
             "type": "Event", "element": "Same", "cost": "0", "snapshot_top": 80},
            {"id": 104, "zh-HANS": "破冰踏雪的回音", "en-US": "Echoes of Breaking Frost", "ja-JP": "氷",
             "share_id": 104, "type": "Artifact", "element": "Same", "cost": "1", "snapshot_top": 200},
        ])
        write_csv(self.cards / "generated/share_code.csv", updater.SHARE_HEADERS, [
            {"share_id": 1, "name": "Existing", "is_character": 1, "internal_id": 0},
            {"share_id": 2, "name": "Old action", "is_character": 0, "internal_id": 0},
            {"share_id": 104, "name": "破冰踏雪的回音", "is_character": 0, "internal_id": 104},
            {"share_id": 517, "name": "Unknown517", "is_character": 0, "internal_id": 1},
        ])
        write_csv(self.cards / "generated/artifacts.csv", ["internal_id", "zh-HANS"], [
            {"internal_id": 104, "zh-HANS": "破冰踏雪的回音"},
        ])
        Image.new("RGBA", (420, 720), (1, 2, 3, 255)).save(self.updates / "images/filled517.png")
        Image.new("RGBA", (420, 720), (4, 5, 6, 255)).save(self.updates / "images/defer_v.png")
        batch_payload = {
            "schema_version": 1,
            "version": "v7.3",
            "game_version": "7.3",
            "characters": [
                {"yatta_id": "1599", "zh-HANS": "法尔伽", "zh-HANS_short": "", "ja-JP": "ファルカ",
                 "ja-JP_short": "", "en-US": "Varka", "en-US_short": "", "element": "Anemo",
                 "is_monster": "0", "share_id": "518", "icon_name": "char3", "avatar_name": "avatar3"},
            ],
            "actions": [
                {"yatta_id": "332999", "zh-HANS": "破碎之海", "ja-JP": "砕けた海", "en-US": "Shattered Sea",
                 "type": "Location", "element": "Same", "cost": "1", "snapshot_top": 180,
                 "share_id": "517", "character_share_id": "", "icon_name": "filled517"},
                {"yatta_id": "312999", "zh-HANS": "新圣遗物", "ja-JP": "新聖遺物", "en-US": "Fresh Artifact",
                 "type": "Artifact", "element": "Same", "cost": "2", "snapshot_top": 200,
                 "share_id": "519", "character_share_id": "", "icon_name": "artifact"},
            ],
            "tokens": [],
            "token_candidates": [
                {"zh-HANS": "TokenA", "ja-JP": "トークンA", "en-US": "Token Alpha", "type": "Token",
                 "element": "Same", "cost": "0", "snapshot_top": 250, "icon_name": "tokenA",
                 "obc_content_id": "9001", "decision": "include"},
                {"zh-HANS": "四风将起", "obc_content_id": "9002", "icon_name": "ignored", "decision": "ignore_non_hand"},
                {"zh-HANS": "呼噜噜秘藏瓶·水", "obc_content_id": "9003", "icon_name": "defer_v", "decision": "defer_variant"},
            ],
            "patches": [
                {"card_kind": "action", "internal_id": 0, "zh-HANS": "Old action",
                 "field": "cost", "old_value": "2", "new_value": "1", "accepted": True},
            ],
            "artifacts_plan": {
                "anchor_internal_id": 104,
                "has_new_artifacts": True,
                "ordered_entries": [
                    {"internal_id": None, "temp_key": "artifact", "zh-HANS": "新圣遗物", "is_new": True},
                    {"internal_id": 104, "zh-HANS": "破冰踏雪的回音", "is_new": False},
                ],
            },
            "workflow_state": {},
        }
        batch_mod.save_batch(self.updates, batch_payload)
        result = self.RunUpdater()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        chars = read_csv(self.cards / "generated/characters.csv")
        self.assertEqual(chars[-1]["zh-HANS_short"], "法尔伽")
        self.assertEqual(chars[-1]["en-US_short"], "Varka")
        actions = read_csv(self.cards / "generated/actions.csv")
        by_id = {r["id"]: r for r in actions}
        self.assertEqual(by_id["0"]["cost"], "1")
        self.assertEqual(by_id["1"]["zh-HANS"], "破碎之海")  # Unknown517 filled in-place preserving internal_id=1
        self.assertEqual(by_id["1"]["share_id"], "517")
        arts = read_csv(self.cards / "generated/artifacts.csv")
        self.assertEqual([a["zh-HANS"] for a in arts], ["新圣遗物", "破冰踏雪的回音"])
        meta = json.loads((self.cards / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["game_version"], "7.3")
        triage = meta["obc_triage"]
        self.assertIn("9002", triage["ignored_non_hand"])
        self.assertIn("9003", triage["deferred_variants"])
        self.assertNotIn("archived_image", triage["deferred_variants"]["9003"])
        self.assertFalse((self.cards / "deferred_variants").exists())
        self.assertFalse((self.cards / "obc_triage.json").exists())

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
        items = {"1": {"name": "Existing", "type": "characterCard", "icon": "Char_Existing"},
                 "20": {"name": "New...", "type": "characterCard", "icon": "Char_New"},
                 "21": {"name": "New action", "type": "actionCard", "icon": "Action_New"}}
        requests = []

        def fake_json(url, headers=None, timeout=20):
            requests.append(url)
            if url.endswith("/gcg"):
                return {"data": {"items": items}}
            return {"data": {
                "props": {"GCG_PROP_HP": 10, "GCG_PROP_ENERGY": 2}, "tags": {"TYPE": "Localized tag"},
                "talent": {"1": {"name": "Skill", "tag": "Normal", "description": "Deal $[D__KEY__DAMAGE] damage.\\nDraw a card.",
                                  "effect": "Deal $[D__KEY__DAMAGE] damage.", "params": {"D__KEY__DAMAGE": 2}}},
                "dictionary": {"C1": {"name": "Sub token", "tags": {"GCG_TAG_NON_DISCOVERABLE": True},
                                      "description": "Deal $[D__KEY__DAMAGE] damage.", "params": {"D__KEY__DAMAGE": 4}}},
            }}

        def fake_download(url, destination, headers=None, timeout=25, allow_webp_convert=False):
            Image.new("RGBA", (420, 720), (10, 20, 30, 255)).save(destination)
            return {"ok": True, "format": "PNG", "converted_webp": False}

        before = snapshot(shared)
        batch = batch_mod.fetch_batch(
            version="unused-version",
            cards_dir=shared,
            updates_dir=output,
            use_cardsquare=False,
            use_obc=False,
            use_announcement=False,
            json_getter=fake_json,
            image_downloader=fake_download,
        )
        self.assertEqual(snapshot(shared), before)
        self.assertEqual(len(batch["characters"]), 1)
        self.assertEqual(batch["characters"][0]["zh-HANS_short"], batch["characters"][0]["zh-HANS"])
        self.assertEqual(read_csv(output / "characters.csv")[0]["share_id"], "3")
        self.assertEqual(read_csv(output / "actions.csv")[0]["share_id"], "4")
        self.assertEqual(batch["token_candidates"][0]["zh-HANS"], "Sub token")
        self.assertEqual(len(requests), 9)
        saved = batch_mod.load_batch(output)
        character = saved["characters"][0]["card_details"]
        self.assertEqual((character["hp"], character["energy"]), (10, 2))
        self.assertEqual(character["skills"][0]["description"], "Deal 2 damage.\nDraw a card.")
        action = saved["actions"][0]
        self.assertEqual(action["card_details"]["description"], "Skill\nDeal 2 damage.\nDraw a card.")
        self.assertEqual(action["effect_summary"].count("Deal 2 damage."), 1)
        self.assertEqual(saved["token_candidates"][0]["description"], "Deal 4 damage.")
        self.assertTrue((output / "batch.json").exists())
        self.assertTrue((output / "new_cards_api_data.json").exists())
        self.assertFalse((output / "unused-version").exists())

    def TestFetchRejectsSharedDirectAndJunctionOutputsBeforeMkdirOrNetwork(self):
        target = self.root / "_shared/output"
        target.mkdir(parents=True)
        alias = self.root / "output-alias"
        self.Junction(alias, target)
        with mock.patch.object(batch_mod, "fetch_json", side_effect=AssertionError("network forbidden")):
            for output in (target / "batch", alias / "batch"):
                with self.assertRaises(PermissionError):
                    batch_mod.fetch_batch(
                        "v-test", cards_dir=self.cards, updates_dir=output,
                        use_cardsquare=False, use_obc=False, use_announcement=False,
                    )
                self.assertEqual(list(target.iterdir()), [])
        batch_mod.fetch_batch(
            "v-test", cards_dir=self.cards, updates_dir=alias / "batch",
            allow_shared_write=True, use_cardsquare=False, use_obc=False, use_announcement=False,
            json_getter=lambda url, **kw: {"data": {"items": {}}},
        )
        self.assertTrue((target / "batch/images").is_dir())

    def TestPreFlightValidationSnapshotZeroPartialRecoveryAndRollbackCleanup(self):
        # 1. Explicit numeric snapshot_top=0 is preserved (not overwritten with 250).
        base_batch = {
            "schema_version": 1, "version": "v7.9", "game_version": "7.9",
            "characters": [], "tokens": [], "token_candidates": [], "patches": [],
            "actions": [{
                "zh-HANS": "ZeroTop", "ja-JP": "ゼロ", "en-US": "Zero Top",
                "type": "Event", "element": "Same", "cost": "1", "snapshot_top": 0,
                "share_id": "3", "character_share_id": "", "icon_name": "artifact",
            }],
            "artifacts_plan": {}, "workflow_state": {},
        }
        batch_mod.save_batch(self.updates, base_batch)
        plan = updater.plan_update(self.cards, self.updates)
        act_write = next(w for w in plan.writes if w.destination.name == "actions.csv")
        self.assertIn(b",0,3\r\n", act_write.content)

        # 2. Gap after max_existing_sid (max=2, appended=4) is rejected.
        gap_batch = json.loads(json.dumps(base_batch))
        gap_batch["actions"][0]["share_id"] = "4"
        batch_mod.save_batch(self.updates, gap_batch)
        with self.assertRaisesRegex(ValueError, "starting at 3"):
            updater.plan_update(self.cards, self.updates)

        # 3. Invalid patch cost / mixed cost with Same / zh-HANS rename / post-patch enum collision all fail pre-flight.
        bad_patches = [
            ({"card_kind": "action", "internal_id": 0, "field": "cost", "new_value": "abc", "accepted": True}, "invalid cost"),
            ({"card_kind": "action", "internal_id": 0, "field": "zh-HANS", "new_value": "Renamed", "accepted": True}, "not supported"),
            ({"card_kind": "action", "internal_id": 0, "field": "en-US", "new_value": "Old Token", "accepted": True}, "Duplicate action enum"),
        ]
        for patch, regex in bad_patches:
            b = json.loads(json.dumps(base_batch))
            b["patches"] = [patch]
            batch_mod.save_batch(self.updates, b)
            with self.assertRaisesRegex(ValueError, regex):
                updater.plan_update(self.cards, self.updates)

        # 4. PartialRecoveryError preserves .rollback/ instead of deleting the last snapshot; reset_batch_draft refuses it.
        batch_mod.save_batch(self.updates, base_batch)
        with mock.patch.object(cards_cli, "apply_planned_writes", side_effect=updater.PartialRecoveryError("disk", ["a: perm"])):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = cards_cli.main(["apply", "v7.9", "--cards-dir", str(self.cards), "--updates-dir", str(self.updates), "--json"])
        self.assertEqual(rc, 1)
        self.assertTrue((self.updates / updater.ROLLBACK_DIR_NAME / updater.ROLLBACK_MANIFEST_NAME).is_file())
        with self.assertRaisesRegex(ValueError, "rollback"):
            updater.reset_batch_draft(self.updates)

        # 5. Rollback deletes stale qq_doc_paste.json and qq_doc_sync.md.
        (self.updates / "qq_doc_paste.json").write_text("{}", encoding="utf-8")
        (self.updates / "qq_doc_sync.md").write_text("# old\n", encoding="utf-8")
        updater.rollback_last_apply(self.updates, expected_cards_dir=self.cards)
        self.assertFalse((self.updates / "qq_doc_paste.json").exists())
        self.assertFalse((self.updates / "qq_doc_sync.md").exists())

    def TestRound2RollbackLifoRequiredFieldsAndArtifactsDerivation(self):
        # 1. [P0-01]/[D-02] PartialRecoveryError leaves .rollback/; retry CLI apply & save_rollback_snapshot refuse to overwrite it.
        base_batch = {
            "schema_version": 1, "version": "v7.9", "game_version": "7.9",
            "characters": [], "tokens": [], "token_candidates": [], "patches": [],
            "actions": [{
                "zh-HANS": "测试圣遗物", "ja-JP": "テスト聖遺物", "en-US": "Test Artifact",
                "type": "Artifact", "element": "Same", "cost": "2", "snapshot_top": 200,
                "share_id": "3", "character_share_id": "", "icon_name": "artifact",
            }],
            "artifacts_plan": {}, "workflow_state": {},
        }
        write_csv(self.cards / "generated/actions.csv", updater.ACTION_HEADERS, [
            {"id": 0, "zh-HANS": "Old action", "en-US": "Old Action", "ja-JP": "旧", "share_id": 2,
             "type": "Event", "element": "Same", "cost": "2", "snapshot_top": 200},
            {"id": 104, "zh-HANS": "破冰踏雪的回音", "en-US": "Echoes of Breaking Frost", "ja-JP": "氷",
             "share_id": 104, "type": "Artifact", "element": "Same", "cost": "1", "snapshot_top": 200},
        ])
        write_csv(self.cards / "generated/share_code.csv", updater.SHARE_HEADERS, [
            {"share_id": 1, "name": "Existing", "is_character": 1, "internal_id": 0},
            {"share_id": 2, "name": "Old action", "is_character": 0, "internal_id": 0},
            {"share_id": 104, "name": "破冰踏雪的回音", "is_character": 0, "internal_id": 104},
        ])
        write_csv(self.cards / "generated/artifacts.csv", updater.ARTIFACT_HEADERS, [
            {"internal_id": 104, "zh-HANS": "破冰踏雪的回音"},
        ])
        base_batch["actions"][0]["share_id"] = "105"
        batch_mod.save_batch(self.updates, base_batch)
        before_cards = snapshot(self.cards)

        with mock.patch.object(cards_cli, "apply_planned_writes", side_effect=updater.PartialRecoveryError("io", ["a: err"])):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_fail = cards_cli.main(["apply", "v7.9", "--cards-dir", str(self.cards), "--updates-dir", str(self.updates), "--json"])
        self.assertEqual(rc_fail, 1)
        manifest_path = self.updates / updater.ROLLBACK_DIR_NAME / updater.ROLLBACK_MANIFEST_NAME
        orig_manifest = manifest_path.read_bytes()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc_retry = cards_cli.main(["apply", "v7.9", "--cards-dir", str(self.cards), "--updates-dir", str(self.updates), "--json"])
        self.assertEqual(rc_retry, 1)
        self.assertEqual(manifest_path.read_bytes(), orig_manifest)
        with self.assertRaisesRegex(RuntimeError, "Unconsumed"):
            updater.save_rollback_snapshot(self.updates, updater.plan_update(self.cards, self.updates))
        updater.rollback_last_apply(self.updates, expected_cards_dir=self.cards)
        self.assertEqual(snapshot(self.cards), before_cards)

        # 2. [D-03] Authoritative artifacts.csv derivation works even when artifacts_plan is empty, inserting before anchor 104.
        # Also verify CLI apply refuses a second apply after applied=True.
        with contextlib.redirect_stdout(io.StringIO()):
            rc_ok = cards_cli.main(["apply", "v7.9", "--cards-dir", str(self.cards), "--updates-dir", str(self.updates), "--json"])
        self.assertEqual(rc_ok, 0)
        arts = read_csv(self.cards / "generated/artifacts.csv")
        self.assertEqual([a["zh-HANS"] for a in arts], ["测试圣遗物", "破冰踏雪的回音"])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc_second = cards_cli.main(["apply", "v7.9", "--cards-dir", str(self.cards), "--updates-dir", str(self.updates), "--json"])
        self.assertEqual(rc_second, 1)
        updater.rollback_last_apply(self.updates, expected_cards_dir=self.cards)
        self.assertEqual(snapshot(self.cards), before_cards)

        # 3. [B-02] LIFO rollback blocks rolling back older sibling batch while a newer applied batch exists.
        updates_root = self.root / "lifo_updates"
        b1 = updates_root / "v7.1"
        b2 = updates_root / "v7.2"
        for bdir, ver, sid, name, en in (
            (b1, "v7.1", "105", "批次一卡", "Batch One Card"),
            (b2, "v7.2", "106", "批次二卡", "Batch Two Card"),
        ):
            (bdir / "images").mkdir(parents=True, exist_ok=True)
            Image.new("RGBA", (2, 2), (10, 20, 30, 255)).save(bdir / "images/card.png")
            batch_mod.save_batch(bdir, {
                "schema_version": 1, "version": ver, "game_version": ver.lstrip("v"),
                "characters": [], "tokens": [], "token_candidates": [], "patches": [],
                "actions": [{
                    "zh-HANS": name, "ja-JP": name, "en-US": en,
                    "type": "Event", "element": "Same", "cost": "1", "snapshot_top": 250,
                    "share_id": sid, "character_share_id": "", "icon_name": "card",
                }],
                "artifacts_plan": {}, "workflow_state": {},
            })
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cards_cli.main(["apply", "v7.1", "--cards-dir", str(self.cards), "--updates-dir", str(b1), "--json"]), 0)
            self.assertEqual(cards_cli.main(["apply", "v7.2", "--cards-dir", str(self.cards), "--updates-dir", str(b2), "--json"]), 0)
        with self.assertRaisesRegex(ValueError, "v7.2"):
            updater.rollback_last_apply(b1, expected_cards_dir=self.cards, updates_root=updates_root)
        updater.rollback_last_apply(b2, expected_cards_dir=self.cards, updates_root=updates_root)
        updater.rollback_last_apply(b1, expected_cards_dir=self.cards, updates_root=updates_root)
        self.assertEqual(snapshot(self.cards), before_cards)

        # 4. [B-03] Required-field pre-flight validation rejects blank patches and blank batch_json en-US/element/cost.
        bad_cases = [
            ({**base_batch, "patches": [{"card_kind": "action", "internal_id": 0, "field": "cost", "new_value": "", "accepted": True}]}, "cannot be blank"),
            ({**base_batch, "actions": [{**base_batch["actions"][0], "en-US": ""}]}, "'en-US' is blank"),
            ({**base_batch, "actions": [{**base_batch["actions"][0], "element": ""}]}, "'element' is blank"),
            ({**base_batch, "actions": [{**base_batch["actions"][0], "cost": ""}]}, "'cost' is blank"),
            ({**base_batch, "tokens": [{"zh-HANS": "空英衍生", "en-US": "", "type": "Token", "element": "Same", "cost": "1", "icon_name": "artifact"}]}, "'en-US' is blank"),
        ]
        for payload, regex in bad_cases:
            batch_mod.save_batch(self.updates, payload)
            with self.assertRaisesRegex(ValueError, regex):
                updater.plan_update(self.cards, self.updates)


def load_tests(loader, tests, pattern):
    loader.testMethodPrefix = "Test"
    return loader.loadTestsFromTestCase(CardScriptTests)


if __name__ == "__main__":
    unittest.main(verbosity=2)
