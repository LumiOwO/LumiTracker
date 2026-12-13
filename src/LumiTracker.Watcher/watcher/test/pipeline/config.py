"""Small JSON contracts, grouped discovery, and local input resolution."""

import copy
import json
import math
import os
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]
TAPES = REPO / "agent/temp/backend-tests/tapes"
RUNS = REPO / "agent/temp/backend-tests/runs"
DEFAULT_PACK = REPO / "cards/testcases/pack.json"
DB_FILES = ("db.json", "templates.npz")
FAMILIES = {"actions", "characters", "controls", "digits", "inline_controls"}
ADAPTERS = {
    "database_audit": {"database"}, "card_crop": {"action", "character"},
    "video": {"frame_manager"},
    "frame_observation": {"card_played", "center_cards", "game_start", "game_over", "game_phase",
                          "round", "card_back", "characters", "control", "inline_control", "digit", "frame_all"},
}


class ConfigError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ConfigError(message)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def read_json(path):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON key: " + key)
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=pairs,
                      parse_constant=lambda value: require(False, "Non-finite JSON: " + value))


def json_text(value, pretty=False):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2 if pretty else None)


def write_json(path, value):
    Path(path).write_text(json_text(value, True) + "\n", encoding="utf-8")


def assertions_for(case):
    expect = case.get("expect", [])
    prefix = "audit." if case["kind"] == "database_audit" else "observation."
    if isinstance(expect, dict):
        expect = [{"path": key if key.startswith(("audit.", "observation.", "timing.", "media.")) else prefix + key, "op": "eq", "value": value}
                  for key, value in expect.items()]
    return expect + [{"path": "timing.backend." + key, "op": "max", "value": value}
                     for key, value in case.get("perf_budget", {}).items()]


def validate_assertions(assertions):
    require(isinstance(assertions, list), "Assertions must be a list")
    for item in assertions:
        require(isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]
                and item.get("op") in {"eq", "min", "max", "contains"} and "value" in item, "Invalid assertion")
        require(number(item.get("tolerance", 0)) and item.get("tolerance", 0) >= 0, "Invalid tolerance")


def validate_expectation(value):
    require(isinstance(value, dict) and isinstance(value.get("case_id"), str), "Expectation needs case_id")
    require(type(value.get("reviewed", True)) is bool, "reviewed must be bool")
    require("xfail" not in value or isinstance(value["xfail"], str) and value["xfail"].strip(), "xfail needs a reason")
    coverage, events = value.get("coverage", []), value.get("events", [])
    require(isinstance(coverage, list) and isinstance(events, list), "Expected coverage/events lists")
    for interval in coverage:
        require(isinstance(interval, dict) and number(interval.get("start")) and number(interval.get("end"))
                and 0 <= interval["start"] <= interval["end"] and isinstance(interval.get("types"), list)
                and interval["types"] and all(isinstance(t, str) for t in interval["types"])
                and type(interval.get("negative", False)) is bool, "Invalid coverage interval")
    for event in events:
        require(isinstance(event, dict), "Expected event object")
        window = event.get("window", [])
        require(isinstance(event.get("type"), str) and isinstance(event.get("payload"), dict)
                and isinstance(window, list) and len(window) == 2 and all(number(v) for v in window)
                and 0 <= window[0] <= window[1], "Invalid expected event")
        require(any(not c.get("negative") and event["type"] in c["types"]
                    and c["start"] <= window[0] <= window[1] <= c["end"] for c in coverage),
                "Event window must be inside positive coverage")
        require(isinstance(event.get("tolerances", {}), dict) and all(number(v) and v >= 0 for v in event.get("tolerances", {}).values()), "Invalid event tolerance")
    validate_assertions(value.get("assertions", []))
    if "audit_policy" in value:
        policy = value["audit_policy"]
        require(isinstance(policy, dict) and type(policy.get("forbid_unlisted", False)) is bool, "Invalid audit_policy")
        require(isinstance(policy.get("allowed_confusions", []), list), "Invalid allowed_confusions")
        for pair in policy.get("allowed_confusions", []):
            require(isinstance(pair, dict) and pair.get("family") in FAMILIES and isinstance(pair.get("identities"), list)
                    and len(pair["identities"]) == 2 and all(type(v) is int for v in pair["identities"]), "Invalid allowed confusion")
        if "max_source_art_mismatches" in policy:
            require(type(policy["max_source_art_mismatches"]) is int and policy["max_source_art_mismatches"] >= 0,
                    "Invalid source art limit")


