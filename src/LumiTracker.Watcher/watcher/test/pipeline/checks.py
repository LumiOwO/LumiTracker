"""Sequence comparison, assertions, status, and latency summaries."""

import math
from collections import Counter
from statistics import median

from .config import json_text, require, validate_expectation


MULTISETS = {"MyDrawn", "MyCreateDeck", "OpCreateDeck"}
IGNORED_FIELDS = {"info", "name", "names"}
ENUM_SENTINELS = {
    "NumActions", "NumSharables", "NumTokens", "NumExtraGoldens", "NumArcaneLegends",
    "NumCharacters", "NUM_CTRLS_ANN", "CTRL_SINGLE_FIRST", "CTRL_SINGLE_LAST", "NUM_CTRLS_SINGLE",
    "GAME_OVER_WIN_FIRST", "GAME_OVER_WIN_LAST", "GAME_OVER_LOSE_FIRST", "GAME_OVER_LOSE_LAST",
    "GAME_OVER_FIRST", "GAME_OVER_LAST", "ROUND_FIRST", "ROUND_LAST", "PHASE_ACTION_FIRST", "PHASE_ACTION_LAST",
}


def resolve_enum_id(value, family="action"):
    if not isinstance(value, str):
        return value
    name = value.split(".", 1)[1] if value.startswith(("EActionCard.", "ECharacterCard.", "ECtrlType.")) else value
    if not name or name in ENUM_SENTINELS:
        raise ValueError("Unknown enum identity: " + value)
    from watcher.enums import EActionCard, ECharacterCard, ECtrlType
    if family == "character":
        member = ECharacterCard.__members__.get(name)
        if member is not None and 0 <= member.value < ECharacterCard.NumCharacters.value:
            return member.value
    elif family == "control":
        member = ECtrlType.__members__.get(name)
        if member is not None and 0 <= member.value < ECtrlType.NUM_CTRLS_ANN.value:
            return member.value
    elif family == "inline_control":
        member = ECtrlType.__members__.get(name)
        if member is not None:
            offset = member.value - ECtrlType.CTRL_SINGLE_FIRST.value
            if 0 <= offset < ECtrlType.NUM_CTRLS_SINGLE.value:
                return offset
    else:
        member = EActionCard.__members__.get(name)
        if member is not None and 0 <= member.value < EActionCard.NumActions.value:
            return member.value
    raise ValueError("Unknown enum identity: " + value)


def identity_family_for(path, result):
    adapter = result.get("adapter", "")
    if "character" in path or adapter in {"character", "characters"}:
        return "character"
    if adapter == "inline_control":
        return "inline_control"
    if adapter in {"control", "game_start"} or ".game_start." in path:
        return "control"
    return "action"


def semantic_payload(payload):
    return {key: value for key, value in payload.items() if key not in IGNORED_FIELDS | {"type"}}


def equal_value(actual, expected, tolerance=0):
    if type(actual) is bool or type(expected) is bool:
        return type(actual) is type(expected) and actual == expected
    if type(actual) in (int, float) and type(expected) in (int, float):
        return math.isfinite(actual) and math.isfinite(expected) and abs(actual - expected) <= tolerance
    return type(actual) is type(expected) and actual == expected


def payload_matches(expected, actual):
    if expected["type"] != actual["type"]:
        return False
    family = "character" if expected["type"] in {"MyCharacters", "OpCharacters"} else "action"
    for key, value in semantic_payload(expected["payload"]).items():
        if key not in actual["payload"]:
            return False
        observed = actual["payload"][key]
        try:
            if key == "card_id" and isinstance(value, str):
                value = resolve_enum_id(value, family)
            elif key in {"cards", "starting_hand"} and isinstance(value, list):
                value = [resolve_enum_id(item, family) if isinstance(item, str) else item for item in value]
        except ValueError:
            return False
        unordered = (key == "cards" and expected["type"] in MULTISETS) or (
            key == "starting_hand" and expected["type"] == "GameOver")
        if unordered and isinstance(value, list) and isinstance(observed, list):
            if Counter(map(json_text, value)) != Counter(map(json_text, observed)):
                return False
        elif not equal_value(observed, value, expected.get("tolerances", {}).get(key, 0)):
            return False
    return True


def in_window(expected, actual):
    return expected["window"][0] <= actual["time"] <= expected["window"][1]


def covered(event, coverage):
    return any(event["type"] in c["types"] and c["start"] <= event["time"] <= c["end"]
               for c in coverage)


