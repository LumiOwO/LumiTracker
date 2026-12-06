"""Compare Stage 1A reports without importing the recognition runtime."""

import argparse
import difflib
import json
import math
import sys
from pathlib import Path


ACCEPTED_STATUSES = {"PASS", "XFAIL", "OBSERVED"}
MULTISETS = {"MyDrawn", "MyCreateDeck", "OpCreateDeck"}


def read_report(path):
    path = Path(path)
    if path.is_dir():
        path /= "report.json"
    with path.open(encoding="utf-8-sig") as stream:
        report = json.load(stream)
    if not isinstance(report, dict):
        raise ValueError(f"{path}: expected a report object")
    results = report.get("results")
    if not isinstance(results, list) or not results:
        raise ValueError(f"{path}: expected a non-empty results array")
    cases = {}
    for result in results:
        if not isinstance(result, dict):
            raise ValueError(f"{path}: expected case objects in results")
        case_id = result.get("id")
        if not isinstance(case_id, str) or not case_id or case_id in cases:
            raise ValueError(f"{path}: missing or duplicate case id {case_id!r}")
        cases[case_id] = result
    return cases


def normalize(value):
    if isinstance(value, dict):
        return {key: normalize(item) for key, item in value.items() if key != "timing"}
    if isinstance(value, list):
        return [normalize(item) for item in value]
    return value


def semantic_result(case):
    kind = case["kind"]
    if kind == "database_audit":
        return normalize(case["audit"])
    if kind in {"card_crop", "frame_observation"}:
        return normalize(case["observation"])
    if kind != "video":
        raise ValueError(f"{case['id']}: unsupported case kind {kind!r}")
    events = []
    for event in case["events"]:
        payload = {key: normalize(value) for key, value in event["payload"].items()
                   if key not in {"info", "name", "names", "type"}}
        for key in payload:
            unordered = (key == "cards" and event["type"] in MULTISETS) or (
                key == "starting_hand" and event["type"] == "GameOver")
            if unordered and isinstance(payload[key], list):
                payload[key] = sorted(payload[key], key=lambda item: json.dumps(item, sort_keys=True))
        events.append({"frame": event["frame"], "time": event["time"], "type": event["type"], "payload": payload})
    # Transition info contains the state change itself; only the logging level is incidental.
    transitions = [{key: normalize(value) for key, value in item.items() if key != "level"}
                   for item in case["transitions"]]
    return {"events": events, "transitions": transitions}


def p95(case):
    value = case.get("timing", {}).get("backend", {}).get("p95_ms")
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{case['id']}: missing or invalid backend p95_ms")
    return value


def compare(base, target, allow_subset=False, max_p95_pct=25.0, max_p95_abs_ms=2.0, skip_latency=False):
    differences = []
    missing = sorted(base.keys() - target.keys())
    extra = sorted(target.keys() - base.keys())
    if missing and not allow_subset:
        differences.append("Missing target cases: " + ", ".join(missing))
    if extra:
        differences.append("Unexpected target cases: " + ", ".join(extra))
    for case_id in sorted(base.keys() & target.keys()):
        before, after = base[case_id], target[case_id]
        for label, case in (("base", before), ("target", after)):
            if case.get("status") not in ACCEPTED_STATUSES:
                differences.append(f"{case_id}: {label} has disallowed status {case.get('status')!r}")
        if before.get("status") != after.get("status"):
            differences.append(f"{case_id}: status {before.get('status')} -> {after.get('status')}")
        if before.get("kind") != after.get("kind") or before.get("adapter") != after.get("adapter"):
            differences.append(f"{case_id}: kind or adapter changed")
            continue
        try:
            left, right = semantic_result(before), semantic_result(after)
            # JSON preserves the distinction between booleans and numbers.
            left_text = json.dumps(left, sort_keys=True, indent=2, allow_nan=False)
            right_text = json.dumps(right, sort_keys=True, indent=2, allow_nan=False)
            if left_text != right_text:
                diff = list(difflib.unified_diff(left_text.splitlines(), right_text.splitlines(),
                                               fromfile="base", tofile="target", lineterm=""))
                differences.append(f"{case_id}: semantic mismatch\n" + "\n".join(diff[:80]))
                if len(diff) > 80:
                    differences.append(f"{case_id}: {len(diff) - 80} additional diff lines omitted")
            if not skip_latency:
                base_p95, target_p95 = p95(before), p95(after)
                limit = max(max_p95_abs_ms, base_p95 * max_p95_pct / 100.0)
                if target_p95 - base_p95 > limit:
                    differences.append(f"{case_id}: p95 {base_p95:.3f} -> {target_p95:.3f} ms; "
                                       f"increase {target_p95 - base_p95:.3f} exceeds {limit:.3f} ms")
        except (KeyError, TypeError, ValueError) as error:
            differences.append(f"{case_id}: invalid report: {error}")
    return differences


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--allow-subset", action="store_true", help="Allow target to contain a subset of baseline cases.")
    parser.add_argument("--max-p95-pct", type=float, default=25.0)
    parser.add_argument("--max-p95-abs-ms", type=float, default=2.0)
    parser.add_argument("--skip-latency", action="store_true")
    args = parser.parse_args(argv)
    try:
        for value in (args.max_p95_pct, args.max_p95_abs_ms):
            if not math.isfinite(value) or value < 0:
                raise ValueError("Latency tolerances must be finite and non-negative")
        base, target = read_report(args.base), read_report(args.target)
        differences = compare(base, target, args.allow_subset, args.max_p95_pct, args.max_p95_abs_ms, args.skip_latency)
    except (OSError, KeyError, TypeError, ValueError) as error:
        differences = [str(error)]
    if differences:
        print("Comparison FAILED:\n" + "\n".join(differences), file=sys.stderr)
        return 1
    print(f"Comparison PASS: {len(target)} cases; exact statuses and semantics; "
          + ("latency skipped." if args.skip_latency else "p95 within tolerance."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
