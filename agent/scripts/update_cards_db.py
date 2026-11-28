import argparse
import csv
import io
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import NamedTuple, Optional
from PIL import Image

def get_next_id(csv_path):
    if not os.path.exists(csv_path):
        return 0
    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        if rows:
            return int(rows[-1]["id"]) + 1
    return 0

def validate_data(file_path, required_fields, is_token=False):
    if not os.path.exists(file_path):
        if is_token:
            return []
        print(f"Error: Required file not found: {file_path}")
        sys.exit(1)

    with open(file_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        missing = set(required_fields) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing CSV headers in {file_path}: {', '.join(sorted(missing))}")
        rows = list(reader)

    if is_token and not rows:
        return []

    for i, row in enumerate(rows):
        if None in row:
            raise ValueError(f"Unexpected extra CSV cells in {file_path} at row {i+2}")
        for field in required_fields:
            if not row.get(field) or not str(row.get(field)).strip():
                print(f"Validation Error in {file_path} at row {i+2}: '{field}' is missing or blank.")
                print("Please fix the errors and try again.")
                sys.exit(1)
    return rows

def validate_images(images_dir, characters, actions, tokens):
    errors = []
    for category, rows in [("Character", characters), ("Action", actions), ("Token", tokens)]:
        for row in rows:
            fields = ["icon_name", "avatar_name"] if category == "Character" else ["icon_name"]
            for field in fields:
                image_path = os.path.join(images_dir, f"{row[field]}.png")
                item = f"{category} '{row['zh-HANS']}' ({field}): {image_path}"
                if not os.path.isfile(image_path):
                    errors.append(f"Missing image for {item}")
                    continue
                try:
                    with Image.open(image_path) as image:
                        if image.format != "PNG":
                            raise ValueError("expected PNG format")
                        image.verify()
                    with Image.open(image_path) as image:
                        image.load()
                except (OSError, ValueError, SyntaxError) as error:
                    errors.append(f"Invalid image for {item}: {error}")
    if errors:
        for error in errors:
            print(f"Validation Error: {error}")
        print("Image validation failed. No database files were changed. Please fix the images and try again.")
        sys.exit(1)

CHAR_HEADERS = ["id", "zh-HANS", "zh-HANS_short", "ja-JP", "ja-JP_short", "en-US", "en-US_short", "element", "is_monster", "talent_id", "share_id"]
ACTION_HEADERS = ["id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top", "share_id"]
TOKEN_HEADERS = ["id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top"]
SHARE_HEADERS = ["share_id", "name", "is_character", "internal_id"]


class PlannedWrite(NamedTuple):
    destination: Path
    source: Optional[Path] = None
    content: Optional[bytes] = None


class UpdatePlan(NamedTuple):
    cards_dir: Path
    writes: tuple
    has_artifact: bool


def check_write(path, allow_shared_write=False):
    resolved = Path(path).resolve()
    if not allow_shared_write and "_shared" in [part.lower() for part in resolved.parts]:
        raise PermissionError("Refusing shared output without --allow-shared-write: " + str(path))
    return resolved


def csv_bytes(rows, headers, include_header=True):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=headers, extrasaction="ignore")
    if include_header:
        writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def plan_csv_append(path, rows, headers):
    path = Path(path)
    existing = path.read_bytes() if path.exists() else b""
    return PlannedWrite(path, content=existing + csv_bytes(rows, headers, not path.exists()))