def compare_events(expected, observed, coverage):
    negative = [c for c in coverage if c.get("negative")]
    actual = [event for event in observed if covered(event, coverage)]
    n, m = len(expected), len(actual)
    require(n * m <= 4000000, "Comparison exceeds 4 million cells; split reviewed coverage into cases")
    # Maximize valid matches first, then minimize distance from the permitted window center.
    previous = [(0, 0.0)] * (m + 1)
    moves = [bytearray(m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        e = expected[i - 1]
        scores = [(0, 0.0)] * (m + 1)
        for j in range(1, m + 1):
            best, move = previous[j], 1
            if scores[j - 1] > best:
                best, move = scores[j - 1], 2
            a = actual[j - 1]
            if payload_matches(e, a) and in_window(e, a) and not covered(a, negative):
                prior = previous[j - 1]
                candidate = (prior[0] + 1, prior[1] - abs(a["time"] - sum(e["window"]) / 2))
                if candidate >= best:
                    best, move = candidate, 3
            scores[j], moves[i][j] = best, move
        previous = scores
    matches = []
    i, j = n, m
    while i and j:
        move = moves[i][j]
        if move == 3:
            matches.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif move == 1:
            i -= 1
        else:
            j -= 1
    matches.reverse()
    missing = sorted(set(range(n)) - {i for i, _ in matches})
    extra = sorted(set(range(m)) - {j for _, j in matches})
    differences = [{"kind": "missing", "expected": expected[i]} for i in missing]
    differences.extend({"kind": "extra", "actual": actual[j]} for j in extra)
    differences.extend({"kind": "negative_interval", "actual": a} for a in actual if covered(a, negative))
    used_expected, used_actual = set(), set()

    def diagnostic(kind, predicate):
        # Maximum bipartite matching is diagnostic only; it never increases true positives.
        partners = {}

        def assign(ei, visited):
            for aj in extra:
                if aj in used_actual or aj in visited or not predicate(expected[ei], actual[aj]):
                    continue
                visited.add(aj)
                if aj not in partners or assign(partners[aj], visited):
                    partners[aj] = ei
                    return True
            return False

        for ei in missing:
            if ei not in used_expected:
                assign(ei, set())
        for aj, ei in sorted(partners.items()):
            differences.append({"kind": kind, "expected": expected[ei], "actual": actual[aj]})
            used_expected.add(ei)
            used_actual.add(aj)

    diagnostic("order_violation", lambda e, a: payload_matches(e, a) and in_window(e, a))
    diagnostic("early", lambda e, a: payload_matches(e, a) and a["time"] < e["window"][0])
    diagnostic("late", lambda e, a: payload_matches(e, a) and a["time"] > e["window"][1])
    diagnostic("wrong_identity", lambda e, a: e["type"] == a["type"] and in_window(e, a))
    for j in extra:
        if j not in used_actual and any(payload_matches(e, actual[j]) for e in expected):
            differences.append({"kind": "duplicate", "actual": actual[j]})
    return {
        "matches": [{"expected_index": i, "actual": actual[j],
                     "offset_from_window_start": actual[j]["time"] - expected[i]["window"][0]}
                    for i, j in matches],
        "differences": differences,
        "counts": {"expected": n, "actual_covered": m, "unreviewed_actual": len(observed) - m,
                   "matched": len(matches), "missing": len(missing), "extra": len(extra),
                   **{kind: sum(d["kind"] == kind for d in differences)
                      for kind in ("wrong_identity", "order_violation", "early", "late", "duplicate", "negative_interval")}},
        "precision": len(matches) / m if m else None,
        "recall": len(matches) / n if n else None,
        "coverage": coverage,
        "diagnostic_counts_are_non_additive": True,
    }


def at_path(value, path):
    for component in path.split("."):
        if isinstance(value, list) and component.isdigit():
            value = value[int(component)]
        else:
            value = value[component]
    return value


def compare_assertions(assertions, result):
    differences = []
    for assertion in assertions:
        try:
            actual = at_path(result, assertion["path"])
            expected = assertion["value"]
            op = assertion["op"]
            if op == "eq" and isinstance(expected, str) and (
                assertion["path"] == "identity" or assertion["path"].endswith(".identity")
            ):
                expected = resolve_enum_id(expected, identity_family_for(assertion["path"], result))
            if op == "eq":
                passed = equal_value(actual, expected, assertion.get("tolerance", 0))
            elif op in {"min", "max"}:
                passed = type(actual) in (int, float) and type(expected) in (int, float) and (
                    actual >= expected if op == "min" else actual <= expected)
            else:
                passed = expected in actual
            if not passed:
                differences.append({"kind": "assertion", "assertion": assertion, "actual": actual})
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("Unknown enum") else "Missing or incompatible field"
            differences.append({"kind": "assertion", "assertion": assertion, "reason": reason})
    return differences


def evaluate(result, expected=None, observe=False, xfail=None):
    if result.get("status") in {"ERROR", "SKIP"}:
        return result
    result = dict(result)
    result.pop("comparison", None)
    result.pop("xfail_reason", None)
    if observe or expected is None or not expected.get("reviewed", True):
        result.update(status="OBSERVED", reason="No reviewed assertions executed")
        return result
    validate_expectation(expected)
    require(expected["case_id"] in (result["id"], result["id"].split(":", 1)[-1]), "Wrong expectation case")
    coverage = expected.get("coverage", [])
    assertions = expected.get("assertions", [])
    policy = expected.get("audit_policy", {})
    if not (coverage or assertions or policy.get("forbid_unlisted") or "max_source_art_mismatches" in policy):
        result.update(status="OBSERVED", reason="No assertions or coverage")
        return result
    if coverage:
        require(result["kind"] == "video", "Event coverage requires video")
        media = result["media"]
        require(all(media["processing_start"] <= c["start"] <= c["end"] <= media["last_processed_time"]
                    for c in coverage), "Coverage exceeds processed video interval")
    comparison = compare_events(expected.get("events", []), result.get("events", []), coverage)
    differences = comparison["differences"]
    differences.extend(compare_assertions(assertions, result))
    if policy:
        require("audit" in result, "Audit policy requires database_audit")
        allowed = {(p["family"], tuple(sorted(p["identities"]))) for p in policy.get("allowed_confusions", [])}
        if policy.get("forbid_unlisted"):
            for family, value in result["audit"]["families"].items():
                for pair in value["close_pairs"]:
                    if not pair["same_identity"] and (family, tuple(sorted(pair["identities"]))) not in allowed:
                        differences.append({"kind": "unlisted_confusion", "family": family, "pair": pair})
        if "max_source_art_mismatches" in policy:
            differences.extend(compare_assertions([{"path": "audit.source_art.mismatched", "op": "max",
                                                    "value": policy["max_source_art_mismatches"]}], result))
    reason = xfail or expected.get("xfail")
    status = ("XFAIL" if differences else "XPASS") if reason else ("FAIL" if differences else "PASS")
    result.pop("reason", None)
    result.update(status=status, comparison=comparison, coverage=coverage)
    if reason:
        result["xfail_reason"] = reason
    return result


def aggregate(results):
    counts = dict(Counter(r["status"] for r in results))
    code = 2 if counts.get("ERROR") else 1 if counts.get("FAIL") else 3 if (
        not results or counts.get("SKIP") or counts.get("OBSERVED")) else 0
    return {"exit_code": code, "counts": counts, "xpass_count": counts.get("XPASS", 0)}


def timing_stats(samples):
    """Accept seconds; report milliseconds and backend capacity."""
    values = sorted(v * 1000 for v in samples)
    total, count = sum(values), len(values)
    mean = total / count if count else None
    k1 = max(1, math.ceil(count * 0.01))
    low_1pct_ms = sum(values[-k1:]) / k1 if count else None
    def percentile(q):
        if not count:
            return None
        index = (count - 1) * q
        lo, hi = math.floor(index), math.ceil(index)
        return values[lo] + (values[hi] - values[lo]) * (index - lo)
    return {"samples": count, "total_ms": total, "mean_ms": mean, "p50_ms": percentile(.5),
            "p95_ms": percentile(.95), "p99_ms": percentile(.99), "max_ms": values[-1] if count else None,
            "low_1pct_ms": low_1pct_ms,
            "low_1pct_fps": 1000 / low_1pct_ms if low_1pct_ms and low_1pct_ms > 0 else None,
            "max_fps": 1000 / mean if mean and mean > 0 else None,
            "over_16_67ms_pct": 100 * sum(v > 16.67 for v in values) / count if count else None,
            "over_20ms_pct": 100 * sum(v > 20 for v in values) / count if count else None,
            "over_33_33ms_pct": 100 * sum(v > 33.333333 for v in values) / count if count else None,
            "over_50ms_pct": 100 * sum(v > 50 for v in values) / count if count else None}


def median_timings(results):
    def combine(values):
        if isinstance(values[0], dict):
            return {key: combine([v[key] for v in values]) for key in values[0]}
        present = [v for v in values if v is not None]
        return median(present) if present else None
    return combine([r["timing"] for r in results])


def perf_compare(base, target):
    prior = {r["id"]: r for r in base["results"]}
    rows = []
    for result in target["results"]:
        old = prior.get(result["id"])
        if not old or "timing" not in old or "timing" not in result:
            continue
        scopes = {"backend": (old["timing"].get("backend", {}), result["timing"].get("backend", {}))}
        for state in sorted(old["timing"].get("backend_by_state", {}).keys() | result["timing"].get("backend_by_state", {}).keys()):
            scopes[state] = (old["timing"].get("backend_by_state", {}).get(state, {}),
                             result["timing"].get("backend_by_state", {}).get(state, {}))
        for scope, (before, after) in scopes.items():
            metrics = {}
            for metric in ("mean_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms", "low_1pct_ms", "low_1pct_fps"):
                a, b = before.get(metric), after.get(metric)
                metrics[metric] = {"base": a, "target": b, ("delta_fps" if metric.endswith("fps") else "delta_ms"): b - a if a is not None and b is not None else None,
                                   "delta_pct": 100 * (b - a) / a if a and b is not None else None}
            rows.append({"id": result["id"], "scope": scope, "metrics": metrics})
    return rows
