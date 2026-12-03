import argparse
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
from pathlib import Path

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
    candidates = [Path(baseline)] if baseline else sorted(Path(dst_dir).glob("Package-Python-*.zip"))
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
    raise FileNotFoundError("ISCC.exe not found; use --iscc or INNO_SETUP_COMPILER.")


def run_inno_setup(script_path, compiler_path, defines):
    if not os.path.isfile(script_path):
        raise FileNotFoundError(f"Inno Setup script does not exist: {script_path}")
    if not compiler_path or not os.path.isfile(compiler_path):
        raise FileNotFoundError(f"Inno Setup compiler does not exist: {compiler_path}")
    command = [str(compiler_path), "/Qp", str(script_path)]
    command.extend(f"/D{key}={value}" for key, value in defines.items())
    subprocess.run(command, check=True)
    print("Inno Setup script executed successfully.")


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


def main(publish_dir, skip_full, python_baseline=None, repo_root=None, version=None, iscc=None):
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

    # ================== Packages ==================
    print("Checking Package-Python...")
    python_dir = os.path.join(app_dir, "python")
    prune_staged_python(python_dir)
    python_files = get_all_files(python_dir)
    package_python(python_files, publish_dir, python_dir, md5s, python_baseline)
    # Exclude the entire runtime, including caches, from Package-Patch.
    ignored_files = ignored_files | python_files

    print("Packaging Package-Assets...")
    assets_dir    = os.path.join(app_dir, "assets")
    images_dir    = os.path.join(assets_dir, "images")
    assets_files  = get_all_files(images_dir)
    package_separate(files=assets_files, ignored_files=SortedSet(), dst_dir=publish_dir, root_dir=assets_dir, package_name="Assets", md5s=md5s)
    ignored_files = ignored_files | assets_files

    print("Packaging Package-Patch...")
    watcher_dir = os.path.join(app_dir, "watcher")
    if os.path.lexists(watcher_dir):
        prune_staged_watcher(watcher_dir)
    patch_files = get_all_files(app_dir)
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

    print("Running InnoSetup...")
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
    args = parser.parse_args()
    try:
        main(args.publish_dir, args.mode == "skip_full", args.python_baseline, args.repo_root, args.version, args.iscc)
    except subprocess.CalledProcessError as error:
        print(f"Inno Setup failed with exit code {error.returncode}: {error}", file=sys.stderr)
        sys.exit(error.returncode)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as error:
        print(f"Packaging failed: {error}", file=sys.stderr)
        sys.exit(1)