def plan_update(cards_dir, update_dir):
    """Validate the entire batch and prepare final CSV bytes and image copies without writes."""
    cards_dir = Path(cards_dir).resolve()
    update_dir = Path(update_dir).resolve()
    images_dir = update_dir / "images"
    generated_dir = cards_dir / "generated"
    writes = []

    char_temp = os.path.join(update_dir, "characters.csv")
    action_temp = os.path.join(update_dir, "actions.csv")
    token_temp = os.path.join(update_dir, "tokens.csv")

    print(f"Validating CSVs in {update_dir}...")

    characters = validate_data(char_temp, ["share_id", "zh-HANS", "icon_name", "avatar_name"])
    actions = validate_data(action_temp, ["share_id", "zh-HANS", "type", "icon_name"])
    tokens = validate_data(token_temp, ["zh-HANS", "type", "icon_name"], is_token=True)

    for row in actions + tokens:
        row["snapshot_top"] = str(row.get("snapshot_top") or "").strip() or "250"

    validate_images(images_dir, characters, actions, tokens)

    print(f"CSV and image validation passed. Found {len(characters)} characters, {len(actions)} actions, {len(tokens)} tokens.")

    # Validation: Check share_id sequence (added share_ids must be consecutive)
    all_added_sids = []
    for card_list, list_name in [(characters, "Characters"), (actions, "Actions")]:
        for i, row in enumerate(card_list):
            sid_str = str(row.get("share_id", "")).strip()
            if not sid_str:
                print(f"Validation Error in {list_name} at row {i+2}: 'share_id' is missing or blank.")
                sys.exit(1)
            try:
                sid = int(sid_str)
            except ValueError:
                print(f"Validation Error in {list_name} at row {i+2}: 'share_id' ({sid_str}) is not a valid integer.")
                sys.exit(1)
            all_added_sids.append(sid)

    sorted_sids = sorted(all_added_sids)
    if sorted_sids and sorted_sids != list(range(sorted_sids[0], sorted_sids[0] + len(sorted_sids))):
        print(f"Validation Error: added share_ids must be consecutive ({sorted_sids[0]}..{sorted_sids[-1]}), "
              f"found gaps or duplicates: {all_added_sids}.")
        sys.exit(1)

    # Assign internal IDs and talent references in numeric share-code order.
    characters.sort(key=lambda row: int(row["share_id"]))
    actions.sort(key=lambda row: int(row["share_id"]))

    share_code_csv = os.path.join(generated_dir, "share_code.csv")
    existing_share_ids = set()
    if os.path.exists(share_code_csv):
        with open(share_code_csv, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("share_id"):
                    existing_share_ids.add(int(row["share_id"].strip()))

    share_code_updates = []
    has_artifact = False

    # Validation: Check for duplicate share_ids
    for card_list in [characters, actions]:
        for row in card_list:
            sid = str(row.get("share_id", "")).strip()
            if sid and int(sid) in existing_share_ids:
                print(f"Fatal Error: Duplicate share_id '{sid}' found for card '{row.get('zh-HANS')}'.")
                print("This share_id already exists in share_code.csv. Please check the database manually.")
                sys.exit(1)
            if sid:
                existing_share_ids.add(int(sid))

    # Update Characters
    char_csv = os.path.join(generated_dir, "characters.csv")
    action_csv = os.path.join(generated_dir, "actions.csv")

    # Read existing characters so new talents can be appended to their talent_id
    char_headers = CHAR_HEADERS
    existing_char_rows = []
    if os.path.exists(char_csv):
        with open(char_csv, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            existing_char_rows = list(reader)

    known_character_share_ids = set()
    for row in characters:
        known_character_share_ids.add(str(row.get("share_id", "")).strip())
    for row in existing_char_rows:
        if row.get("share_id"):
            known_character_share_ids.add(row["share_id"].strip())

    # Pre-compute new action internal ids so character talent_id can reference them
    next_action_id = get_next_id(action_csv)
    talent_ids_by_character = {}
    for idx, row in enumerate(actions):
        if row.get("type") == "Talent":
            csid = str(row.get("character_share_id", "")).strip()
            if not csid:
                print(f"Fatal Error: Talent card '{row.get('zh-HANS')}' is missing 'character_share_id'.")
                print("Please fill in the character_share_id for every talent card and try again.")
                sys.exit(1)
            if csid not in known_character_share_ids:
                print(f"Fatal Error: Talent card '{row.get('zh-HANS')}' has character_share_id '{csid}' "
                      "which does not match any existing or newly added character.")
                sys.exit(1)
            talent_ids_by_character.setdefault(csid, []).append(next_action_id + idx)

    next_char_id = get_next_id(char_csv)

    # Append new talent ids to existing characters' talent_id
    for row in existing_char_rows:
        csid = str(row.get("share_id", "")).strip()
        new_tids = talent_ids_by_character.get(csid)
        if not new_tids:
            continue
        existing_tids = [t.strip() for t in str(row.get("talent_id", "")).split(",") if t.strip()]
        for t in new_tids:
            if str(t) not in existing_tids:
                existing_tids.append(str(t))
        row["talent_id"] = ",".join(existing_tids)

    # Build new character rows
    if characters:
        for row in characters:
            icon = row.get("icon_name")
            zh_name = row.get("zh-HANS")
            share_id = row.get("share_id")

            row["id"] = next_char_id
            row["talent_id"] = ",".join(str(t) for t in talent_ids_by_character.get(str(share_id), []))

            # Migrate Image
            if icon and zh_name:
                src_img = os.path.join(images_dir, f"{icon}.png")
                dest_img = os.path.join(cards_dir, "characters", f"character_{next_char_id}_{zh_name}.png")
                writes.append(PlannedWrite(Path(dest_img), source=Path(src_img)))

                src_avatar = os.path.join(images_dir, f"{row.get('avatar_name')}.png")
                dest_avatar = os.path.join(cards_dir, "avatars", f"avatar_{next_char_id}_{zh_name}.png")
                writes.append(PlannedWrite(Path(dest_avatar), source=Path(src_avatar)))

            share_code_updates.append({
                "share_id": share_id,
                "name": zh_name,
                "is_character": 1,
                "internal_id": next_char_id
            })
            next_char_id += 1

    # Write back all character rows (existing rows may have updated talent_id)
    all_char_rows = existing_char_rows + characters
    if all_char_rows:
        writes.append(PlannedWrite(Path(char_csv), content=csv_bytes(all_char_rows, char_headers)))

    # Update Actions
    if actions:
        action_csv = os.path.join(generated_dir, "actions.csv")
        next_id = get_next_id(action_csv)

        for row in actions:
            icon = row.get("icon_name")
            zh_name = row.get("zh-HANS")
            share_id = row.get("share_id")
            type_val = row.get("type", "")

            if type_val == "Artifact":
                has_artifact = True

            row["id"] = next_id

            # Migrate Image
            if icon and zh_name:
                src_img = os.path.join(images_dir, f"{icon}.png")
                dest_img = os.path.join(cards_dir, "actions", f"action_{next_id}_{zh_name}.png")
                writes.append(PlannedWrite(Path(dest_img), source=Path(src_img)))

            share_code_updates.append({
                "share_id": share_id,
                "name": zh_name,
                "is_character": 0,
                "internal_id": next_id
            })
            next_id += 1

        writes.append(plan_csv_append(action_csv, actions, ACTION_HEADERS))

    # Update Tokens
    if tokens:
        token_csv = os.path.join(generated_dir, "tokens.csv")
        next_id = get_next_id(token_csv)

        for row in tokens:
            icon = row.get("icon_name")
            zh_name = row.get("zh-HANS")

            row["id"] = next_id

            # Migrate Image
            if icon and zh_name:
                src_img = os.path.join(images_dir, f"{icon}.png")
                dest_img = os.path.join(cards_dir, "actions", "tokens", f"token_{next_id}_{zh_name}.png")
                writes.append(PlannedWrite(Path(dest_img), source=Path(src_img)))
            next_id += 1

        writes.append(plan_csv_append(token_csv, tokens, TOKEN_HEADERS))

    if share_code_updates:
        share_code_updates.sort(key=lambda row: int(row["share_id"]))
        writes.append(plan_csv_append(share_code_csv, share_code_updates, SHARE_HEADERS))

    # Copy every image before committing CSVs so rollback covers both kinds of output.
    writes.sort(key=lambda write: write.source is None)
    destinations = set()
    for write in writes:
        destination = write.destination.resolve()
        if destination in destinations:
            raise ValueError("Duplicate planned destination: " + str(destination))
        destinations.add(destination)
        if destination.exists() and not destination.is_file():
            raise ValueError("Destination is not a file: " + str(destination))
        for parent in destination.parents:
            if parent.exists() and not parent.is_dir():
                raise ValueError("Destination parent is not a directory: " + str(parent))
    return UpdatePlan(cards_dir, tuple(writes), has_artifact)


def create_parents(directory, created_dirs):
    missing = []
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    for directory in reversed(missing):
        directory.mkdir()
        created_dirs.append(directory)


def apply_planned_writes(plan, allow_shared_write=False, on_before_write=None):
    """Apply a plan, restoring file bytes, modes and timestamps on failure.

    Backups stay in memory; no staging directory is needed. The optional hook
    receives each PlannedWrite immediately before its destination is modified.
    """
    check_write(plan.cards_dir, allow_shared_write)
    writes = [write._replace(destination=check_write(write.destination, allow_shared_write))
              for write in plan.writes]
    backups = {}
    touched = []
    created_dirs = []
    try:
        # Snapshot all existing files before modifying the first destination.
        for write in writes:
            path = write.destination
            if path.exists():
                metadata = path.stat()
                backups[path] = (path.read_bytes(), metadata)
        for write in writes:
            if on_before_write is not None:
                on_before_write(write)
            path = write.destination
            create_parents(path.parent, created_dirs)
            touched.append(path)
            if write.source is not None:
                shutil.copy2(write.source, path)
            else:
                path.write_bytes(write.content)
    except BaseException:
        rollback_errors = []
        for path in reversed(touched):
            try:
                if path in backups:
                    content, metadata = backups[path]
                    if path.exists():
                        path.chmod(stat.S_IWRITE | stat.S_IREAD)
                    path.write_bytes(content)
                    path.chmod(stat.S_IMODE(metadata.st_mode))
                    os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
                elif path.exists():
                    path.chmod(stat.S_IWRITE | stat.S_IREAD)
                    path.unlink()
            except OSError as error:
                rollback_errors.append(str(error))
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError as error:
                rollback_errors.append(str(error))
        print("Database update failed; rolling back CSV and PNG writes.", file=sys.stderr)
        for error in rollback_errors:
            print("Rollback error: " + error, file=sys.stderr)
        raise


def print_plan(plan, dry_run=False, allow_shared_write=False):
    images = sum(write.source is not None for write in plan.writes)
    print(f"{'Dry run' if dry_run else 'Planned update'}: {len(plan.writes) - images} CSV edits, {images} PNG writes.")
    for write in plan.writes:
        operation = "overwrite" if write.destination.exists() else "create"
        kind = "PNG" if write.source is not None else "CSV"
        print(f"  {operation} {kind}: {write.destination}")
    if dry_run:
        try:
            check_write(plan.cards_dir, allow_shared_write)
            for write in plan.writes:
                check_write(write.destination, allow_shared_write)
        except PermissionError:
            print("Shared output: applying this plan requires --allow-shared-write.")
        print("Dry run complete. No files or directories changed.")
    if plan.has_artifact:
        print("\n" + "=" * 60)
        print("WARNING: Artifact card(s) detected in the update!")
        print(f"Please manually update '{plan.cards_dir / 'generated/artifacts.csv'}' "
              "to maintain the correct sequential ordering of artifacts.")
        print("=" * 60 + "\n")


def main(argv=None):
    repo_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Update cards database with manually corrected data")
    parser.add_argument("version", help="Target version number (e.g. v6.4)")
    parser.add_argument("--cards-dir", type=Path, default=repo_root / "cards",
                        help="Cards root to update (default: <repo_root>/cards)")
    parser.add_argument("--updates-dir", type=Path,
                        help="Exact update batch input directory; version is not appended "
                             "(default: <repo_root>/agent/temp/updates/<version>)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Validate and list all planned CSV/PNG writes without filesystem mutations")
    parser.add_argument("--allow-shared-write", action="store_true",
                        help="Explicitly allow writes resolving into _shared; not needed for dry-run")
    args = parser.parse_args(argv)
    try:
        if not args.dry_run:
            check_write(args.cards_dir, args.allow_shared_write)
        plan = plan_update(args.cards_dir, args.updates_dir or repo_root / "agent/temp/updates" / args.version)
        print_plan(plan, args.dry_run, args.allow_shared_write)
        if not args.dry_run:
            apply_planned_writes(plan, args.allow_shared_write)
            print("Database update complete.")
    except (OSError, ValueError, csv.Error) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
