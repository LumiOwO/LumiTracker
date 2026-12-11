"""Offline template database, enum and optional image generation."""

import argparse
import csv
import io
import json
import os
import re
import shutil
import struct
import sys
import zlib
import zipfile
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

AVATAR_MAX_SIZE = 128
AVATAR_QUANTIZE_COLORS = 256
SNAPSHOT_SIZE = (264, 100)
SNAPSHOT_JPEG_QUALITY = 82

SOURCE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOURCE_ROOT / "src/LumiTracker.Watcher"))

import cv2
import numpy as np

from watcher.config import LoadConfig, LogDebug, LogWarning
from watcher.enums import EActionCardType, EAnnType, ECostType, ECtrlType, EElementType, ELanguage
from watcher.cv_recognition import descriptor_metadata, extract_l1, extract_l2, safe_mask
from watcher.feature import (
    CropBox,
    ExtractFeature_Control,
    ExtractFeature_Control_Single,
    ExtractFeature_Digit,
    FeatureDistance,
    ImageHash,
)
from watcher.image_io import LoadImage, SaveImage
from watcher.text_cv import ExtractDigitGlyph, ExtractControlStrip, MakeSyntheticChevron, normalize


def check_write(path, allow_shared_write=False):
    resolved = Path(path).resolve()
    if not allow_shared_write and "_shared" in [part.lower() for part in resolved.parts]:
        raise PermissionError("Refusing shared output without --allow-shared-write: " + str(path))
    return resolved


def resize_avatar(image):
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGRA)
    elif image.shape[2] == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
    if max(image.shape[:2]) <= AVATAR_MAX_SIZE:
        return image

    # Filter premultiplied colors so invisible RGB cannot bleed into edge pixels.
    working = image.astype(np.float32)
    working[:, :, :3] *= working[:, :, 3:4] / 255.0
    working = cv2.resize(working, (AVATAR_MAX_SIZE, AVATAR_MAX_SIZE), interpolation=cv2.INTER_AREA)
    alpha = working[:, :, 3:4]
    np.divide(working[:, :, :3] * 255.0, alpha, out=working[:, :, :3], where=alpha > 0)
    return np.clip(np.rint(working), 0, 255).astype(np.uint8)


def encode_avatar_png(image):
    image = resize_avatar(image)
    if AVATAR_QUANTIZE_COLORS == 0:
        return cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 9])[1].tobytes()

    pixels = image.reshape(-1, 4).copy()
    transparent = pixels[:, 3] == 0
    pixels[transparent] = 0
    palette, indices = np.unique(pixels, axis=0, return_inverse=True)
    if len(palette) > AVATAR_QUANTIZE_COLORS:
        reserved = int(transparent.any())
        samples = pixels[~transparent].astype(np.float32) / 255.0
        cv2.setRNGSeed(0)
        _, labels, centers = cv2.kmeans(
            samples, AVATAR_QUANTIZE_COLORS - reserved, None,
            (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_MAX_ITER, 30, 0.0001),
            1, cv2.KMEANS_PP_CENTERS,
        )
        palette = np.clip(np.rint(centers * 255.0), 0, 255).astype(np.uint8)
        indices = np.zeros(len(pixels), dtype=np.uint8)
        indices[~transparent] = labels.ravel() + reserved
        if reserved:
            palette = np.vstack((np.zeros((1, 4), dtype=np.uint8), palette))

    height, width = image.shape[:2]
    scanlines = np.zeros((height, width + 1), dtype=np.uint8)
    scanlines[:, 1:] = indices.reshape(height, width)

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0))
        + chunk(b"PLTE", palette[:, [2, 1, 0]].tobytes())
        + chunk(b"tRNS", palette[:, 3].tobytes())
        + chunk(b"IDAT", zlib.compress(scanlines.tobytes(), 9))
        + chunk(b"IEND", b"")
    )


def encode_snapshot_jpeg(image):
    snapshot = cv2.resize(image, SNAPSHOT_SIZE, interpolation=cv2.INTER_AREA)
    return cv2.imencode(".jpg", snapshot, [cv2.IMWRITE_JPEG_QUALITY, SNAPSHOT_JPEG_QUALITY])[1].tobytes()


def alert(info):
    raise ValueError(info)