def validate_case(case):
    require(isinstance(case, dict), "Case must be an object")
    for key in ("case_id", "description", "kind", "adapter"):
        require(isinstance(case.get(key), str) and case[key], "Case needs " + key)
    require(case["adapter"] in ADAPTERS.get(case["kind"], ()), "Unknown kind/adapter")
    if "remote" in case:
        from .remote_media import validate_remote_spec
        require(case["kind"] == "video", "remote is only supported on video cases")
        validate_remote_spec(case["remote"])
    require(type(case.get("enabled", True)) is bool, "enabled must be bool")
    require(isinstance(case.get("tags", []), list) and all(isinstance(t, str) for t in case.get("tags", [])), "Invalid tags")
    require(isinstance(case.get("context", {}), dict), "context must be an object")
    require("xfail" not in case or isinstance(case["xfail"], str) and case["xfail"].strip(), "xfail needs a reason")
    require(isinstance(case.get("expect", []), (dict, list)), "Invalid expect")
    require(isinstance(case.get("perf_budget", {}), dict) and all(
        key in {"mean_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms"} and number(v) and v >= 0
        for key, v in case.get("perf_budget", {}).items()), "Invalid perf_budget")
    validate_assertions(assertions_for(case))
    if case["kind"] != "database_audit":
        source = case.get("source", {})
        require(isinstance(source, dict) and isinstance(source.get("root"), str)
                and isinstance(source.get("path"), str) and source["path"], "Source needs root and path")
        resize = source.get("resize")
        require(resize is None or (isinstance(resize, list) and len(resize) == 2
                and all(type(v) is int and v > 0 for v in resize)), "Invalid source.resize")
        roi = source.get("roi")
        require(roi is None or isinstance(roi, list) and len(roi) == 4 and all(type(v) is int for v in roi)
                and 0 <= roi[0] < roi[2] and 0 <= roi[1] < roi[3], "Invalid pixel ROI")
    if case["kind"] == "video":
        replay = {"max_hz": 50, "start": 0, "epoch": "2000-01-01T00:00:00", "timestamp_mode": "cfr",
                  **case.get("replay", {})}
        require(number(replay["max_hz"]) and replay["max_hz"] > 0 and number(replay["start"])
                and replay["start"] >= 0, "Invalid replay sampling")
        require(replay.get("end") is None or number(replay["end"]) and replay["end"] >= replay["start"], "Invalid replay end")
        require("fps" not in replay or number(replay["fps"]) and replay["fps"] > 0, "Invalid FPS")
        require(replay["timestamp_mode"] in {"cfr", "sidecar"}, "Invalid timestamp_mode")
        require(replay["timestamp_mode"] != "sidecar" or isinstance(replay.get("timestamps"), str), "Missing timestamps")
        datetime.fromisoformat(replay["epoch"])
        case["replay"] = replay
    if case["kind"] == "database_audit":
        audit = {"families": sorted(FAMILIES), "cutoff": 20, **case.get("audit", {})}
        require(isinstance(audit["families"], list) and audit["families"] and set(audit["families"]) <= FAMILIES
                and number(audit["cutoff"]) and audit["cutoff"] >= 0
                and type(audit.get("source_art_check", False)) is bool, "Invalid audit")
        case["audit"] = audit


def load_pack(path=DEFAULT_PACK):
    path = Path(path).resolve()
    path = path / "pack.json" if path.is_dir() else path
    pack = read_json(path)
    require(isinstance(pack, dict) and isinstance(pack.get("asset_roots"), dict), "Pack needs asset_roots object")
    require(pack.get("schema_version") == 1 and isinstance(pack.get("pack_id"), str) and pack["pack_id"], "Expected schema_version 1 pack")
    roots = dict(pack.get("asset_roots", {}))
    local = path.with_name("pack.local.json")
    if local.exists():
        roots.update(read_json(local).get("asset_roots", {}))
    require(all(isinstance(k, str) and isinstance(v, str) for k, v in roots.items()), "Invalid asset_roots")
    require(type(pack.get("visualization", False)) is bool, "visualization must be bool")
    require("default_suite" not in pack or isinstance(pack["default_suite"], str), "Invalid default_suite")
    pack.update(root=path.parent, roots={k: (path.parent / v).resolve() for k, v in roots.items()}, cases={})
    for file in sorted((path.parent / "cases").rglob("*.json")):
        document = read_json(file)
        defaults = document.get("defaults", {}) if isinstance(document, dict) else {}
        cases = document.get("cases", [document]) if isinstance(document, dict) else document
        require(isinstance(cases, list) and isinstance(defaults, dict), "Invalid grouped cases: " + str(file))
        for case in cases:
            require(isinstance(case, dict), "Case must be an object")
            case = {**defaults, **case}
            validate_case(case)
            require(case["case_id"] not in pack["cases"], "Duplicate case_id: " + case["case_id"])
            pack["cases"][case["case_id"]] = case
    from .remote_media import normalized_remote
    remote_targets = {}
    for case in pack["cases"].values():
        if "remote" in case:
            target = os.path.normcase(resolve_source(pack, case))
            remote = normalized_remote(case["remote"])
            require(target not in remote_targets or remote_targets[target] == remote,
                    "Conflicting remote recipes for a shared source.path")
            remote_targets[target] = remote
    return pack


