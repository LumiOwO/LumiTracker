"""Offline tests for local credential isolation, QQ Docs MCP sync, and clean workbook save."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AGENT_TEMP = REPO / "agent/temp"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from cicd.card_studio import credentials, qq_docs, verify_workbook


def _temp_dir(prefix):
    AGENT_TEMP.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=AGENT_TEMP, prefix=prefix)


def _write_csv_fixture(cards_dir):
    gen = Path(cards_dir) / "generated"
    gen.mkdir(parents=True, exist_ok=True)
    (gen / "characters.csv").write_bytes((
        "id,zh-HANS,zh-HANS_short,ja-JP,ja-JP_short,en-US,en-US_short,element,is_monster,talent_id,share_id\n"
        "0,甘雨,甘雨,甘雨,甘雨,Ganyu,Ganyu,Cryo,0,0,1\n"
        "1,迪奥娜,迪奥娜,ディオナ,ディオナ,Diona,Diona,Cryo,0,1,2\n"
    ).encode("utf-8"))
    (gen / "actions.csv").write_bytes((
        "id,zh-HANS,ja-JP,en-US,type,element,cost,snapshot_top,share_id\n"
        "0,唯此一心,唯一の心,Undivided Heart,Talent,Cryo,5,250,61\n"
        "1,修正译名,修正名,Fixed Name,Event,Same,1,180,62\n"
    ).encode("utf-8"))
    (gen / "tokens.csv").write_bytes((
        "id,zh-HANS,ja-JP,en-US,type,element,cost,snapshot_top\n"
        "0,雷楔,雷楔,Lightning Stiletto,Token,Electro,3,220\n"
        "1,藏品,所蔵品,Collectible,Token,Same,1,250\n"
    ).encode("utf-8"))
    (gen / "artifacts.csv").write_bytes((
        "internal_id,zh-HANS\n"
        "87,冒险家头带\n"
        "500,新圣遗物\n"
        "104,破冰踏雪的回音\n"
    ).encode("utf-8"))
    (gen / "language.csv").write_bytes((
        "Project\tFile\tKey\tComment\t\tComment.zh-Hans\t.zh-Hans\tComment.ja-JP\t.ja-JP\n"
        "LumiTracker.Config\tLang\tAppName\t\tLumiTracker\t\tLumiTracker\t\tLumiTracker\n"
        "LumiTracker.Config\tLang\tGameVersion\t\tGenshin Version\t\t对应原神版本\t\t対応原神バージョン\n"
    ).encode("utf-8"))


def _grid_to_cells(rows):
    cells = []
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            if val is None or val == "":
                continue
            if isinstance(val, int):
                cells.append({"row": r, "col": c, "value_type": "NUMBER", "number_value": val})
            else:
                cells.append({"row": r, "col": c, "value_type": "STRING", "string_value": str(val)})
    return cells


class FakeMcpServer:
    """In-memory mock of Tencent Docs MCP (manage + sheet endpoints, JSON & SSE)."""

    def __init__(self, remote_tables, sse_for_sheet=True):
        self.tables = {name: [list(r) for r in rows] for name, rows in remote_tables.items()}
        self.sheet_ids = {name: f"sid_{idx}" for idx, name in enumerate(self.tables, start=1)}
        self.id_to_name = {v: k for k, v in self.sheet_ids.items()}
        self.sse_for_sheet = sse_for_sheet
        self.calls = []
        self.export_polls = 0
        self.exported_bytes = b"fake-xlsx-bytes"
        self.last_modify_time = 1700000000

    def http(self, method, url, headers=None, body=None, timeout=60):
        if method == "GET" and url.startswith("https://cos.test/export.xlsx"):
            return 200, {}, self.exported_bytes
        self.calls.append((method, url, headers or {}))
        req = json.loads(body.decode("utf-8"))
        rpc_method = req.get("method")
        if rpc_method == "initialize":
            return 200, {"Mcp-Session-Id": "sess-1"}, json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {}}).encode("utf-8")
        if rpc_method == "notifications/initialized":
            return 200, {}, b""
        assert rpc_method == "tools/call", req
        tool = req["params"]["name"]
        args = req["params"]["arguments"]
        self.calls[-1] = (method, url, tool, args)

        if tool == "manage.query_file_info":
            res = {"file_id": args["file_id"], "title": "TCG Data", "type": "sheet", "last_modify_time": self.last_modify_time}
        elif tool == "get_sheet_info":
            res = {
                "sheets": [
                    {
                        "sheet_id": self.sheet_ids[name],
                        "sheet_name": name,
                        "sheet_type": "worksheet",
                        "row_count": max(10, len(rows)),
                        "col_count": max(5, len(rows[0]) if rows else 0),
                        "used_range": {"row_count": len(rows), "col_count": len(rows[0]) if rows else 0},
                    }
                    for name, rows in self.tables.items()
                ]
            }
        elif tool == "get_cell_data":
            name = self.id_to_name[args["sheet_id"]]
            rows = self.tables[name]
            sr, er = args["start_row"], args["end_row"]
            sc, ec = args["start_col"], args["end_col"]
            cells = [
                c for c in _grid_to_cells(rows)
                if sr <= c["row"] <= er and sc <= c["col"] <= ec
            ]
            res = {"cells": cells}
        elif tool == "insert_dimension":
            name = self.id_to_name[args["sheet_id"]]
            rows = self.tables[name]
            idx = args["index"]
            width = len(rows[0]) if rows else 2
            for _ in range(args["count"]):
                rows.insert(idx, [""] * width)
            res = {}
        elif tool == "set_range_value":
            name = self.id_to_name[args["sheet_id"]]
            rows = self.tables[name]
            width = len(rows[0]) if rows else 1
            for cell in args["values"]:
                r, c = cell["row"], cell["col"]
                while len(rows) <= r:
                    rows.append([""] * width)
                while len(rows[r]) <= c:
                    rows[r].append("")
                if cell["value_type"] == "NUMBER":
                    rows[r][c] = int(cell["number_value"])
                else:
                    rows[r][c] = str(cell.get("string_value", ""))
            res = {}
        elif tool == "validate_file_data":
            res = {"is_valid": True, "checked_version": 42}
        elif tool == "manage.export_file":
            res = {"task_id": "exp-1"}
        elif tool == "manage.export_progress":
            self.export_polls += 1
            if self.export_polls < 2:
                res = {"progress": 50}
            else:
                res = {"progress": 100, "file_url": "https://cos.test/export.xlsx"}
        else:
            raise AssertionError(f"Unexpected MCP tool: {tool}")

        envelope = {
            "jsonrpc": "2.0",
            "id": req["id"],
            "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]},
        }
        if self.sse_for_sheet and "sheet/mcp" in url:
            sse = f"event: message\ndata: {json.dumps(envelope, ensure_ascii=False)}\n\n".encode("utf-8")
            return 200, {"Content-Type": "text/event-stream"}, sse
        return 200, {"Content-Type": "application/json"}, json.dumps(envelope, ensure_ascii=False).encode("utf-8")


class CredentialsAndQqDocsTests(unittest.TestCase):
    def test_credential_precedence_override_over_env_legacy_and_gcm_without_leaking(self):
        with _temp_dir("creds-") as tmp:
            root = Path(tmp)
            cred_file = root / "local_credentials.json"
            legacy_file = root / "release_tokens.json"
            legacy_file.write_text(json.dumps({"GITEE_TOKEN": "legacy-gt"}), encoding="utf-8")
            git_map = {"github.com": "gcm-gh", "gitee.com": "gcm-gt"}

            # 1) Auto-detected defaults: GitHub via GCM, Gitee via legacy file, QQ via env.
            res = credentials.resolve_all_credentials(
                repo_root=root,
                credentials_file=cred_file,
                legacy_tokens_file=legacy_file,
                env={"TENCENT_DOCS_TOKEN": "env-tdoc"},
                git_probe_fn=lambda h: git_map.get(h, ""),
            )
            self.assertEqual(("gcm-gh", "git_gcm", False), (res["GITHUB_TOKEN"]["value"], res["GITHUB_TOKEN"]["source"], res["GITHUB_TOKEN"]["has_override"]))
            self.assertEqual(("legacy-gt", "legacy_file", False), (res["GITEE_TOKEN"]["value"], res["GITEE_TOKEN"]["source"], res["GITEE_TOKEN"]["has_override"]))
            self.assertEqual(("env-tdoc", "env", False), (res["TENCENT_DOCS_TOKEN"]["value"], res["TENCENT_DOCS_TOKEN"]["source"], res["TENCENT_DOCS_TOKEN"]["has_override"]))

            # 2) Settings panel override beats env/legacy/GCM and extracts file_id from URL.
            credentials.update_local_credentials(
                updates={
                    "GITHUB_TOKEN": "panel-gh",
                    "TENCENT_DOCS_FILE_ID": "https://docs.qq.com/sheet/DR12345AbCd?tab=BB08J2",
                },
                repo_root=root,
                credentials_file=cred_file,
            )
            res2 = credentials.resolve_all_credentials(
                repo_root=root,
                credentials_file=cred_file,
                legacy_tokens_file=legacy_file,
                env={"GITHUB_TOKEN": "env-gh", "TENCENT_DOCS_TOKEN": "env-tdoc"},
                git_probe_fn=lambda h: git_map.get(h, ""),
            )
            self.assertEqual(("panel-gh", "override", True, "env"), (
                res2["GITHUB_TOKEN"]["value"],
                res2["GITHUB_TOKEN"]["source"],
                res2["GITHUB_TOKEN"]["has_override"],
                res2["GITHUB_TOKEN"]["default_source"],
            ))
            self.assertEqual("DR12345AbCd", res2["TENCENT_DOCS_FILE_ID"]["value"])

            # 3) Status payload contains ZERO secret values.
            status = credentials.get_credentials_status(
                repo_root=root,
                credentials_file=cred_file,
                legacy_tokens_file=legacy_file,
                env={"GITHUB_TOKEN": "env-gh", "TENCENT_DOCS_TOKEN": "env-tdoc"},
                git_probe_fn=lambda h: git_map.get(h, ""),
            )
            dumped = json.dumps(status)
            for secret in ("panel-gh", "env-gh", "gcm-gh", "legacy-gt", "env-tdoc", "DR12345AbCd"):
                self.assertNotIn(secret, dumped)
            self.assertTrue(status["github_configured"])
            self.assertTrue(status["qq_docs_configured"])

            # 4) Clearing override restores automatic default.
            credentials.update_local_credentials(clear=["GITHUB_TOKEN"], repo_root=root, credentials_file=cred_file)
            res3 = credentials.resolve_credential(
                "GITHUB_TOKEN",
                repo_root=root,
                credentials_file=cred_file,
                legacy_tokens_file=legacy_file,
                env={"GITHUB_TOKEN": "env-gh"},
                git_probe_fn=lambda h: git_map.get(h, ""),
            )
            self.assertEqual(("env-gh", "env", False), (res3["value"], res3["source"], res3["has_override"]))

    def test_verify_credentials_routes_proxies_checks_permissions_and_sanitizes_errors(self):
        with _temp_dir("cred-verify-") as tmp:
            root = Path(tmp)
            cred_file = root / "temp/card_studio/local_credentials.json"
            credentials.update_local_credentials(
                updates={
                    "GITHUB_TOKEN": "ghp_FAKE_VERIFY_SECRET_111",
                    "GITEE_TOKEN": "gt_FAKE_VERIFY_SECRET_222",
                    "TENCENT_DOCS_TOKEN": "td_FAKE_VERIFY_SECRET_333",
                    "TENCENT_DOCS_FILE_ID": "DTestVerifyFileId999",
                },
                repo_root=root,
                credentials_file=cred_file,
            )
            seen_proxies = {}

            def fake_http(url, headers=None, use_system_proxy=True, timeout=10):
                if "api.github.com" in url:
                    seen_proxies["github"] = use_system_proxy
                    return 200, {"permissions": {"push": True}}, ""
                if "gitee.com" in url:
                    seen_proxies["gitee"] = use_system_proxy
                    return 401, {"message": "Unauthorized"}, ""
                raise AssertionError(f"Unexpected URL: {url}")

            class FakeQqClient:
                def query_file_info(self, fid):
                    raise qq_docs.TencentDocsError("Token expired 400006 for DTestVerifyFileId999", code=400006)

            res = credentials.verify_credentials(
                repo_root=root,
                credentials_file=cred_file,
                enable_git_fallback=False,
                http_probe_fn=fake_http,
                qq_client_factory=lambda tok: FakeQqClient(),
            )
            self.assertTrue(res["ok"])
            self.assertEqual({"github": True, "gitee": False}, seen_proxies)
            self.assertTrue(res["results"]["GITHUB_TOKEN"]["ok"])
            self.assertEqual("valid", res["results"]["GITHUB_TOKEN"]["status"])
            self.assertFalse(res["results"]["GITEE_TOKEN"]["ok"])
            self.assertEqual("invalid", res["results"]["GITEE_TOKEN"]["status"])
            self.assertFalse(res["results"]["QQ_DOCS"]["ok"])
            self.assertEqual("expired", res["results"]["QQ_DOCS"]["status"])
            dumped = json.dumps(res, ensure_ascii=False)
            for secret in ("ghp_FAKE_VERIFY_SECRET_111", "gt_FAKE_VERIFY_SECRET_222", "td_FAKE_VERIFY_SECRET_333", "DTestVerifyFileId999"):
                self.assertNotIn(secret, dumped)

    def test_qq_docs_diff_execute_inserts_artifacts_preserves_notes_and_verifies(self):
        with _temp_dir("qq-sync-") as tmp:
            root = Path(tmp)
            cards_dir = root / "cards"
            _write_csv_fixture(cards_dir)

            remote_tables = {
                "language": [
                    ["Key", "备注", ".zh-Hans", ".ja-JP", ".en-US"],
                    ["AppName", "重要备注保留", "LumiTracker", "LumiTracker", "LumiTracker"],
                ],
                "characters": [
                    ["id", "zh-HANS", "zh-HANS_short", "ja-JP", "ja-JP_short", "en-US", "en-US_short", "element", "is_monster", "talent_id", "share_id"],
                    [0, "甘雨", "甘雨", "甘雨", "甘雨", "Ganyu", "Ganyu", "Cryo", 0, 0, 1],
                ],
                "actions": [
                    ["id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top", "share_id"],
                    [0, "唯此一心", "唯一の心", "Undivided Heart", "Talent", "Cryo", 5, 250, 61],
                    [1, "旧译名", "旧名", "Old Name", "Event", "Same", 1, 180, 62],
                ],
                "tokens": [
                    ["id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top"],
                    [0, "雷楔", "雷楔", "Lightning Stiletto", "Token", "Electro", 3, 220],
                ],
                "artifacts": [
                    ["internal_id", "zh-HANS"],
                    [87, "冒险家头带"],
                    [104, "破冰踏雪的回音"],
                ],
                "草稿": [["不应被触碰"]],
            }
            fake = FakeMcpServer(remote_tables, sse_for_sheet=True)
            client = qq_docs.TencentDocsMcpClient("test-token", http_fn=fake.http)

            # 1) Read-only diff plans appends, in-place patches, and mid-table artifact insertion.
            preview = qq_docs.sync_qq_docs(cards_dir, repo_root=root, execute=False, client=client, file_id="FID123")
            self.assertTrue(preview["ok"], preview)
            self.assertTrue(preview["has_changes"])
            self.assertFalse(preview["has_conflicts"])
            self.assertEqual(3, preview["total_appends"])       # 1 lang + 1 char + 1 token
            self.assertEqual(3, preview["total_cell_updates"])  # 3 action name fields
            self.assertEqual(1, preview["total_insertions"])    # artifact 500 before 104

            # 2) Execute applies writes, validates, exports .xlsx, and invokes verifier with save target.
            saved_targets = []
            def fake_verify(wb_path, c_dir, save_verified_to=None, allow_shared_write=False):
                saved_targets.append(save_verified_to)
                if save_verified_to:
                    Path(save_verified_to).write_bytes(Path(wb_path).read_bytes())
                return {"ok": True, "saved_local_copy": bool(save_verified_to), "tables": []}

            result = qq_docs.sync_qq_docs(
                cards_dir,
                repo_root=root,
                execute=True,
                update_local_xlsx=True,
                download_dir=root / "dl",
                client=client,
                file_id="FID123",
                sleep_fn=lambda _: None,
                verify_fn=fake_verify,
            )
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["saved_local_copy"])
            self.assertEqual(cards_dir / verify_workbook.WORKBOOK_FILENAME, saved_targets[0])
            self.assertTrue((cards_dir / verify_workbook.WORKBOOK_FILENAME).is_file())

            # Verify remote state after sync: artifact 500 inserted before 104, 备注 & 草稿 untouched!
            self.assertEqual([[87, "冒险家头带"], [500, "新圣遗物"], [104, "破冰踏雪的回音"]], fake.tables["artifacts"][1:])
            self.assertEqual("重要备注保留", fake.tables["language"][1][1])
            self.assertEqual("GameVersion", fake.tables["language"][2][0])
            self.assertEqual("对应原神版本", fake.tables["language"][2][2])
            self.assertEqual("修正译名", fake.tables["actions"][2][1])
            self.assertEqual([["不应被触碰"]], fake.tables["草稿"])

            # 3) Second diff after sync reports zero changes!
            after = qq_docs.sync_qq_docs(cards_dir, repo_root=root, execute=False, client=client, file_id="FID123")
            self.assertTrue(after["ok"])
            self.assertFalse(after["has_changes"])

    def test_qq_docs_aborts_on_remote_conflict_and_token_expired_400006(self):
        with _temp_dir("qq-conflict-") as tmp:
            root = Path(tmp)
            cards_dir = root / "cards"
            _write_csv_fixture(cards_dir)

            remote_tables = {
                "language": [["Key", "备注", ".zh-Hans", ".ja-JP", ".en-US"], ["RemoteOnlyKey", "", "x", "x", "x"]],
                "characters": [["id", "zh-HANS", "zh-HANS_short", "ja-JP", "ja-JP_short", "en-US", "en-US_short", "element", "is_monster", "talent_id", "share_id"]],
                "actions": [["id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top", "share_id"]],
                "tokens": [
                    ["id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top"],
                    [58, "远端测试衍生", "テスト", "Remote Token", "Token", "Same", "0", "250"],
                ],
                "artifacts": [["internal_id", "zh-HANS"]],
            }
            fake = FakeMcpServer(remote_tables)
            client = qq_docs.TencentDocsMcpClient("test-token", http_fn=fake.http)
            res = qq_docs.sync_qq_docs(cards_dir, repo_root=root, execute=True, client=client, file_id="FID123")
            self.assertFalse(res["ok"])
            self.assertTrue(res["has_conflicts"])
            self.assertIn("冲突", res["error"])
            tok_conflicts = res["sheets"]["tokens"]["conflicts"]
            self.assertEqual(len(tok_conflicts), 1)
            self.assertEqual(tok_conflicts[0]["remote_name"], "远端测试衍生")
            self.assertIn("「远端测试衍生」", tok_conflicts[0]["message"])
            # Ensure no mutation tools were called on conflict.
            tools = [c[2] for c in fake.calls if len(c) >= 3]
            self.assertNotIn("set_range_value", tools)
            self.assertNotIn("insert_dimension", tools)

            # 400006 token expired error surfaces actionable refresh guidance.
            def expired_http(method, url, headers=None, body=None, timeout=60):
                req = json.loads(body.decode("utf-8"))
                return 200, {}, json.dumps({
                    "jsonrpc": "2.0",
                    "id": req["id"],
                    "error": {"code": 400006, "message": "token invalid"},
                }).encode("utf-8")

            bad_client = qq_docs.TencentDocsMcpClient("expired", http_fn=expired_http)
            with self.assertRaises(qq_docs.TencentDocsError) as ctx:
                bad_client.query_file_info("FID123")
            self.assertEqual(400006, ctx.exception.code)
            self.assertIn("open-claw.html", str(ctx.exception))

    def test_language_resx_drift_detection_and_csv_sync(self):
        with _temp_dir("lang-drift-") as tmp:
            root = Path(tmp)
            cfg = root / "src/LumiTracker.Config"
            cfg.mkdir(parents=True)
            for fname, val in (
                ("Lang.resx", "Genshin Version"),
                ("Lang.zh-HANS.resx", "对应原神版本"),
                ("Lang.ja-JP.resx", "対応原神バージョン"),
            ):
                (cfg / fname).write_text(
                    '<?xml version="1.0" encoding="utf-8"?><root>'
                    '<data name="AppName" xml:space="preserve"><value>LumiTracker</value></data>'
                    f'<data name="GameVersion" xml:space="preserve"><value>{val}</value></data>'
                    '</root>',
                    encoding="utf-8",
                )
            cards_dir = root / "cards"
            (cards_dir / "generated").mkdir(parents=True)
            (cards_dir / "generated/language.csv").write_bytes((
                "Project\tFile\tKey\tComment\t\tComment.zh-Hans\t.zh-Hans\tComment.ja-JP\t.ja-JP\n"
                "LumiTracker.Config\tLang\tAppName\t\tLumiTracker\t\tLumiTracker\t\tLumiTracker\n"
            ).encode("utf-8"))
            drift = qq_docs.check_language_resx_drift(root, cards_dir)
            self.assertFalse(drift["in_sync"])
            self.assertEqual(["GameVersion"], [item["Key"] for item in drift["missing_in_csv"]])

            synced = qq_docs.sync_resx_to_language_csv(root, cards_dir)
            self.assertEqual((1, 0), (synced["added"], synced["updated"]))
            after = qq_docs.check_language_resx_drift(root, cards_dir)
            self.assertTrue(after["in_sync"])

    def test_qq_docs_merges_resx_into_language_diff_and_auto_syncs_with_conflict_guard(self):
        with _temp_dir("qq-resx-merge-") as tmp:
            root = Path(tmp)
            cfg = root / "src/LumiTracker.Config"
            cfg.mkdir(parents=True)
            for fname, val in (
                ("Lang.resx", "Genshin Version"),
                ("Lang.zh-HANS.resx", "对应原神版本"),
                ("Lang.ja-JP.resx", "対応原神バージョン"),
            ):
                (cfg / fname).write_text(
                    '<?xml version="1.0" encoding="utf-8"?><root>'
                    '<data name="AppName" xml:space="preserve"><value>LumiTracker</value></data>'
                    f'<data name="GameVersion" xml:space="preserve"><value>{val}</value></data>'
                    '</root>',
                    encoding="utf-8",
                )
            cards_dir = root / "cards"
            _write_csv_fixture(cards_dir)
            # Strip GameVersion from language.csv so Lang*.resx leads language.csv AND remote QQ Docs by 1 key.
            (cards_dir / "generated/language.csv").write_bytes((
                "Project\tFile\tKey\tComment\t\tComment.zh-Hans\t.zh-Hans\tComment.ja-JP\t.ja-JP\n"
                "LumiTracker.Config\tLang\tAppName\t\tLumiTracker\t\tLumiTracker\t\tLumiTracker\n"
            ).encode("utf-8"))

            remote_tables = {
                "language": [
                    ["Key", "备注", ".zh-Hans", ".ja-JP", ".en-US"],
                    ["AppName", "保留备注", "LumiTracker", "LumiTracker", "LumiTracker"],
                ],
                "characters": [
                    ["id", "zh-HANS", "zh-HANS_short", "ja-JP", "ja-JP_short", "en-US", "en-US_short", "element", "is_monster", "talent_id", "share_id"],
                    [0, "甘雨", "甘雨", "甘雨", "甘雨", "Ganyu", "Ganyu", "Cryo", 0, 0, 1],
                    [1, "迪奥娜", "迪奥娜", "ディオナ", "ディオナ", "Diona", "Diona", "Cryo", 0, 1, 2],
                ],
                "actions": [
                    ["id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top", "share_id"],
                    [0, "唯此一心", "唯一の心", "Undivided Heart", "Talent", "Cryo", 5, 250, 61],
                    [1, "修正译名", "修正名", "Fixed Name", "Event", "Same", 1, 180, 62],
                ],
                "tokens": [
                    ["id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top"],
                    [0, "雷楔", "雷楔", "Lightning Stiletto", "Token", "Electro", 3, 220],
                    [1, "藏品", "所蔵品", "Collectible", "Token", "Same", 1, 250],
                ],
                "artifacts": [
                    ["internal_id", "zh-HANS"],
                    [87, "冒险家头带"],
                    [500, "新圣遗物"],
                    [104, "破冰踏雪的回音"],
                ],
            }
            fake = FakeMcpServer(remote_tables)
            client = qq_docs.TencentDocsMcpClient("test-token", http_fn=fake.http)
            progress_events = []

            # 1) Read-only diff merges GameVersion from Lang*.resx directly into language sheet without editing CSV.
            preview = qq_docs.sync_qq_docs(
                cards_dir, repo_root=root, execute=False, client=client, file_id="FID123",
                progress_cb=lambda pct, detail: progress_events.append((pct, detail)),
            )
            self.assertTrue(preview["ok"], preview)
            self.assertTrue(preview["has_changes"])
            lang_plan = preview["sheets"]["language"]
            self.assertTrue(lang_plan["resx_sync_needed"])
            self.assertEqual(["GameVersion"], lang_plan["resx_added_keys"])
            self.assertEqual(1, len(lang_plan["appends"]))
            self.assertTrue(len(progress_events) >= 5)
            # CSV still untouched during read-only preview.
            self.assertNotIn("GameVersion", (cards_dir / "generated/language.csv").read_text(encoding="utf-8"))

            # 2) Execute automatically syncs Lang*.resx -> language.csv -> QQ Docs in one step!
            #    Ensure CRLF line endings in language.csv are preserved for byte-for-byte generate.py parity.
            lang_path = cards_dir / "generated/language.csv"
            lang_path.write_bytes(lang_path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            res = qq_docs.sync_qq_docs(
                cards_dir, repo_root=root, execute=True, download_dir=root / "dl",
                client=client, file_id="FID123", sleep_fn=lambda _: None,
                verify_fn=lambda wb, cd, save_verified_to=None, allow_shared_write=False: {"ok": True, "tables": []},
            )
            self.assertTrue(res["ok"], res)
            self.assertIn("GameVersion", lang_path.read_text(encoding="utf-8"))
            self.assertIn(b"\r\n", lang_path.read_bytes())
            self.assertNotIn(b"\n", lang_path.read_bytes().replace(b"\r\n", b""))
            self.assertEqual("GameVersion", fake.tables["language"][2][0])
            self.assertTrue(res["language_resx_drift"]["in_sync"])

            # 3) 3-way collaborator conflict: remote changed AppName ja-JP AND Lang*.resx changed AppName ja-JP differently -> blocked!
            fake.tables["language"][1][3] = "コラボ訳"
            (cfg / "Lang.ja-JP.resx").write_text(
                '<?xml version="1.0" encoding="utf-8"?><root>'
                '<data name="AppName" xml:space="preserve"><value>ローカル訳</value></data>'
                '<data name="GameVersion" xml:space="preserve"><value>対応原神バージョン</value></data>'
                '</root>',
                encoding="utf-8",
            )
            conflict_diff = qq_docs.sync_qq_docs(cards_dir, repo_root=root, execute=False, client=client, file_id="FID123")
            self.assertFalse(conflict_diff["ok"])
            self.assertTrue(conflict_diff["has_conflicts"])
            self.assertTrue(any(c["type"] == "resx_remote_conflict" for c in conflict_diff["sheets"]["language"]["conflicts"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
