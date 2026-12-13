"""CLI orchestration and persistent worker sessions."""

import argparse
import copy
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .checks import aggregate, evaluate, median_timings, perf_compare, semantic_payload
from .config import DB_FILES, DEFAULT_PACK, REPO, RUNS, TAPES, apply_review, json_text, load_pack, make_plan, read_json, require, select_cases, write_json
from .remote_media import cached_status, describe_media_config, ensure_remote_video, load_media_config

_session = None


def execute_case(work):
    global _session
    from .backend import BackendSession
    plan, options = work
    if _session is None:
        _session = BackendSession()
        from multiprocessing.util import Finalize
        Finalize(_session, _session.Close, exitpriority=10)
    iterations, catalog = [], None
    functional = copy.deepcopy(plan["expected"])
    functional["assertions"] = [a for a in functional.get("assertions", []) if not a["path"].startswith("timing.")]
    for _ in range(options["repeat"]):
        result = _session.Execute(plan, collect_overlays=options["overlays"] and not options["benchmark"])
        catalog = result.pop("_catalog", None) or catalog
        iterations.append(evaluate(result, functional, options["observe"], plan["case"].get("xfail")))
    result = next((r for status in ("ERROR", "FAIL", "XFAIL") for r in iterations if r["status"] == status), iterations[0]).copy()
    result["timing"] = median_timings(iterations)
    result = evaluate(result, plan["expected"], options["observe"], plan["case"].get("xfail"))
    result.update(repeat=len(iterations), timing_summary="median of iteration metrics",
                  benchmark=options["benchmark"], worker_pid=os.getpid())
    if len(iterations) > 1:
        result.update(repeat_statuses=[r["status"] for r in iterations], repeat_timings=[r["timing"] for r in iterations])
    if catalog:
        result["_catalog"] = catalog
    return result


def error_result(case, pack_id, exc):
    return {"id": pack_id + ":" + case["case_id"], "kind": case["kind"], "adapter": case["adapter"],
            "description": case.get("description", ""),
            "status": "SKIP" if isinstance(exc, FileNotFoundError) and not case.get("required", True) else "ERROR",
            "reason": f"{type(exc).__name__}: {exc}"}


def output_report(report, label, visualization=False):
    label = re.sub(r"[^a-zA-Z0-9_-]", "-", label)[:50]
    directory = RUNS / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + label + "-" + uuid4().hex[:10])
    directory.mkdir(parents=True)
    report.update(schema_version=1, created_at=datetime.now(timezone.utc).isoformat(), run_dir=str(directory),
                  visualization=visualization, summary=aggregate(report["results"]))
    if visualization:
        template = Path(__file__).with_name("templates").joinpath("viewer.html").read_text(encoding="utf-8")
        payload = json_text(report).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        (directory / "report.html").write_text(template.replace("__REPORT__", payload), encoding="utf-8")
        report["html"] = str(directory / "report.html")
    write_json(directory / "report.json", report)
    return report


def print_summary(report):
    sys.stderr.write("Case                                      Status   mean ms    p95 ms\n")
    for result in report["results"]:
        metrics = result.get("timing", {}).get("backend", {})
        mean, p95 = metrics.get("mean_ms"), metrics.get("p95_ms")
        mean, p95 = (f"{v:.3f}" if v is not None else "-" for v in (mean, p95))
        sys.stderr.write(f"{result['id']:<42} {result['status']:<8} {mean:>8} {p95:>9}\n")
    sys.stderr.write("Summary: " + json_text(report["summary"]) + "\n")
    if report["summary"]["xpass_count"]:
        sys.stderr.write("XPASS: known defects now pass; review their xfail markers.\n")
    if "run_dir" in report:
        sys.stderr.write("Report: " + str(Path(report["run_dir"]) / "report.json") + "\n")
    if "html" in report:
        sys.stderr.write("HTML: " + report["html"] + "\n")


