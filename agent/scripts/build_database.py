"""Offline database, index, enum and optional image generation."""

import argparse
import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

AVATAR_MAX_SIZE = 128
AVATAR_QUANTIZE_COLORS = 256
SNAPSHOT_SIZE = (264, 100)
SNAPSHOT_JPEG_QUALITY = 82

SOURCE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOURCE_ROOT / "src/LumiTracker.Watcher"))

from watcher.image_io import LoadImage, SaveImage


def check_write(path, allow_shared_write=False):
    resolved = Path(path).resolve()
    if not allow_shared_write and "_shared" in [part.lower() for part in resolved.parts]:
        raise PermissionError("Refusing shared output without --allow-shared-write: " + str(path))
    return resolved


from annoy import AnnoyIndex
import numpy as np
import cv2

import logging
import time
import json
import csv
import os
import re
import shutil
from pathlib import Path
from collections import defaultdict

from watcher.config import LoadConfig, LogDebug, LogInfo, LogWarning, LogError
from watcher.enums import ECtrlType, EAnnType, EActionCardType, EElementType, ECostType, ELanguage
from watcher.feature import CropBox, ActionCardHandler, CharacterCardHandler, FeatureDistance, GetHashSize, ImageHash
from watcher.feature import ExtractFeature_Control, ExtractFeature_Digit, ExtractFeature_Control_Single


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
        return cv2.imencode('.png', image, [cv2.IMWRITE_PNG_COMPRESSION, 9])[1].tobytes()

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
            1, cv2.KMEANS_PP_CENTERS)
        palette = np.clip(np.rint(centers * 255.0), 0, 255).astype(np.uint8)
        indices = np.zeros(len(pixels), dtype=np.uint8)
        indices[~transparent] = labels.ravel() + reserved
        if reserved:
            palette = np.vstack((np.zeros((1, 4), dtype=np.uint8), palette))

    height, width = image.shape[:2]
    scanlines = np.zeros((height, width + 1), dtype=np.uint8)
    scanlines[:, 1:] = indices.reshape(height, width)

    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff))

    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 3, 0, 0, 0))
            + chunk(b'PLTE', palette[:, [2, 1, 0]].tobytes())
            + chunk(b'tRNS', palette[:, 3].tobytes())
            + chunk(b'IDAT', zlib.compress(scanlines.tobytes(), 9))
            + chunk(b'IEND', b''))


def encode_snapshot_jpeg(image):
    snapshot = cv2.resize(image, SNAPSHOT_SIZE, interpolation=cv2.INTER_AREA)
    return cv2.imencode('.jpg', snapshot, [cv2.IMWRITE_JPEG_QUALITY, SNAPSHOT_JPEG_QUALITY])[1].tobytes()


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
                close_dists[dist].append(f'{i}{name_func(i)} <-----> {j}{name_func(j)}')

    close_dists = {key: close_dists[key] for key in sorted(close_dists)}
    LogWarning(
        indent=2,
        test_name=test_name,
        min_dist=min_dist,
        close_dists=close_dists,
        )

def string_to_variable_name(s):
    # Remove apostrophes
    s = s.replace("'", "")
    # Remove all non-alphanumeric characters except for spaces
    s = re.sub(r"[^a-zA-Z0-9\s]", " ", s)
    # Split the string by spaces
    words = s.split()
    # Capitalize the first letter of each word
    words = [word.capitalize() for word in words]
    # Join the words together to form the variable name
    return "".join(words)

class DatabaseUpdateContext:
    def __init__(self):
        self.save_image_assets      = False
        self.num_sharable_actions   = 0
        self.num_extra_goldens      = 0
        self.num_arcane_legends     = 0
        self.num_artifacts          = 0
        self.num_characters         = 0

DEFAULT_ANN_N_TREES = 20