def select_cases(pack, suite=None, case=None, tag=None, all_cases=False):
    if case:
        require(case in pack["cases"], "Unknown case: " + case)
        return [dict(pack["cases"][case], required=True)]
    suite = suite or (pack.get("default_suite") if not tag and not all_cases else None)
    if suite:
        path = pack["root"] / "suites" / (suite if suite.endswith(".json") else suite + ".json")
        selection = read_json(path)
        require(isinstance(selection, dict) and isinstance(selection.get("suite_id"), str) and sum(k in selection for k in ("cases", "tags", "all")) == 1,
                "Suite needs one selection method")
    else:
        selection = {"tags": [tag]} if tag else {"all": True}
    if "cases" in selection:
        require(isinstance(selection["cases"], list), "Invalid suite cases")
        result = []
        for entry in selection["cases"]:
            item = {"case_id": entry} if isinstance(entry, str) else entry
            require(isinstance(item, dict) and item.get("case_id") in pack["cases"]
                    and type(item.get("required", True)) is bool, "Unknown suite case or invalid required flag")
            result.append(dict(pack["cases"][item["case_id"]], required=item.get("required", True)))
        require(len({c["case_id"] for c in result}) == len(result), "Duplicate suite case")
        return result
    require(selection.get("all") is True or isinstance(selection.get("tags"), list)
            and all(isinstance(t, str) for t in selection["tags"]), "Invalid suite selection")
    return [dict(c, required=True) for c in pack["cases"].values() if c.get("enabled", True)
            and (selection.get("all") or set(c.get("tags", [])) & set(selection["tags"]))]


def resolve_source(pack, case):
    source = case["source"]
    require(source["root"] in pack["roots"], "Unknown asset root/path")
    root = pack["roots"][source["root"]].resolve()
    path = (root / source["path"]).resolve()
    if "remote" in case:
        require(root in path.parents, "Remote source.path escapes its asset root")
    return str(path)


def make_plan(pack, case, require_source=True):
    validate_case(case)
    def asset(ref):
        require(isinstance(ref, dict) and ref.get("root") in pack["roots"] and isinstance(ref.get("path"), str), "Unknown asset root/path")
        return str((pack["roots"][ref["root"]] / ref["path"]).resolve())
    plan = {"id": pack["pack_id"] + ":" + case["case_id"], "case": case, "profile": None,
            "database": asset(case["database"]) if "database" in case else str(REPO / "assets/database")}
    if "source" in case:
        plan["source_path"] = resolve_source(pack, case)
    if case.get("profile"):
        path = pack["root"] / case["profile"]
        if not path.is_file():
            path = pack["root"] / "profiles" / (case["profile"] + ("" if case["profile"].endswith(".json") else ".json"))
        profile = read_json(path)
        require(isinstance(profile.get("profile_id"), str) and isinstance(profile.get("provenance"), str)
                and isinstance(profile.get("regions"), dict), "Invalid profile")
        defaults = read_json(REPO / "assets/regions.json")
        for ratio, entries in profile["regions"].items():
            require(ratio in defaults and isinstance(entries, dict), "Unknown profile ratio")
            for region, box in entries.items():
                require(region in defaults["E16_9"] and isinstance(box, list) and len(box) == 4
                        and all(number(v) for v in box), "Invalid profile region")
        plan["profile"] = profile
    expected = read_json(pack["root"] / case["expectation"]) if "expectation" in case else {"case_id": case["case_id"]}
    expected["assertions"] = expected.get("assertions", []) + assertions_for(case)
    validate_expectation(expected)
    require(expected["case_id"] in (case["case_id"], plan["id"]), "Wrong expectation case")
    plan["expected"] = expected
    if case.get("replay", {}).get("timestamp_mode") == "sidecar":
        stamps = read_json(pack["root"] / case["replay"]["timestamps"])
        require(isinstance(stamps, list) and stamps and all(number(v) and v >= 0 for v in stamps)
                and all(a <= b for a, b in zip(stamps, stamps[1:])), "Invalid timestamps")
        plan["timestamps"] = stamps
    cards = case.get("audit", {}).get("cards_root", "cards")
    plan["cards_root"] = str(pack["roots"].get(cards, (REPO if cards == "cards" else pack["root"]) / cards))
    for path in [Path(plan["database"]) / name for name in DB_FILES] + ([Path(plan["source_path"])] if require_source and "source_path" in plan else []):
        if not path.is_file():
            raise FileNotFoundError(str(path))
    if case.get("audit", {}).get("source_art_check") and not Path(plan["cards_root"]).is_dir():
        raise FileNotFoundError(plan["cards_root"])
    return plan


