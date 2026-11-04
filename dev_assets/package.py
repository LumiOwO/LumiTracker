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
from pathlib import Path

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


def run_inno_setup(script_path, compiler_path, defines):
    # Check if the script file exists
    if not os.path.isfile(script_path):
        print(f"Script file {script_path} does not exist.")
        return
    
    # Check if the Inno Setup Compiler executable exists
    if not os.path.isfile(compiler_path):
        print(f"Inno Setup Compiler {compiler_path} does not exist.")
        return

    # Command to run Inno Setup Compiler
    command = [compiler_path, "/Qp", script_path]
    for key, value in defines.items():
        command.append(f'/D{key}={value}')

    try:
        # Run the command and wait for it to complete
        subprocess.run(command, check=True)
        print("Inno Setup script executed successfully.")
    except subprocess.CalledProcessError as e:
        print(f"An error occurred while running Inno Setup: {e}")

def main(publish_dir, skip_full, python_baseline=None):
    publish_dir = os.path.abspath(publish_dir)
    root_dir = os.path.join(publish_dir, "LumiTracker")
    app_dir  = ""
    for item in os.listdir(root_dir):
        item_path = os.path.join(root_dir, item)
        if os.path.isdir(item_path) and item.startswith("LumiTrackerApp"):
            app_dir = item_path
            break
    if not app_dir:
        return
    version = app_dir.split("-", 1)[-1]

    ignored_files = SortedSet()
    md5s = {}

    # ================== Packages ==================
    print("Checking Package-Python...")
    python_dir = os.path.join(app_dir, "python")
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
    script_file_path = os.path.join(publish_dir, "..", "dev_assets", f"setup.iss")
    inno_setup_compiler_path = 'D:\\Program Files (x86)\\Inno Setup 6\\ISCC.exe'
    defines = {
        'MyAppVersion': version,
        'MyRootDir': os.path.join(publish_dir, ".."),
        'MyPublishDir': publish_dir,
    }
    run_inno_setup(script_file_path, inno_setup_compiler_path, defines)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Package LumiTracker releases.")
    parser.add_argument("publish_dir")
    parser.add_argument("mode", nargs="?", choices=["skip_full"])
    parser.add_argument("--python-baseline", metavar="ZIP",
                        help="Use this Python package instead of discovering baselines in publish_dir.")
    args = parser.parse_args()
    try:
        main(args.publish_dir, args.mode == "skip_full", args.python_baseline)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as error:
        print(f"Packaging failed: {error}", file=sys.stderr)
        sys.exit(1)
