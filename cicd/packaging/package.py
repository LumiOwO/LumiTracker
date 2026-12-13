import argparse
import json
import sys
import py7zr
import zipfile
import os
import hashlib
import shutil
from sortedcontainers import SortedSet
from tqdm import tqdm
import subprocess
import re
import stat
import tempfile
from pathlib import Path

PYTHON_BASELINES_DIR = ".python-baselines"

STAGED_PYTHON_SMOKE_CODE = (
    "import watcher.main, watcher.protocol.session; "
    "from watcher.engine.context import RuntimeContext; "
    "from watcher.engine.frame_manager import FrameManager; "
    "ctx = RuntimeContext(); ctx.db.Load(); "
    "FrameManager('YuanShen', '', False, ctx=ctx); "
    "ctx.db.Close()"
)


def _assert_safe_mutation_path(path, label):
    target = Path(os.path.abspath(path))
    for current in (target, *target.parents):
        if not current.exists() and not current.is_symlink():
            continue
        info = current.lstat()
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or "_shared" in (part.casefold() for part in current.parts)
                or "_shared" in (part.casefold() for part in current.resolve().parts)):
            raise ValueError(f"Refusing shared or reparse-point {label} mutation: {current}")
    return target


def _mirror_python_baseline(dst_dir, archive_path, meta_path):
    baselines_dir = Path(dst_dir).resolve() / PYTHON_BASELINES_DIR
    baselines_dir.mkdir(parents=True, exist_ok=True)
    for source in (Path(archive_path), Path(meta_path)):
        dest = baselines_dir / source.name
        if dest.resolve() == source.resolve():
            continue
        if dest.exists() and calculate_md5(dest) == calculate_md5(source):
            continue
        shutil.copy2(source, dest)


def prepare_publish_staging(publish_dir):
    """Preserve valid Python baselines and clean stale release artifacts before MSBuild Publish."""
    pub = _assert_safe_mutation_path(publish_dir, "publish")
    pub.mkdir(parents=True, exist_ok=True)

    # Preserve valid Package-Python baselines before removing stale top-level packages.
    for candidate in sorted(pub.glob("Package-Python-*.zip")):
        try:
            baseline = read_python_baseline(candidate)
        except (OSError, ValueError, zipfile.BadZipFile):
            continue
        _mirror_python_baseline(pub, baseline["path"], baseline["metadata"])

    stale_patterns = (
        "Package-Patch-*.zip",
        "Package-Patch-*.txt",
        "Package-Assets-*.zip",
        "Package-Assets-*.txt",
        "Package-Python-*.zip",
        "Package-Python-*.txt",
        "LumiTracker_v*.7z",
        "LumiTracker_v*_Setup.exe",
    )
    removed = []
    for pattern in stale_patterns:
        for entry in sorted(pub.glob(pattern)):
            if entry.is_file():
                _assert_safe_mutation_path(entry, "publish artifact")
                entry.unlink()
                removed.append(entry.name)

    staged_root = pub / "LumiTracker"
    if staged_root.exists() or staged_root.is_symlink():
        _assert_safe_mutation_path(staged_root, "staged root")
        for app_dir in sorted(staged_root.glob("LumiTrackerApp-*")):
            if app_dir.is_dir() or app_dir.is_symlink():
                _assert_safe_mutation_path(app_dir, "staged app")
                # Check direct children for junctions before deleting.
                for child_root, child_dirs, child_files in os.walk(app_dir, followlinks=False):
                    for name in child_dirs + child_files:
                        _assert_safe_mutation_path(Path(child_root) / name, "staged app child")
                shutil.rmtree(app_dir)
                removed.append(f"LumiTracker/{app_dir.name}")
        legacy_utils = staged_root / "Utils.bat"
        if legacy_utils.exists() or legacy_utils.is_symlink():
            _assert_safe_mutation_path(legacy_utils, "legacy Utils.bat")
            legacy_utils.unlink()
            removed.append("LumiTracker/Utils.bat")
    return {"publish_dir": str(pub), "removed": removed}