def write_json_preserving_order(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def apply_review(pack_path, review_path, dry_run=False):
    pack = load_pack(pack_path)
    review = read_json(review_path)
    require(isinstance(review, dict) and review.get("schema_version") == 1
            and review.get("kind") == "lumitracker_review_batch"
            and isinstance(review.get("cases"), dict), "Invalid review batch format")
    if review.get("pack_id"):
        require(review["pack_id"] == pack["pack_id"],
                f"Review pack_id '{review['pack_id']}' does not match pack '{pack['pack_id']}'")

    docs, index = {}, {}
    for file in sorted((pack["root"] / "cases").rglob("*.json")):
        document = read_json(file)
        docs[file] = document
        defaults = document.get("defaults", {}) if isinstance(document, dict) else {}
        items = document.get("cases", [document]) if isinstance(document, dict) else document
        for item in items:
            index[item["case_id"]] = (file, defaults, item)

    modified_files = set()
    pending_expectations = {}
    updated = []
    pack_root = pack["root"].resolve()

    for raw_id, entry in review["cases"].items():
        require(isinstance(raw_id, str) and isinstance(entry, dict), "Invalid review case entry")
        case_id = raw_id.split(":", 1)[1] if raw_id.startswith(pack["pack_id"] + ":") else raw_id
        require(case_id in index, "Unknown case in review: " + raw_id)
        decision = entry.get("decision", "approve")
        require(decision in {"approve", "xfail", "clear"}, "Invalid review decision: " + str(decision))

        file, defaults, case_obj = index[case_id]
        merged_kind = case_obj.get("kind", defaults.get("kind"))

        if decision == "clear":
            case_obj.pop("expect", None)
            case_obj.pop("xfail", None)
            case_obj.pop("expectation", None)
            validate_case(copy.deepcopy({**defaults, **case_obj}))
            modified_files.add(file)
            updated.append({"case_id": case_id, "decision": "clear", "file": str(file)})
            continue

        xfail_reason = None
        if decision == "xfail":
            xfail_reason = entry.get("xfail")
            require(isinstance(xfail_reason, str) and xfail_reason.strip(), "xfail decision needs non-empty reason: " + case_id)
            xfail_reason = xfail_reason.strip()

        if merged_kind == "video":
            expectation = copy.deepcopy(entry.get("expectation"))
            require(isinstance(expectation, dict), "Video review needs expectation object: " + case_id)
            exp_cid = expectation.get("case_id", case_id)
            require(exp_cid in (case_id, pack["pack_id"] + ":" + case_id), "Mismatched expectation case_id: " + case_id)
            expectation["case_id"] = case_id
            if decision == "approve":
                expectation.pop("xfail", None)
            validate_expectation(expectation)
            rel_exp = case_obj.get("expectation") or f"expected/{case_id}.json"
            exp_path = (pack_root / rel_exp).resolve()
            require(pack_root == exp_path.parent or pack_root in exp_path.parents, "Expectation path escapes pack root")
            case_obj["expectation"] = rel_exp
            if decision == "xfail":
                case_obj["xfail"] = xfail_reason
            else:
                case_obj.pop("xfail", None)
            validate_case(copy.deepcopy({**defaults, **case_obj}))
            pending_expectations[exp_path] = expectation
            modified_files.add(file)
            updated.append({"case_id": case_id, "decision": decision, "file": str(file), "expectation": str(exp_path)})
        else:
            require("expect" in entry, "Review entry needs expect: " + case_id)
            case_obj["expect"] = copy.deepcopy(entry["expect"])
            if decision == "xfail":
                case_obj["xfail"] = xfail_reason
            else:
                case_obj.pop("xfail", None)
            validate_case(copy.deepcopy({**defaults, **case_obj}))
            modified_files.add(file)
            updated.append({"case_id": case_id, "decision": decision, "file": str(file)})

    if not dry_run:
        for exp_path, expectation in sorted(pending_expectations.items()):
            exp_path.parent.mkdir(parents=True, exist_ok=True)
            write_json_preserving_order(exp_path, expectation)
        for file in sorted(modified_files):
            write_json_preserving_order(file, docs[file])
        load_pack(pack_path)

    return {
        "pack_id": pack["pack_id"],
        "dry_run": dry_run,
        "updated_cases": updated,
        "modified_case_files": [str(p) for p in sorted(modified_files)],
        "written_expectations": [str(p) for p in sorted(pending_expectations)],
    }