def prepare_media(pack, cases, args):
    results, plans, targets = [], [], {}
    for case in cases:
        if not case.get("enabled", True):
            results.append({"id": pack["pack_id"] + ":" + case["case_id"], "status": "SKIP", "reason": "Disabled"})
            continue
        try:
            plan = make_plan(pack, case, require_source=False)
            plans.append(plan)
            if case.get("remote"):
                targets.setdefault(os.path.normcase(plan["source_path"]), (plan["source_path"], case["remote"]))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            results.append(error_result(case, pack["pack_id"], exc))
    fetched, fetch_errors = {}, {}
    cfg, config_error = None, None
    for key, (target, remote) in targets.items():
        try:
            status = None if args.refresh_media else cached_status(Path(target), remote)
            if status:
                fetched[key] = status
                continue
            if getattr(args, "offline", False):
                raise FileNotFoundError("Remote video unavailable offline; fetch it first")
            if cfg is None and config_error is None:
                try:
                    cfg = load_media_config(getattr(args, "media_config", None))
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    config_error = exc
            if config_error is not None:
                raise config_error
            fetched[key] = ensure_remote_video(target, remote, cfg, refresh=args.refresh_media)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            fetch_errors[key] = exc
    valid = []
    for plan in plans:
        key = os.path.normcase(plan.get("source_path", ""))
        if key in fetch_errors:
            results.append(error_result(plan["case"], pack["pack_id"], fetch_errors[key]))
        else:
            valid.append(plan)
    return valid, results, fetched


def run_cases(pack, cases, args):
    visualization = args.visualization if args.visualization is not None else pack.get("visualization", False) and not args.benchmark
    options = {"repeat": args.repeat, "benchmark": args.benchmark, "observe": args.observe, "overlays": visualization}
    plans, results, _ = prepare_media(pack, cases, args)
    work = []
    for plan in plans:
        try:
            work.append((make_plan(pack, plan["case"], require_source=True), options))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            results.append(error_result(plan["case"], pack["pack_id"], exc))
    if args.jobs == 1:
        for item in work:
            try:
                results.append(execute_case(item))
            except Exception as exc:
                results.append(error_result(item[0]["case"], pack["pack_id"], exc))
    else:
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            futures = [(item, pool.submit(execute_case, item)) for item in work]
            for item, future in futures:
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(error_result(item[0]["case"], pack["pack_id"], exc))
    order = {pack["pack_id"] + ":" + c["case_id"]: i for i, c in enumerate(cases)}
    results.sort(key=lambda r: order[r["id"]])
    catalogs = {r["database"]: r.pop("_catalog") for r in results if "_catalog" in r}
    if args.jobs == 1 and _session:
        from .backend import extract_catalog_names
        for key in {r["database"] for r in results if "database" in r} - catalogs.keys():
            if key in _session.databases:
                catalogs[key] = extract_catalog_names(_session.databases[key])
    return output_report({"results": results, "catalogs": catalogs, "benchmark": args.benchmark, "jobs": args.jobs,
                          "scope": "Offline Python recognition; excludes capture, IPC, C# and UI latency"},
                         pack["pack_id"], visualization)


def visualization_flags(cli):
    cli.add_argument("--open", action="store_true", help="Open the generated HTML report in the default browser")
    group = cli.add_mutually_exclusive_group()
    group.add_argument("--visualization", action="store_true", default=None)
    group.add_argument("--no-visualization", dest="visualization", action="store_false")


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    for command in ("list", "validate", "fetch", "run", "record-tapes"):
        child = sub.add_parser(command)
        child.add_argument("--pack", default=str(DEFAULT_PACK))
        if command != "list":
            child.add_argument("--media-config")
            select = child.add_mutually_exclusive_group()
            select.add_argument("--suite")
            select.add_argument("--case")
            select.add_argument("--tag")
            select.add_argument("--all", dest="all_cases", action="store_true")
        if command in ("fetch", "run", "record-tapes"):
            child.add_argument("--refresh-media", action="store_true")
            child.add_argument("--offline", action="store_true")
        if command == "record-tapes":
            child.add_argument("--jobs", type=int, default=1)
            child.add_argument("--tape-dir", default=str(TAPES))
        if command == "run":
            child.add_argument("--observe", action="store_true")
            child.add_argument("--benchmark", action="store_true")
            child.add_argument("--repeat", type=int, default=1)
            child.add_argument("--jobs", type=int, default=1)
            visualization_flags(child)
    child = sub.add_parser("replay-tapes")
    child.add_argument("--case")
    child.add_argument("--jobs", type=int, default=1)
    child.add_argument("--tape-dir", default=str(TAPES))
    sub.add_parser("doctor").add_argument("--media-config")
    child = sub.add_parser("compare")
    child.add_argument("--run", required=True)
    child.add_argument("--expectations", required=True)
    visualization_flags(child)
    child = sub.add_parser("perf-compare")
    child.add_argument("--base", required=True)
    child.add_argument("--target", required=True)
    child = sub.add_parser("apply-review")
    child.add_argument("--review", required=True, help="Path to review-draft.json exported from the HTML viewer")
    child.add_argument("--pack", default=str(DEFAULT_PACK))
    child.add_argument("--dry-run", action="store_true", help="Validate and report planned edits without modifying files")
    return cli