def validate_staged_release(root_dir, app_dir, version, skip_full, python_files, assets_files, patch_files):
    """Enforce packaging protocol invariants without coupling to business/dependency filenames."""
    root = Path(root_dir)
    app = Path(app_dir)
    errors = []

    top_exes = [p for p in app.glob("*.exe") if p.is_file() and p.stat().st_size > 0] if app.is_dir() else []
    if not top_exes:
        errors.append(f"Staged application directory contains no launchable *.exe: {app}")
    if not patch_files:
        errors.append("Package-Patch has no files to package.")

    images_dir = app / "assets" / "images"
    if images_dir.is_dir() and not assets_files:
        errors.append("Staged assets/images directory is empty.")
    python_dir = app / "python"
    if python_dir.is_dir() and not python_files:
        errors.append("Staged python directory is empty.")

    if (app / "watcher" / "test").exists():
        errors.append("Forbidden test directory present in staged output: watcher/test")

    if app.is_dir():
        for entry in sorted(app.iterdir()):
            low = entry.name.casefold()
            if entry.is_file() and (low.endswith(".tests.dll") or (low.startswith("xunit") and low.endswith(".dll"))):
                errors.append(f"Forbidden test assembly present in staged output: {entry.name}")

        # Verify every runtime/native/resource assembly declared in staged *.deps.json exists on disk.
        for deps_file in sorted(app.glob("*.deps.json")):
            try:
                deps = json.loads(deps_file.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(f"Invalid deps manifest {deps_file.name}: {exc}")
                continue
            missing_deps = []
            for libs in (deps.get("targets") or {}).values():
                if not isinstance(libs, dict):
                    continue
                for lib in libs.values():
                    if not isinstance(lib, dict):
                        continue
                    for rel in (lib.get("runtime") or {}):
                        fname = Path(rel).name
                        if fname.lower().endswith(".dll") and not (app / fname).is_file():
                            missing_deps.append(fname)
                    for rel, meta in (lib.get("runtimeTargets") or {}).items():
                        if isinstance(meta, dict) and meta.get("assetType") == "native":
                            if not (app / rel).is_file():
                                missing_deps.append(rel.replace("\\", "/"))
                    for rel, meta in (lib.get("resources") or {}).items():
                        locale = meta.get("locale") if isinstance(meta, dict) else None
                        if locale and not (app / locale / Path(rel).name).is_file():
                            missing_deps.append(f"{locale}/{Path(rel).name}")
            if missing_deps:
                unique_missing = sorted(set(missing_deps))
                sample = ", ".join(unique_missing[:8])
                errors.append(
                    f"Missing {len(unique_missing)} assembly/native file(s) declared in {deps_file.name}: {sample}"
                )

    # Guarantee pairwise disjoint extraction paths across Patch, Assets, and Python
    # because legacy v1.3.14 clients extract archives without overwriteFiles.
    assets_dir = app / "assets"
    patch_rel = {
        os.path.relpath(f, app).replace("\\", "/").casefold()
        for f in patch_files
        if os.path.isfile(f)
    }
    assets_rel = {
        ("assets/" + os.path.relpath(f, assets_dir).replace("\\", "/")).casefold()
        for f in assets_files
        if os.path.isfile(f)
    }
    python_rel = {
        ("python/" + os.path.relpath(f, python_dir).replace("\\", "/")).casefold()
        for f in python_files
        if os.path.isfile(f)
    }
    font_scope = list(patch_files) + list(assets_files) + list(python_files)
    if not skip_full and root.is_dir():
        font_scope.extend(get_all_files(str(root)))
    for file in sorted(set(font_scope)):
        if Path(file).suffix.casefold() in {".ttf", ".otf"}:
            errors.append(f"Forbidden font file: {file}")
    for file in patch_files:
        relative = Path(os.path.relpath(file, app)).as_posix().casefold()
        if relative.startswith("assets/database/") and relative.endswith(".ann"):
            errors.append(f"Legacy ANN file: {relative}")
    for label_a, set_a, label_b, set_b in (
        ("Patch", patch_rel, "Assets", assets_rel),
        ("Patch", patch_rel, "Python", python_rel),
        ("Assets", assets_rel, "Python", python_rel),
    ):
        overlap = sorted(set_a & set_b)
        if overlap:
            sample = ", ".join(overlap[:5])
            errors.append(f"Overlapping files between Package-{label_a} and Package-{label_b} ({len(overlap)}): {sample}")

    if not skip_full:
        app_dirs = sorted(p.name for p in root.glob("LumiTrackerApp-*") if p.is_dir())
        expected = f"LumiTrackerApp-{version}"
        if app_dirs != [expected]:
            errors.append(
                f"Full package staging must contain only {expected}; found: {', '.join(app_dirs) or 'none'}"
            )
        launcher = root / "LumiTracker.exe"
        if not launcher.is_file() or launcher.stat().st_size == 0:
            errors.append("Missing or empty root launcher: LumiTracker.exe")
        if (root / "Utils.bat").exists():
            errors.append("Stale root Utils.bat must not be packaged in full distributions.")

    if errors:
        raise ValueError("Staged release protocol gate failed:\n  - " + "\n  - ".join(errors))


def smoke_staged_release(app_dir, runner=subprocess.run):
    """Run live smoke probes against the pruned staged binaries and optional Python runtime."""
    app = Path(app_dir).resolve()
    app_exes = sorted(
        p for p in app.glob("LumiTracker*.exe")
        if p.is_file() and p.stat().st_size > 0
    )
    if not app_exes:
        raise RuntimeError(f"No LumiTracker*.exe binaries found for staged smoke check in {app}")

    with tempfile.TemporaryDirectory(prefix="lumi-stage-smoke-") as temp_root:
        env = dict(os.environ)
        env["LUMITRACKER_DATA_ROOT"] = temp_root
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        for exe in app_exes:
            proc = runner(
                [str(exe), "--smoke-resources"],
                cwd=str(app),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(
                    f"Staged resource smoke failed for {exe.name} (exit {proc.returncode}): {detail}"
                )

        py_exe = app / "python" / "python.exe"
        if py_exe.is_file() and (app / "watcher").is_dir():
            proc = runner(
                [str(py_exe), "-B", "-c", STAGED_PYTHON_SMOKE_CODE],
                cwd=str(app),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(
                    f"Staged Python/DB smoke failed (exit {proc.returncode}): {detail}"
                )

def _preflight_staged_dir(target_dir, expected_name, label):
    root = Path(os.path.abspath(target_dir))
    if (root.name != expected_name or not root.parent.name.startswith("LumiTrackerApp-")
            or root.parent.parent.name != "LumiTracker"):
        raise ValueError(f"Not a staged {label} directory: {root}")

    def check_path(path):
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or "_shared" in (part.casefold() for part in path.parts)
                or "_shared" in (part.casefold() for part in path.resolve().parts)):
            raise ValueError(f"Refusing shared or reparse-point {label} mutation: {path}")

    for path in (root, *root.parents):
        check_path(path)
    if not root.is_dir():
        raise ValueError(f"{label} directory is missing: {root}")
    resolved_root = root.resolve()
    entries = []

    def walk_error(error):
        raise error

    # Complete preflight before deleting anything, including through inner junctions.
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        for name in dirs + files:
            path = Path(directory) / name
            check_path(path)
            if resolved_root not in path.resolve().parents:
                raise ValueError(f"{label} prune target escapes staging: {path}")
            entries.append(path)
    return root, resolved_root, entries


def _remove_staged_targets(resolved_root, directories, files, label):
    selected_dirs = []
    for path in sorted(directories, key=lambda item: len(item.parts)):
        if not any(parent in selected_dirs for parent in path.parents):
            selected_dirs.append(path)
    targets = selected_dirs + [path for path in files
                              if not any(parent in selected_dirs for parent in path.parents)]
    for path in targets:
        if resolved_root not in path.resolve().parents:
            raise ValueError(f"{label} prune target escapes staging: {path}")
    for path in targets:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


def prune_staged_python(python_dir):
    root, resolved_root, entries = _preflight_staged_dir(python_dir, "python", "Python runtime")
    package_root = root / "Lib" / "site-packages"
    tools = {"pip", "setuptools", "wheel", "pkg_resources", "_distutils_hack"}
    numpy_dirs = {"testing", "f2py", "distutils", "doc", "core/include",
                  "_core/include", "core/lib", "random/lib"}
    extensions = {".pyi", ".lib", ".a", ".h", ".hpp", ".pxd", ".c", ".cpp", ".chm"}
    directories = []
    files = []
    for path in entries:
        relative = path.relative_to(root)
        in_packages = package_root in path.parents
        if path.is_dir():
            remove = relative == Path("Scripts") or path.name == "__pycache__"
            if in_packages:
                package_relative = path.relative_to(package_root)
                parts = package_relative.parts
                remove |= (len(parts) == 1 and (path.name in tools or
                    re.fullmatch(r"(?:pip|setuptools|wheel)-.+\.dist-info", path.name) is not None))
                remove |= (parts[0] == "numpy" and (path.name == "tests" or
                    "/".join(parts[1:]) in numpy_dirs))
                remove |= package_relative == Path("cv2/data")
            if remove:
                directories.append(path)
        elif (path.suffix.lower() in {".pyc", ".pyo"}
                or in_packages and (path.suffix.lower() in extensions
                    or path == package_root / "distutils-precedence.pth")):
            files.append(path)
    _remove_staged_targets(resolved_root, directories, files, "Python")


def prune_staged_watcher(watcher_dir):
    _, resolved_root, entries = _preflight_staged_dir(watcher_dir, "watcher", "watcher")
    directories = [path for path in entries if path.is_dir() and path.name == "__pycache__"]
    files = [path for path in entries if path.is_file() and path.suffix.lower() in {".pyc", ".pyo"}]
    _remove_staged_targets(resolved_root, directories, files, "watcher")

def calculate_stream_md5(stream):
    md5_hash = hashlib.md5()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        md5_hash.update(chunk)
    return md5_hash.hexdigest()

def calculate_md5(file_path):
    with open(file_path, 'rb') as file:
        return calculate_stream_md5(file)

def get_all_files(dst_dir):
    file_list = SortedSet()
    for root, dirs, filenames in os.walk(dst_dir):
        for filename in filenames:
            file_path = os.path.join(root, filename)
            file_list.add(file_path)
    return file_list

def is_python_cache(name, names):
    if not name.endswith((".pyc", ".pyo")):
        return False
    path = name.split("/")
    if len(path) > 1 and path[-2] == "__pycache__":
        match = re.fullmatch(r"(.+)\.(?:cpython-\d+|pypy[^.]*)(?:\.opt-\d+)?\.py[co]", path[-1])
        source = "/".join(path[:-2] + [match[1] + ".py"]) if match else ""
    else:
        source = name[:-1]
    return source in names

def python_fingerprint(hashes):
    hasher = hashlib.md5(b"LumiTracker Python package v1\0")
    for name in sorted(hashes):
        encoded = name.encode("utf-8")
        hasher.update(len(encoded).to_bytes(4, "big"))
        hasher.update(encoded)
        hasher.update(bytes.fromhex(hashes[name]))
    return hasher.hexdigest()

def read_python_baseline(archive_path):
    archive_path = Path(archive_path).resolve()
    match = re.fullmatch(r"Package-Python-([0-9a-f]{32})\.zip", archive_path.name)
    if not match or not archive_path.is_file():
        raise ValueError(f"Invalid or missing Python baseline: {archive_path}")
    package_id = match[1]
    metadata = list(archive_path.parent.glob(f"Package-Python-{package_id}-*.txt"))
    if len(metadata) != 1:
        raise ValueError(f"Expected one metadata file for {archive_path}, found {len(metadata)}.")
    meta_match = re.fullmatch(
        rf"Package-Python-{package_id}-(\d+)-([0-9a-f]{{32}})\.txt", metadata[0].name)
    if (not meta_match or archive_path.stat().st_size != int(meta_match[1])
            or calculate_md5(archive_path) != meta_match[2]):
        raise ValueError(f"Python baseline size/checksum does not match {metadata[0]}.")

    hashes = {}
    with zipfile.ZipFile(archive_path) as archive:
        entries = {}
        seen = set()
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            name = entry.filename.replace("\\", "/")
            if (any(part in ("", ".", "..") for part in name.split("/"))
                    or ":" in name or name.casefold() in seen):
                raise ValueError(f"Invalid or duplicate path in {archive_path}: {name}")
            seen.add(name.casefold())
            entries[name] = entry
        for name, entry in entries.items():
            if not is_python_cache(name, entries):
                with archive.open(entry) as stream:
                    hashes[name] = calculate_stream_md5(stream)
    return {"path": archive_path, "metadata": metadata[0], "id": package_id,
            "hashes": hashes, "fingerprint": python_fingerprint(hashes)}

def package_python(files, dst_dir, root_dir, md5s, baseline=None):
    if not os.path.isdir(root_dir) or not files:
        raise ValueError(f"Python runtime directory is missing or empty: {root_dir}")
    paths = {os.path.relpath(file, root_dir).replace("\\", "/"): file for file in files}
    hashes = {name: calculate_md5(file) for name, file in paths.items()
              if not is_python_cache(name, paths)}
    fingerprint = python_fingerprint(hashes)
    if baseline:
        candidates = [Path(baseline)]
    else:
        seen_ids = set()
        candidates = []
        search_dirs = [Path(dst_dir), Path(dst_dir) / PYTHON_BASELINES_DIR]
        for folder in search_dirs:
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("Package-Python-*.zip")):
                match = re.fullmatch(r"Package-Python-([0-9a-f]{32})\.zip", path.name)
                if match and match[1] not in seen_ids:
                    seen_ids.add(match[1])
                    candidates.append(path)
    baselines = [read_python_baseline(path) for path in candidates]
    matches = [item for item in baselines if item["fingerprint"] == fingerprint]
    if len(matches) > 1:
        names = ", ".join(item["path"].name for item in matches)
        raise ValueError(f"Multiple matching Python baselines: {names}. Select one with --python-baseline.")
    if matches:
        selected = matches[0]
        os.makedirs(dst_dir, exist_ok=True)
        for source in [selected["path"], selected["metadata"]]:
            destination = Path(dst_dir).resolve() / source.name
            if source.resolve() == destination:
                continue
            if destination.exists():
                if calculate_md5(source) != calculate_md5(destination):
                    raise ValueError(f"Refusing to replace a different baseline artifact: {destination}")
            else:
                shutil.copy2(source, destination)
        _mirror_python_baseline(dst_dir, selected["path"], selected["metadata"])
        md5s["Python"] = selected["id"]
        print(f"### Python runtime unchanged; reusing {selected['path'].name} (generated caches ignored).")
        return

    if baselines:
        closest = min(baselines, key=lambda item: sum(
            hashes.get(name) != item["hashes"].get(name)
            for name in hashes.keys() | item["hashes"].keys()))
        previous = closest["hashes"]
        print(f"Python runtime changed compared with {closest['path'].name}:")
        for label, names in [
            ("Added", sorted(hashes.keys() - previous.keys())),
            ("Removed", sorted(previous.keys() - hashes.keys())),
            ("Changed", sorted(name for name in hashes.keys() & previous.keys()
                               if hashes[name] != previous[name]))]:
            if names:
                print(f"  {label} ({len(names)}): {', '.join(names[:10])}")
                if len(names) > 10:
                    print(f"    ... and {len(names) - 10} more")
    else:
        print("No Python baseline found; creating the initial package.")
    included_files = [paths[name] for name in sorted(hashes)]
    package_separate(included_files, set(), dst_dir, root_dir, "Python", md5s,
                     package_id=fingerprint)
    created_zip = Path(dst_dir).resolve() / f"Package-Python-{fingerprint}.zip"
    created_meta = sorted(Path(dst_dir).resolve().glob(f"Package-Python-{fingerprint}-*.txt"))
    if created_zip.is_file() and len(created_meta) == 1:
        _mirror_python_baseline(dst_dir, created_zip, created_meta[0])

def package_full(files, dst_dir, root_dir, version):
    os.makedirs(dst_dir, exist_ok=True)
    dst_file = os.path.join(dst_dir, f"LumiTracker_v{version}.7z")

    with py7zr.SevenZipFile(dst_file, 'w') as archive:
        with tqdm(total=len(files), unit='file') as pbar:
            for file in files:
                # Add file to the archive
                archive.write(file, arcname=os.path.relpath(file, root_dir))

                # Update the progress bar
                pbar.update(1)

def package_separate(files, ignored_files, dst_dir, root_dir, package_name, md5s, package_id=None):
    os.makedirs(dst_dir, exist_ok=True)
    dst_file = os.path.join(dst_dir, f"Package-{package_name}.zip")
    hasher = hashlib.md5()

    # Initialize the progress bar
    with zipfile.ZipFile(dst_file, 'w', zipfile.ZIP_DEFLATED) as zipf:
        # Wrap the files list with tqdm
        with tqdm(total=len(files), unit='file') as pbar:
            for file in files:
                file_path = os.path.join(dst_dir, file)
                if (file not in ignored_files) and os.path.isfile(file_path):
                    zipf.write(file_path, arcname=os.path.relpath(file, root_dir))
                    if package_id is None:
                        file_hash = calculate_md5(file_path)
                        hasher.update(file_hash.encode('utf-8'))
                # Update the progress bar
                pbar.update(1)
    # Update package metas
    md5  = package_id if package_id is not None else hasher.hexdigest()
    md5s[package_name] = md5

    package_file = os.path.join(dst_dir, f"Package-{package_name}-{md5}.zip")
    if os.path.exists(package_file):
        print(f"### Package-{package_name} no need to update.")
        os.remove(dst_file)
    else:
        os.rename(dst_file, package_file)

    size = os.path.getsize(package_file)
    checksum = calculate_md5(package_file)
    meta_file = os.path.join(dst_dir, f"Package-{package_name}-{md5}-{size}-{checksum}.txt")
    with open(meta_file, 'w') as file:
        pass  # No need to write anything


def _find_inno_setup_registry():
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:
        return None
    subkeys = (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1",
    )
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for subkey in subkeys:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    for value_name in ("InstallLocation", "Inno Setup: App Path"):
                        try:
                            install_dir, _ = winreg.QueryValueEx(key, value_name)
                        except OSError:
                            continue
                        if install_dir:
                            candidate = Path(str(install_dir)) / "ISCC.exe"
                            if candidate.is_file():
                                return str(candidate)
            except OSError:
                continue
    return None


def find_inno_setup(explicit=None):
    if explicit:
        return explicit
    configured = os.environ.get("INNO_SETUP_COMPILER")
    if configured:
        return configured
    discovered = shutil.which("ISCC.exe")
    if discovered:
        return discovered
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        directory = os.environ.get(variable)
        if directory:
            candidate = Path(directory) / "Inno Setup 6" / "ISCC.exe"
            if candidate.is_file():
                return str(candidate)
    reg_found = _find_inno_setup_registry()
    if reg_found:
        return reg_found
    raise FileNotFoundError("ISCC.exe not found; use --iscc or INNO_SETUP_COMPILER.")


def run_inno_setup(script_path, compiler_path, defines):
    if not os.path.isfile(script_path):
        raise FileNotFoundError(f"Inno Setup script does not exist: {script_path}")
    if not compiler_path or not os.path.isfile(compiler_path):
        raise FileNotFoundError(f"Inno Setup compiler does not exist: {compiler_path}")
    command = [str(compiler_path), "/Qp", str(script_path)]
    command.extend(f"/D{key}={value}" for key, value in defines.items())
    subprocess.run(command, check=True)
    print("\nInno Setup script executed successfully.", flush=True)


def select_app_dir(root_dir, version=None):
    directory = Path(root_dir)
    candidates = sorted(p for p in directory.glob("LumiTrackerApp*") if p.is_dir())
    if version is not None:
        candidates = [p for p in candidates if p.name == "LumiTrackerApp-" + version]
    if len(candidates) != 1:
        names = ", ".join(p.name for p in candidates) or "none"
        raise ValueError(f"Expected exactly one LumiTrackerApp directory in {root_dir}; found {len(candidates)} ({names}). Use --version to select one.")
    app_dir = str(candidates[0])
    name = os.path.basename(app_dir)
    if not name.startswith("LumiTrackerApp-") or not name.split("-", 1)[1]:
        raise ValueError(f"Invalid versioned application directory: {name}")
    return app_dir, name.split("-", 1)[1]


def main(publish_dir, skip_full, python_baseline=None, repo_root=None, version=None, iscc=None,
         smoke_staged=False):
    repo_root = Path(repo_root).resolve() if repo_root else Path(__file__).resolve().parents[2]
    publish_dir = os.path.abspath(publish_dir)
    root_dir = os.path.join(publish_dir, "LumiTracker")
    app_dir, version = select_app_dir(root_dir, version)
    script_file_path = repo_root / "cicd" / "packaging" / "setup.iss"
    if not skip_full:
        if not script_file_path.is_file():
            raise FileNotFoundError(f"Inno Setup script does not exist: {script_file_path}")
        inno_setup_compiler_path = find_inno_setup(iscc)
        if not Path(inno_setup_compiler_path).is_file():
            raise FileNotFoundError(f"Inno Setup compiler does not exist: {inno_setup_compiler_path}")

    ignored_files = SortedSet()
    md5s = {}

    # Prune staged caches/tooling, verify protocol invariants, and optionally run live staged smoke probes.
    python_dir = os.path.join(app_dir, "python")
    if os.path.lexists(python_dir):
        prune_staged_python(python_dir)
    watcher_dir = os.path.join(app_dir, "watcher")
    if os.path.lexists(watcher_dir):
        prune_staged_watcher(watcher_dir)

    python_files = get_all_files(python_dir) if os.path.isdir(python_dir) else SortedSet()
    assets_dir = os.path.join(app_dir, "assets")
    images_dir = os.path.join(assets_dir, "images")
    assets_files = get_all_files(images_dir) if os.path.isdir(images_dir) else SortedSet()
    patch_files = get_all_files(app_dir)
    patch_only_files = patch_files - (python_files | assets_files)

    print("Validating staged release protocol invariants...")
    validate_staged_release(
        root_dir, app_dir, version, skip_full,
        python_files=python_files, assets_files=assets_files, patch_files=patch_only_files,
    )
    if smoke_staged:
        print("Running dynamic staged release smoke probes...")
        smoke_staged_release(app_dir)

    # ================== Packages ==================
    print("Checking Package-Python...")
    package_python(python_files, publish_dir, python_dir, md5s, python_baseline)
    # Exclude the entire runtime, including caches, from Package-Patch.
    ignored_files = ignored_files | python_files

    print("Packaging Package-Assets...")
    package_separate(files=assets_files, ignored_files=SortedSet(), dst_dir=publish_dir, root_dir=assets_dir, package_name="Assets", md5s=md5s)
    ignored_files = ignored_files | assets_files

    print("Packaging Package-Patch...")
    package_separate(files=patch_files, ignored_files=ignored_files, dst_dir=publish_dir, root_dir=app_dir, package_name="Patch", md5s=md5s)

    if skip_full:
        return
    # ================== Full app ==================
    print("Updating .ini file...")
    ini_file = os.path.join(root_dir, f"LumiTracker.ini")
    with open(ini_file, 'w') as file:
        # Write sections and options
        file.write(f'[Application]\n')
        file.write(f'Version = {version}\n')
        file.write(f'Console = 0\n')
        file.write(f'Patch = {md5s["Patch"]}\n')
        file.write(f'Assets = {md5s["Assets"]}\n')
        file.write(f'Python = {md5s["Python"]}\n')

    print("Packaging Full App...")
    full_files = get_all_files(root_dir)
    package_full(files=full_files, dst_dir=publish_dir, root_dir=root_dir, version=version)

    print("Running InnoSetup...", flush=True)
    defines = {
        'MyAppVersion': version,
        'MyRootDir': str(repo_root),
        'MyPublishDir': publish_dir,
    }
    run_inno_setup(script_file_path, inno_setup_compiler_path, defines)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Package LumiTracker releases.")
    parser.add_argument("publish_dir")
    parser.add_argument("mode", nargs="?", choices=["skip_full"])
    parser.add_argument("--python-baseline", metavar="ZIP",
                        help="Use this Python package instead of discovering baselines in publish_dir.")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--version", help="Select LumiTrackerApp-<version> explicitly.")
    parser.add_argument("--iscc", help="Path to the Inno Setup compiler.")
    parser.add_argument("--prepare-staging", action="store_true",
                        help="Preserve Python baselines and clean stale publish artifacts, then exit.")
    parser.add_argument("--smoke-staged", action="store_true",
                        help="Execute live --smoke-resources and pruned Python/DB probes against the staged app before zipping.")
    args = parser.parse_args()
    try:
        if args.prepare_staging:
            res = prepare_publish_staging(args.publish_dir)
            print(f"Prepared staging at {res['publish_dir']} (removed {len(res['removed'])} stale item(s)).")
            sys.exit(0)
        main(
            args.publish_dir,
            args.mode == "skip_full",
            args.python_baseline,
            args.repo_root,
            args.version,
            args.iscc,
            smoke_staged=args.smoke_staged,
        )
    except subprocess.CalledProcessError as error:
        print(f"Inno Setup failed with exit code {error.returncode}: {error}", file=sys.stderr)
        sys.exit(error.returncode)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as error:
        print(f"Packaging failed: {error}", file=sys.stderr)
        sys.exit(1)
