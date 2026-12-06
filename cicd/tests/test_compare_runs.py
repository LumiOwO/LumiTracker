"""Synthetic regression tests for the report comparison gate."""

import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("compare_runs", ROOT / "cicd/scripts/compare_runs.py")
COMPARE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COMPARE)


def case(kind="card_crop", status="PASS"):
    return {"id": "case", "kind": kind, "status": status, "adapter": "action",
            "observation": {"id": 1, "distance": 2},
            "audit": {"source_art": {"matched": 12, "timing": {"p95_ms": 20}}},
            "events": [{"frame": 1, "time": 0.5, "type": "MyDrawn", "payload": {"cards": [1, 2, 1]}}],
            "transitions": [{"frame": 1, "time": 0.5, "level": "DEBUG", "data": {"info": "[GameState] A -> B"}}],
            "timing": {"backend": {"p95_ms": 10}}}


class CompareTests(unittest.TestCase):
    def test_membership_is_exact_unless_subset_is_explicit(self):
        base = {"case": case(), "other": case()}
        target = {"case": case()}
        self.assertTrue(COMPARE.compare(base, target))
        self.assertFalse(COMPARE.compare(base, target, allow_subset=True))
        self.assertTrue(COMPARE.compare(target, base, allow_subset=True))

    def test_status_preservation_including_observed_and_xfail(self):
        for status in ("PASS", "XFAIL", "OBSERVED"):
            base = {"case": case(status=status)}
            self.assertFalse(COMPARE.compare(base, copy.deepcopy(base)))
            for changed in {"PASS", "XFAIL", "OBSERVED", "FAIL", "ERROR", "SKIP"} - {status}:
                self.assertTrue(COMPARE.compare(base, {"case": case(status=changed)}))

    def test_all_case_kinds_compare_their_semantic_payload(self):
        for kind, field in (("database_audit", "audit"), ("card_crop", "observation"),
                            ("frame_observation", "observation"), ("video", "transitions")):
            base = {"case": case(kind)}
            target = copy.deepcopy(base)
            self.assertFalse(COMPARE.compare(base, target))
            target["case"][field] = [] if kind == "video" else {"changed": True}
            self.assertTrue(COMPARE.compare(base, target))

    def test_normalization_keeps_multiplicity_order_timing_and_state_changes(self):
        base = {"case": case("video")}
        target = copy.deepcopy(base)
        target["case"]["events"][0]["payload"] = {"cards": [2, 1, 1], "names": ["localized"]}
        self.assertFalse(COMPARE.compare(base, target))
        target["case"]["events"][0]["payload"]["cards"] = [1, 2]
        self.assertTrue(COMPARE.compare(base, target))
        for field, value in (("time", 0.6), ("frame", 2), ("type", "OpDrawn")):
            target = copy.deepcopy(base)
            target["case"]["events"][0][field] = value
            self.assertTrue(COMPARE.compare(base, target))
        target = copy.deepcopy(base)
        target["case"]["transitions"][0]["data"]["info"] = "[GameState] A -> C"
        self.assertTrue(COMPARE.compare(base, target))

    def test_audit_timing_is_not_semantics(self):
        base = {"case": case("database_audit")}
        target = copy.deepcopy(base)
        target["case"]["audit"]["source_art"]["timing"]["p95_ms"] = 200
        self.assertFalse(COMPARE.compare(base, target))

    def test_latency_threshold_boundary_and_missing_metrics(self):
        base = {"case": case()}
        target = copy.deepcopy(base)
        for value, fails in ((12.5, False), (12.501, True)):
            target["case"]["timing"]["backend"]["p95_ms"] = value
            self.assertEqual(fails, bool(COMPARE.compare(base, target)))
        base["case"]["timing"]["backend"]["p95_ms"] = 1
        target["case"]["timing"]["backend"]["p95_ms"] = 3
        self.assertFalse(COMPARE.compare(base, target))
        target["case"]["timing"] = {}
        self.assertTrue(COMPARE.compare(base, target))
        self.assertFalse(COMPARE.compare(base, target, skip_latency=True))

    def test_report_file_and_directory_and_invalid_inputs(self):
        scratch = ROOT / "agent/temp/compare-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(scratch)) as temporary:
            path = Path(temporary) / "report.json"
            path.write_text(json.dumps({"results": [case()]}), encoding="utf-8")
            self.assertEqual(COMPARE.read_report(path), COMPARE.read_report(path.parent))
            self.assertEqual(0, COMPARE.main(["--base", str(path), "--target", str(path.parent)]))
            path.write_text(json.dumps({"results": [case(), case()]}), encoding="utf-8")
            self.assertEqual(1, COMPARE.main(["--base", str(path), "--target", str(path)]))


if __name__ == "__main__":
    unittest.main()