def check_hash_distances(test_name, hashs, name_func, threshold):
    n = len(hashs)
    min_dist = 100000
    close_dists = defaultdict(list)
    for i in range(n):
        for j in range(i + 1, n):
            dist = FeatureDistance(hashs[i], hashs[j])
            min_dist = min(dist, min_dist)
            if dist <= threshold:
                close_dists[dist].append(f"{i}{name_func(i)} <-----> {j}{name_func(j)}")

    close_dists = {key: close_dists[key] for key in sorted(close_dists)}
    LogWarning(
        indent=2,
        test_name=test_name,
        min_dist=min_dist,
        close_dists=close_dists,
    )


def string_to_variable_name(s):
    s = s.replace("'", "")
    s = re.sub(r"[^a-zA-Z0-9\s]", " ", s)
    words = s.split()
    words = [word.capitalize() for word in words]
    return "".join(words)


def write_template_archive(path, arrays):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name in sorted(arrays):
            array = np.ascontiguousarray(arrays[name])
            if array.dtype.kind == "f":
                array = array.astype("<f4", copy=False)
            buffer = io.BytesIO()
            np.lib.format.write_array(buffer, array, version=(1, 0), allow_pickle=False)
            info = zipfile.ZipInfo(name + ".npy", date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, buffer.getvalue(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)


def mine_confusable_clusters(layer1, layer2):
    similarities = layer1 @ layer1.T
    parents = list(range(len(layer1)))

    def find_root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    pairs = np.argwhere(np.triu(similarities > 0.88, k=1))
    for left, right in pairs:
        left_root, right_root = find_root(int(left)), find_root(int(right))
        if left_root != right_root:
            parents[max(left_root, right_root)] = min(left_root, right_root)
    groups = defaultdict(list)
    for index in range(len(layer1)):
        groups[find_root(index)].append(index)

    valid = safe_mask("action", (48, 72)).astype(np.float32)
    patch_size = 10
    mask_integral = cv2.integral(valid)
    coverage = (mask_integral[patch_size:, patch_size:] - mask_integral[:-patch_size, patch_size:]
                - mask_integral[patch_size:, :-patch_size] + mask_integral[:-patch_size, :-patch_size])
    clusters = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        variance = np.var(layer2[members].astype(np.float32), axis=0)
        energy = (variance[:, :, 0] + 2.0 * (variance[:, :, 1] + variance[:, :, 2])) * valid
        integral = cv2.integral(energy)
        scores = (integral[patch_size:, patch_size:] - integral[:-patch_size, patch_size:]
                  - integral[patch_size:, :-patch_size] + integral[:-patch_size, :-patch_size])
        scores[coverage < patch_size * patch_size * 0.5] = -1.0
        y, x = np.unravel_index(np.argmax(scores), scores.shape)
        first_score = float(scores[y, x])
        patches = [[int(x), int(y), int(x + patch_size), int(y + patch_size)]]
        # Cover the least-separated sibling pair instead of repeating a dominant variation.
        least_coverage = float("inf")
        second_energy = energy
        for left_index, left in enumerate(members):
            for right in members[left_index + 1:]:
                variance = (layer2[left].astype(np.float32) - layer2[right].astype(np.float32)) ** 2 / 4.0
                pair_energy = (variance[:, :, 0] + 2.0 * variance[:, :, 1:].sum(axis=2)) * valid
                total = float(pair_energy.sum())
                if total < 1e-3:
                    continue
                fraction = float(pair_energy[y:y + patch_size, x:x + patch_size].sum()) / total
                if fraction < least_coverage:
                    least_coverage = fraction
                    second_energy = pair_energy
        integral = cv2.integral(second_energy)
        scores = (integral[patch_size:, patch_size:] - integral[:-patch_size, patch_size:]
                  - integral[patch_size:, :-patch_size] + integral[:-patch_size, :-patch_size])
        scores[coverage < patch_size * patch_size * 0.5] = -1.0
        scores[max(0, y - patch_size + 1):y + patch_size,
               max(0, x - patch_size + 1):x + patch_size] = -1.0
        y, x = np.unravel_index(np.argmax(scores), scores.shape)
        if float(scores[y, x]) > first_score * 0.30:
            patches.append([int(x), int(y), int(x + patch_size), int(y + patch_size)])
        clusters[str(len(clusters))] = {"members": members, "patches": patches}
    return clusters


class DatabaseUpdateContext:
    def __init__(self):
        self.save_image_assets = False
        self.num_sharable_actions = 0
        self.num_extra_goldens = 0
        self.num_arcane_legends = 0
        self.num_artifacts = 0
        self.num_characters = 0


class DatabaseBuilder:
    def __init__(self, cards_dir, assets_dir, repo_root, allow_shared_write=False, font_path=None):
        self.cfg = LoadConfig()
        self.cfg.cards_dir = str(Path(cards_dir).resolve())
        self.cfg.assets_dir = str(Path(assets_dir).resolve())
        self.cfg.database_dir = str(Path(assets_dir).resolve() / "database")
        self.repo_root = Path(repo_root).resolve()
        self.allow_shared_write = allow_shared_write
        self.font_path = font_path
        self.data = {}
        self.templates = {}
        self.ctx = SimpleNamespace(cfg=self.cfg, observer=None)

    def CheckHashDistances(self, test_name, hashs, name_func):
        check_hash_distances(test_name, hashs, name_func, self.cfg.threshold)

    def CheckWrite(self, path):
        return check_write(path, self.allow_shared_write)

    def SaveImage(self, image, path, remove_alpha=False):
        SaveImage(image, self.CheckWrite(path), remove_alpha)

    def Close(self):
        pass

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    def _UpdateControls(self, ctx: DatabaseUpdateContext):
        LogDebug(ctrl_types=[(e.name, e.value) for e in ECtrlType], indent=2)

        n_controls = ECtrlType.NUM_CTRLS_ANN.value
        features = [None] * n_controls
        strips, metadata = [], []

        controls_dir = os.path.join(self.cfg.cards_dir, "controls")
        for i in range(n_controls):
            name = ECtrlType(i).name.lower()
            image = LoadImage(os.path.join(controls_dir, f"control_{name}.png"))
            feature = ExtractFeature_Control(image, ctx=self.ctx)
            features[i] = feature
            strip, meta = ExtractControlStrip(image)
            strips.append(strip)
            metadata.append(meta)

        self.templates["ctrls_bits"] = np.asarray(features, dtype=np.uint8)
        self.templates["ctrls_strips"] = np.asarray(strips, dtype=np.float32)
        self.templates["ctrls_meta"] = np.asarray(metadata, dtype=np.float32)
        self.templates["turn_lab"] = np.asarray([
            cv2.cvtColor(cv2.resize(LoadImage(os.path.join(controls_dir, f"control_{name}.png"))[:, :, :3],
                                   (16, 16), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2LAB)
            for name in ("my_turn", "op_turn")], dtype=np.uint8)
        chevron_path = Path(controls_dir) / "control_tuning_chevron.png"
        self.data["tuning_chevron_synthetic"] = not chevron_path.is_file()
        if chevron_path.is_file():
            image = LoadImage(str(chevron_path))
            gray = image if image.ndim == 2 else cv2.cvtColor(image[:, :, :3], cv2.COLOR_BGR2GRAY)
            self.templates["tuning_chevron"] = normalize(cv2.resize(gray, (24, 24), interpolation=cv2.INTER_AREA))
        else:
            self.templates["tuning_chevron"] = MakeSyntheticChevron()

        print(f"Loaded {n_controls} images from {controls_dir}")

        single_ctrls = []
        for i in range(ECtrlType.CTRL_SINGLE_FIRST.value, ECtrlType.CTRL_SINGLE_LAST.value + 1):
            ctrl_type = ECtrlType(i)
            name = ctrl_type.name.lower()
            image = LoadImage(os.path.join(controls_dir, f"control_{name}.png"))
            feature = ExtractFeature_Control_Single(image, ctx=self.ctx)
            single_ctrls.append(f"{ImageHash(feature)}")
        print(f"Added {ECtrlType.NUM_CTRLS_SINGLE.value} ctrl hashs to database")
        self.data["ctrls"] = single_ctrls

        if self.cfg.DEBUG:
            self.CheckHashDistances("ctrls", features, name_func=lambda i: ECtrlType(i).name.lower())

    def _UpdateActionCards(self, ctx: DatabaseUpdateContext):
        with open(
            os.path.join(self.cfg.cards_dir, "generated", "actions.csv"),
            mode="r", newline="", encoding="utf-8",
        ) as csv_file:
            csv_data = [row for row in csv.DictReader(csv_file)]
        num_sharable = len(csv_data)

        with open(
            os.path.join(self.cfg.cards_dir, "generated", "tokens.csv"),
            mode="r", newline="", encoding="utf-8",
        ) as tokens_file:
            for row in csv.DictReader(tokens_file):
                row["id"] = int(row["id"]) + num_sharable
                csv_data.append(row)

        arcane_legends = []
        action_cards_dir = os.path.join(self.cfg.cards_dir, "actions")
        num_actions = len(csv_data)
        actions = [None] * num_actions
        layer1 = [None] * num_actions
        layer2 = [None] * num_actions
        for image_idx, row in enumerate(csv_data):
            card_id = int(row["id"])
            if image_idx < num_sharable:
                image_file = f'action_{card_id}_{row["zh-HANS"]}.png'
            else:
                image_file = f'tokens/token_{card_id - num_sharable}_{row["zh-HANS"]}.png'

            image_path = os.path.join(action_cards_dir, image_file)
            image = LoadImage(image_path)
            if image is None:
                alert(info=f"Failed to load image: {image_path}")

            snapshot_path = os.path.join(self.cfg.assets_dir, "images", "snapshots", f"{card_id}.jpg")
            if ctx.save_image_assets:
                top = int(row["snapshot_top"])
                left = 12
                height = 150
                crop_box = CropBox(left, top, 420 - left, top + height)
                snapshot = image[crop_box.top:crop_box.bottom, crop_box.left:crop_box.right]
                output = self.CheckWrite(snapshot_path)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(encode_snapshot_jpeg(snapshot))

            layer1[card_id] = extract_l1(image, "action")
            layer2[card_id] = extract_l2(image, "action")

            cost_type = row["element"]
            if "," in row["cost"]:
                cost_type += "Attack"
                cost = sum(int(val) for val in row["cost"].split(","))
            else:
                cost = int(row["cost"])
            cost_type = ECostType[cost_type].value

            name_langs = {}
            for lang_idx in range(ELanguage.NumELanguages.value):
                lang = ELanguage(lang_idx)
                if lang == ELanguage.FollowSystem:
                    continue
                lang_name = lang.name.replace("_", "-")
                name_langs[lang_name] = row[lang_name].strip()

            action = {
                **name_langs,
                "type": EActionCardType[row["type"]].value,
                "cost": (cost, cost_type),
            }
            if action["type"] == EActionCardType.ArcaneLegend.value:
                arcane_legends.append((card_id, image))
            elif action["type"] == EActionCardType.Artifact.value:
                ctx.num_artifacts += 1

            actions[card_id] = action

        print(f"Loaded {len(layer1)} images from {action_cards_dir}")
        self.data["actions"] = actions

        num_extra_goldens = 0
        num_arcane_legends = len(arcane_legends)
        num_extras = num_arcane_legends * 2
        extras = [None] * num_extras
        layer1_extras = [None] * num_extras
        layer2_extras = [None] * num_extras

        boxes = [
            (-22, 0, 315, 540),
            (128, 50, 315, 540),
        ]
        for j, (left, top, width, height) in enumerate(boxes):
            for i, (mapped_id, image) in enumerate(arcane_legends):
                r = min(left + width, 420)
                b = min(top + height, 720)
                l = max(left, 0)
                t = max(top, 0)
                region = image[t:b, l:r]

                buffer = np.zeros((height, width, 4), dtype=image.dtype)
                if left < 0:
                    buffer[-top:, -left:] = region
                else:
                    buffer[:720 - top, :420 - left] = region
                buffer = cv2.resize(buffer, (420, 720), interpolation=cv2.INTER_LANCZOS4)
                extra_id = j * num_arcane_legends + i
                extras[extra_id] = mapped_id
                layer1_extras[extra_id] = extract_l1(buffer, "action")
                layer2_extras[extra_id] = extract_l2(buffer, "action")

        print(f"Added {num_extras} generated views = {num_arcane_legends} arcane legends * 2")
        self.data["extras"] = extras
        self.templates["action_l1"] = np.asarray(layer1 + layer1_extras, dtype=np.float32)
        self.templates["action_l2"] = np.asarray(layer2 + layer2_extras, dtype=np.uint8)

        ctx.num_sharable_actions = num_sharable
        ctx.num_extra_goldens = num_extra_goldens
        ctx.num_arcane_legends = num_arcane_legends

    def _UpdateCharacters(self, ctx: DatabaseUpdateContext):
        with open(
            os.path.join(self.cfg.cards_dir, "generated", "characters.csv"),
            mode="r", newline="", encoding="utf-8",
        ) as csv_file:
            data = [row for row in csv.DictReader(csv_file)]
        num_characters = len(data)

        characters_dir = os.path.join(self.cfg.cards_dir, "characters")
        layer1 = [None] * num_characters
        ingame_layer1 = [None] * num_characters
        layer2 = [None] * num_characters
        talent_to_character = {}
        characters = [None] * num_characters

        for row in data:
            card_id = int(row["id"])
            image_path = os.path.join(characters_dir, f"character_{card_id}_{row['zh-HANS']}.png")
            image = LoadImage(image_path)
            if image is None:
                alert(info=f"Failed to load image: {image_path}")

            layer1[card_id] = extract_l1(image, "char")
            ingame_layer1[card_id] = extract_l1(image, "char_ingame")
            layer2[card_id] = extract_l2(image, "char")

            name_langs = {}
            for lang_idx in range(ELanguage.NumELanguages.value):
                lang = ELanguage(lang_idx)
                if lang == ELanguage.FollowSystem:
                    continue
                lang_name = lang.name.replace("_", "-")
                name_langs[lang_name] = row[lang_name].strip()
                name_langs[lang_name + "_short"] = row[lang_name + "_short"].strip()

            characters[card_id] = {
                **name_langs,
                "element": EElementType[row["element"]].value,
                "is_monster": row["is_monster"] == "1",
            }
            for talent_id in str(row["talent_id"]).split(","):
                if talent_id.strip():
                    talent_to_character[int(talent_id.strip())] = int(row["id"])

            if ctx.save_image_assets:
                src_file = os.path.join(self.cfg.cards_dir, "avatars", f'avatar_{row["id"]}_{row["zh-HANS"]}.png')
                dst_file = os.path.join(self.cfg.assets_dir, "images", "avatars", f'{row["id"]}.png')
                output = self.CheckWrite(dst_file)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(encode_avatar_png(LoadImage(src_file)))

        print(f"Loaded {num_characters} images from {characters_dir}")
        self.data["characters"] = characters
        self.data["talent_to_character"] = talent_to_character
        ctx.num_characters = num_characters

        self.templates["char_l1"] = np.asarray(layer1, dtype=np.float32)
        self.templates["char_ingame_l1"] = np.asarray(ingame_layer1, dtype=np.float32)
        self.templates["char_l2"] = np.asarray(layer2, dtype=np.uint8)

    def _UpdateGeneratedEnums(self, ctx: DatabaseUpdateContext):
        e_actions = [string_to_variable_name(action["en-US"]) for action in self.data["actions"]]
        e_characters = [string_to_variable_name(character["en-US"]) for character in self.data["characters"]]

        indent = 0
        file = None

        def write_line(line):
            print(" " * (indent * 4) + line, file=file)

        # C# generated enums
        file = open(
            self.CheckWrite(os.path.join(self.repo_root, "src", "LumiTracker.Config", "Enums.gen.cs")),
            mode="w", encoding="utf-8",
        )
        write_line("// This file is generated. Do not modify.")
        write_line("")
        write_line("namespace LumiTracker.Config")
        write_line("{")
        indent += 1
        write_line("public enum EActionCard : int")
        write_line("{")
        indent += 1
        for e_action in e_actions:
            write_line(e_action + ",")
        write_line("")
        write_line("NumActions,")
        write_line(f"NumSharables = {ctx.num_sharable_actions},")
        write_line("NumTokens = NumActions - NumSharables,")
        write_line(f"NumExtraGoldens = {ctx.num_extra_goldens},")
        write_line(f"NumArcaneLegends = {ctx.num_arcane_legends},")
        indent -= 1
        write_line("}")
        write_line("")
        write_line("public enum ECharacterCard : int")
        write_line("{")
        indent += 1
        for e_character in e_characters:
            write_line(e_character + ",")
        write_line("")
        write_line("NumCharacters,")
        indent -= 1
        write_line("}")
        indent -= 1
        write_line("}")
        file.close()

        # Python generated enums
        file = open(
            self.CheckWrite(os.path.join(self.repo_root, "src", "LumiTracker.Watcher", "watcher", "_enums_gen.py")),
            mode="w", encoding="utf-8",
        )
        write_line("# This file is generated. Do not modify.")
        write_line("")
        write_line("import enum")
        write_line("")
        write_line("class EActionCard(enum.Enum):")
        indent += 1
        write_line(f"{e_actions[0]} = 0")
        for e_action in e_actions[1:]:
            write_line(f"{e_action} = enum.auto()")
        write_line("")
        write_line("NumActions = enum.auto()")
        write_line(f"NumSharables = {ctx.num_sharable_actions}")
        write_line("NumTokens = NumActions - NumSharables")
        write_line(f"NumExtraGoldens = {ctx.num_extra_goldens}")
        write_line(f"NumArcaneLegends = {ctx.num_arcane_legends}")
        indent -= 1
        write_line("")
        write_line("class ECharacterCard(enum.Enum):")
        indent += 1
        write_line(f"{e_characters[0]} = 0")
        for e_character in e_characters[1:]:
            write_line(f"{e_character} = enum.auto()")
        write_line("")
        write_line("NumCharacters = enum.auto()")
        indent -= 1
        write_line("")
        file.close()

    def _UpdateExtraInfos(self, ctx: DatabaseUpdateContext):
        # Optional game_version metadata from cards/metadata.json
        metadata_path = Path(self.cfg.cards_dir) / "metadata.json"
        if metadata_path.is_file():
            try:
                meta = json.loads(metadata_path.read_text(encoding="utf-8"))
                game_version = str(meta.get("game_version") or "").strip()
                if game_version:
                    self.data["game_version"] = game_version
            except (OSError, ValueError) as exc:
                alert(info=f"Invalid metadata.json at {metadata_path}: {exc}")

        # Share codes
        with open(
            os.path.join(self.cfg.cards_dir, "generated", "share_code.csv"),
            mode="r", newline="", encoding="utf-8",
        ) as share_code_file:
            share_code_data = [row for row in csv.DictReader(share_code_file)]
        if len(share_code_data) != ctx.num_sharable_actions + ctx.num_characters:
            alert(
                info=f"Share id number check failed: share_code.csv({len(share_code_data)}) != "
                     f"num_sharable_actions({ctx.num_sharable_actions}) + num_characters({ctx.num_characters})"
            )

        share_to_internal = [0] + [None] * len(share_code_data)
        for i, row in enumerate(share_code_data):
            share_id = int(row["share_id"])
            if share_id != i + 1:
                alert(info=f"Share id consecutiveness check failed at share_id = {share_id}")
            internal_id = int(row["internal_id"])
            is_character = int(row["is_character"]) == 1
            share_to_internal[share_id] = -(internal_id + 1) if is_character else (internal_id + 1)
        self.data["share_to_internal"] = share_to_internal

        # Artifacts
        with open(
            os.path.join(self.cfg.cards_dir, "generated", "artifacts.csv"),
            mode="r", newline="", encoding="utf-8",
        ) as artifacts_file:
            artifacts_data = [row for row in csv.DictReader(artifacts_file)]
        if len(artifacts_data) != ctx.num_artifacts:
            alert(info=f"Artifacts number check failed: artifacts.csv({len(artifacts_data)}) != actions.csv({ctx.num_artifacts})")

        self.data["artifacts_order"] = {int(row["internal_id"]): i for i, row in enumerate(artifacts_data)}

        # Digits
        digit_hashs = [None] * 20
        glyphs = []
        font = None
        if self.font_path is not None:
            from PIL import Image, ImageDraw, ImageFont
            font = ImageFont.truetype(str(self.font_path), 48)
        for i in range(20):
            image = LoadImage(os.path.join(self.cfg.cards_dir, "digits", f"{i}.png"))
            if font is not None:
                canvas = Image.new("L", (96, 96))
                ImageDraw.Draw(canvas).text((16, 8), str(i % 10), font=font, fill=255 if i < 10 else 0,
                                           stroke_width=0 if i < 10 else 2, stroke_fill=255)
                image = np.asarray(canvas)
            _, binary = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            glyphs.append(ExtractDigitGlyph(binary))
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGRA)
            digit_hashs[i] = ExtractFeature_Digit(image, ctx=self.ctx)
        self.templates["digits_bits"] = np.asarray(digit_hashs, dtype=np.uint8)
        self.templates["digits_glyphs"] = np.asarray(glyphs, dtype=np.float32)
        if self.cfg.DEBUG:
            self.CheckHashDistances("digits", digit_hashs, name_func=lambda i: "")

        if ctx.save_image_assets:
            for name in ECostType.__members__:
                src_file = os.path.join(self.cfg.cards_dir, "costs", f"{name}.png")
                dst_file = os.path.join(self.cfg.assets_dir, "images", "costs", f"{name}.png")
                self.CheckWrite(dst_file)
                os.makedirs(os.path.dirname(dst_file), exist_ok=True)
                shutil.copy(src_file, dst_file)

            dst_file = os.path.join(self.cfg.assets_dir, "images", "empty.png")
            self.CheckWrite(dst_file)
            os.makedirs(os.path.dirname(dst_file), exist_ok=True)
            shutil.copy(os.path.join(self.cfg.cards_dir, "empty.png"), dst_file)

    def _Update(self, ctx: DatabaseUpdateContext):
        outputs = [Path(self.cfg.database_dir) / self.cfg.db_filename,
                   Path(self.cfg.database_dir) / "templates.npz"]
        outputs += [
            self.repo_root / "src/LumiTracker.Config/Enums.gen.cs",
            self.repo_root / "src/LumiTracker.Watcher/watcher/_enums_gen.py",
        ]
        if ctx.save_image_assets:
            outputs.append(Path(self.cfg.assets_dir) / "images")
        for output in outputs:
            self.CheckWrite(output)
        for output in outputs:
            output.parent.mkdir(parents=True, exist_ok=True)

        self._UpdateControls(ctx)
        self._UpdateActionCards(ctx)
        self._UpdateCharacters(ctx)
        self._UpdateExtraInfos(ctx)
        self.data["cv_meta"] = descriptor_metadata()
        count = len(self.data["actions"])
        self.data["cv_meta"]["confusable_clusters"] = mine_confusable_clusters(
            self.templates["action_l1"][:count], self.templates["action_l2"][:count])
        self._UpdateGeneratedEnums(ctx)

        write_template_archive(self.CheckWrite(Path(self.cfg.database_dir) / "templates.npz"), self.templates)
        with open(self.CheckWrite(os.path.join(self.cfg.database_dir, self.cfg.db_filename)), "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=None, ensure_ascii=False)

        database_dir = Path(self.cfg.database_dir).resolve()
        for ann_type in EAnnType:
            if ann_type == EAnnType.ANN_COUNT:
                continue
            obsolete = self.CheckWrite(database_dir / (ann_type.name.lower() + ".ann"))
            if obsolete.parent != database_dir:
                raise PermissionError("Obsolete index must stay inside the database directory")
            obsolete.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_image", nargs="?", choices=["image"])
    parser.add_argument("--cards-dir", default="./cards")
    parser.add_argument("--assets-dir", default="./assets")
    parser.add_argument("--repo-root", default=str(SOURCE_ROOT))
    parser.add_argument("--font-path", type=Path)
    parser.add_argument("--images", action="store_true")
    parser.add_argument("--allow-shared-write", action="store_true")
    args = parser.parse_args(argv)
    ctx = DatabaseUpdateContext()
    ctx.save_image_assets = args.images or args.legacy_image == "image"
    builder = DatabaseBuilder(args.cards_dir, args.assets_dir, args.repo_root, args.allow_shared_write, args.font_path)
    try:
        builder._Update(ctx)
    finally:
        builder.Close()
    print("Database Updated.")


if __name__ == "__main__":
    main()
