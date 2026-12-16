"""Comprehensive offline tests for cicd/card_studio/ core engine, sources, Eagle sync, and Card Studio."""

import base64
import csv
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock
from pathlib import Path
from PIL import Image

REPO = Path(__file__).resolve().parents[2]
AGENT_TEMP = REPO / "agent/temp"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _temp_dir(prefix):
    AGENT_TEMP.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=AGENT_TEMP, prefix=prefix)

from cicd.card_studio import batch as batch_mod
from cicd.card_studio import eagle_sync, rules, share_code, verify_workbook
from cicd.card_studio.sources import cardsquare, miyoushe, obc, yatta
from cicd.card_studio.web.server import create_studio_server


def _write_csv(path, headers, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=headers)
        w.writeheader()
        w.writerows(rows)


def _png_bytes(size=(420, 720), mode="RGBA", color=(30, 80, 140, 255)):
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format="PNG")
    return buf.getvalue()


class RulesAndShareCodeTests(unittest.TestCase):
    def test_normalization_and_name_short(self):
        self.assertEqual(rules.normalize_name("<color=#fff>法尔伽【角色牌】</color>", strip_obc_suffix=True), "法尔伽")
        self.assertEqual(rules.normalize_name("呼噜噜...秘藏瓶"), "呼噜噜···秘藏瓶")
        self.assertEqual(rules.normalize_name("测试·卡"), "测试・卡")
        row = {"zh-HANS": "法尔伽", "zh-HANS_short": "", "ja-JP": "ファルカ", "ja-JP_short": "", "en-US": "Varka", "en-US_short": ""}
        rules.apply_name_short_defaults(row)
        self.assertEqual(row["zh-HANS_short"], "法尔伽")
        self.assertEqual(row["ja-JP_short"], "ファルカ")
        self.assertEqual(row["en-US_short"], "Varka")

    def test_snapshot_top_tiered_rules(self):
        self.assertEqual(rules.extract_game_version_label("v7.2"), "7.2")
        self.assertEqual(rules.extract_game_version_label(" v7特别版 "), "v7特别版")
        self.assertEqual(rules.normalize_batch_version("7.2"), "v7.2")
        self.assertEqual(rules.normalize_batch_version("V7.2.1"), "v7.2.1")
        self.assertEqual(rules.normalize_batch_version("v7.2"), "v7.2")
        self.assertEqual(rules.normalize_batch_version(" v7特别版 "), "v7特别版")
        self.assertEqual(rules.normalize_batch_version("unused-version"), "unused-version")
        self.assertEqual(rules.recommend_snapshot_top("Artifact", "昔时之歌")[:2], (200, 1))
        self.assertEqual(rules.recommend_snapshot_top("Claymore", "狼的末路")[:2], (180, 1))
        self.assertEqual(rules.recommend_snapshot_top("Transfiguration", "烈风")[:2], (180, 1))
        self.assertEqual(rules.recommend_snapshot_top("Item", "便携营养袋")[:2], (250, 1))
        self.assertEqual(rules.recommend_snapshot_top("Resonance", "元素共鸣：交织之风")[:2], (250, 1))
        self.assertEqual(rules.recommend_snapshot_top("Resonance", "风与自由")[:2], (70, 1))
        self.assertEqual(rules.recommend_snapshot_top("Resonance", "元素共鸣：迅捷之风")[:2], (165, 1))
        self.assertEqual(rules.recommend_snapshot_top("Food", "仙跳墙")[:2], (70, 2))
        for card_type, top in rules.SNAPSHOT_RULES["defaults"].items():
            self.assertEqual(rules.recommend_snapshot_top(card_type)[0], top)
        self.assertEqual(rules.recommend_snapshot_top("Companion", "凯瑟琳")[:2], (120, 3))
        self.assertEqual(rules.recommend_snapshot_top("Event", "燃烧祝佑")[:2], (250, 3))

    def test_enum_collision_and_artifact_anchor(self):
        errs = rules.check_enum_collisions(["Existing Card"], [("row1", "Existing-Card"), ("row2", "123Invalid")])
        self.assertEqual(len(errs), 2)
        existing_arts = [
            {"internal_id": "10", "zh-HANS": "赌徒的耳环"},
            {"internal_id": "104", "zh-HANS": "破冰踏雪的回音"},
            {"internal_id": "105", "zh-HANS": "冰风迷途的勇士"},
        ]
        ordered = rules.plan_artifacts_order(existing_arts, [{"zh-HANS": "昔时之歌", "icon_name": "art_new"}])
        self.assertEqual([e["zh-HANS"] for e in ordered], ["赌徒的耳环", "昔时之歌", "破冰踏雪的回音", "冰风迷途的勇士"])

    def test_image_health_checks_png_dimensions_alpha_and_rejects_webp(self):
        with _temp_dir("img-health-") as tmp:
            root = Path(tmp)
            ok_avatar = root / "av.png"
            ok_avatar.write_bytes(_png_bytes((256, 256), "RGBA"))
            self.assertTrue(rules.inspect_image_health(ok_avatar, kind="avatar")["ok"])

            rgb_avatar = root / "av_rgb.png"
            rgb_avatar.write_bytes(_png_bytes((256, 256), "RGB", (10, 20, 30)))
            rgb_h = rules.inspect_image_health(rgb_avatar, kind="avatar")
            self.assertEqual(rgb_h["status"], "warn")
            self.assertFalse(rgb_h["has_alpha"])

            ok_card = root / "card.png"
            ok_card.write_bytes(_png_bytes((420, 720), "RGBA"))
            self.assertTrue(rules.inspect_image_health(ok_card, kind="card")["ok"])

            fake_webp = root / "fake.png"
            Image.new("RGBA", (420, 720), (1, 2, 3, 255)).save(fake_webp, format="WEBP")
            h = rules.inspect_image_health(fake_webp, kind="card")
            self.assertFalse(h["ok"])
            self.assertEqual(h["status"], "webp")

    def test_share_code_order_and_known_anchors_across_decks(self):
        existing = [
            {"share_id": "608", "name": "杜林"},
            {"share_id": "61", "name": "派蒙"},
            {"share_id": "636", "name": "Unknown636"},
        ]
        first = [639, 608, 638, 637, 61, 61, 636, 637] + [0] * 25
        second = [638, 640, 608, 636, 635, 61] + [0] * 27
        code1, _ = share_code.encode_share_code(first, key=17)
        code2, _ = share_code.encode_share_code(second, key=18)
        analysis = share_code.analyze_share_codes(["", code1, code2], existing, [{}] * 3, [{}] * 3)
        self.assertEqual(analysis["errors"], [])
        self.assertEqual(analysis["ordered_new_char_sids"], [639, 638, 640])
        self.assertEqual(analysis["new_char_sids"], [638, 639, 640])
        self.assertEqual(analysis["ordered_new_action_sids"], [637, 636, 635])
        self.assertEqual(analysis["new_action_sids"], [635, 636, 637])
        self.assertEqual(analysis["decoded_codes"][0]["actions"], first[3:])
        self.assertEqual(analysis["decoded_decks"][0], {
            "index": 1, "code": code1,
            "characters": [
                {"share_id": 639, "count": 1, "kind": "new", "known_name": ""},
                {"share_id": 608, "count": 1, "kind": "known", "known_name": "杜林"},
                {"share_id": 638, "count": 1, "kind": "new", "known_name": ""},
            ],
            "actions": [
                {"share_id": 637, "count": 2, "kind": "new", "known_name": ""},
                {"share_id": 61, "count": 2, "kind": "known", "known_name": "派蒙"},
                {"share_id": 636, "count": 1, "kind": "placeholder", "known_name": "Unknown636"},
            ],
        })
        self.assertEqual([row["share_id"] for row in analysis["decoded_decks"][1]["actions"]], [636, 635, 61])
        self.assertEqual(analysis["decoded_decks"][1]["index"], 2)
        invalid = share_code.analyze_share_codes(["bad", ""], existing, [], [])
        self.assertEqual(len(invalid["errors"]), 1)
        for field in ("decoded_decks", "ordered_new_char_sids", "ordered_new_action_sids"):
            self.assertEqual(invalid[field], [])

        enriched = share_code.analyze_share_codes(
            [code1],
            [
                {"share_id": "608", "name": "杜林", "is_character": "1", "internal_id": "142"},
                {"share_id": "61", "name": "派蒙", "is_character": "0", "internal_id": "10"},
                {"share_id": "636", "name": "Unknown636", "is_character": "0", "internal_id": "99"},
            ],
            [{}] * 2,
            [{}] * 2,
            existing_characters=[{"id": "142", "zh-HANS": "杜林", "element": "Pyro", "share_id": "608"}],
            existing_actions=[{"id": "10", "zh-HANS": "派蒙", "type": "Companion", "element": "Same", "cost": "3", "share_id": "61"}],
        )
        known_char = next(row for row in enriched["decoded_decks"][0]["characters"] if row["share_id"] == 608)
        self.assertEqual(known_char, {"share_id": 608, "count": 1, "kind": "known", "known_name": "杜林", "internal_id": 142, "element": "Pyro"})
        known_act = next(row for row in enriched["decoded_decks"][0]["actions"] if row["share_id"] == 61)
        self.assertEqual(known_act, {"share_id": 61, "count": 2, "kind": "known", "known_name": "派蒙", "internal_id": 10, "element": "Same", "cost": "3", "type": "Companion"})
        self.assertEqual(enriched["order_conflicts"], [])

        # Pairwise cross-deck order contradiction detection (e.g. 636 before 637 vs 637 before 636).
        c_ab, _ = share_code.encode_share_code([630, 608, 0, 636, 637] + [0] * 28, key=11)
        c_ba, _ = share_code.encode_share_code([630, 608, 0, 637, 636] + [0] * 28, key=12)
        conflict_res = share_code.analyze_share_codes([c_ab, c_ba], existing, [{}], [{}, {}])
        self.assertEqual(len(conflict_res["order_conflicts"]), 1)
        self.assertEqual(conflict_res["order_conflicts"][0]["group"], "actions")
        self.assertEqual(conflict_res["order_conflicts"][0]["share_ids"], [636, 637])
        self.assertTrue(any("顺序相反" in w for w in conflict_res["warnings"]))

    def test_share_code_roundtrip_reroll_gaps_and_placeholder_fill(self):
        cards = [1, 2, 3] + list(range(10, 40))
        code1, k1 = share_code.encode_share_code(cards, key=17)
        code2, k2 = share_code.encode_share_code(cards, key=201)
        self.assertNotEqual(code1, code2)
        self.assertEqual(k1, 17)
        self.assertEqual(k2, 201)
        self.assertEqual(share_code.decode_share_code(code1), cards)
        self.assertEqual(share_code.decode_share_code(code2), cards)

        existing = [
            {"share_id": "1", "name": "C1", "is_character": "1", "internal_id": "0"},
            {"share_id": "2", "name": "C2", "is_character": "1", "internal_id": "1"},
            {"share_id": "3", "name": "C3", "is_character": "1", "internal_id": "2"},
            {"share_id": "10", "name": "Unknown10", "is_character": "0", "internal_id": "0"},
            {"share_id": "11", "name": "A11", "is_character": "0", "internal_id": "1"},
        ]
        # Construct deck containing new char 12, placeholder fill 10, new action 14 (gap at 13!).
        deck = [12, 1, 2, 10, 14] + [11] * 28
        code, _ = share_code.encode_share_code(deck, key=42)
        analysis = share_code.analyze_share_codes([code], existing, [{"zh-HANS": "NC"}], [{"zh-HANS": "Fill10"}, {"zh-HANS": "NA14"}])
        self.assertEqual(analysis["errors"], [])
        self.assertEqual(analysis["new_char_sids"], [12])
        self.assertEqual(analysis["new_action_sids"], [10, 14])
        self.assertEqual(analysis["placeholder_fills"], [10])
        self.assertEqual(analysis["gaps"], [13])

        # Multi-deck test generation (>15 unique actions splits into 15-per-deck groups, 2 copies each = 30 slots).
        decks = share_code.generate_test_deck_codes([100, 101], list(range(200, 235)), [1, 2, 3], list(range(11, 35)), key=5)
        self.assertEqual(len(decks), 3)
        decoded_all = set()
        for d in decks:
            decoded_all.update(share_code.decode_share_code(d["code"])[3:])
        self.assertTrue(set(range(200, 235)).issubset(decoded_all))

    def test_talent_auto_binding_prefers_yatta_id_and_falls_back_to_icon(self):
        self.assertEqual(rules.talent_character_yatta_id("216141"), "1614")
        self.assertEqual(rules.talent_character_yatta_id("221012"), "2101")
        self.assertEqual(rules.talent_character_yatta_id("321043"), "")
        self.assertEqual(rules.talent_character_yatta_id("202"), "")

        existing_shares = [
            {"share_id": "10", "name": "凯亚", "is_character": "1", "internal_id": "1"},
            {"share_id": "637", "name": "旧卡", "is_character": "0", "internal_id": "1"},
        ]
        chs_items = {
            "1103": {
                "name": "凯亚",
                "type": "characterCard",
                "icon": "UI_Gcg_CardFace_Char_Avatar_Kaeya",
                "tags": {"GCG_TAG_ELEMENT_CRYO": "冰"},
            },
            "1614": {
                "name": "莉奈娅",
                "type": "characterCard",
                "icon": "UI_Gcg_CardFace_Char_Avatar_Linnea",
                "tags": {"GCG_TAG_ELEMENT_GEO": "岩"},
            },
        }
        chars = [
            {
                "yatta_id": "1614",
                "zh-HANS": "莉奈娅",
                "element": "Geo",
                "icon_name": "UI_Gcg_CardFace_Char_Avatar_Linnea",
                "share_id": "",
            },
        ]
        actions = [
            # New batch char with mismatched talent icon suffix -> matched via yatta_id.
            {
                "yatta_id": "216141",
                "zh-HANS": "大师级的冒险者",
                "type": "Talent",
                "element": "Geo",
                "icon_name": "UI_Gcg_CardFace_Modify_Adventurer",
                "share_id": "",
                "character_share_id": "",
            },
            # Existing char with mismatched talent icon suffix -> matched via yatta_id.
            {
                "yatta_id": "211032",
                "zh-HANS": "冷血之剑二式",
                "type": "Talent",
                "element": "Cryo",
                "icon_name": "UI_Gcg_CardFace_Modify_Talent_Keaya",
                "share_id": "",
                "character_share_id": "",
            },
            # Non-6-digit synthetic ID -> falls back to icon suffix matching.
            {
                "yatta_id": "999",
                "zh-HANS": "图标兜底天赋",
                "type": "Talent",
                "element": "Geo",
                "icon_name": "UI_Gcg_CardFace_Modify_Talent_Linnea",
                "share_id": "",
                "character_share_id": "",
            },
        ]
        batch_mod._auto_fill_share_and_talents(chars, actions, existing_shares, chs_items)
        self.assertEqual(chars[0]["share_id"], "638")
        self.assertEqual(actions[0]["character_share_id"], "638")
        self.assertEqual(actions[0]["character_yatta_id"], "1614")
        self.assertEqual(actions[1]["character_share_id"], "10")
        self.assertEqual(actions[2]["character_share_id"], "638")
        self.assertEqual(actions[2]["character_yatta_id"], "1614")

        # sync_talent_character_share_ids also recovers unbound talent via 6-digit yatta_id.
        unbound_actions = [
            {"yatta_id": "216141", "zh-HANS": "大师级的冒险者", "type": "Talent", "character_share_id": ""},
        ]
        share_code.sync_talent_character_share_ids(
            [{"yatta_id": "1614", "share_id": "645"}],
            unbound_actions,
            ["638"],
        )
        self.assertEqual(unbound_actions[0]["character_share_id"], "645")
        self.assertEqual(unbound_actions[0]["character_yatta_id"], "1614")