def record_tape(work):
    global _session
    from watcher.config import LoadConfig
    from watcher.logic.tape import TapeWriter
    from .backend import BackendSession
    directory, plan = work
    name = plan["case"]["case_id"]
    filename = name + ".jsonl"
    require(Path(filename).name == filename, "Invalid tape name")
    if _session is None:
        _session = BackendSession()
        from multiprocessing.util import Finalize
        Finalize(_session, _session.Close, exitpriority=10)
    with TapeWriter(directory / filename) as writer:
        result = _session.Execute(plan, observation_sink=writer)
    if result["status"] == "ERROR":
        sys.stderr.write(name + ": " + result["reason"] + "\n")
    return {"case_id": name, "tape": filename, "observer_mode": getattr(LoadConfig(), "observer_mode", "auto"),
            "frames": result.get("media", {}).get("selected", 0),
            "events": [{"type": e["type"], "payload": e["payload"]} for e in result["events"]],
            "status": "ERROR" if result["status"] == "ERROR" else "PASS"}


def replay_entry(work):
    from watcher.logic.tape import replay_tape_with_count
    directory, entry = work
    path = directory / entry["tape"]
    require(Path(entry["tape"]).name == entry["tape"] and path.resolve().parent == directory.resolve(),
            "Tape outside tape directory")
    events, frames = replay_tape_with_count(path, observer_mode=entry.get("observer_mode", "auto"))
    actual = [{"type": ev.event, "payload": semantic_payload(ev.payload)} for ev in events
              if ev.event not in {"LogFps", "UnsupportedRatio", "CaptureTest"}]
    expected_frames = entry.get("frames")
    passed = (entry["status"] == "PASS" and frames == expected_frames
              and json_text(actual) == json_text(entry["events"]))
    return {"case_id": entry["case_id"], "frames": frames, "expected_frames": expected_frames,
            "events": len(actual), "expected_events": len(entry["events"]),
            "status": "PASS" if passed else "FAIL"}


def run_tapes(args):
    start = time.perf_counter()
    require(args.jobs > 0, "jobs must be positive")
    directory = Path(args.tape_dir)
    manifest = directory / "manifest.json"
    recording = args.command == "record-tapes"
    if recording:
        pack = load_pack(args.pack)
        cases = select_cases(pack, args.suite, args.case, args.tag, args.all_cases)
        videos = [case for case in cases if case["kind"] == "video" and case.get("enabled", True)]
        plans, errors, _ = prepare_media(pack, videos, args)
        if errors:
            raise ValueError(json_text(errors))
        items = [make_plan(pack, plan["case"], require_source=True) for plan in plans]
        names = [item["case"]["case_id"] + ".jsonl" for item in items]
        require(all(Path(name).name == name for name in names), "Invalid tape name")
        require(len({os.path.normcase(name) for name in names}) == len(names),
                "Colliding tape filenames after case normalization")
        directory.mkdir(parents=True, exist_ok=True)
    else:
        data = read_json(manifest)
        require(data["schema_version"] == 1, "Unsupported tape manifest")
        items = [e for e in data["cases"] if not args.case or args.case == e["case_id"]]
    require(items, "No matching videos or tapes")
    work = [(directory, item) for item in items]
    if recording or args.jobs > 1:
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(record_tape if recording else replay_entry, work))
    else:
        results = list(map(replay_entry, work))
    if recording:
        write_json(manifest, {"schema_version": 1, "cases": results})
    summary = aggregate(results)
    sys.stderr.write(f"{args.command} {summary['counts']} in {time.perf_counter() - start:.3f}s\n")
    sys.stdout.write(json_text({"results": results, "summary": summary}, True) + "\n")
    return summary["exit_code"]