class DatabaseBuilder:
    def __init__(self, cards_dir, assets_dir, repo_root, allow_shared_write=False):
        self.cfg = LoadConfig()
        self.ann_n_trees = DEFAULT_ANN_N_TREES
        self.cfg.cards_dir = str(Path(cards_dir).resolve())
        self.cfg.assets_dir = str(Path(assets_dir).resolve())
        self.cfg.database_dir = str(Path(assets_dir).resolve() / "database")
        self.repo_root = Path(repo_root).resolve()
        self.allow_shared_write = allow_shared_write
        self.data = {}
        self.anns = [None] * EAnnType.ANN_COUNT.value
        self.ctx = SimpleNamespace(cfg=self.cfg, observer=None)

    def CheckHashDistances(self, test_name, hashs, name_func):
        check_hash_distances(test_name, hashs, name_func, self.cfg.threshold)

    def CheckWrite(self, path):
        return check_write(path, self.allow_shared_write)

    def SaveImage(self, image, path, remove_alpha=False):
        SaveImage(image, self.CheckWrite(path), remove_alpha)

    def Close(self):
        for ann in self.anns:
            if ann is not None:
                ann.unload()

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    def _UpdateControls(self, ctx: DatabaseUpdateContext):
        LogDebug(ctrl_types=[(e.name, e.value) for e in ECtrlType], indent=2)

        n_controls = ECtrlType.NUM_CTRLS_ANN.value
        features = [None] * n_controls

        controls_dir = os.path.join(self.cfg.cards_dir, "controls")
        for i in range(n_controls):
            name = ECtrlType(i).name.lower()
            image = LoadImage(os.path.join(controls_dir, f"control_{name}.png"))
            feature = ExtractFeature_Control(image, ctx=self.ctx)
            features[i] = feature

        ann = self.CreateAndSaveAnn(features, EAnnType.CTRLS)
        self.anns[EAnnType.CTRLS.value] = ann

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
        # sharables
        with open(os.path.join(self.cfg.cards_dir, "generated", "actions.csv"),
                    mode='r', newline='', encoding='utf-8') as csv_file:
            csv_reader = csv.DictReader(csv_file)
            csv_data = [row for row in csv_reader]
        num_sharable = len(csv_data)
        # tokens
        with open(os.path.join(self.cfg.cards_dir, "generated", "tokens.csv"),
                    mode='r', newline='', encoding='utf-8') as tokens_file:
            tokens_reader = csv.DictReader(tokens_file)
            for row in tokens_reader:
                row["id"] = int(row["id"]) + num_sharable
                csv_data.append(row)

        handler = ActionCardHandler(ctx=self.ctx)
        handler.OnResize(CropBox(0, 0, 420, 720))

        arcane_legends = []

        action_cards_dir = os.path.join(self.cfg.cards_dir, "actions")
        num_actions = len(csv_data)
        actions  = [None] * num_actions
        ahashs   = [None] * num_actions
        dhashs   = [None] * num_actions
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

            snapshot_path = os.path.join(
                self.cfg.assets_dir, "images", "snapshots", f"{card_id}.jpg")
            if ctx.save_image_assets:
                # create snapshot
                top    = int(row["snapshot_top"])
                left   = 12
                height = 150
                crop_box = CropBox(left, top, 420 - left, top + height)
                snapshot = image[
                    crop_box.top  : crop_box.bottom,
                    crop_box.left : crop_box.right
                ]
                output = self.CheckWrite(snapshot_path)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(encode_snapshot_jpeg(snapshot))

            handler.frame_buffer = image
            ahash, dhash = handler.ExtractCardFeatures()
            # SaveImage(handler.feature_buffer, snapshot_path)

            cost_type = row["element"]
            # special case: talent for Attack
            if "," in row["cost"]:
                cost_type += "Attack"
                cost = sum([int(val) for val in row["cost"].split(",")])
            else:
                cost = int(row["cost"])
            cost_type = ECostType[cost_type].value

            name_langs = {}
            for lang in range(ELanguage.NumELanguages.value):
                lang = ELanguage(lang)
                if lang == ELanguage.FollowSystem:
                    continue
                lang_name = lang.name.replace('_', '-')
                name_langs[lang_name] = row[lang_name].strip()

            action = {
                **name_langs,
                "type" : EActionCardType[row["type"]].value,
                "cost" : (cost, cost_type),
            }
            if action["type"] == EActionCardType.ArcaneLegend.value:
                arcane_legends.append((card_id, image))
            elif action["type"] == EActionCardType.Artifact.value:
                ctx.num_artifacts += 1

            ahashs[card_id]   = ahash
            dhashs[card_id]   = dhash
            actions[card_id]  = action

        print(f"Loaded {len(ahashs)} images from {action_cards_dir}")
        self.data["actions"] = actions


        # extras
        extra_cards_dir = os.path.join(action_cards_dir, "extras")
        extra_image_names = os.listdir(extra_cards_dir)
        num_extra_goldens = len(extra_image_names)
        num_arcane_legends = len(arcane_legends)
        num_extras = num_extra_goldens + num_arcane_legends * 2
        extras = [None] * num_extras
        ahash_extras = [None] * num_extras
        dhash_extras = [None] * num_extras

        for extra_image_name in extra_image_names:
            info = extra_image_name[:-4] # remove ".png"
            parts = info.split('_')
            extra_id  = int(parts[1])
            mapped_id = int(parts[3])
            if parts[2] == "token":
                mapped_id += num_sharable

            extra_path = os.path.join(action_cards_dir, "extras", extra_image_name)
            image = LoadImage(extra_path)
            if image is None:
                alert(info=f"Failed to load image: {extra_path}")

            handler.frame_buffer = image
            ahash, dhash = handler.ExtractCardFeatures()

            extras[extra_id] = mapped_id
            ahash_extras[extra_id] = ahash
            dhash_extras[extra_id] = dhash

        boxes = [
            (-22, 0, 315, 540), # my
            (128, 50, 315, 540), # op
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
                    buffer[:720-top, :420-left] = region
                buffer = cv2.resize(buffer, (420, 720), interpolation=cv2.INTER_LANCZOS4)
                # cv2.imshow("name", buffer)
                # cv2.waitKey(0)
                handler.frame_buffer = buffer
                ahash, dhash = handler.ExtractCardFeatures()

                extra_id = j * num_arcane_legends + i + num_extra_goldens
                extras[extra_id] = mapped_id
                ahash_extras[extra_id] = ahash
                dhash_extras[extra_id] = dhash

        print(f"Added {len(ahash_extras)} extra images = {num_extra_goldens} goldens + {num_arcane_legends} arcane legends * 2")

        ahashs += ahash_extras
        dhashs += dhash_extras
        self.data["extras"] = extras

        if self.cfg.DEBUG:
            # ahash
            self.CheckHashDistances("actions_a", ahashs,
                lambda i: actions[i if i < num_actions else extras[i - num_actions]]["zh-HANS"])
            # dhash
            self.CheckHashDistances("actions_d", dhashs,
                lambda i: actions[i if i < num_actions else extras[i - num_actions]]["zh-HANS"])

        ann_ahash = self.CreateAndSaveAnn(ahashs, EAnnType.ACTIONS_A)
        self.anns[EAnnType.ACTIONS_A.value] = ann_ahash

        ann_dhash = self.CreateAndSaveAnn(dhashs, EAnnType.ACTIONS_D)
        self.anns[EAnnType.ACTIONS_D.value] = ann_dhash

        ctx.num_sharable_actions = num_sharable
        ctx.num_extra_goldens = num_extra_goldens
        ctx.num_arcane_legends = num_arcane_legends

    def _UpdateCharacters(self, ctx: DatabaseUpdateContext):
        with open(os.path.join(self.cfg.cards_dir, "generated", "characters.csv"),
                    mode='r', newline='', encoding='utf-8') as csv_file:
            reader = csv.DictReader(csv_file)
            data = [row for row in reader]
        num_characters = len(data)

        handler = CharacterCardHandler(ctx=self.ctx)
        handler.OnResize(CropBox(0, 0, 420, 720))
        characters_dir = os.path.join(self.cfg.cards_dir, "characters")
        ahashs  = [None] * num_characters
        dhashs  = [None] * num_characters

        talent_to_character = {}
        characters = [None] * num_characters
        for idx, row in enumerate(data):
            card_id = int(row["id"])

            image_path = os.path.join(characters_dir, f"character_{card_id}_{row['zh-HANS']}.png")
            image = LoadImage(image_path)
            if image is None:
                alert(info=f"Failed to load image: {image_path}")

            handler.frame_buffer = image
            ahash, dhash = handler.ExtractCardFeatures()
            ahashs[card_id] = ahash
            dhashs[card_id] = dhash
            # SaveImage(handler.feature_buffer, snapshot_path)

            name_langs = {}
            for lang in range(ELanguage.NumELanguages.value):
                lang = ELanguage(lang)
                if lang == ELanguage.FollowSystem:
                    continue
                lang_name = lang.name.replace('_', '-')
                name_langs[lang_name] = row[lang_name].strip()
                name_langs[lang_name + "_short"] = row[lang_name + "_short"].strip()

            character = {
                **name_langs,
                "element"    : EElementType[row["element"]].value,
                "is_monster" : True if row["is_monster"] == "1" else False,
            }
            characters[card_id] = character
            talent_ids = str(row["talent_id"]).split(",")
            for talent_id in talent_ids:
                if talent_id.strip():
                    talent_to_character[int(talent_id.strip())] = int(row["id"])

            if ctx.save_image_assets:
                src_file = os.path.join(
                    self.cfg.cards_dir, "avatars", f'avatar_{row["id"]}_{row["zh-HANS"]}.png'
                    )
                dst_file = os.path.join(
                    self.cfg.assets_dir, "images", "avatars", f'{row["id"]}.png'
                    )
                output = self.CheckWrite(dst_file)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(encode_avatar_png(LoadImage(src_file)))

        print(f"Loaded {num_characters} images from {characters_dir}")
        self.data["characters"] = characters
        self.data["talent_to_character"] = talent_to_character
        ctx.num_characters = num_characters

        if self.cfg.DEBUG:
            # ahash
            self.CheckHashDistances("characters_a", ahashs, lambda i: characters[i]["zh-HANS"])
            # dhash
            self.CheckHashDistances("characters_d", dhashs, lambda i: characters[i]["zh-HANS"])

        ann_ahash = self.CreateAndSaveAnn(ahashs, EAnnType.CHARACTERS_A)
        self.anns[EAnnType.CHARACTERS_A.value] = ann_ahash

        ann_dhash = self.CreateAndSaveAnn(dhashs, EAnnType.CHARACTERS_D)
        self.anns[EAnnType.CHARACTERS_D.value] = ann_dhash

    def _UpdateGeneratedEnums(self, ctx: DatabaseUpdateContext):
        eActions = [string_to_variable_name(action["en-US"]) for action in self.data["actions"]]
        eCharacters = [string_to_variable_name(character["en-US"]) for character in self.data["characters"]]

        indent = 0
        file = None
        def write_line(line):
            print(" " * (indent * 4) + line, file=file)

        ####################
        # c-sharp
        file = open(self.CheckWrite(os.path.join(self.repo_root, "src", "LumiTracker.Config", "Enums.gen.cs")),
                    mode='w', encoding='utf-8')
        write_line("// This file is generated. Do not modify.")
        write_line("")
        write_line("namespace LumiTracker.Config")
        write_line("{")
        indent += 1

        # actions
        write_line("public enum EActionCard : int")
        write_line("{")
        indent += 1
        for eAction in eActions:
            write_line(eAction + ",")
        # controls
        write_line(f"")
        write_line(f"NumActions,")
        write_line(f"NumSharables = {ctx.num_sharable_actions},")
        write_line(f"NumTokens = NumActions - NumSharables,")
        write_line(f"NumExtraGoldens = {ctx.num_extra_goldens},")
        write_line(f"NumArcaneLegends = {ctx.num_arcane_legends},")
        indent -= 1
        write_line("}")
        write_line("")

        # characters
        write_line("public enum ECharacterCard : int")
        write_line("{")
        indent += 1
        for eCharacter in eCharacters:
            write_line(eCharacter + ",")
        # controls
        write_line(f"")
        write_line(f"NumCharacters,")
        indent -= 1
        write_line("}")

        indent -= 1
        write_line("}")
        file.close()

        ####################
        # python
        file = open(self.CheckWrite(os.path.join(self.repo_root, "src", "LumiTracker.Watcher", "watcher", "_enums_gen.py")),
                    mode='w', encoding='utf-8')
        write_line("# This file is generated. Do not modify.")
        write_line("")
        write_line("import enum")
        write_line("")

        # actions
        write_line("class EActionCard(enum.Enum):")
        indent += 1
        write_line(f"{eActions[0]} = 0")
        for eAction in eActions[1:]:
            write_line(f"{eAction} = enum.auto()")
        # controls
        write_line(f"")
        write_line(f"NumActions = enum.auto()")
        write_line(f"NumSharables = {ctx.num_sharable_actions}")
        write_line(f"NumTokens = NumActions - NumSharables")
        write_line(f"NumExtraGoldens = {ctx.num_extra_goldens}")
        write_line(f"NumArcaneLegends = {ctx.num_arcane_legends}")
        indent -= 1
        write_line("")

        # characters
        write_line("class ECharacterCard(enum.Enum):")
        indent += 1
        write_line(f"{eCharacters[0]} = 0")
        for eCharacter in eCharacters[1:]:
            write_line(f"{eCharacter} = enum.auto()")
        # controls
        write_line(f"")
        write_line(f"NumCharacters = enum.auto()")
        indent -= 1
        write_line("")

        file.close()

    def _UpdateExtraInfos(self, ctx: DatabaseUpdateContext):
        # share code
        with open(os.path.join(self.cfg.cards_dir, "generated", "share_code.csv"),
                    mode='r', newline='', encoding='utf-8') as share_code_file:
            share_code_reader = csv.DictReader(share_code_file)
            share_code_data = [row for row in share_code_reader]
        if len(share_code_data) != ctx.num_sharable_actions + ctx.num_characters:
            alert(info=
                f"Share id number check failed: share_code.csv({len(share_code_data)}) != "
                f"num_sharable_actions({ctx.num_sharable_actions}) + num_characters({ctx.num_characters})")

        share_to_internal = [0] + [None] * len(share_code_data)
        for i, row in enumerate(share_code_data):
            share_id = int(row["share_id"])
            if share_id != i + 1:
                alert(info=f"Share id consecutiveness check failed at share_id = {share_id}")
            internal_id = int(row["internal_id"])
            is_character = (int(row["is_character"]) == 1)
            if is_character:
                share_to_internal[share_id] = -(internal_id + 1)
            else:
                share_to_internal[share_id] = internal_id + 1

        self.data["share_to_internal"] = share_to_internal

        # artifacts
        with open(os.path.join(self.cfg.cards_dir, "generated", "artifacts.csv"),
                    mode='r', newline='', encoding='utf-8') as artifacts_file:
            artifacts_reader = csv.DictReader(artifacts_file)
            artifacts_data = [row for row in artifacts_reader]
        if len(artifacts_data) != ctx.num_artifacts:
            alert(info=f"Artifacts number check failed: artifacts.csv({len(artifacts_data)}) != actions.csv({ctx.num_artifacts})")

        artifacts_order = {}
        for i, row in enumerate(artifacts_data):
            internal_id = int(row["internal_id"])
            artifacts_order[internal_id] = i

        self.data["artifacts_order"] = artifacts_order

        # digits
        digit_hashs = [None] * 20
        for i in range(20):
            image = LoadImage(os.path.join(self.cfg.cards_dir, "digits", f"{i}.png"))
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGRA)
            feature = ExtractFeature_Digit(image, ctx=self.ctx)
            digit_hashs[i] = feature
        ann_digits = self.CreateAndSaveAnn(digit_hashs, EAnnType.DIGITS)
        self.anns[EAnnType.DIGITS.value] = ann_digits
        if self.cfg.DEBUG:
            self.CheckHashDistances("digits", digit_hashs, name_func=lambda i: "")

        if ctx.save_image_assets:
            # cost images
            for name in ECostType.__members__:
                src_file = os.path.join(
                    self.cfg.cards_dir, "costs", f'{name}.png'
                    )
                dst_file = os.path.join(
                    self.cfg.assets_dir, "images", "costs", f'{name}.png'
                    )
                self.CheckWrite(dst_file)
                os.makedirs(os.path.dirname(dst_file), exist_ok=True)
                shutil.copy(src_file, dst_file)

            # empty image
            dst_file = os.path.join(self.cfg.assets_dir, "images", 'empty.png')
            self.CheckWrite(dst_file)
            os.makedirs(os.path.dirname(dst_file), exist_ok=True)
            shutil.copy(os.path.join(self.cfg.cards_dir, 'empty.png'), dst_file)

    def _Update(self, ctx: DatabaseUpdateContext):
        outputs = [Path(self.cfg.database_dir) / self.cfg.db_filename]
        outputs += [Path(self.cfg.database_dir) / (ann.name.lower() + ".ann")
                    for ann in EAnnType if ann != EAnnType.ANN_COUNT]
        outputs += [self.repo_root / "src/LumiTracker.Config/Enums.gen.cs",
                    self.repo_root / "src/LumiTracker.Watcher/watcher/_enums_gen.py"]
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
        self._UpdateGeneratedEnums(ctx)

        with open(self.CheckWrite(os.path.join(self.cfg.database_dir, self.cfg.db_filename)), 'w', encoding='utf-8') as f:
            json.dump(self.data, f, indent=None, ensure_ascii=False)


    def CreateAndSaveAnn(self, features, ann_type):
        hash_size = GetHashSize(ann_type, ctx=self.ctx)
        index_len = hash_size * hash_size
        ann = AnnoyIndex(index_len, self.cfg.ann_metric)
        for i in range(len(features)):
            ann.add_item(i, features[i])
        ann.build(self.ann_n_trees)
        ann_filename = f"{ann_type.name.lower()}.ann"
        ann.save(str(self.CheckWrite(os.path.join(self.cfg.database_dir, ann_filename))))
        return ann

    def SearchByFeature(self, feature, ann_type):
        ann = self.anns[ann_type.value]

        # !!!!! Must use a large n, or it may not find the optimal result !!!!!
        ids, dists = ann.get_nns_by_vector(feature, n=20, include_distances=True)
        return ids, dists

    def GetFeatureById(self, target_id, ann_type):
        ann = self.anns[ann_type.value]
        return np.array(ann.get_item_vector(target_id))



def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_image", nargs="?", choices=["image"])
    parser.add_argument("--cards-dir", default="./cards")
    parser.add_argument("--assets-dir", default="./assets")
    parser.add_argument("--repo-root", default=str(SOURCE_ROOT))
    parser.add_argument("--images", action="store_true")
    parser.add_argument("--allow-shared-write", action="store_true")
    args = parser.parse_args(argv)
    ctx = DatabaseUpdateContext()
    ctx.save_image_assets = args.images or args.legacy_image == "image"
    builder = DatabaseBuilder(args.cards_dir, args.assets_dir, args.repo_root, args.allow_shared_write)
    try:
        builder._Update(ctx)
    finally:
        builder.Close()
    print("Database Updated.")


if __name__ == "__main__":
    main()