class SourceAdaptersTests(unittest.TestCase):
    def test_yatta_diff_and_character_detail_tokens(self):
        bulk = {
            "chs": {
                "1403": {"name": "刻晴", "type": "characterCard", "icon": "UI_Gcg_CardFace_Char_Avatar_Keqing",
                         "tags": {"GCG_TAG_ELEMENT_ELECTRO": "雷"}},
                "330001": {"name": "旧卡", "type": "actionCard", "icon": "UI_Gcg_CardFace_Event_Old",
                           "tags": {"GCG_TAG_DICE_ELECTRO": "雷"},
                           "props": {"GCG_COST_DICE_ELECTRO": 1, "GCG_COST_DICE_VOID": 2}},
            },
            "en": {"1403": {"name": "Keqing"}, "330001": {"name": "Old Card"}},
            "jp": {"1403": {"name": "刻晴"}, "330001": {"name": "旧カード"}},
        }
        existing_chars = [{"id": "0", "zh-HANS": "刻晴", "ja-JP": "刻晴", "en-US": "Keqing", "element": "Electro"}]
        existing_actions = [{"id": "0", "zh-HANS": "旧卡", "ja-JP": "旧カード", "en-US": "Old Card",
                             "type": "Event", "element": "Electro", "cost": "2,1"}]
        diffs = yatta.compute_existing_card_diffs(existing_chars, existing_actions, bulk)
        self.assertEqual(len(diffs), 1)
        self.assertEqual((diffs[0]["field"], diffs[0]["old_value"], diffs[0]["new_value"]), ("cost", "2,1", "1,2"))

        details = {
            ("1403", "chs"): {"name": "刻晴", "dictionary": {"C114031": {"name": "雷楔", "tags": {"GCG_TAG_NON_DISCOVERABLE": True}}}},
            ("1403", "en"): {"name": "Keqing", "dictionary": {"C114031": {"name": "Lightning Stiletto"}}},
            ("1403", "jp"): {"name": "刻晴", "dictionary": {"C114031": {"name": "雷楔"}}},
        }
        cands = yatta.extract_detail_token_candidates(["1403"], details, set(), set())
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["zh-HANS"], "雷楔")
        self.assertEqual(cands[0]["en-US"], "Lightning Stiletto")

    def test_cardsquare_obc_and_miyoushe_parsers(self):
        cs_payload = {"retcode": 0, "data": {"roles": [
            {"basic": {"item_id": 1599, "name": "法尔伽", "icon": "https://img/card.png", "icon_small": "https://img/av.png"}}
        ]}}
        idx = cardsquare.fetch_roles_index(json_getter=lambda url, **kw: cs_payload)
        self.assertEqual(cardsquare.lookup_role(idx, "1599", "")["avatar_url"], "https://img/av.png")
        self.assertEqual(cardsquare.lookup_role(idx, "0", "法尔伽")["card_url"], "https://img/card.png")

        obc_payload = {"retcode": 0, "data": {"list": [{"id": 231, "children": [
            {"id": 233, "list": [{"content_id": 1, "title": "法尔伽【角色牌】", "icon": "https://obc/c.png", "ext": "{}"}]},
            {"id": 234, "list": [
                {"content_id": 10, "title": "烈风终坠", "icon": "https://obc/t.png",
                 "ext": json.dumps({"c_234": {"filter": {"text": '["类型/事件牌"]'}}})},
                {"content_id": 11, "title": "无标签杂项", "icon": "https://obc/n1.png",
                 "ext": json.dumps({"c_234": {"filter": {"text": "[]"}}})},
                {"content_id": 12, "title": "巧局卡", "icon": "https://obc/n2.png",
                 "ext": json.dumps({"c_234": {"filter": {"text": '["特殊模式/自行巧局"]'}}})},
                {"content_id": 13, "title": "已忽略效果", "icon": "https://obc/ign.png",
                 "ext": json.dumps({"c_234": {"filter": {"text": '["类型/支援牌"]'}}})},
            ]},
        ]}]}}
        cat = obc.fetch_obc_catalog(json_getter=lambda url, **kw: obc_payload)
        triage = {"ignored_non_hand": {"13": {"title": "已忽略效果"}}, "deferred_variants": {}}
        cands, noise = obc.find_incremental_token_candidates(cat, set(), set(), set(), triage)
        self.assertEqual([c["zh-HANS"] for c in cands], ["烈风终坠"])
        self.assertEqual(noise, 2)

        def fake_mys(url, **kw):
            if "getNewsList" in url:
                raise RuntimeError("primary news endpoint down")
            if "userPost" in url:
                return {"retcode": 0, "data": {"list": [
                    {"post": {"post_id": "79322732", "subject": "「月之八」版本更新说明"}}
                ]}}
            return {"retcode": 0, "data": {"post": {"post": {
                "post_id": "79322732",
                "subject": "「月之八」版本更新说明",
                "content": "<p>其他内容</p><p>「七圣召唤」玩法更新：新增角色牌法尔伽及对应天赋牌。</p><p>行动牌费用调整：由2改为1。</p>",
            }}}}

        ann = miyoushe.fetch_announcement("", json_getter=fake_mys)
        self.assertEqual(ann["post_id"], "79322732")
        self.assertEqual(ann["url"], "https://www.miyoushe.com/ys/article/79322732")
        self.assertTrue(any("法尔伽" in item.get("text", "") for item in ann["tcg_excerpts"]))

        # Long balance sections (>40 lines) must not be truncated while stopping at the next major heading.
        long_items = "".join(f"<p>{i}. 调整了行动牌「测试卡{i}」费用。</p>" for i in range(1, 66))
        long_html = f"<p>〓七圣召唤平衡性调整〓</p>{long_items}<p>九、其他调整</p><p>非七圣无关条目</p>"
        long_excerpts = miyoushe.extract_tcg_excerpts(long_html)
        self.assertEqual(len(long_excerpts), 1)
        self.assertIn("测试卡65", long_excerpts[0]["text"])
        self.assertNotIn("九、其他调整", long_excerpts[0]["text"])
        self.assertNotIn("非七圣无关条目", long_excerpts[0]["text"])

    def test_graceful_degradation_when_optional_sources_fail(self):
        with _temp_dir("degrade-") as tmp:
            root = Path(tmp)
            cards = root / "cards"
            _write_csv(cards / "generated/characters.csv", rules.CHAR_HEADERS, [])
            _write_csv(cards / "generated/actions.csv", rules.ACTION_HEADERS, [])
            _write_csv(cards / "generated/tokens.csv", rules.TOKEN_HEADERS, [])
            _write_csv(cards / "generated/share_code.csv", rules.SHARE_HEADERS, [])
            _write_csv(cards / "generated/artifacts.csv", rules.ARTIFACT_HEADERS, [])

            def fake_json(url, **kw):
                if "yatta.moe" in url and url.endswith("/gcg"):
                    return {"data": {"items": {"99": {"name": "测试事件", "type": "actionCard", "icon": "UI_Test"}}}}
                if "yatta.moe" in url:
                    return {"data": {"dictionary": {}}}
                raise RuntimeError("simulated upstream outage")

            def fake_dl(url, dest, **kw):
                Path(dest).write_bytes(_png_bytes((420, 720)))
                return {"ok": True, "format": "PNG", "converted_webp": False}

            batch = batch_mod.fetch_batch(
                "v9.9", cards_dir=cards, updates_dir=root / "batch",
                json_getter=fake_json, image_downloader=fake_dl,
            )
            self.assertTrue(batch["sources_status"]["yatta"]["ok"])
            self.assertFalse(batch["sources_status"]["cardsquare"]["ok"])
            self.assertFalse(batch["sources_status"]["obc"]["ok"])
            self.assertFalse(batch["sources_status"]["miyoushe"]["ok"])
            self.assertEqual(len(batch["actions"]), 1)


class WorkbookAndEagleTests(unittest.TestCase):
    def test_verify_workbook_zero_diff_and_mismatch_detection(self):
        with _temp_dir("wb-test-") as tmp:
            root = Path(tmp)
            cards = root / "cards"
            gen = cards / "generated"
            gen.mkdir(parents=True)
            for tbl in verify_workbook.EXPECTED_TABLES:
                (gen / f"{tbl}.csv").write_bytes(b"col1,col2\r\n1,ok\r\n")
            # Minimal isolated generate.py stub mimicking real export into ./generated/
            (cards / "generate.py").write_text(
                f"from pathlib import Path\n"
                f"src = Path({verify_workbook.WORKBOOK_FILENAME!r}).read_bytes()\n"
                f"out = Path('generated'); out.mkdir(exist_ok=True)\n"
                f"for name in ('characters.csv','actions.csv','tokens.csv','artifacts.csv','share_code.csv','language.csv'):\n"
                f"    (out / name).write_bytes(src if name == 'actions.csv' else b'col1,col2\\r\\n1,ok\\r\\n')\n",
                encoding="utf-8",
            )
            wb = root / "downloaded.xlsx"
            wb.write_bytes(b"col1,col2\r\n1,ok\r\n")
            ok_res = verify_workbook.verify_workbook(wb, cards)
            self.assertTrue(ok_res["ok"], ok_res)

            wb.write_bytes(b"col1,col2\r\n1,CHANGED\r\n")
            bad_res = verify_workbook.verify_workbook(wb, cards)
            self.assertFalse(bad_res["ok"])
            act_tbl = next(t for t in bad_res["tables"] if t["table"] == "actions")
            self.assertEqual(act_tbl["status"], "diff")

    def test_eagle_sync_dry_run_execute_and_offline_skip(self):
        with _temp_dir("eagle-") as tmp:
            cards = Path(tmp) / "cards"
            for sub in ("characters", "avatars", "actions", "actions/tokens"):
                (cards / sub).mkdir(parents=True)
            _write_csv(cards / "generated/characters.csv", rules.CHAR_HEADERS, [
                {"id": 0, "zh-HANS": "愚人众・冰萤术士"},
                {"id": 1, "zh-HANS": "B"},
            ])
            _write_csv(cards / "generated/actions.csv", rules.ACTION_HEADERS, [])
            _write_csv(cards / "generated/tokens.csv", rules.TOKEN_HEADERS, [])
            (cards / "characters/character_0_愚人众・冰萤术士.png").write_bytes(_png_bytes((10, 10)))
            (cards / "characters/character_1_B.png").write_bytes(_png_bytes((10, 10)))

            calls = []

            class FakeEagle(eagle_sync.EagleClient):
                def get_json(self, endpoint, params=None):
                    calls.append(("GET", endpoint, params))
                    if endpoint == "application/info":
                        return {"status": "success", "data": {"version": "4.0.0"}}
                    if endpoint == "folder/list":
                        return {"status": "success", "data": [
                            {"id": "root7", "name": "七圣", "children": [
                                {"id": "f_ch", "name": "characters", "children": []},
                                {"id": "f_av", "name": "avatars", "children": []},
                                {"id": "f_ac", "name": "actions", "children": [
                                    {"id": "f_tk", "name": "tokens", "children": []},
                                ]},
                            ]}
                        ]}
                    if endpoint == "item/list":
                        if (params or {}).get("folders") == "f_ch":
                            return {"status": "success", "data": [{"name": "character_0_愚人众·冰萤术士"}]}
                        return {"status": "success", "data": []}
                    raise AssertionError(endpoint)

                def post_json(self, endpoint, payload):
                    calls.append(("POST", endpoint, payload))
                    return {"status": "success"}

            dry = eagle_sync.plan_and_sync_eagle(cards, execute=False, client=FakeEagle())
            self.assertTrue(dry["ok"])
            self.assertEqual(dry["total_to_add"], 1)
            self.assertEqual(dry["added"], 0)
            self.assertFalse(any(m == "POST" for m, _, _ in calls))

            exe = eagle_sync.plan_and_sync_eagle(cards, execute=True, client=FakeEagle())
            self.assertTrue(exe["ok"])
            self.assertEqual(exe["added"], 1)
            posts = [p for m, _, p in calls if m == "POST"]
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0]["folderId"], "f_ch")
            self.assertEqual(posts[0]["items"][0]["name"], "character_1_B")

            class OfflineEagle(eagle_sync.EagleClient):
                def get_json(self, endpoint, params=None):
                    raise urllib.error.URLError("Connection refused")

            offline = eagle_sync.plan_and_sync_eagle(cards, execute=False, client=OfflineEagle())
            self.assertTrue(offline["ok"])
            self.assertTrue(offline["skipped"])


class CardStudioHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _temp_dir("studio-http-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cards = root / "cards"
        self.updates = root / "updates"
        _write_csv(self.cards / "generated/characters.csv", rules.CHAR_HEADERS, [
            {"id": i, "zh-HANS": f"角色{i}", "en-US": f"Char {i}", "ja-JP": f"キャラ{i}", "share_id": i + 1, "element": "Cryo"}
            for i in range(3)
        ])
        _write_csv(self.cards / "generated/actions.csv", rules.ACTION_HEADERS, [
            {"id": i, "zh-HANS": f"旧行动{i}", "en-US": f"Old Act {i}", "ja-JP": f"旧{i}", "share_id": 4 + i,
             "type": "Event", "element": "Same", "cost": "1", "snapshot_top": 250}
            for i in range(20)
        ])
        _write_csv(self.cards / "generated/tokens.csv", rules.TOKEN_HEADERS, [])
        _write_csv(self.cards / "generated/share_code.csv", rules.SHARE_HEADERS, [
            {"share_id": i + 1, "name": f"角色{i}", "is_character": 1, "internal_id": i} for i in range(3)
        ] + [
            {"share_id": 4 + i, "name": f"旧行动{i}", "is_character": 0, "internal_id": i} for i in range(20)
        ])
        _write_csv(self.cards / "generated/artifacts.csv", rules.ARTIFACT_HEADERS, [])
        (self.cards / "costs").mkdir(parents=True, exist_ok=True)
        (self.cards / "costs/Same.png").write_bytes(_png_bytes((32, 32)))
        (self.cards / "empty.png").write_bytes(_png_bytes((420, 720)))

        bdir = self.updates / "v7.9"
        (bdir / "images").mkdir(parents=True)
        (bdir / "images/act_new.png").write_bytes(_png_bytes((420, 720)))
        batch_mod.save_batch(bdir, {
            "schema_version": 1, "version": "v7.9", "game_version": "7.9",
            "sources_status": {"yatta": {"ok": True}},
            "announcement": {"post_id": "1", "title": "7.9", "url": "https://www.miyoushe.com/ys/article/1", "tcg_excerpts": []},
            "characters": [],
            "actions": [
                {"yatta_id": "331", "zh-HANS": "测试新卡", "ja-JP": "テスト", "en-US": "Test New",
                 "type": "Event", "element": "Same", "cost": "1", "snapshot_top": 250, "snapshot_tier": 3,
                 "share_id": "3", "character_share_id": "", "icon_name": "act_new"},
            ],
            "tokens": [], "token_candidates": [], "patches": [],
            "artifacts_plan": {"anchor_internal_id": 104, "has_new_artifacts": False, "ordered_entries": []},
            "share_codes": {"input_codes": [], "analysis": None},
            "workflow_state": dict(batch_mod.DEFAULT_WORKFLOW_STATE),
        })

        self.server = create_studio_server(
            repo_root=root, cards_dir=self.cards, updates_root=self.updates,
            assets_dir=root / "assets", logs_dir=root / "logs", instance_file=root / "instance.json", port=0,
        )
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()

    def _req(self, method, path, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            self.base_url + path, data=data, method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def _app_props(self, patch="0", beta="1", version="1.3.15"):
        (self.server.studio_ctx.repo_root / "Directory.Build.props").write_text(
            f"<Project><VersionNumber>{version}</VersionNumber><BetaNumber>{beta}</BetaNumber>"
            f"<PatchNumber>{patch}</PatchNumber></Project>", encoding="utf-8",
        )

    def _app_batch(self):
        status, raw = self._req("GET", "/api/batch/_app_release")
        self.assertEqual(status, 200, raw)
        return json.loads(raw)["batch"]

    def _app_flags(self, **flags):
        batch = self._app_batch()
        batch["workflow_state"].update(flags)
        batch_mod.save_batch(self.updates / "_app_release", batch)
        return batch

    def _wait_job(self, raw):
        import time
        job_id = json.loads(raw)["job_id"]
        for _ in range(200):
            _, response = self._req("GET", f"/api/jobs/{job_id}")
            job = json.loads(response)["job"]
            if job["status"] != "running":
                return job
            time.sleep(0.01)
        self.fail("Background job did not complete")

    def test_app_only_lazy_init_listing_route_guards_and_restricted_save(self):
        self._app_props()
        before = {str(p.relative_to(self.cards)): p.read_bytes() for p in self.cards.rglob("*") if p.is_file()}
        with mock.patch("cicd.card_studio.web.server.refresh_batch_image_health", side_effect=AssertionError("card hydration")):
            batch = self._app_batch()
            self.assertEqual(batch["mode"], "app_only")
            self.assertEqual(batch["app_props_key"], "1.3.15|1|0")
            status, raw = self._req("POST", "/api/batch/_app_release/save", {
                "changelog_draft": "notes", "patch_notes_draft": "patch", "manual_checklist": {"git_review_commit": True},
                "app_props_key": batch["app_props_key"], "workflow_state": {"built": True},
                "mode": "cards", "version": "v9", "actions": [{"injected": True}],
            })
            self.assertEqual(status, 200, raw)
            saved = json.loads(raw)["batch"]
            self.assertEqual(saved["actions"], [])
            self.assertEqual(saved["mode"], "app_only")
            self.assertEqual(saved["version"], "_app_release")
            self.assertFalse(saved["workflow_state"]["built"])
            self.assertTrue(saved["manual_checklist"]["git_review_commit"])
        self.assertEqual({p.name for p in (self.updates / "_app_release").iterdir()}, {"batch.json"})
        status, raw = self._req("GET", "/api/batch/_app_release")
        bundle = json.loads(raw)
        self.assertIsNone(bundle["review_hints"])
        self.assertIsNone(bundle["qq_paste"])
        self.assertEqual(bundle["rollback_info"], {"available": False})
        alias = batch_mod.make_app_only_batch()
        alias["version"] = "alias"
        batch_mod.save_batch(self.updates / "alias", alias)
        self.assertEqual([b["version"] for b in json.loads(self._req("GET", "/api/batches")[1])["batches"]], ["v7.9"])
        for action in (
            "fetch", "rescan-obc", "enrich-tokens", "announcement", "decode-share-codes", "insert-placeholder",
            "encode-test-codes", "upload-image", "switch-image-source", "dry-run", "apply-and-build", "rollback", "reset-draft", "eagle-sync",
        ):
            with self.subTest(action=action):
                self.assertEqual(self._req("POST", f"/api/batch/_app_release/{action}", {})[0], 400)
        self.assertEqual(self._req("GET", "/api/batch/_app_release/qq-paste")[0], 400)
        # Windows case/trailing-dot/whitespace aliases must be rejected uniformly without touching _app_release.
        for alias, url_alias in (("_APP_RELEASE", "_APP_RELEASE"), ("_app_release.", "_app_release."), (" _app_release ", "%20_app_release%20")):
            with self.subTest(alias=alias):
                self.assertEqual(self._req("GET", f"/api/batch/{url_alias}")[0], 400)
                self.assertEqual(self._req("GET", f"/api/batch/{url_alias}/qq-paste")[0], 400)
                self.assertEqual(self._req("GET", f"/api/eagle/status?version={url_alias}")[0], 400)
                self.assertEqual(self._req("POST", f"/api/batch/{url_alias}/save", {
                    "actions": [{"injected": True}], "workflow_state": {"built": True},
                })[0], 400)
                self.assertEqual(self._req("POST", f"/api/batch/{url_alias}/fetch", {})[0], 400)
                self.assertEqual(self._req("POST", f"/api/batch/{url_alias}/run-stage3-pipeline", {"sync": True})[0], 400)
                self.assertEqual(self._req("POST", "/api/ops/build", {"version": alias})[0], 400)
                self.assertEqual(self._req("POST", "/api/ops/verify-fast", {"version": alias, "sync": True})[0], 400)
                self.assertEqual(self._req("POST", "/api/ops/package", {"version": alias, "mode": "patch"})[0], 400)
                self.assertEqual(self._req("POST", "/api/props", {"version": alias, "version_number": "1.9.9"})[0], 400)
                self.assertEqual(self._req("POST", "/api/qq-docs/diff", {"version": alias, "sync": True})[0], 400)
                self.assertEqual(self._req("POST", "/api/ops/release-dry-run", {"version": alias, "changelog": "x"})[0], 400)
                self.assertEqual(self._req("POST", "/api/ops/release-execute", {
                    "version": alias, "confirm_tag": "v1.3.15-beta1", "changelog": "zh\n----------\nen\n----------\nja",
                })[0], 400)
        still_clean = self._app_batch()
        self.assertEqual(still_clean["actions"], [])
        self.assertFalse(still_clean["workflow_state"]["built"])
        self.assertEqual(still_clean["app_props_key"], "1.3.15|1|0")
        self.assertEqual(before, {str(p.relative_to(self.cards)): p.read_bytes() for p in self.cards.rglob("*") if p.is_file()})
        self.assertFalse((self.updates / "_app_release/.rollback").exists())

    def test_app_only_props_cycle_reset_from_disk_and_card_api_and_stale_save(self):
        self._app_props()
        batch = self._app_flags(built=True, fast_verified=True, packaged=True, workbook_verified=True, qq_sync_pending=True)
        batch.update(changelog_draft="keep", patch_notes_draft="patch", manual_checklist={"git_review_commit": True})
        batch_mod.save_batch(self.updates / "_app_release", batch)
        self._app_props(patch="1")
        fresh = self._app_batch()
        self.assertEqual(fresh["manual_checklist"], {})
        self.assertEqual(fresh["changelog_draft"], "keep")
        self.assertEqual(fresh["patch_notes_draft"], "patch")
        self.assertTrue(fresh["workflow_state"]["qq_sync_pending"])
        self.assertFalse(fresh["workflow_state"]["built"])
        self._req("POST", "/api/batch/_app_release/save", {
            "app_props_key": batch["app_props_key"], "manual_checklist": {"git_review_commit": True},
        })
        self.assertEqual(self._app_batch()["manual_checklist"], {})
        for version, patch in (("v7.9", "2"), ("_app_release", "3")):
            self._app_flags(built=True)
            status, raw = self._req("POST", "/api/props", {
                "version": version, "version_number": "1.3.15", "beta_number": "1", "patch_number": patch,
            })
            self.assertEqual(status, 200, raw)
            self.assertFalse(self._app_batch()["workflow_state"]["built"])
            self.assertEqual(self._app_batch()["app_props_key"], f"1.3.15|1|{patch}")

    def test_app_only_props_lock_conflicts_are_symmetric_and_atomic(self):
        self._app_props()
        ctx = self.server.studio_ctx
        for domain in ("cards_write", "build_pkg", "qq_docs", "props_write"):
            with self.subTest(domain=domain):
                self.assertTrue(ctx._domain_locks.try_acquire(domain)[0])
                try:
                    status, raw = self._req("POST", "/api/props", {"version_number": "1.4.0"})
                    self.assertEqual(status, 409, raw)
                finally:
                    ctx._domain_locks.release(domain)
        self.assertEqual(self._app_batch()["app_props_key"], "1.3.15|1|0")
        # Card pipeline transition cards_write -> build_pkg never overlaps props_write.
        self.assertTrue(ctx._domain_locks.try_acquire("cards_write")[0])
        try:
            self.assertFalse(ctx._domain_locks.try_acquire("props_write")[0])
            ctx._domain_locks.downgrade("cards_write", "build_pkg")
            self.assertEqual(ctx._domain_locks.active_domains(), ["build_pkg"])
            self.assertFalse(ctx._domain_locks.try_acquire("props_write")[0])
        finally:
            ctx._domain_locks.release("build_pkg")
        # Synchronous card Stage 3 pipeline holds cards_write across compile/verify and blocks /api/props with 409.
        bdir = self.updates / "v7.9"
        card_batch = batch_mod.load_batch(bdir)
        card_batch["workflow_state"].update({"dry_run_ok": True, "applied": True, "db_built": True, "built": False, "fast_verified": False})
        batch_mod.save_batch(bdir, card_batch)
        props_statuses = []

        def check_props_blocked_during_sync_build(log_fn, configuration="Release"):
            props_statuses.append(self._req("POST", "/api/props", {"version_number": "1.4.0"})[0])

        with mock.patch.object(ctx, "run_msbuild", side_effect=check_props_blocked_during_sync_build), \
                mock.patch.object(ctx, "run_release_smoke_and_fast_verify", return_value={"fast_cases": 1}):
            st_pipe, raw_pipe = self._req("POST", "/api/batch/v7.9/run-stage3-pipeline", {"sync": True})
            self.assertEqual(st_pipe, 200, raw_pipe)
        self.assertEqual(props_statuses, [409])
        self.assertEqual(self._app_batch()["app_props_key"], "1.3.15|1|0")
        entered, release = threading.Event(), threading.Event()
        from cicd.card_studio.web import server as server_mod
        real_write = server_mod.write_build_props

        def paused_write(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return real_write(*args, **kwargs)

        responses = []
        with mock.patch.object(server_mod, "write_build_props", side_effect=paused_write):
            thread = threading.Thread(target=lambda: responses.append(self._req("POST", "/api/props", {"version_number": "1.4.0"})))
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertFalse(ctx._domain_locks.try_acquire("cards_write")[0])
                self.assertFalse(ctx._domain_locks.try_acquire("build_pkg")[0])
                self.assertFalse(ctx._domain_locks.try_acquire("qq_docs")[0])
            finally:
                release.set()
                thread.join(5)
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(ctx._domain_locks.active_domains(), [])

    def test_app_only_pipeline_resume_build_verify_and_package_flags(self):
        self._app_props()
        ctx = self.server.studio_ctx
        seen = []

        def build(log, configuration):
            self.assertEqual(configuration, "Release")
            seen.append(("build", ctx._domain_locks.active_domains()))

        def verify(log):
            seen.append(("verify", ctx._domain_locks.active_domains()))
            return {"passed_tests": 258}

        with mock.patch.object(ctx, "run_msbuild", side_effect=build) as build_mock, \
                mock.patch.object(ctx, "run_app_only_smoke_and_tests", side_effect=verify) as verify_mock, \
                mock.patch.object(ctx, "run_db_build", side_effect=AssertionError("DB")), \
                mock.patch.object(ctx, "run_release_smoke_and_fast_verify", side_effect=AssertionError("recognition")):
            status, raw = self._req("POST", "/api/batch/_app_release/run-stage3-pipeline", {"sync": True})
            self.assertEqual(status, 200, raw)
            self.assertEqual([s["id"] for s in json.loads(raw)["result"]["steps"]], ["build", "verify"])
            self.assertEqual(seen, [("build", ["build_pkg"]), ("verify", ["build_pkg"])])
            status, raw = self._req("POST", "/api/batch/_app_release/run-stage3-pipeline", {"sync": True})
            self.assertEqual([s["status"] for s in json.loads(raw)["result"]["steps"]], ["skipped", "skipped"])
            build_mock.assert_called_once()
            verify_mock.assert_called_once()
            self._app_flags(packaged=True, packaged_mode="full", release_dry_run_ok=True)
            status, raw = self._req("POST", "/api/ops/build", {"version": "_app_release"})
            self.assertEqual(status, 202, raw)
            self.assertEqual(self._wait_job(raw)["status"], "done")
            wf = self._app_batch()["workflow_state"]
            for key in ("fast_verified", "packaged", "packaged_mode", "release_dry_run_ok"):
                self.assertFalse(wf[key])
            self._req("POST", "/api/ops/verify-fast", {"version": "_app_release", "sync": True})
            self.assertTrue(self._app_batch()["workflow_state"]["fast_verified"])
            self._app_flags(built=False, fast_verified=False)
            self._req("POST", "/api/ops/verify-fast", {"version": "_app_release", "sync": True})
            self.assertFalse(self._app_batch()["workflow_state"]["fast_verified"])
            self._app_flags(built=True, fast_verified=True)
            with mock.patch.object(ctx, "run_publish_and_package"):
                status, raw = self._req("POST", "/api/ops/package", {"version": "_app_release", "mode": "patch"})
                self.assertEqual(self._wait_job(raw)["status"], "done")
            wf = self._app_batch()["workflow_state"]
            self.assertTrue(wf["fast_verified"])
            self.assertTrue(wf["packaged"])
            self.assertEqual(wf["packaged_mode"], "patch")

        # Failed explicit verify-fast rerun clears fast_verified & release_dry_run_ok while preserving built,
        # so the one-click pipeline skips build and re-runs verify.
        self._app_flags(built=True, fast_verified=True, packaged=True, packaged_mode="patch", release_dry_run_ok=True)
        with mock.patch.object(ctx, "run_app_only_smoke_and_tests", side_effect=RuntimeError("Main smoke failed")):
            st_vf_fail, raw_vf_fail = self._req("POST", "/api/ops/verify-fast", {"version": "_app_release"})
            self.assertEqual(st_vf_fail, 202, raw_vf_fail)
            self.assertEqual(self._wait_job(raw_vf_fail)["status"], "error")
        wf_after_vf_fail = self._app_batch()["workflow_state"]
        self.assertTrue(wf_after_vf_fail["built"])
        self.assertFalse(wf_after_vf_fail["fast_verified"])
        self.assertFalse(wf_after_vf_fail["release_dry_run_ok"])
        with mock.patch.object(ctx, "run_msbuild", side_effect=AssertionError("build should be skipped")), \
                mock.patch.object(ctx, "run_app_only_smoke_and_tests", return_value={"passed_tests": 258}) as verify_rerun:
            st_res, raw_res = self._req("POST", "/api/batch/_app_release/run-stage3-pipeline", {"sync": True})
            self.assertEqual(st_res, 200, raw_res)
            self.assertEqual([s["status"] for s in json.loads(raw_res)["result"]["steps"]], ["skipped", "done"])
            verify_rerun.assert_called_once()

        # Failed explicit Release rebuild clears built, fast_verified, packaged, and release_dry_run_ok;
        # Debug rebuild leaves Release flags intact.
        self._app_flags(built=True, fast_verified=True, packaged=True, packaged_mode="full", release_dry_run_ok=True)
        with mock.patch.object(ctx, "run_msbuild", side_effect=RuntimeError("Debug compile failed")):
            st_dbg, raw_dbg = self._req("POST", "/api/ops/build", {"version": "_app_release", "configuration": "Debug"})
            self.assertEqual(st_dbg, 202, raw_dbg)
            self.assertEqual(self._wait_job(raw_dbg)["status"], "error")
        wf_after_dbg = self._app_batch()["workflow_state"]
        self.assertTrue(wf_after_dbg["built"] and wf_after_dbg["fast_verified"] and wf_after_dbg["release_dry_run_ok"])
        with mock.patch.object(ctx, "run_msbuild", side_effect=RuntimeError("Release compile failed")):
            st_rel, raw_rel = self._req("POST", "/api/ops/build", {"version": "_app_release", "configuration": "Release"})
            self.assertEqual(st_rel, 202, raw_rel)
            self.assertEqual(self._wait_job(raw_rel)["status"], "error")
        wf_after_rel_fail = self._app_batch()["workflow_state"]
        for key in ("built", "fast_verified", "packaged", "packaged_mode", "release_dry_run_ok"):
            self.assertFalse(wf_after_rel_fail[key], key)

        # Failed explicit package rerun clears packaged/release_dry_run_ok while preserving built and fast_verified.
        self._app_flags(built=True, fast_verified=True, packaged=True, packaged_mode="patch", release_dry_run_ok=True)
        with mock.patch.object(ctx, "run_publish_and_package", side_effect=RuntimeError("ISCC failed")):
            st_pkg_fail, raw_pkg_fail = self._req("POST", "/api/ops/package", {"version": "_app_release", "mode": "full"})
            self.assertEqual(st_pkg_fail, 202, raw_pkg_fail)
            self.assertEqual(self._wait_job(raw_pkg_fail)["status"], "error")
        wf_after_pkg_fail = self._app_batch()["workflow_state"]
        self.assertTrue(wf_after_pkg_fail["built"])
        self.assertTrue(wf_after_pkg_fail["fast_verified"])
        self.assertFalse(wf_after_pkg_fail["packaged"])
        self.assertEqual(wf_after_pkg_fail["packaged_mode"], "")
        self.assertFalse(wf_after_pkg_fail["release_dry_run_ok"])

    def test_app_only_stale_background_completions_do_not_credit_new_cycle(self):
        ctx = self.server.studio_ctx
        for endpoint, runner in (("build", "run_msbuild"), ("verify-fast", "run_app_only_smoke_and_tests"), ("package", "run_publish_and_package")):
            with self.subTest(endpoint=endpoint):
                self._app_props(patch="0")
                self._app_flags(built=True)

                def change_props(*args, **kwargs):
                    self._app_props(patch="1")
                    return {"passed_tests": 258}

                with mock.patch.object(ctx, runner, side_effect=change_props):
                    status, raw = self._req("POST", f"/api/ops/{endpoint}", {"version": "_app_release"})
                    self.assertEqual(status, 202, raw)
                    self.assertEqual(self._wait_job(raw)["status"], "done")
                wf = self._app_batch()["workflow_state"]
                self.assertFalse(wf["built"])
                self.assertFalse(wf["fast_verified"])
                self.assertFalse(wf["packaged"])

    def test_app_only_localization_gate_partial_failure_and_global_latch(self):
        from cicd.card_studio.web import server as server_mod
        self._app_props()
        ctx = self.server.studio_ctx
        drift = {"available": True, "missing_in_csv": ["NewKey"]}
        good = {"ok": True, "has_conflicts": False, "has_changes": False, "verify": {"ok": True}}
        body = {"version": "_app_release", "changelog": "zh\n----------\nen\n----------\nja", "confirm_tag": "v1.3.15-beta1"}
        with mock.patch.object(server_mod, "check_language_resx_drift", side_effect=lambda *args: dict(drift)):
            for gate in ({"missing_in_csv": ["NewKey"]}, {"value_diffs": ["Changed"]}, {"error": "missing language.csv"}):
                drift.clear()
                drift.update(available=True, **gate)
                for route in ("release-dry-run", "release-execute"):
                    self.assertEqual(self._req("POST", f"/api/ops/{route}", body)[0], 400)
            drift.clear()
            drift.update(available=True, missing_in_csv=["NewKey"])

            def partial_sync(**kwargs):
                self.assertTrue(batch_mod.load_batch(self.updates / "_app_release")["workflow_state"]["qq_sync_pending"])
                drift.clear()
                drift.update(available=True, csv_only=["HistoricalKey"])
                raise RuntimeError("Remote write failed after CSV sync")

            with mock.patch.object(server_mod, "sync_qq_docs", side_effect=partial_sync):
                status, _ = self._req("POST", "/api/qq-docs/sync", {"version": "_app_release", "confirm": True, "sync": True})
                self.assertEqual(status, 500)
            self.assertTrue(self._app_batch()["workflow_state"]["qq_sync_pending"])
            with mock.patch.object(server_mod, "sync_qq_docs", return_value=good):
                self._req("POST", "/api/qq-docs/diff", {"version": "_app_release", "sync": True})
                self.assertFalse(self._app_batch()["workflow_state"]["workbook_verified"])
                self.assertEqual(self._req("POST", "/api/ops/release-dry-run", body)[0], 400)
                self._req("POST", "/api/qq-docs/sync", {"version": "_app_release", "confirm": True, "sync": True})
            self.assertFalse(self._app_batch()["workflow_state"]["qq_sync_pending"])
            self.assertTrue(self._app_batch()["workflow_state"]["workbook_verified"])
            self._app_flags(workbook_verified=False)
            with mock.patch.object(server_mod.subprocess, "run", return_value=mock.Mock(stdout='{"ok":true}', stderr="", returncode=0)):
                self.assertEqual(self._req("POST", "/api/ops/release-dry-run", body)[0], 200)
            drift["value_diffs"] = ["Changed"]

            def sync_csv(*args, **kwargs):
                self.assertTrue(batch_mod.load_batch(self.updates / "_app_release")["workflow_state"]["qq_sync_pending"])
                drift.pop("value_diffs")
                return {"added": 0, "updated": 1}

            with mock.patch.object(server_mod, "sync_resx_to_language_csv", side_effect=sync_csv):
                self.assertEqual(self._req("POST", "/api/language/sync-resx", {})[0], 200)
            self.assertTrue(self._app_batch()["workflow_state"]["qq_sync_pending"])
            with mock.patch.object(server_mod, "sync_qq_docs", return_value=good):
                self._req("POST", "/api/qq-docs/sync", {"version": "v7.9", "confirm": True, "sync": True})
            self.assertFalse(self._app_batch()["workflow_state"]["qq_sync_pending"])
            drift["missing_in_csv"] = ["NewerKey"]
            with mock.patch.object(server_mod, "sync_qq_docs", side_effect=partial_sync):
                self._req("POST", "/api/qq-docs/sync", {"version": "v7.9", "confirm": True, "sync": True})
            self.assertTrue(self._app_batch()["workflow_state"]["qq_sync_pending"])

            # RESX edit appearing after pre-check (during remote inspection) still latches before CSV mutation.
            self._app_flags(qq_sync_pending=False, workbook_verified=False)
            drift.clear()
            drift.update(available=True)
            from cicd.card_studio import qq_docs as qq_docs_mod
            fake_diff = {
                "ok": True, "has_conflicts": False, "has_changes": True,
                "file_info": {},
                "sheets": {
                    "language": {"resx_sync_needed": True, "appends": [], "cell_updates": [{"key": "LateKey"}], "row_insertions": [], "conflicts": []},
                    "characters": {"appends": [], "cell_updates": [], "row_insertions": [], "conflicts": []},
                    "actions": {"appends": [], "cell_updates": [], "row_insertions": [], "conflicts": []},
                    "tokens": {"appends": [], "cell_updates": [], "row_insertions": [], "conflicts": []},
                    "artifacts": {"appends": [], "cell_updates": [], "row_insertions": [], "conflicts": []},
                },
            }

            def fake_resx_mutation(*args, **kwargs):
                self.assertTrue(batch_mod.load_batch(self.updates / "_app_release")["workflow_state"]["qq_sync_pending"])
                return {"added": 1, "updated": 0}

            with mock.patch.object(qq_docs_mod, "resolve_all_credentials", return_value={
                    "TENCENT_DOCS_TOKEN": {"value": "tok"}, "TENCENT_DOCS_FILE_ID": {"value": "fid"},
                }), \
                mock.patch.object(qq_docs_mod, "diff_remote_workbook", return_value=fake_diff), \
                mock.patch.object(qq_docs_mod, "sync_resx_to_language_csv", side_effect=fake_resx_mutation) as mut, \
                mock.patch.object(qq_docs_mod, "check_language_resx_drift", return_value={"available": True}), \
                mock.patch.object(qq_docs_mod, "_apply_sheet_plan", side_effect=RuntimeError("remote write failed")):
                st_late, _ = self._req("POST", "/api/qq-docs/sync", {"version": "_app_release", "confirm": True, "sync": True})
                self.assertEqual(st_late, 500)
                mut.assert_called_once()
            self.assertTrue(self._app_batch()["workflow_state"]["qq_sync_pending"])
            self.assertEqual(self._req("POST", "/api/ops/release-dry-run", body)[0], 400)

    def test_app_only_workbook_and_qq_stale_completions(self):
        from cicd.card_studio.web import server as server_mod
        ctx = self.server.studio_ctx
        self._app_props()
        self._app_flags(qq_sync_pending=True)
        payload = {"workbook_path": str(ctx.repo_root / "fixture.xlsx"), "save_local_copy": False}
        with mock.patch.object(server_mod, "verify_workbook", return_value={"ok": True}), \
                mock.patch.object(server_mod, "check_language_resx_drift", return_value={"available": True, "error": "CSV missing"}):
            self._req("POST", "/api/batch/_app_release/verify-workbook", payload)
        self.assertTrue(self._app_batch()["workflow_state"]["qq_sync_pending"])

        def stale_verify(*args, **kwargs):
            self._app_props(patch="1")
            return {"ok": True, "verify": {"ok": True}, "has_conflicts": False}

        for endpoint, target, request in (
            ("/api/batch/_app_release/verify-workbook", "verify_workbook", payload),
            ("/api/qq-docs/sync", "sync_qq_docs", {"version": "_app_release", "confirm": True, "sync": True}),
        ):
            with self.subTest(endpoint=endpoint):
                self._app_props(patch="0")
                self._app_flags(qq_sync_pending=True)
                with mock.patch.object(server_mod, target, side_effect=stale_verify):
                    self._req("POST", endpoint, request)
                wf = self._app_batch()["workflow_state"]
                self.assertTrue(wf["qq_sync_pending"])
                self.assertFalse(wf["workbook_verified"])
        with mock.patch.object(server_mod, "verify_workbook", return_value={"ok": True}):
            self._req("POST", "/api/batch/_app_release/verify-workbook", payload)
        self.assertFalse(self._app_batch()["workflow_state"]["qq_sync_pending"])
        self.assertTrue(self._app_batch()["workflow_state"]["workbook_verified"])

    def test_release_execute_rejections_never_clobber_notes_and_revalidate_after_lock(self):
        from cicd.card_studio.web import server as server_mod
        self._app_props(patch="2")
        ctx = self.server.studio_ctx
        self._app_batch()
        patch_file = ctx.repo_root / "publish/Patch2.md"
        patch_file.parent.mkdir()
        notes_file = self.updates / "_app_release/changelog_draft.md"
        patch_file.write_text("original patch", encoding="utf-8")
        notes_file.write_text("original notes", encoding="utf-8")
        body = {"version": "_app_release", "confirm_tag": "v1.3.15-beta1", "changelog": "zh\n----------\nen\n----------\nja", "patch_notes": "new patch"}
        for invalid in ({"confirm_tag": "wrong"}, {"changelog": "invalid"}):
            self.assertEqual(self._req("POST", "/api/ops/release-execute", {**body, **invalid})[0], 400)
        self.assertTrue(ctx._domain_locks.try_acquire("build_pkg")[0])
        try:
            self.assertEqual(self._req("POST", "/api/ops/release-execute", body)[0], 409)
        finally:
            ctx._domain_locks.release("build_pkg")
        original_start = ctx.start_domain_job

        def change_before_lock(domain, name, target):
            self._app_props(patch="3")
            return original_start(domain, name, target)

        with mock.patch.object(ctx, "start_domain_job", side_effect=change_before_lock), \
                mock.patch.object(ctx, "run_subprocess_logged") as publish:
            status, raw = self._req("POST", "/api/ops/release-execute", body)
            self.assertEqual(status, 202, raw)
            self.assertEqual(self._wait_job(raw)["status"], "error")
            publish.assert_not_called()
        self._app_props(patch="2")
        drift = {"available": True}

        def drift_before_lock(domain, name, target):
            drift["error"] = "language.csv missing"
            return original_start(domain, name, target)

        with mock.patch.object(ctx, "start_domain_job", side_effect=drift_before_lock), \
                mock.patch.object(server_mod, "check_language_resx_drift", side_effect=lambda *args: dict(drift)), \
                mock.patch.object(ctx, "run_subprocess_logged") as publish:
            status, raw = self._req("POST", "/api/ops/release-execute", body)
            self.assertEqual(self._wait_job(raw)["status"], "error")
            publish.assert_not_called()
        self.assertEqual(patch_file.read_text(encoding="utf-8"), "original patch")
        self.assertEqual(notes_file.read_text(encoding="utf-8"), "original notes")
        self.assertFalse((patch_file.parent / "Patch3.md").exists())

    def test_app_only_release_completion_checks_cycle_and_saved_notes(self):
        from cicd.card_studio.web import server as server_mod
        ctx = self.server.studio_ctx
        self._app_props()
        body = {"version": "_app_release", "confirm_tag": "v1.3.15-beta1", "changelog": "zh\n----------\nen\n----------\nja", "patch_notes": "patch"}
        self._req("POST", "/api/batch/_app_release/save", {"changelog_draft": body["changelog"], "patch_notes_draft": "patch"})

        def preview(*args, **kwargs):
            self.assertEqual(ctx._domain_locks.active_domains(), ["build_pkg"])
            return mock.Mock(stdout='{"ok":true}', stderr="", returncode=0)

        with mock.patch.object(server_mod.subprocess, "run", side_effect=preview):
            self.assertEqual(self._req("POST", "/api/ops/release-dry-run", body)[0], 200)
        self.assertTrue(self._app_batch()["workflow_state"]["release_dry_run_ok"])
        for key in ("changelog_draft", "patch_notes_draft"):
            def edited_preview(*args, **kwargs):
                batch = batch_mod.load_batch(self.updates / "_app_release")
                batch[key] = "edited"
                batch["workflow_state"]["release_dry_run_ok"] = False
                batch_mod.save_batch(self.updates / "_app_release", batch)
                return preview()

            with mock.patch.object(server_mod.subprocess, "run", side_effect=edited_preview):
                self._req("POST", "/api/ops/release-dry-run", body)
            self.assertFalse(self._app_batch()["workflow_state"]["release_dry_run_ok"])

        def stale_preview(*args, **kwargs):
            self._app_props(patch="1")
            return preview()

        with mock.patch.object(server_mod.subprocess, "run", side_effect=stale_preview):
            self._req("POST", "/api/ops/release-dry-run", body)
        self.assertFalse(self._app_batch()["workflow_state"]["release_dry_run_ok"])
        self._req("POST", "/api/batch/_app_release/save", {
            "changelog_draft": body["changelog"], "patch_notes_draft": body["patch_notes"],
        })
        with mock.patch.object(ctx, "run_subprocess_logged", return_value=(0, "published")):
            status, raw = self._req("POST", "/api/ops/release-execute", body)
            self.assertEqual(self._wait_job(raw)["status"], "done")
        self.assertTrue(self._app_batch()["workflow_state"]["release_published"])
        self._app_flags(release_published=False)

        def edited_publish(*args, **kwargs):
            self._req("POST", "/api/batch/_app_release/save", {"patch_notes_draft": "new notes"})
            return 0, "published"

        with mock.patch.object(ctx, "run_subprocess_logged", side_effect=edited_publish):
            status, raw = self._req("POST", "/api/ops/release-execute", body)
            self.assertEqual(self._wait_job(raw)["status"], "done")
        self.assertFalse(self._app_batch()["workflow_state"]["release_published"])
        self.assertFalse(self._app_batch()["workflow_state"]["release_dry_run_ok"])

        def stale_publish(*args, **kwargs):
            self._app_props(patch="2")
            return 0, "published"

        with mock.patch.object(ctx, "run_subprocess_logged", side_effect=stale_publish):
            status, raw = self._req("POST", "/api/ops/release-execute", body)
            self.assertEqual(self._wait_job(raw)["status"], "done")
        self.assertFalse(self._app_batch()["workflow_state"]["release_published"])

    def test_studio_api_end_to_end(self):
        st, html = self._req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b"LumiTracker Card Studio", html)

        st, raw = self._req("GET", "/api/batches")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["batches"][0]["version"], "v7.9")

        # Decode a share code with a gap (sid=24 missing -> gap at 24) and insert Unknown24 placeholder.
        code, _ = share_code.encode_share_code([1, 2, 3, 25] + [4] * 29, key=10)
        st, raw = self._req("POST", "/api/batch/v7.9/decode-share-codes", {"codes": [code], "apply_to_batch": True})
        data = json.loads(raw)
        self.assertEqual(st, 200)
        self.assertEqual(data["analysis"]["gaps"], [24])

        st, raw = self._req("POST", "/api/batch/v7.9/insert-placeholder", {"share_id": 24})
        self.assertEqual(st, 200)
        self.assertTrue(any(a["zh-HANS"] == "Unknown24" for a in json.loads(raw)["batch"]["actions"]))

        # Drag-and-drop PNG upload + health re-check.
        b64_png = base64.b64encode(_png_bytes((420, 720))).decode("ascii")
        st, raw = self._req("POST", "/api/batch/v7.9/upload-image", {
            "filename": "act_new.png", "data_base64": "data:image/png;base64," + b64_png,
            "kind": "card", "row_group": "actions", "row_index": 0,
        })
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["health"]["ok"])

        # Dry-run & QQ paste preview (zero mutations to cards/).
        st, raw = self._req("POST", "/api/batch/v7.9/dry-run", {})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["ok"])
        st, raw = self._req("GET", "/api/batch/v7.9/qq-paste")
        self.assertEqual(st, 200)
        self.assertIn("测试新卡", json.loads(raw)["qq_paste"]["actions_append_tsv"])

        # Encode test deck codes (random key).
        st, raw = self._req("POST", "/api/batch/v7.9/encode-test-codes", {"key": None})
        self.assertEqual(st, 200)
        self.assertGreaterEqual(len(json.loads(raw)["decks"]), 1)

        # Eagle sync refuses unconfirmed execute.
        st, raw = self._req("POST", "/api/batch/v7.9/eagle-sync", {"execute": True, "confirm": False})
        self.assertEqual(st, 400)

        # Changelog validator.
        st, raw = self._req("POST", "/api/changelog/validate", {"text": "中\n----------\nEN\n----------\n日"})
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["ok"])

    def test_existing_token_next_id_in_state(self):
        st, raw = self._req("GET", "/api/state")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["existing_token_next_id"], 0)
        _write_csv(self.cards / "generated/tokens.csv", rules.TOKEN_HEADERS, [
            {"id": 0, "zh-HANS": "旧衍生0", "ja-JP": "旧0", "en-US": "Old 0", "type": "Token", "element": "Same", "cost": "0", "snapshot_top": 250},
            {"id": 57, "zh-HANS": "旧衍生57", "ja-JP": "旧57", "en-US": "Old 57", "type": "Token", "element": "Same", "cost": "1", "snapshot_top": 250},
        ])
        st, raw = self._req("GET", "/api/state")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["existing_token_next_id"], 58)

    def test_apply_rollback_and_reset_draft_preserve_edits(self):
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["actions"][0]["share_id"] = "24"
        batch["actions"][0]["snapshot_top"] = 310
        batch["changelog_draft"] = "Keep this draft"
        batch["workflow_state"]["snapshots_reviewed"] = True
        batch_mod.save_batch(bdir, batch)
        before = {p.relative_to(self.cards): p.read_bytes() for p in self.cards.rglob("*") if p.is_file()}
        st, raw = self._req("POST", "/api/batch/v7.9/apply-and-build", {"sync": True, "build_db": False})
        self.assertEqual(st, 200, raw)
        self.assertTrue(json.loads(raw)["rollback_info"]["available"])
        self.assertTrue(json.loads(raw)["batch"]["workflow_state"]["applied"])
        st, raw = self._req("GET", "/api/batch/v7.9")
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["rollback_info"]["available"])
        st, raw = self._req("POST", "/api/batch/v7.9/reset-draft", {})
        self.assertEqual(st, 400)
        self.assertEqual(json.loads(raw)["error"], "该批次已写入 cards/，清空草稿前请先执行「撤销写入」。")
        edited = batch_mod.load_batch(bdir)
        edited["actions"][0]["snapshot_top"] = 315
        for key in ("built", "fast_verified", "workbook_verified", "eagle_synced", "packaged", "release_dry_run_ok"):
            edited["workflow_state"][key] = True
        edited["workflow_state"]["packaged_mode"] = "full"
        batch_mod.save_batch(bdir, edited)
        st, raw = self._req("POST", "/api/batch/v7.9/rollback", {"rebuild_db": False})
        self.assertEqual(st, 200, raw)
        data = json.loads(raw)
        self.assertFalse(data["rollback_info"]["available"])
        for key in (
            "dry_run_ok", "applied", "db_built", "built", "fast_verified",
            "workbook_verified", "eagle_synced", "packaged", "release_dry_run_ok",
        ):
            self.assertFalse(data["batch"]["workflow_state"][key], f"Expected {key} reset on rollback")
        self.assertEqual(data["batch"]["workflow_state"]["packaged_mode"], "")
        self.assertTrue(data["batch"]["workflow_state"]["snapshots_reviewed"])
        after = {p.relative_to(self.cards): p.read_bytes() for p in self.cards.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        restored = batch_mod.load_batch(bdir)
        for key in ("characters", "actions", "tokens", "token_candidates", "patches", "artifacts_plan",
                    "share_codes", "announcement", "changelog_draft"):
            self.assertEqual(restored[key], edited[key])
        self.assertFalse((bdir / ".rollback").exists())
        st, raw = self._req("POST", "/api/batch/v7.9/reset-draft", {})
        self.assertEqual(st, 200, raw)
        self.assertFalse(bdir.exists())
        st, raw = self._req("GET", "/api/batches")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["batches"], [])

    def test_rollback_optional_database_rebuild_sync_and_background(self):
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["actions"][0]["share_id"] = "24"
        batch_mod.save_batch(bdir, batch)
        ctx = self.server.studio_ctx
        for sync in (True, False):
            st, raw = self._req("POST", "/api/batch/v7.9/apply-and-build", {"sync": True, "build_db": False})
            self.assertEqual(st, 200, raw)
            with mock.patch.object(ctx, "run_subprocess_logged", return_value=(0, "")) as run:
                with mock.patch.object(ctx.jobs, "start", side_effect=lambda name, work: (work(lambda line: None), "job-test")[1]) as start:
                    # Omitting rebuild_db defaults to True to keep cards/ and assets/ synchronized.
                    st, raw = self._req("POST", "/api/batch/v7.9/rollback", {"sync": sync})
                self.assertEqual(st, 200 if sync else 202, raw)
                cmd = run.call_args.args[0]
                self.assertIn("--images", cmd)
                self.assertIn(str(self.cards), cmd)
                self.assertTrue(any(str(arg).endswith("build_database.py") for arg in cmd))
                self.assertEqual(start.call_count, 0 if sync else 1)
                self.assertFalse(json.loads(raw)["rollback_info"]["available"])

    def test_workflow_invalidation_and_dry_run_logging(self):
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["actions"][0]["share_id"] = "24"
        batch["workflow_state"]["release_dry_run_ok"] = True
        batch_mod.save_batch(bdir, batch)
        st, raw = self._req("POST", "/api/batch/v7.9/dry-run", {})
        self.assertEqual(st, 200, raw)
        self.assertTrue(json.loads(raw)["batch"]["workflow_state"]["dry_run_ok"])
        log_text = self.server.studio_ctx.log_file.read_text(encoding="utf-8")
        self.assertIn("=== [Dry-Run v7.9] ===", log_text)

        # Editing an unapplied draft clears dry_run_ok; editing changelog clears release_dry_run_ok.
        edited = batch_mod.load_batch(bdir)
        edited["actions"][0]["snapshot_top"] = 275
        st, raw = self._req("POST", "/api/batch/v7.9/save", {"actions": edited["actions"]})
        self.assertEqual(st, 200, raw)
        self.assertFalse(json.loads(raw)["batch"]["workflow_state"]["dry_run_ok"])
        self.assertTrue(json.loads(raw)["batch"]["workflow_state"]["release_dry_run_ok"])

        st, raw = self._req("POST", "/api/batch/v7.9/save", {"changelog_draft": "Updated notes"})
        self.assertEqual(st, 200, raw)
        self.assertFalse(json.loads(raw)["batch"]["workflow_state"]["release_dry_run_ok"])

    def test_verify_fast_and_stage3_pipeline_fail_fast_and_resume(self):
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["actions"][0]["share_id"] = "24"
        batch_mod.save_batch(bdir, batch)
        ctx = self.server.studio_ctx

        # Standalone verify-fast runs before apply+build without prematurely marking fast_verified=True.
        with mock.patch.object(ctx, "run_release_smoke_and_fast_verify", return_value={"smoke": "PASS", "fast_cases": 5}) as verify_fn:
            st, raw = self._req("POST", "/api/ops/verify-fast", {"version": "v7.9", "sync": True})
        self.assertEqual(st, 200, raw)
        verify_fn.assert_called_once()
        self.assertFalse(json.loads(raw)["batch"]["workflow_state"]["fast_verified"])

        # Reset flags and test one-click Stage 3 pipeline fail-fast on Step 3 (build).
        batch = batch_mod.load_batch(bdir)
        batch["workflow_state"]["fast_verified"] = False
        batch_mod.save_batch(bdir, batch)
        with (
            mock.patch.object(ctx, "run_db_build") as db_fn,
            mock.patch.object(ctx, "run_msbuild", side_effect=RuntimeError("MSBuild error")) as build_fn,
            mock.patch.object(ctx, "run_release_smoke_and_fast_verify") as fast_fn,
        ):
            st, raw = self._req("POST", "/api/batch/v7.9/run-stage3-pipeline", {"sync": True})
        self.assertEqual(st, 500, raw)
        db_fn.assert_called_once()
        build_fn.assert_called_once()
        fast_fn.assert_not_called()
        mid_wf = batch_mod.load_batch(bdir)["workflow_state"]
        self.assertTrue(mid_wf["dry_run_ok"])
        self.assertTrue(mid_wf["applied"])
        self.assertTrue(mid_wf["db_built"])
        self.assertFalse(mid_wf["built"])
        self.assertFalse(mid_wf["fast_verified"])

        # Re-running the pipeline smart-resumes from Step 3 without re-applying cards/.
        with (
            mock.patch.object(ctx, "run_db_build") as db_fn2,
            mock.patch.object(ctx, "run_msbuild") as build_fn2,
            mock.patch.object(ctx, "run_release_smoke_and_fast_verify", return_value={"smoke": "PASS", "fast_cases": 5}) as fast_fn2,
        ):
            st, raw = self._req("POST", "/api/batch/v7.9/run-stage3-pipeline", {"sync": True})
        self.assertEqual(st, 200, raw)
        db_fn2.assert_not_called()
        build_fn2.assert_called_once()
        fast_fn2.assert_called_once()
        payload = json.loads(raw)
        final_wf = payload["batch"]["workflow_state"]
        self.assertTrue(all(final_wf[k] for k in ("dry_run_ok", "applied", "db_built", "built", "fast_verified")))
        step_map = {s["id"]: s["status"] for s in payload["result"]["steps"]}
        self.assertEqual(step_map["dry_run"], "skipped")
        self.assertEqual(step_map["apply_db"], "skipped")
        self.assertEqual(step_map["build"], "done")
        self.assertEqual(step_map["verify"], "done")
        self.assertEqual(step_map["test_codes"], "done")
        self.assertTrue(len(payload["result"]["decks"]) >= 1)

        # Once applied && built are true, standalone verify-fast DOES mark fast_verified=True.
        b_done = batch_mod.load_batch(bdir)
        b_done["workflow_state"]["fast_verified"] = False
        batch_mod.save_batch(bdir, b_done)
        with mock.patch.object(ctx, "run_release_smoke_and_fast_verify", return_value={"smoke": "PASS", "fast_cases": 5}):
            st_post, raw_post = self._req("POST", "/api/ops/verify-fast", {"version": "v7.9", "sync": True})
        self.assertEqual(st_post, 200, raw_post)
        self.assertTrue(json.loads(raw_post)["batch"]["workflow_state"]["fast_verified"])

    def test_default_workbook_path_and_artifact_insertions(self):
        from cicd.card_studio.apply import compute_artifact_insertions

        wb = self.cards / "【七圣】多语言文本&卡牌数据.xlsx"
        wb.write_bytes(b"placeholder")
        st, raw = self._req("GET", "/api/state")
        self.assertEqual(st, 200, raw)
        self.assertEqual(json.loads(raw)["default_workbook_path"], str(wb))

        entries = [
            {"internal_id": 478, "zh-HANS": "旧圣遗物"},
            {"internal_id": 485, "zh-HANS": "昔时之歌"},
            {"internal_id": 486, "zh-HANS": "长夜之誓"},
            {"internal_id": 104, "zh-HANS": "赌徒的耳环"},
        ]
        ins = compute_artifact_insertions(entries, {485, 486})
        self.assertEqual(len(ins), 2)
        self.assertEqual(ins[0]["id"], 485)
        self.assertEqual(ins[0]["prev"], {"id": 478, "zh-HANS": "旧圣遗物"})
        self.assertEqual(ins[0]["next"], {"id": 104, "zh-HANS": "赌徒的耳环"})
        self.assertEqual(ins[1]["id"], 486)
        self.assertEqual(ins[1]["prev"], {"id": 485, "zh-HANS": "昔时之歌"})
        self.assertEqual(ins[1]["next"], {"id": 104, "zh-HANS": "赌徒的耳环"})

    def test_failed_apply_cleans_unused_snapshot(self):
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["actions"][0]["share_id"] = "24"
        batch_mod.save_batch(bdir, batch)
        with mock.patch("cicd.card_studio.web.server.apply_planned_writes", side_effect=OSError("injected failure")):
            st, raw = self._req("POST", "/api/batch/v7.9/apply-and-build", {"sync": True, "build_db": False})
        self.assertEqual(st, 500, raw)
        self.assertFalse((bdir / ".rollback").exists())
        self.assertFalse(batch_mod.load_batch(bdir)["workflow_state"]["applied"])

    def test_announcement_only_switch_preserves_all_other_data(self):
        path = self.updates / "v7.9/batch.json"
        batch = json.loads(path.read_text(encoding="utf-8"))
        batch["announcement"]["recent_posts"] = [{"post_id": "123456", "title": "old"}]
        batch["actions"][0].update({"snapshot_top": 333, "share_id": "45"})
        batch["hints_review"] = {"items": {"test": "rejected"}, "auto_opened": True}
        batch_mod.save_json_atomic(path, batch)
        before_files = {p.relative_to(self.cards): p.read_bytes() for p in self.cards.rglob("*") if p.is_file()}
        staged = {p.relative_to(self.updates): p.read_bytes() for p in self.updates.rglob("*") if p.is_file() and p != path}
        for excerpts in ([{"text": "TCG"}], []):
            ann = {"post_id": "234567", "title": "New", "tcg_excerpts": excerpts}
            with mock.patch("cicd.card_studio.web.server.miyoushe.fetch_announcement", return_value=ann) as fetch:
                with mock.patch("cicd.card_studio.web.server.fetch_batch", side_effect=AssertionError("must not fetch cards")):
                    status, raw = self._req("POST", "/api/batch/v7.9/announcement", {"announcement": "234567"})
            self.assertEqual(status, 200, raw)
            fetch.assert_called_once_with("234567")
            payload = json.loads(raw)
            self.assertEqual(payload["has_tcg_excerpts"], bool(excerpts))
            self.assertEqual(bool(payload["warning"]), not bool(excerpts))
            result = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(result["announcement"]["recent_posts"], batch["announcement"]["recent_posts"])
            for key in batch.keys() - {"announcement", "sources_status"}:
                self.assertEqual(result[key], batch[key], key)
            self.assertEqual(result["sources_status"]["yatta"], batch["sources_status"]["yatta"])
        self.assertEqual(before_files, {p.relative_to(self.cards): p.read_bytes() for p in self.cards.rglob("*") if p.is_file()})
        self.assertEqual(staged, {p.relative_to(self.updates): p.read_bytes() for p in self.updates.rglob("*") if p.is_file() and p != path})
        before = path.read_bytes()
        for value, response in [("invalid", {}), ("234567", {}), ("234567", RuntimeError("offline"))]:
            with mock.patch("cicd.card_studio.web.server.miyoushe.fetch_announcement", **({"side_effect": response} if isinstance(response, Exception) else {"return_value": response})) as fetch:
                status, raw = self._req("POST", "/api/batch/v7.9/announcement", {"announcement": value})
            self.assertEqual(status, 400, raw)
            self.assertFalse(json.loads(raw)["ok"])
            self.assertEqual(path.read_bytes(), before)
            if value == "invalid":
                fetch.assert_not_called()

    def test_decode_invalid_and_preview_do_not_write_draft(self):
        path = self.updates / "v7.9/batch.json"
        before = path.read_bytes()
        analysis = {"errors": ["invalid"], "new_char_sids": [], "new_action_sids": []}
        for errors in (["invalid"], []):
            analysis["errors"] = errors
            with mock.patch("cicd.card_studio.web.server.analyze_share_codes", return_value=analysis):
                status, raw = self._req("POST", "/api/batch/v7.9/decode-share-codes", {"codes": "test", "apply_to_batch": False})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["ok"], not errors)
            self.assertEqual(path.read_bytes(), before)

        # Real decode preview against fixture CSVs enriches known character/action metadata.
        shares = batch_mod.read_csv_rows(self.cards / "generated/share_code.csv")
        known_chars = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 1][:3]
        known_acts = [int(r["share_id"]) for r in shares if int(r["is_character"]) == 0][:1]
        deck_code, _ = share_code.encode_share_code(known_chars + [known_acts[0]] * 2 + [24] + [0] * 27, key=19)
        status, raw = self._req("POST", "/api/batch/v7.9/decode-share-codes", {"codes": deck_code, "apply_to_batch": False})
        self.assertEqual(status, 200, raw)
        decoded = json.loads(raw)["analysis"]["decoded_decks"][0]
        self.assertIn("internal_id", decoded["characters"][0])
        self.assertIn("element", decoded["characters"][0])
        known_action_entry = next(entry for entry in decoded["actions"] if entry["kind"] == "known")
        for field in ("internal_id", "element", "cost", "type"):
            self.assertIn(field, known_action_entry)
        self.assertEqual(path.read_bytes(), before)

        # Historical batch.json with un-enriched decoded_decks is hydrated automatically on GET /api/batch/<ver>.
        saved_batch = json.loads(path.read_text(encoding="utf-8"))
        saved_batch["share_codes"] = {
            "input_codes": [deck_code],
            "analysis": {
                "decoded_decks": [{
                    "index": 0, "code": deck_code,
                    "characters": [{"share_id": known_chars[0], "count": 1, "kind": "known", "known_name": ""}],
                    "actions": [{"share_id": known_acts[0], "count": 2, "kind": "known", "known_name": ""}],
                }],
            },
        }
        batch_mod.save_json_atomic(path, saved_batch)
        st_load, raw_load = self._req("GET", "/api/batch/v7.9")
        self.assertEqual(st_load, 200, raw_load)
        hydrated_deck = json.loads(raw_load)["batch"]["share_codes"]["analysis"]["decoded_decks"][0]
        self.assertIn("internal_id", hydrated_deck["characters"][0])
        self.assertIn("element", hydrated_deck["characters"][0])
        for field in ("internal_id", "element", "cost", "type"):
            self.assertIn(field, hydrated_deck["actions"][0])

    def test_state_studio_enum_labels_and_order(self):
        status, raw = self._req("GET", "/api/state")
        self.assertEqual(status, 200)
        state = json.loads(raw)
        elements = {"Cryo": "冰", "Hydro": "水", "Pyro": "火", "Electro": "雷", "Anemo": "风",
                    "Geo": "岩", "Dendro": "草", "Same": "同色", "Any": "任意"}
        types = {"Talent": "天赋", "Token": "衍生牌", "Catalyst": "法器", "Bow": "弓", "Claymore": "大剑",
                 "Polearm": "长柄武器", "Sword": "单手剑", "Artifact": "圣遗物", "Technique": "特技",
                 "Location": "场地", "Companion": "伙伴", "Item": "道具", "ArcaneLegend": "秘传",
                 "Transfiguration": "元素幻变", "Resonance": "元素共鸣", "Event": "事件", "Food": "料理"}
        self.assertEqual(state["character_element_options"], list(elements)[:7])
        self.assertEqual(state["element_options"], list(elements))
        self.assertEqual(state["type_options"], list(types))
        self.assertEqual(state["element_labels"], elements)
        self.assertEqual(state["type_labels"], types)
        self.assertEqual(rules.ALLOWED_ELEMENTS, set(state["character_element_options"]))
        self.assertEqual(rules.ALLOWED_COST_ELEMENTS, set(state["element_options"]))
        self.assertEqual(rules.ALLOWED_ACTION_TYPES, set(state["type_options"]))

    def test_hint_review_and_rule_defaults_roundtrip(self):
        review = {"visited_ai_view": True, "dismissed": {"token:test:include": True},
                  "confirmed_patches": {"patch:action:1:cost:false": True}, "acked_alerts": {"alert:risk": True}}
        status, raw = self._req("POST", "/api/batch/v7.9/save", {"hints_review": review})
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw)["batch"]["hints_review"], review)
        self.assertEqual(batch_mod.load_batch(self.updates / "v7.9")["hints_review"], review)
        status, raw = self._req("GET", "/api/meta")
        self.assertEqual(json.loads(raw)["snapshot_rules"], rules.SNAPSHOT_RULES)

    def test_autosaved_draft_roundtrip_and_log_cursor(self):
        before = (self.cards / "generated/actions.csv").read_bytes()
        draft = batch_mod.load_batch(self.updates / "v7.9")
        for top, name in [(120, "First edit"), (165, "Latest edit")]:
            draft["actions"][0]["snapshot_top"] = top
            draft["actions"][0]["en-US"] = name
            draft["changelog_draft"] = name
            status, raw = self._req("POST", "/api/batch/v7.9/save", draft)
            self.assertEqual(status, 200, raw)
        status, raw = self._req("GET", "/api/batch/v7.9")
        saved = json.loads(raw)["batch"]
        self.assertEqual(saved["actions"][0]["snapshot_top"], 165)
        self.assertEqual(saved["changelog_draft"], "Latest edit")
        self.assertEqual((self.cards / "generated/actions.csv").read_bytes(), before)
        status, raw = self._req("GET", "/api/logs")
        self.assertEqual(status, 200)
        tail = json.loads(raw)
        self.assertTrue(any("POST /api/batch/v7.9/save" in line for line in tail["lines"]))
        status, raw = self._req("GET", f'/api/logs?since={tail["next_seq"]}')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["lines"], [])

    def test_patch_context_v2_validation_is_atomic(self):
        import subprocess
        bdir = self.updates / "v7.9"
        seeded = batch_mod.load_batch(bdir)
        seeded["token_candidates"] = [
            {"zh-HANS": "T", "en-US": "Tok", "ja-JP": "トク", "source": "obc_ch234",
             "element": "Same", "element_verified": False, "cost": "2", "obc_tags": ["类型/事件牌"], "decision": "pending"},
        ]
        seeded["patches"] = [
            {"id": "action:1:cost", "card_kind": "action", "internal_id": 1, "zh-HANS": "旧行动1",
             "field": "cost", "old_value": "1", "new_value": "2", "accepted": True},
        ]
        batch_mod.save_batch(bdir, seeded)
        batch_before = (bdir / "batch.json").read_bytes()
        good = {"summary": "Review", "token_decisions": [{"name": "T", "decision": "include", "reason": "Hand", "group": "New"}],
                "patch_decisions": [{"id": "action:1:cost", "accepted": True, "reason": "Balance"}],
                "alerts": [{"id": "risk", "text": "Check art"}]}
        command = [sys.executable, "-B", str(REPO / "agent/scripts/patch_context.py"), "v7.9", "--updates-dir", str(bdir), "--write-hints", "-"]
        def run(raw):
            return subprocess.run(command, input=raw, capture_output=True, text=True, encoding="utf-8")
        result = run(json.dumps(good))
        self.assertEqual(result.returncode, 0, result.stderr)
        dest = bdir / "review_hints.json"
        self.assertEqual(json.loads(dest.read_text())["recommended_token_decisions"], {"T": "include"})
        bullets = {"summary_items": ["Verified", {"level": "warn", "text": "Confirm crop"}]}
        result = run(json.dumps(bullets))
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual(saved["summary_items"][0], {"level": "info", "text": "Verified"})
        self.assertEqual(saved["summary"], "Verified；Confirm crop")
        before = dest.read_bytes()
        bad = [[], {}, {"summary": ""}, {"summary": "x" * 201}, {**good, "token_decisions": "bad"},
               {**good, "token_decisions": [{"name": "T", "decision": "bad", "reason": ""}]},
               {**good, "token_decisions": [{"name": "TypoToken", "decision": "include", "reason": "typo"}]},
               {**good, "token_decisions": [{"name": "T", "decision": "include", "reason": "x" * 121}]},
               {**good, "token_decisions": [{"name": "T", "decision": "include", "reason": "", "group": "x" * 61}]},
               {**good, "patch_decisions": [{"id": "action:1:cost", "accepted": 1, "reason": ""}]},
               {**good, "patch_decisions": [{"id": "action:999:cost", "accepted": True, "reason": "missing"}]},
               {**good, "patch_decisions": [{"id": "action:1:cost", "accepted": True, "reason": "x" * 121}]},
               {**good, "alerts": ["x"] * 6}, {**good, "alerts": ["x" * 101]},
               {**good, "recommended_token_decisions": {"T": "invalid"}},
               {**good, "recommended_token_decisions": {"TypoToken": "include"}},
               {**good, "summary_items": []}, {**good, "summary_items": ["x"] * 5},
               {**good, "summary_items": [" "]}, {**good, "summary_items": ["x" * 46]},
               {**good, "summary_items": [{"level": "bad", "text": "x"}]},
               {**good, "summary_items": [{"level": "ok", "text": 1}]},
               {**good, "summary_items": "bad"}, {**bullets, "summary": ""},
               {**bullets, "summary": "x" * 201}]
        for raw in ["{bad"] + [json.dumps(value) for value in bad]:
            result = run(raw)
            self.assertEqual(result.returncode, 1, raw)
            self.assertIn("Invalid review hints", result.stderr)
            self.assertEqual(dest.read_bytes(), before)
        self.assertEqual((bdir / "batch.json").read_bytes(), batch_before)

    def test_patch_context_accepts_utf8_bom_and_stdin(self):
        import subprocess
        bdir = self.updates / "v7.9"
        seeded = batch_mod.load_batch(bdir)
        seeded["token_candidates"] = [{"zh-HANS": "T", "decision": "pending"}]
        batch_mod.save_batch(bdir, seeded)
        original_batch = (bdir / "batch.json").read_bytes()
        bom_file = bdir / "_bom_hints.json"
        bom_file.write_bytes(b"\xef\xbb\xbf" + json.dumps({"summary": "BOM ok", "notes": ["n1"]}).encode("utf-8"))
        proc = subprocess.run(
            [sys.executable, "-B", str(REPO / "agent/scripts/patch_context.py"), "v7.9",
             "--updates-dir", str(bdir), "--write-hints", str(bom_file)],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads((bdir / "review_hints.json").read_text(encoding="utf-8"))["summary"], "BOM ok")

        stdin_proc = subprocess.run(
            [sys.executable, "-B", str(REPO / "agent/scripts/patch_context.py"), "v7.9",
             "--updates-dir", str(bdir), "--write-hints", "-"],
            input=json.dumps({"summary": "stdin ok", "recommended_token_decisions": {"T": "include"}}),
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(stdin_proc.returncode, 0, stdin_proc.stderr)
        self.assertEqual(json.loads((bdir / "review_hints.json").read_text(encoding="utf-8"))["summary"], "stdin ok")
        self.assertEqual((bdir / "batch.json").read_bytes(), original_batch)

    def test_plan_b_single_file_triage_renamed_include_and_token_patch(self):
        from cicd.card_studio.sources import obc as obc_mod

        _write_csv(self.cards / "generated/tokens.csv", rules.TOKEN_HEADERS, [
            {"id": 0, "zh-HANS": "雷楔", "ja-JP": "雷楔", "en-US": "Lightning Stiletto",
             "type": "Token", "element": "Electro", "cost": "3", "snapshot_top": 220},
        ])
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["actions"][0]["share_id"] = "24"
        img_path = bdir / "images" / "obc_510297.png"
        img_path.parent.mkdir(parents=True, exist_ok=True)
        img_path.write_bytes(_png_bytes((420, 720), "RGBA", (90, 120, 200, 255)))
        (bdir / "images" / "obc_509371.png").write_bytes(_png_bytes((420, 720), "RGBA", (120, 90, 200, 255)))
        batch["token_candidates"] = [
            {
                "source": "obc_ch234", "obc_content_id": "510297", "obc_title": "藏品・膨膨兽",
                "zh-HANS": "藏品", "ja-JP": "収蔵品", "en-US": "Collectible",
                "type": "Token", "element": "Same", "cost": "1", "snapshot_top": "250",
                "icon_name": "obc_510297", "obc_tags": ["类型/事件牌", "花费/花费1"],
                "decision": "include",
            },
            {
                "source": "obc_ch234", "obc_content_id": "509371", "obc_title": "呼噜噜秘藏瓶・冰",
                "zh-HANS": "呼噜噜秘藏瓶・冰", "ja-JP": "", "en-US": "",
                "type": "Token", "element": "Same", "cost": "4", "snapshot_top": "250",
                "icon_name": "obc_509371", "obc_icon_url": "https://example.invalid/509371.png",
                "obc_tags": ["类型/事件牌", "花费/花费4"], "decision": "defer_variant",
                "triage_reason": "color_variant_orb_collision",
            },
        ]
        # Manual old-card patches including both action (4 Any -> 3 Same) and existing token.
        batch["patches"] = [
            {"id": "action:10:element", "card_kind": "action", "internal_id": 10, "zh-HANS": "派蒙",
             "field": "element", "old_value": "Same", "new_value": "Any", "accepted": True, "manual": True},
            {"id": "token:0:cost", "card_kind": "token", "internal_id": 0, "zh-HANS": "雷楔",
             "field": "cost", "old_value": "3", "new_value": "2", "accepted": True, "manual": True},
        ]
        batch_mod.save_batch(bdir, batch)

        # /api/state exposes existing_cards for manual patch lookup across action/character/token.
        st, raw = self._req("GET", "/api/state")
        self.assertEqual(st, 200, raw)
        ex = json.loads(raw)["existing_cards"]
        self.assertTrue(any(r["id"] == 0 and r["zh-HANS"] == "雷楔" for r in ex["token"]))
        self.assertTrue(any(r["id"] == 10 for r in ex["action"]))

        st, raw = self._req("POST", "/api/batch/v7.9/apply-and-build", {"sync": True, "build_db": False})
        self.assertEqual(st, 200, raw)
        payload = json.loads(raw)

        # Consolidated single-file metadata.json: NO cards/obc_triage.json and NO cards/deferred_variants/.
        self.assertFalse((self.cards / "deferred_variants").exists())
        self.assertFalse((self.cards / "obc_triage.json").exists())
        meta = json.loads((self.cards / "metadata.json").read_text(encoding="utf-8"))
        triage = meta["obc_triage"]
        self.assertIn("509371", triage["deferred_variants"])
        self.assertEqual(triage["deferred_variants"]["509371"]["reason"], "color_variant_orb_collision")
        self.assertNotIn("archived_image", triage["deferred_variants"]["509371"])
        # Renamed include automatically silenced original obc_content_id 510297.
        self.assertIn("510297", triage["ignored_non_hand"])
        self.assertEqual(triage["ignored_non_hand"]["510297"]["reason"], "renamed_to:藏品")
        self.assertEqual(batch_mod.read_obc_triage(self.cards)["ignored_non_hand"]["510297"]["reason"], "renamed_to:藏品")

        # Subsequent OBC scan skips BOTH deferred 509371 and renamed-silenced 510297.
        catalog = {"actions": [
            {"content_id": "510297", "norm_name": "藏品・膨膨兽", "icon_url": "u1", "tags": ["类型/事件牌", "花费/花费1"]},
            {"content_id": "509371", "norm_name": "呼噜噜秘藏瓶・冰", "icon_url": "u2", "tags": ["类型/事件牌", "花费/花费4"]},
        ]}
        cands, _ = obc_mod.find_incremental_token_candidates(catalog, set(), {"藏品"}, set(), triage)
        self.assertEqual(cands, [])

        # Existing token patched in-place & new unified token appended; QQ paste reports tokens_modified.
        tok_rows = batch_mod.read_csv_rows(self.cards / "generated/tokens.csv")
        self.assertEqual(tok_rows[0]["cost"], "2")
        self.assertEqual(tok_rows[-1]["zh-HANS"], "藏品")
        self.assertTrue(any(m["id"] == 0 and "cost: 3 -> 2" in m["changes"] for m in payload["qq_paste"]["tokens_modified"]))
        md = (bdir / "qq_doc_sync.md").read_text(encoding="utf-8")
        self.assertIn("Existing `tokens` rows modified", md)

    def test_obc_token_enrichment_yatta_fandom_and_circuit_breaker(self):
        from cicd.card_studio.sources import token_enrich

        yatta_bulk = {"chs": {"1712": {"name": "奈芙尔", "type": "characterCard"}}}
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            if "/chs/gcg/1712" in url:
                return {"data": {
                    "name": "奈芙尔",
                    "talent": {"1": {"name": "月兆祝赐", "description": "生成手牌$[C117121]。"}},
                    "dictionary": {
                        "C117121": {
                            "name": "诳言之核",
                            "description": "$[K1]：使用技能幻戏。",
                            "cost": {"GCG_COST_DICE_DENDRO": 5},
                            "params": {"K1": "战斗行动"},
                        },
                    },
                }}
            if "/en/gcg/1712" in url:
                return {"data": {"dictionary": {"C117121": {"name": "Seeds of Deceit"}}}}
            if "/jp/gcg/1712" in url:
                return {"data": {"dictionary": {"C117121": {"name": "虚言の核"}}}}
            if "fandom.com" in url and "Seeds+of+Deceit" in url:
                return {"query": {"pages": {"1": {"revisions": [{"slots": {"main": {"*": (
                    "{{Genius Invokation TCG Infobox\n"
                    "|element = Dendro\n"
                    "|effect = Combat Action: Use Phantasm Performance.\n"
                    "|createdby = Nefer\n"
                    "}}\n|en = Seeds of Deceit\n|zhs = 诳言之核\n|ja = 虚言の核\n"
                )}}}]}}}}
            if "fandom.com" in url:
                return {"query": {"pages": {"-1": {}}, "search": []}}
            raise RuntimeError("unexpected url: " + url)

        # Yatta dictionary cost gives verified element & EN/JP even with Fandom disabled!
        cands = [{"source": "obc_ch234", "zh-HANS": "诳言之核", "en-US": "", "ja-JP": "", "element": "Same", "cost": "5", "description": ""}]
        count = token_enrich.enrich_obc_token_candidates(cands, yatta_bulk=yatta_bulk, json_getter=fake_get, enable_fandom=False)
        self.assertEqual(count, 1)
        self.assertEqual(cands[0]["parent_name"], "奈芙尔")
        self.assertIn("战斗行动", cands[0]["description"])
        self.assertIn("生成手牌诳言之核", cands[0]["parent_context"])
        self.assertEqual(cands[0]["en-US"], "Seeds of Deceit")
        self.assertEqual(cands[0]["ja-JP"], "虚言の核")
        self.assertEqual(cands[0]["element"], "Dendro")
        self.assertTrue(cands[0]["element_verified"])
        self.assertEqual(cands[0]["enrichment_source"], "Yatta")

        # Circuit breaker: first Fandom network error stops remaining Fandom requests immediately.
        fandom_attempts = []

        def offline_get(url, **kwargs):
            fandom_attempts.append(url)
            raise OSError("network unreachable")

        offline_cands = [
            {"source": "obc_ch234", "zh-HANS": "未知卡1", "element": "Same", "description": ""},
            {"source": "obc_ch234", "zh-HANS": "未知卡2", "element": "Same", "description": ""},
            {"source": "obc_ch234", "zh-HANS": "未知卡3", "element": "Same", "description": ""},
        ]
        self.assertEqual(token_enrich.enrich_obc_token_candidates(offline_cands, yatta_bulk={}, json_getter=offline_get), 0)
        self.assertEqual(len(fandom_attempts), 1)

        # HTTP POST /api/batch/<ver>/enrich-tokens route updates a stored candidate in sync mode.
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["token_candidates"] = [{"source": "obc_ch234", "zh-HANS": "诳言之核", "element": "Same", "description": ""}]
        batch_mod.save_batch(bdir, batch)
        with (
            mock.patch("cicd.card_studio.web.server.yatta.fetch_bulk_all_langs", return_value=yatta_bulk),
            mock.patch("cicd.card_studio.sources.token_enrich.fetch_json", side_effect=fake_get),
        ):
            st, raw = self._req("POST", "/api/batch/v7.9/enrich-tokens", {"index": 0, "sync": True})
        self.assertEqual(st, 200, raw)
        res = json.loads(raw)
        self.assertEqual(res["result"]["enriched"], 1)
        self.assertEqual(res["batch"]["token_candidates"][0]["element"], "Dendro")

    def test_review_fixes_enrichment_cache_breaker_share_talent_sync_and_guards(self):
        from cicd.card_studio.sources import token_enrich

        # 1. Real (cid, lang) existing_details cache avoids HTTP calls, and re-enrichment fills missing EN/JP without clobbering manual values.
        existing_details = {
            ("1712", "chs"): {
                "name": "奈芙尔",
                "dictionary": {
                    "C117121": {
                        "name": "诳言之核",
                        "description": "使用技能幻戏。",
                        "cost": {"GCG_COST_DICE_DENDRO": 5},
                    },
                },
            },
            ("1712", "en"): {"dictionary": {"C117121": {"name": "Seeds of Deceit"}}},
            ("1712", "jp"): {"dictionary": {"C117121": {"name": "虚言の核"}}},
        }
        cand_cached = [{"source": "obc_ch234", "zh-HANS": "诳言之核", "en-US": "", "ja-JP": "", "element": "Same", "cost": "5", "description": ""}]
        self.assertEqual(
            token_enrich.enrich_obc_token_candidates(
                cand_cached,
                yatta_bulk={"chs": {"1712": {"name": "奈芙尔", "type": "characterCard"}}},
                existing_details=existing_details,
                json_getter=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should reuse cached details")),
                enable_fandom=False,
            ),
            1,
        )
        self.assertEqual(cand_cached[0]["en-US"], "Seeds of Deceit")
        self.assertEqual(cand_cached[0]["element"], "Dendro")

        # Re-enrichment fills missing ja-JP on a candidate that already has description, while preserving manual element!
        cand_partial = [{
            "source": "obc_ch234", "zh-HANS": "诳言之核", "en-US": "Manual EN", "ja-JP": "",
            "element": "Pyro", "element_verified": True, "cost": "5", "description": "已有描述",
        }]
        self.assertEqual(
            token_enrich.enrich_obc_token_candidates(
                cand_partial,
                yatta_bulk={"chs": {"1712": {"name": "奈芙尔", "type": "characterCard"}}},
                existing_details=existing_details,
                json_getter=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should reuse cached details")),
                enable_fandom=False,
            ),
            1,
        )
        self.assertEqual(cand_partial[0]["ja-JP"], "虚言の核")
        self.assertEqual(cand_partial[0]["en-US"], "Manual EN")
        self.assertEqual(cand_partial[0]["element"], "Pyro")

        # Yatta consecutive-failure circuit breaker stops scanning quickly and passes max_retries=1.
        yatta_calls = []

        def flaky_yatta(url, timeout=10, max_retries=3):
            yatta_calls.append((url, max_retries))
            raise OSError("down")

        many_chars = {str(1000 + i): {"name": f"C{i}", "type": "characterCard"} for i in range(40)}
        token_enrich.enrich_obc_token_candidates(
            [{"source": "obc_ch234", "zh-HANS": "不存在的卡", "element": "Same", "cost": "1", "description": ""}],
            yatta_bulk={"chs": many_chars},
            json_getter=flaky_yatta,
            enable_fandom=False,
        )
        self.assertLess(len(yatta_calls), 25)
        self.assertTrue(all(retries == 1 for _, retries in yatta_calls))

        # 2. Shared share-code mapping applies first-appearance + action type order & syncs Talent character_share_id.
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["characters"] = [
            {"yatta_id": "101", "zh-HANS": "角色A", "share_id": "24", "element": "Pyro", "icon_name": "cA", "avatar_name": "aA"},
            {"yatta_id": "102", "zh-HANS": "角色B", "share_id": "25", "element": "Cryo", "icon_name": "cB", "avatar_name": "aB"},
        ]
        batch["actions"] = [
            {"yatta_id": "201", "zh-HANS": "事件卡", "type": "Event", "share_id": "26", "icon_name": "e1"},
            {"yatta_id": "202", "zh-HANS": "角色A天赋", "type": "Talent", "share_id": "27", "character_share_id": "24", "character_yatta_id": "101", "icon_name": "tA"},
        ]
        batch_mod.save_batch(bdir, batch)
        # First-appearance order: chars [25, 24] (swapped!), actions [27, 26] (Talent comes before Event!).
        code_swap, _ = share_code.encode_share_code([25, 24, 1, 27, 26] + [11] * 28, key=7)
        st, raw = self._req("POST", "/api/batch/v7.9/decode-share-codes", {"codes": code_swap, "apply_to_batch": True})
        self.assertEqual(st, 200, raw)
        res = json.loads(raw)
        self.assertTrue(res["applied"])
        self.assertEqual([c["share_id"] for c in res["batch"]["characters"]], ["25", "24"])
        # Talent comes before Event in ACTION_TYPE_OPTIONS -> Talent gets 27, Event gets 26;
        # and Talent A's character_share_id followed Character A from 24 -> 25!
        self.assertEqual(res["batch"]["actions"][1]["share_id"], "27")
        self.assertEqual(res["batch"]["actions"][0]["share_id"], "26")
        self.assertEqual(res["batch"]["actions"][1]["character_share_id"], "25")

        # 3. Switch image source passes overwrite=True and replaces existing PNG; corrupt download preserves old PNG.
        img_file = bdir / "images" / "e1.png"
        img_file.parent.mkdir(parents=True, exist_ok=True)
        old_bytes = _png_bytes((420, 720), "RGBA", (10, 10, 10, 255))
        new_bytes = _png_bytes((420, 720), "RGBA", (200, 50, 50, 255))
        img_file.write_bytes(old_bytes)
        b_now = batch_mod.load_batch(bdir)
        b_now["actions"][0]["image_urls"] = {"obc_card": "https://example.invalid/new.png"}
        batch_mod.save_batch(bdir, b_now)
        with mock.patch("cicd.card_studio.sources.http_utils.fetch_bytes", return_value=b"not-a-png"):
            st_bad, _ = self._req("POST", "/api/batch/v7.9/switch-image-source", {"row_group": "actions", "row_index": 0, "slot": "card", "source": "obc"})
        self.assertEqual(st_bad, 400)
        self.assertEqual(img_file.read_bytes(), old_bytes)
        with mock.patch("cicd.card_studio.sources.http_utils.fetch_bytes", return_value=new_bytes):
            st_ok, _ = self._req("POST", "/api/batch/v7.9/switch-image-source", {"row_group": "actions", "row_index": 0, "slot": "card", "source": "obc"})
        self.assertEqual(st_ok, 200)
        self.assertEqual(img_file.read_bytes(), new_bytes)

        # 4. Eagle skipped=True does NOT set eagle_synced=True.
        with mock.patch("cicd.card_studio.web.server.plan_and_sync_eagle", return_value={"ok": True, "skipped": True, "reason": "offline", "planned": {}, "added": 0}):
            st_e, raw_e = self._req("POST", "/api/batch/v7.9/eagle-sync", {"execute": True, "confirm": True})
        self.assertEqual(st_e, 200, raw_e)
        self.assertFalse(json.loads(raw_e)["batch"]["workflow_state"]["eagle_synced"])

        # 5. Standalone apply-and-build resumes applied=True && db_built=False without re-running apply,
        #    and full fetch rejects an already-applied batch.
        b_res = batch_mod.load_batch(bdir)
        b_res["workflow_state"]["applied"] = True
        b_res["workflow_state"]["db_built"] = False
        batch_mod.save_batch(bdir, b_res)
        st_rf, _ = self._req("POST", "/api/batch/v7.9/fetch", {})
        self.assertEqual(st_rf, 400)
        db_calls = []
        with (
            mock.patch("cicd.card_studio.web.server.plan_update", side_effect=AssertionError("must not re-plan")),
            mock.patch.object(self.server.studio_ctx, "run_db_build", side_effect=lambda log_fn, build_images=True: db_calls.append(build_images)),
        ):
            st_ab, raw_ab = self._req("POST", "/api/batch/v7.9/apply-and-build", {"sync": True, "build_db": True})
        self.assertEqual(st_ab, 200, raw_ab)
        self.assertEqual(db_calls, [True])
        self.assertTrue(json.loads(raw_ab)["batch"]["workflow_state"]["db_built"])

        # 6. Unapplied batch ignores stale qq_doc_paste.json on GET /qq-paste; verify-workbook failure clears workbook_verified.
        b_un = batch_mod.load_batch(bdir)
        b_un["workflow_state"]["applied"] = False
        b_un["workflow_state"]["workbook_verified"] = True
        b_un["characters"] = []
        b_un["actions"] = []
        batch_mod.save_batch(bdir, b_un)
        (bdir / "qq_doc_paste.json").write_text(json.dumps({"characters_append_tsv": "STALE"}), encoding="utf-8")
        st_qq, raw_qq = self._req("GET", "/api/batch/v7.9/qq-paste")
        self.assertEqual(st_qq, 200, raw_qq)
        self.assertEqual(json.loads(raw_qq)["source"], "preview")
        self.assertEqual(json.loads(raw_qq)["qq_paste"]["characters_append_tsv"], "")
        with mock.patch("cicd.card_studio.web.server.verify_workbook", return_value={"ok": False, "tables": [{"table": "actions.csv", "status": "diff"}]}):
            st_wb, raw_wb = self._req("POST", "/api/batch/v7.9/verify-workbook", {"workbook_path": "dummy.xlsx"})
        self.assertEqual(st_wb, 200, raw_wb)
        self.assertFalse(json.loads(raw_wb)["batch"]["workflow_state"]["workbook_verified"])

        # 7. Release dry-run rejects path traversal version & clears stale release_dry_run_ok on failure.
        st_bad_ver, _ = self._req("POST", "/api/ops/release-dry-run", {"version": "../escape", "changelog": "x"})
        self.assertEqual(st_bad_ver, 400)
        b_cl = batch_mod.load_batch(bdir)
        b_cl["workflow_state"]["release_dry_run_ok"] = True
        batch_mod.save_batch(bdir, b_cl)
        st_empty_cl, _ = self._req("POST", "/api/ops/release-dry-run", {"version": "v7.9", "changelog": ""})
        self.assertEqual(st_empty_cl, 400)
        self.assertFalse(batch_mod.load_batch(bdir)["workflow_state"]["release_dry_run_ok"])

        # 8. Concurrent dataset lock returns HTTP 409 when another mutation holds _dataset_lock.
        self.assertTrue(self.server.studio_ctx._dataset_lock.acquire(blocking=False))
        try:
            st_409, _ = self._req("POST", "/api/ops/package", {"mode": "patch", "version": "v7.9"})
            self.assertEqual(st_409, 409)
        finally:
            self.server.studio_ctx._dataset_lock.release()

    def test_round2_workflow_gating_apply_lock_partial_share_and_unconsumed_rollback(self):
        bdir = self.updates / "v7.9"

        # 1. [B-04] Partial share-code decode clears colliding residual provisional share_id and keeps share_ids_reviewed=False.
        batch = batch_mod.load_batch(bdir)
        batch["characters"] = []
        batch["actions"] = [
            {"yatta_id": "201", "zh-HANS": "事件一", "en-US": "Event One", "type": "Event", "element": "Same", "cost": "1", "share_id": "24", "icon_name": "e1"},
            {"yatta_id": "202", "zh-HANS": "事件二", "en-US": "Event Two", "type": "Event", "element": "Same", "cost": "1", "share_id": "25", "icon_name": "e2"},
        ]
        batch["workflow_state"]["share_ids_reviewed"] = True
        batch_mod.save_batch(bdir, batch)
        # Decode only share_id 25 (colliding with action[1]'s old provisional share_id 25!).
        partial_code, _ = share_code.encode_share_code([1, 2, 3, 25] + [11] * 29, key=9)
        st, raw = self._req("POST", "/api/batch/v7.9/decode-share-codes", {"codes": partial_code, "apply_to_batch": True})
        self.assertEqual(st, 200, raw)
        res = json.loads(raw)
        self.assertTrue(res["applied"])
        self.assertEqual([a["share_id"] for a in res["batch"]["actions"]], ["25", ""])
        self.assertFalse(res["batch"]["workflow_state"]["share_ids_reviewed"])

        # 2. [B-01] Save with draft_changed returns HTTP 409 while _applying_version matches, while changelog_draft save succeeds.
        self.server.studio_ctx._applying_version = "v7.9"
        try:
            st_c, _ = self._req("POST", "/api/batch/v7.9/save", {"game_version": "7.99"})
            self.assertEqual(st_c, 409)
            st_cl, _ = self._req("POST", "/api/batch/v7.9/save", {"changelog_draft": "a\n----------\nb\n----------\nc"})
            self.assertEqual(st_cl, 200)
        finally:
            self.server.studio_ctx._applying_version = None

        # 3. [D-01] Pre-apply build/verify do NOT set built/fast_verified; apply clears stale downstream flags.
        b_gate = batch_mod.load_batch(bdir)
        b_gate["workflow_state"].update({
            "applied": False, "db_built": False, "built": False, "fast_verified": False,
        })
        batch_mod.save_batch(bdir, b_gate)
        with mock.patch.object(self.server.studio_ctx, "run_release_smoke_and_fast_verify", return_value={"fast_cases": 1}):
            st_vf, raw_vf = self._req("POST", "/api/ops/verify-fast", {"version": "v7.9", "sync": True})
        self.assertEqual(st_vf, 200, raw_vf)
        self.assertFalse(batch_mod.load_batch(bdir)["workflow_state"]["fast_verified"])

        # Apply clears stale built/fast_verified/packaged flags even if previously true.
        b_stale = batch_mod.load_batch(bdir)
        b_stale["actions"] = [
            {"yatta_id": "201", "zh-HANS": "事件一", "ja-JP": "事件一", "en-US": "Event One",
             "type": "Event", "element": "Same", "cost": "1", "snapshot_top": 250, "share_id": "24", "icon_name": "e1"},
        ]
        b_stale["workflow_state"].update({"applied": False, "built": True, "fast_verified": True, "packaged": True})
        batch_mod.save_batch(bdir, b_stale)
        (bdir / "images").mkdir(parents=True, exist_ok=True)
        (bdir / "images/e1.png").write_bytes(_png_bytes((420, 720)))
        st_ap, raw_ap = self._req("POST", "/api/batch/v7.9/apply-and-build", {"sync": True, "build_db": False})
        self.assertEqual(st_ap, 200, raw_ap)
        wf_after = json.loads(raw_ap)["batch"]["workflow_state"]
        self.assertTrue(wf_after["applied"])
        self.assertFalse(wf_after["built"])
        self.assertFalse(wf_after["fast_verified"])
        self.assertFalse(wf_after["packaged"])

        # 4. [P0-01] HTTP apply-and-build refuses unconsumed .rollback/ when applied=False without deleting it.
        b_un = batch_mod.load_batch(bdir)
        b_un["workflow_state"]["applied"] = False
        batch_mod.save_batch(bdir, b_un)
        self.assertTrue((bdir / ".rollback/manifest.json").is_file())
        st_rb_guard, _ = self._req("POST", "/api/batch/v7.9/apply-and-build", {"sync": True, "build_db": False})
        self.assertGreaterEqual(st_rb_guard, 400)
        self.assertTrue((bdir / ".rollback/manifest.json").is_file())

    def test_patch_context_anomalies_and_cli_run_local_fail_fast_and_resume(self):
        import contextlib
        from agent.scripts.patch_context import build_agent_context
        from cicd.card_studio import cli as cards_cli

        # 1. patch_context emits sources_status, enriched token fields, and deterministic anomalies.
        ctx_batch = {
            "version": "v7.9",
            "game_version": "7.9",
            "sources_status": {"yatta": {"ok": True}, "obc": {"ok": False, "error": "timeout"}, "miyoushe": {"ok": False, "skipped": True}},
            "characters": [
                {"zh-HANS": "愚人众・冰萤术士", "zh-HANS_short": "愚人众・冰萤术士", "card_image_health": {"ok": True},
                 "avatar_image_health": {"ok": False, "status": "missing", "error": "not found"}},
            ],
            "actions": [
                {"zh-HANS": "新天赋", "type": "Talent", "character_share_id": "", "card_image_health": {"ok": True}},
            ],
            "token_candidates": [
                {"zh-HANS": "未核实衍生", "en-US": "", "ja-JP": "テスト", "source": "obc_ch234",
                 "element": "Same", "element_verified": False, "enrichment_source": "Yatta",
                 "obc_tags": ["类型/事件牌", "花费/花费2"], "cost": "2", "decision": "include", "decision_auto": True},
            ],
            "patches": [],
        }
        ctx = build_agent_context(ctx_batch)
        self.assertEqual(ctx["sources_status"]["obc"]["ok"], False)
        self.assertEqual(ctx["token_candidates"][0]["element"], "Same")
        self.assertEqual(ctx["token_candidates"][0]["element_verified"], False)
        self.assertEqual(ctx["token_candidates"][0]["decision_auto"], True)
        self.assertEqual(ctx["token_candidates"][0]["obc_tags"], ["类型/事件牌", "花费/花费2"])
        anomaly_kinds = {a["kind"] for a in ctx["anomalies"]}
        self.assertEqual(anomaly_kinds, {
            "source_failed", "image_issue", "unbound_talent",
            "unverified_token_element", "missing_token_translation", "long_character_name",
        })

        # 2. CLI run-local --build fails fast on build error, then smart-resumes without re-applying.
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["actions"][0]["share_id"] = "24"
        batch_mod.save_batch(bdir, batch)
        cli_args = [
            "run-local", "v7.9", "--cards-dir", str(self.cards), "--updates-dir", str(bdir),
            "--assets-dir", str(self.cards.parent / "assets"), "--repo-root", str(self.cards.parent),
            "--build", "--json",
        ]
        # Verify CLI _resolve_updates_dir normalizes numeric versions to v<ver> matching Web UI.
        self.assertEqual(cards_cli._resolve_updates_dir("7.2", None).name, "v7.2")
        self.assertEqual(cards_cli._resolve_updates_dir("v7.2", None).name, "v7.2")

        out1 = io.StringIO()
        err1 = io.StringIO()
        with (
            mock.patch.object(cards_cli._ops, "run_db_build", side_effect=lambda ctx, log_fn, build_images=True: log_fn("db_step_ok")) as db_fn,
            mock.patch.object(cards_cli._ops, "run_msbuild", side_effect=RuntimeError("MSBuild boom")) as build_fn,
            mock.patch.object(cards_cli._ops, "run_release_smoke_and_fast_verify") as verify_fn,
            contextlib.redirect_stdout(out1),
            contextlib.redirect_stderr(err1),
        ):
            rc1 = cards_cli.main(cli_args)
        self.assertEqual(rc1, 1)
        # --json mode keeps stderr completely empty (preventing PowerShell 2>&1 false NativeCommandError)
        # and persists step logs to run_local.log.
        self.assertEqual(err1.getvalue(), "")
        p1 = json.loads(out1.getvalue())
        self.assertFalse(p1["ok"])
        self.assertEqual(p1["failed_step"], "build")
        self.assertTrue(Path(p1["log_file"]).is_file())
        self.assertIn("db_step_ok", Path(p1["log_file"]).read_text(encoding="utf-8"))
        db_fn.assert_called_once()
        build_fn.assert_called_once()
        verify_fn.assert_not_called()

        out2 = io.StringIO()
        err2 = io.StringIO()
        with (
            mock.patch.object(cards_cli._ops, "run_db_build") as db_fn2,
            mock.patch.object(cards_cli._ops, "run_msbuild", side_effect=lambda ctx, log_fn, configuration="Release": log_fn("msbuild_ok")) as build_fn2,
            mock.patch.object(cards_cli._ops, "run_release_smoke_and_fast_verify", return_value={"smoke": "PASS", "fast_cases": 10}) as verify_fn2,
            contextlib.redirect_stdout(out2),
            contextlib.redirect_stderr(err2),
        ):
            rc2 = cards_cli.main(cli_args)
        self.assertEqual(rc2, 0, out2.getvalue())
        self.assertEqual(err2.getvalue(), "")
        p2 = json.loads(out2.getvalue())
        self.assertTrue(p2["ok"])
        self.assertTrue(Path(p2["log_file"]).is_file())
        self.assertIn("msbuild_ok", Path(p2["log_file"]).read_text(encoding="utf-8"))
        db_fn2.assert_not_called()
        build_fn2.assert_called_once()
        verify_fn2.assert_called_once()
        step_map = {s["id"]: s["status"] for s in p2["steps"]}
        self.assertEqual(step_map, {
            "dry_run": "skipped", "apply": "skipped", "build_db": "skipped",
            "build": "done", "verify": "done", "encode_test": "done",
        })
        self.assertTrue(Path(p2["qq_doc_sync_path"]).is_file())
        self.assertTrue(len(p2["decks"]) >= 1)
        self.assertTrue(all(p2["workflow_state"][k] for k in ("dry_run_ok", "applied", "db_built", "built", "fast_verified")))

    def test_stage3_props_credentials_eagle_qq_docs_release_execute_and_checklist(self):
        import time
        root = self.server.studio_ctx.repo_root
        # Seed isolated Directory.Build.props, runtime db_version, and Lang*.resx.
        props_path = root / "Directory.Build.props"
        props_path.write_text(
            "<Project>\n  <PropertyGroup>\n"
            "    <VersionNumber>1.3.14</VersionNumber>\n"
            "    <BetaNumber></BetaNumber>\n"
            "    <PatchNumber>0</PatchNumber>\n"
            "  </PropertyGroup>\n</Project>\n",
            encoding="utf-8",
        )
        (root / "assets/database").mkdir(parents=True, exist_ok=True)
        (root / "assets/database/db.json").write_text(
            json.dumps({"game_version": "7.2"}), encoding="utf-8"
        )
        loc_dir = root / "src/LumiTracker.Config"
        loc_dir.mkdir(parents=True, exist_ok=True)
        for name, val in (
            ("Lang.resx", "Genshin Version"),
            ("Lang.zh-HANS.resx", "对应原神版本"),
            ("Lang.ja-JP.resx", "対応原神バージョン"),
        ):
            (loc_dir / name).write_text(
                f'<?xml version="1.0" encoding="utf-8"?><root>'
                f'<data name="GameVersion" xml:space="preserve"><value>{val}</value></data>'
                f"</root>\n",
                encoding="utf-8",
            )
        (self.cards / "generated/language.csv").write_text(
            "Project\tFile\tKey\tComment\t\tComment.zh-Hans\t.zh-Hans\tComment.ja-JP\t.ja-JP\n",
            encoding="utf-8",
        )

        # 1. /api/state exposes db_version, cards_version, props, credentials (no secrets), and language drift.
        st, raw = self._req("GET", "/api/state")
        self.assertEqual(st, 200, raw)
        meta = json.loads(raw)
        self.assertEqual(meta["db_version"], "7.2")
        self.assertEqual(meta["props"]["informational_version"], "1.3.14")
        self.assertEqual(meta["props"]["tag"], "v1.3.14")
        self.assertTrue(meta["language_resx_drift"]["available"])
        self.assertFalse(meta["language_resx_drift"]["in_sync"])

        # 2. POST /api/language/sync-resx adds missing GameVersion into language.csv cleanly.
        st, raw = self._req("POST", "/api/language/sync-resx", {})
        self.assertEqual(st, 200, raw)
        sync_res = json.loads(raw)
        self.assertEqual(sync_res["result"]["added"], 1)
        self.assertTrue(sync_res["language_resx_drift"]["in_sync"])

        # 3. POST /api/props validates and updates Directory.Build.props, invalidating downstream build/release flags.
        bdir = self.updates / "v7.9"
        batch = batch_mod.load_batch(bdir)
        batch["workflow_state"].update({
            "applied": True, "db_built": True, "built": True,
            "fast_verified": True, "packaged": True, "packaged_mode": "patch", "release_dry_run_ok": True,
        })
        batch_mod.save_batch(bdir, batch)

        st_bad, _ = self._req("POST", "/api/props", {"version_number": "not-semver", "beta_number": "", "patch_number": "0"})
        self.assertEqual(st_bad, 400)

        st_ok, raw_ok = self._req("POST", "/api/props", {
            "version_number": "1.4.0", "beta_number": "1", "patch_number": "2", "version": "v7.9",
        })
        self.assertEqual(st_ok, 200, raw_ok)
        props_res = json.loads(raw_ok)
        self.assertTrue(props_res["changed"])
        self.assertEqual(props_res["props"]["informational_version"], "1.4.0-beta1")
        self.assertEqual(props_res["props"]["tag"], "v1.4.0-beta1")
        self.assertEqual(props_res["props"]["patch_number"], "2")
        wf_after = props_res["batch"]["workflow_state"]
        self.assertTrue(wf_after["applied"])
        self.assertTrue(wf_after["db_built"])
        for cleared in ("built", "fast_verified", "packaged", "release_dry_run_ok", "release_published"):
            self.assertFalse(wf_after[cleared])
        self.assertEqual(wf_after["packaged_mode"], "")

        # 3b. POST /api/ops/package persists packaged_mode ("patch" / "full").
        with mock.patch.object(self.server.studio_ctx, "run_publish_and_package", return_value=None):
            st_pkg, raw_pkg = self._req("POST", "/api/ops/package", {"mode": "patch", "version": "v7.9"})
            self.assertEqual(st_pkg, 202, raw_pkg)
            job_id = json.loads(raw_pkg)["job_id"]
            for _ in range(100):
                _, jraw = self._req("GET", f"/api/jobs/{job_id}")
                if json.loads(jraw)["job"]["status"] != "running":
                    break
                time.sleep(0.02)
            wf_pkg = batch_mod.load_batch(bdir)["workflow_state"]
            self.assertTrue(wf_pkg["packaged"])
            self.assertEqual(wf_pkg["packaged_mode"], "patch")

        # 4. Credentials override/clear never echoes raw secrets in HTTP response or Studio log.
        secret_tok = "ghp_SUPER_SECRET_STUDIO_TEST_999"
        st_c, raw_c = self._req("POST", "/api/credentials", {
            "updates": {
                "GITHUB_TOKEN": secret_tok,
                "TENCENT_DOCS_FILE_ID": "https://docs.qq.com/sheet/DTestSheetId001?tab=BB08J2",
            }
        })
        self.assertEqual(st_c, 200, raw_c)
        raw_c_text = raw_c.decode("utf-8")
        self.assertNotIn(secret_tok, raw_c_text)
        self.assertNotIn("DTestSheetId001", raw_c_text)
        c_data = json.loads(raw_c)
        self.assertTrue(c_data["keys"]["GITHUB_TOKEN"]["has_override"])
        self.assertEqual(c_data["keys"]["GITHUB_TOKEN"]["source"], "override")
        self.assertTrue(c_data["keys"]["TENCENT_DOCS_FILE_ID"]["configured"])
        log_text = self.server.studio_ctx.log_file.read_text(encoding="utf-8")
        self.assertNotIn(secret_tok, log_text)
        self.assertNotIn("DTestSheetId001", log_text)

        st_clr, raw_clr = self._req("POST", "/api/credentials", {"clear": ["GITHUB_TOKEN", "TENCENT_DOCS_FILE_ID"]})
        self.assertEqual(st_clr, 200, raw_clr)
        self.assertFalse(json.loads(raw_clr)["keys"]["GITHUB_TOKEN"]["has_override"])

        # 4b. Manual POST /api/credentials/verify delegates to verify_credentials and logs sanitized error detail.
        with mock.patch("cicd.card_studio.web.server.verify_credentials", return_value={
            "ok": True,
            "results": {
                "GITHUB_TOKEN": {"configured": True, "ok": False, "status": "network_error", "message": "连接超时或代理异常: EOF"},
                "GITEE_TOKEN": {"configured": False, "ok": False, "status": "missing", "message": "未配置"},
                "QQ_DOCS": {"configured": False, "ok": False, "status": "missing", "message": "未配置"},
            },
        }):
            st_v, raw_v = self._req("POST", "/api/credentials/verify", {})
        self.assertEqual(st_v, 200, raw_v)
        self.assertEqual(json.loads(raw_v)["results"]["GITHUB_TOKEN"]["status"], "network_error")
        log_after_v = self.server.studio_ctx.log_file.read_text(encoding="utf-8")
        self.assertIn("[Credentials Verify] github=network_error(连接超时或代理异常: EOF) gitee=missing qq_docs=missing", log_after_v)

        # 4c. POST /api/batch/<ver>/verify-workbook with empty payload defaults to fixed cards/ workbook path.
        wb_default = self.cards / "【七圣】多语言文本&卡牌数据.xlsx"
        wb_default.write_bytes(b"fake-xlsx")
        with mock.patch("cicd.card_studio.web.server.verify_workbook", return_value={"ok": True, "tables": []}) as mock_vw:
            st_wb, raw_wb = self._req("POST", "/api/batch/v7.9/verify-workbook", {})
        self.assertEqual(st_wb, 200, raw_wb)
        self.assertEqual(Path(mock_vw.call_args[0][0]), wb_default)

        # 5. Quiet Eagle polling passes lightweight=True (fast application/info probe only) and suppresses repeated logs;
        #    explicit non-quiet check passes lightweight=False and auto-marks eagle_synced=True on 0 missing.
        with mock.patch("cicd.card_studio.web.server.plan_and_sync_eagle", return_value={"ok": True, "skipped": True, "lightweight": True, "reason": "offline"}) as mock_e_off:
            st_e1, raw_e1 = self._req("GET", "/api/eagle/status?quiet=1")
            st_e2, raw_e2 = self._req("GET", "/api/eagle/status?quiet=1")
        self.assertEqual(st_e1, 200)
        self.assertEqual(st_e2, 200)
        self.assertTrue(mock_e_off.call_args.kwargs.get("lightweight"))
        self.assertFalse(json.loads(raw_e1)["reachable"])
        self.assertNotIn("[Eagle Check]", self.server.studio_ctx.log_file.read_text(encoding="utf-8"))
        with mock.patch("cicd.card_studio.web.server.plan_and_sync_eagle", return_value={"ok": True, "skipped": False, "eagle_version": "4.0", "total_to_add": 0}) as mock_e_on:
            st_e3, raw_e3 = self._req("GET", "/api/eagle/status?quiet=1")
            self.assertTrue(mock_e_on.call_args.kwargs.get("lightweight"))
            st_e4, raw_e4 = self._req("GET", "/api/eagle/status?version=v7.9")
            self.assertFalse(mock_e_on.call_args.kwargs.get("lightweight"))
        self.assertEqual(st_e3, 200)
        self.assertTrue(json.loads(raw_e3)["reachable"])
        self.assertEqual(st_e4, 200, raw_e4)
        self.assertTrue(batch_mod.load_batch(bdir)["workflow_state"]["eagle_synced"])
        self.assertIn("[Eagle Check] online version=4.0", self.server.studio_ctx.log_file.read_text(encoding="utf-8"))

        # 5b. Lightweight Eagle probe invokes ONLY probe_online (never folder/item scan) and /api/jobs supports include_logs=0.
        class _ProbeOnlyClient:
            def __init__(self):
                self.calls = []
            def probe_online(self):
                self.calls.append("probe_online")
                return {"reachable": True, "version": "4.0.1"}
            def probe_status(self):
                raise AssertionError("lightweight probe must not call full probe_status")

        probe_client = _ProbeOnlyClient()
        lw_res = eagle_sync.plan_and_sync_eagle(self.cards, execute=False, client=probe_client, lightweight=True)
        self.assertTrue(lw_res["ok"] and lw_res["lightweight"] and not lw_res["skipped"])
        self.assertEqual(probe_client.calls, ["probe_online"])

        jid_logs = self.server.studio_ctx.jobs.start("log-test", lambda log: (log("line-1"), {"done": True})[1])
        for _ in range(100):
            _, jr_full = self._req("GET", f"/api/jobs/{jid_logs}")
            if json.loads(jr_full)["job"]["status"] != "running":
                break
            time.sleep(0.01)
        _, jr_lite = self._req("GET", f"/api/jobs/{jid_logs}?include_logs=0")
        self.assertEqual(json.loads(jr_full)["job"]["logs"], ["line-1"])
        self.assertEqual(json.loads(jr_lite)["job"]["logs"], [])

        # 6. manual_checklist preserves release_dry_run_ok; patch_notes_draft invalidates it.
        batch = batch_mod.load_batch(bdir)
        batch["workflow_state"]["release_dry_run_ok"] = True
        batch_mod.save_batch(bdir, batch)
        st_chk, raw_chk = self._req("POST", "/api/batch/v7.9/save", {
            "manual_checklist": {"baidu_pan": True, "bilibili_post": False},
        })
        self.assertEqual(st_chk, 200, raw_chk)
        chk_batch = json.loads(raw_chk)["batch"]
        self.assertTrue(chk_batch["manual_checklist"]["baidu_pan"])
        self.assertTrue(chk_batch["workflow_state"]["release_dry_run_ok"])

        st_pn, raw_pn = self._req("POST", "/api/batch/v7.9/save", {"patch_notes_draft": "zh\n----------\nen\n----------\nja"})
        self.assertEqual(st_pn, 200, raw_pn)
        self.assertFalse(json.loads(raw_pn)["batch"]["workflow_state"]["release_dry_run_ok"])

        # 7. QQ Docs sync requires confirm=true; zero-diff preview AND mocked sync both mark workbook_verified=True.
        st_q_no, _ = self._req("POST", "/api/qq-docs/sync", {"version": "v7.9"})
        self.assertEqual(st_q_no, 400)
        with mock.patch("cicd.card_studio.web.server.sync_qq_docs", return_value={"ok": True, "configured": True, "dry_run": True, "has_conflicts": False, "has_changes": False}):
            st_qd, raw_qd = self._req("POST", "/api/qq-docs/diff", {"version": "v7.9", "sync": True})
        self.assertEqual(st_qd, 200, raw_qd)
        self.assertTrue(batch_mod.load_batch(bdir)["workflow_state"]["workbook_verified"])
        batch = batch_mod.load_batch(bdir)
        batch["workflow_state"]["workbook_verified"] = False
        batch_mod.save_batch(bdir, batch)
        with mock.patch("cicd.card_studio.web.server.sync_qq_docs", return_value={"ok": True, "configured": True, "dry_run": False, "saved_local_copy": True}):
            st_q_ok, raw_q_ok = self._req("POST", "/api/qq-docs/sync", {"version": "v7.9", "confirm": True, "sync": True})
        self.assertEqual(st_q_ok, 200, raw_q_ok)
        self.assertTrue(batch_mod.load_batch(bdir)["workflow_state"]["workbook_verified"])

        # 7b. Release dry-run maps plural errors[] into singular error string cleanly.
        st_rd, raw_rd = self._req("POST", "/api/ops/release-dry-run", {
            "version": "v7.9", "changelog": "", "check_remote_version": False,
        })
        self.assertEqual(st_rd, 400)
        rd_data = json.loads(raw_rd)
        self.assertTrue(rd_data.get("error"), rd_data)
        self.assertIn("=== [Release Dry-Run", self.server.studio_ctx.log_file.read_text(encoding="utf-8"))

        # 8. Live release execute enforces exact tag confirmation, valid trilingual changelog, and auto-derives channel when omitted.
        good_cl = "中文\n----------\nEnglish\n----------\n日本語"
        st_r_bad_tag, _ = self._req("POST", "/api/ops/release-execute", {
            "changelog": good_cl, "version": "v7.9", "confirm_tag": "v1.3.14",
        })
        self.assertEqual(st_r_bad_tag, 400)
        st_r_bad_cl, _ = self._req("POST", "/api/ops/release-execute", {
            "changelog": "missing separators", "version": "v7.9", "confirm_tag": "v1.4.0-beta1",
        })
        self.assertEqual(st_r_bad_cl, 400)
        with mock.patch.object(self.server.studio_ctx, "run_subprocess_logged", return_value=(0, "published")) as mock_pub:
            st_r_ok, raw_r_ok = self._req("POST", "/api/ops/release-execute", {
                "changelog": good_cl, "patch_notes": good_cl,
                "version": "v7.9", "confirm_tag": "v1.4.0-beta1",
            })
            self.assertEqual(st_r_ok, 202, raw_r_ok)
            job_id = json.loads(raw_r_ok)["job_id"]
            for _ in range(50):
                _, raw_j = self._req("GET", f"/api/jobs/{job_id}")
                job = json.loads(raw_j)["job"]
                if job["status"] != "running":
                    break
                time.sleep(0.05)
        self.assertEqual(job["status"], "done", job)
        cmd_args = mock_pub.call_args[0][0]
        self.assertEqual(cmd_args[cmd_args.index("--channel") + 1], "beta")
        self.assertTrue((root / "publish/Patch2.md").is_file())
        self.assertTrue(batch_mod.load_batch(bdir)["workflow_state"]["release_published"])

        # 9. No-new-card batch generates 1 fallback regression deck code and persists test_decks in batch.json.
        batch_empty = batch_mod.load_batch(bdir)
        batch_empty["characters"] = []
        batch_empty["actions"] = []
        batch_mod.save_batch(bdir, batch_empty)
        st_tc, raw_tc = self._req("POST", "/api/batch/v7.9/encode-test-codes", {"key": 7})
        self.assertEqual(st_tc, 200, raw_tc)
        decks = json.loads(raw_tc)["decks"]
        self.assertEqual(len(decks), 1)
        self.assertTrue(decks[0].get("is_fallback"))
        self.assertEqual(decks[0]["key"], 7)
        self.assertEqual(len(batch_mod.load_batch(bdir)["test_decks"]), 1)

    def test_rehearsal_polish_concurrency_tokens_props_and_logging(self):
        import os
        import time
        from cicd.card_studio.web import ops as ops_mod
        from cicd.card_studio.web.server import DomainLockManager

        bdir = self.updates / "v7.9"
        root = Path(self.tmp.name)

        # 1. DomainLockManager allows build_pkg + eagle + qq_docs concurrently, keeps cards_write exclusive,
        #    and supports lock downgrade cards_write -> build_pkg cleanly.
        mgr = DomainLockManager()
        ok_b, _ = mgr.try_acquire("build_pkg")
        self.assertTrue(ok_b)
        ok_e, _ = mgr.try_acquire("eagle")
        ok_q, _ = mgr.try_acquire("qq_docs")
        self.assertTrue(ok_e)
        self.assertTrue(ok_q)
        self.assertFalse(mgr.try_acquire("build_pkg")[0])
        self.assertFalse(mgr.try_acquire("cards_write")[0])
        mgr.release("build_pkg")
        mgr.release("eagle")
        mgr.release("qq_docs")

        ok_cw, _ = mgr.try_acquire("cards_write")
        self.assertTrue(ok_cw)
        self.assertFalse(mgr.try_acquire("eagle")[0])
        self.assertFalse(mgr.try_acquire("qq_docs")[0])
        self.assertFalse(mgr.try_acquire("build_pkg")[0])
        mgr.downgrade("cards_write", "build_pkg")
        # After downgrade to build_pkg, eagle & qq_docs can run concurrently while build_pkg remains exclusive.
        self.assertTrue(mgr.try_acquire("eagle")[0])
        self.assertTrue(mgr.try_acquire("qq_docs")[0])
        self.assertFalse(mgr.try_acquire("build_pkg")[0])
        mgr.release("build_pkg")
        mgr.release("eagle")
        mgr.release("qq_docs")

        # 2. HTTP release-dry-run returns 409 when build_pkg is held.
        ok_hold, _ = self.server.studio_ctx._domain_locks.try_acquire("build_pkg")
        self.assertTrue(ok_hold)
        try:
            st_busy, raw_busy = self._req("POST", "/api/ops/release-dry-run", {"version": "v7.9", "changelog": "x"})
            self.assertEqual(st_busy, 409, raw_busy)
        finally:
            self.server.studio_ctx._domain_locks.release("build_pkg")

        # 3. Beta="0" is normalized to "" (stable channel) in /api/props, while non-numeric beta is still rejected.
        (root / "Directory.Build.props").write_text(
            "<Project><PropertyGroup>\n"
            "  <VersionNumber>1.3.14</VersionNumber>\n"
            "  <BetaNumber>1</BetaNumber>\n"
            "  <PatchNumber>0</PatchNumber>\n"
            "</PropertyGroup></Project>\n",
            encoding="utf-8",
        )
        st_b0, raw_b0 = self._req("POST", "/api/props", {"version_number": "1.4.0", "beta_number": "0", "patch_number": "0"})
        self.assertEqual(st_b0, 200, raw_b0)
        p0 = json.loads(raw_b0)["props"]
        self.assertEqual(p0["beta_number"], "")
        self.assertEqual(p0["tag"], "v1.4.0")
        st_bad_b, _ = self._req("POST", "/api/props", {"version_number": "1.4.0", "beta_number": "abc", "patch_number": "0"})
        self.assertEqual(st_bad_b, 400)

        # 4. POST /api/props/check-remote compares candidate version against remote latest and degrades gracefully if offline.
        with mock.patch("cicd.scripts.publish.check_remote_latest_version", return_value={
            "ok": False, "local": "v1.4.0", "remote_latest": "v1.4.0", "remote_repo": "LumiOwO/LumiTracker",
            "error": "当前版本 v1.4.0 不大于线上最新版本 v1.4.0", "warnings": [],
        }):
            st_cr, raw_cr = self._req("POST", "/api/props/check-remote", {"version_number": "1.4.0", "beta_number": "", "patch_number": "0"})
        self.assertEqual(st_cr, 200, raw_cr)
        cr = json.loads(raw_cr)
        self.assertTrue(cr["ok"])
        self.assertFalse(cr["remote_ok"])
        self.assertEqual(cr["remote_latest"], "v1.4.0")

        # 5. find_app_dir prefers exact LumiTrackerApp-<informational_version> from Directory.Build.props over newer mtime.
        bin_rel = root / "bin/x64/Release"
        old_target = bin_rel / "LumiTrackerApp-1.4.0"
        new_other = bin_rel / "LumiTrackerApp-1.3.14"
        old_target.mkdir(parents=True, exist_ok=True)
        new_other.mkdir(parents=True, exist_ok=True)
        (old_target / "LumiTrackerApp.exe").write_bytes(b"old")
        (new_other / "LumiTrackerApp.exe").write_bytes(b"new")
        t_now = time.time()
        os.utime(old_target, (t_now - 100, t_now - 100))
        os.utime(new_other, (t_now, t_now))
        self.assertEqual(ops_mod.find_app_dir(root), old_target)

        # 6. Pending candidate tokens are hard-blocked by dry-run / apply.
        batch = batch_mod.load_batch(bdir)
        batch["token_candidates"] = [{
            "zh-HANS": "未决定衍生", "en-US": "Undecided Token", "type": "Token",
            "element": "Same", "cost": "0", "decision": "pending", "icon_name": "tok_pending",
        }]
        batch_mod.save_batch(bdir, batch)
        st_pend, raw_pend = self._req("POST", "/api/batch/v7.9/dry-run", {})
        self.assertEqual(st_pend, 400, raw_pend)
        self.assertIn("待定", json.loads(raw_pend)["error"])

        # 7. Freshly parsed Yatta & OBC token candidates default to decision='include' and decision_auto=True.
        yatta_cands = yatta.extract_detail_token_candidates(
            ["1101"],
            {("1101", "chs"): {"name": "测试角色", "dictionary": {
                "C110101": {"name": "默认收录衍生", "tags": {"GCG_TAG_NON_DISCOVERABLE": True}, "description": "加入手牌", "cost": {"GCG_COST_DICE_SAME": 1}}
            }}},
            existing_token_names=set(),
            existing_action_names=set(),
        )
        self.assertEqual(len(yatta_cands), 1)
        self.assertEqual(yatta_cands[0]["decision"], "include")
        self.assertTrue(yatta_cands[0]["decision_auto"])

        # 8. Structured QQ Docs diff summary is written to studio.log.
        fake_diff = {
            "ok": False, "configured": True, "dry_run": True, "has_changes": True, "has_conflicts": True,
            "total_appends": 1, "total_cell_updates": 0, "total_insertions": 0, "error": "检测到远端协作冲突",
            "sheets": {
                "tokens": {
                    "appends": [], "cell_updates": [], "row_insertions": [],
                    "conflicts": [{"type": "remote_only_row", "key": "58", "remote_name": "远端卡", "message": "远端多出 id=58（「远端卡」）"}],
                },
            },
        }
        with mock.patch("cicd.card_studio.web.server.sync_qq_docs", return_value=fake_diff):
            st_qlog, _ = self._req("POST", "/api/qq-docs/diff", {"version": "v7.9", "sync": True})
        self.assertEqual(st_qlog, 400)
        log_text = self.server.studio_ctx.log_file.read_text(encoding="utf-8")
        self.assertIn("[QQ Docs Diff v7.9]", log_text)
        self.assertIn("conflicts=1", log_text)
        self.assertIn("远端多出 id=58", log_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