def read_report(path):
    path = Path(path)
    return read_json(path / "report.json" if path.is_dir() else path)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command in ("record-tapes", "replay-tapes"):
            return run_tapes(args)
        if args.command == "doctor":
            import cv2
            import numpy
            import overrides
            output = {"python": sys.executable, "version": sys.version, "opencv": cv2.__version__, "numpy": numpy.__version__,
                      "repo": str(REPO), "database_available": all((REPO / "assets/database" / name).is_file() for name in DB_FILES),
                      "default_pack_available": DEFAULT_PACK.is_file()}
            try:
                output["remote_media"] = describe_media_config(load_media_config(args.media_config))
            except (OSError, ValueError) as exc:
                output["remote_media"] = {"status": "ERROR", "reason": str(exc)}
        elif args.command == "perf-compare":
            output = {"cases": perf_compare(read_report(args.base), read_report(args.target))}
            sys.stderr.write("Case / state                              mean delta ms   p95 delta ms\n")
            for row in output["cases"]:
                sys.stderr.write(f"{row['id']} / {row['scope']}: {row['metrics']['mean_ms']['delta_ms']} / {row['metrics']['p95_ms']['delta_ms']}\n")
        elif args.command == "apply-review":
            output = apply_review(args.pack, args.review, dry_run=args.dry_run)
            verb = "Would update" if args.dry_run else "Updated"
            sys.stderr.write(f"{verb} {len(output['updated_cases'])} case(s) across "
                             f"{len(output['modified_case_files'])} case file(s) and "
                             f"{len(output['written_expectations'])} expectation file(s).\n")
        elif args.command == "compare":
            old, expected = read_report(args.run), read_json(args.expectations)
            selected = [r for r in old["results"] if expected.get("case_id") in (r["id"], r["id"].split(":", 1)[-1])]
            require(len(selected) == 1, "Expectation must select exactly one recorded case")
            results = [evaluate(r, expected) if r is selected[0] else r for r in old["results"]]
            output = output_report({"results": results, "catalogs": old.get("catalogs", {}), "compared_run": args.run},
                                   "compare", args.visualization if args.visualization is not None else old.get("visualization", False))
        else:
            pack = load_pack(args.pack)
            if args.command == "list":
                output = {"pack_id": pack["pack_id"], "cases": list(pack["cases"].values())}
            else:
                cases = select_cases(pack, args.suite, args.case, args.tag, args.all_cases)
                if args.command == "run":
                    require(args.repeat > 0 and args.jobs > 0, "repeat and jobs must be positive")
                    output = run_cases(pack, cases, args)
                elif args.command == "fetch":
                    plans, results, fetched = prepare_media(pack, cases, args)
                    for plan in plans:
                        result = {"id": plan["id"], "status": "PASS" if plan["case"].get("remote") else "SKIP"}
                        if plan["case"].get("remote"):
                            result["remote_media"] = fetched[os.path.normcase(plan["source_path"])]
                        else:
                            result["reason"] = "No remote recipe"
                        results.append(result)
                    order = {pack["pack_id"] + ":" + c["case_id"]: i for i, c in enumerate(cases)}
                    results.sort(key=lambda r: order[r["id"]])
                    output = {"results": results, "summary": aggregate(results)}
                else:
                    results = []
                    for case in cases:
                        try:
                            plan = make_plan(pack, case, require_source=not bool(case.get("remote")))
                            result = {"id": pack["pack_id"] + ":" + case["case_id"], "status": "PASS" if case.get("enabled", True) else "SKIP"}
                            if case.get("remote"):
                                result["remote_cached"] = bool(cached_status(Path(plan["source_path"]), case["remote"]))
                            results.append(result)
                        except (OSError, ValueError, TypeError, KeyError) as exc:
                            results.append(error_result(case, pack["pack_id"], exc))
                    output = {"results": results, "summary": aggregate(results)}
        if getattr(args, "open", False) and "html" in output:
            try:
                os.startfile(output["html"])
            except OSError as exc:
                sys.stderr.write("Cannot open HTML report: " + str(exc) + "\n")
        if "summary" in output:
            print_summary(output)
        sys.stdout.write(json_text(output, True) + "\n")
        return output.get("summary", {}).get("exit_code", 0)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        sys.stdout.write(json_text({"status": "ERROR", "reason": f"{type(exc).__name__}: {exc}"}) + "\n")
        return 2
