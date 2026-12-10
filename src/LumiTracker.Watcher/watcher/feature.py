import numpy as np
import cv2

from .config import LogWarning, cfg, LogDebug, override
from .cv_recognition import extract_l1, extract_l2
from .enums import EAnnType, EActionCard, ECharacterCard, ECtrlType, EGameEvent

import itertools

class Counter:
    def __init__(self, data=None):
        self.data = {}
        self.update(data)

    def update(self, data):
        """Update counts for elements in a list, dict, or increment a single key."""
        if data is None:
            return

        if isinstance(data, dict):
            for key, count in data.items():
                self.data[key] = self.data.get(key, 0) + count
        elif isinstance(data, list):
            for key in data:
                self.data[key] = self.data.get(key, 0) + 1
        else:
            # For other types (int, str, float), increment the count for the key
            key = data
            self.data[key] = self.data.get(key, 0) + 1

    def keys(self):
        """Return an iterable of keys."""
        return self.data.keys()

    def items(self):
        """Return an iterable of key-value pairs."""
        return self.data.items()

    def __getitem__(self, key):
        """Return the count for the given key, defaulting to 0 if not found."""
        return self.data.get(key, 0)

    def __setitem__(self, key, value):
        """Set the count for the given key."""
        self.data[key] = value
    
    def __delitem__(self, key):
        """Remove the item with the specified key."""
        if key in self.data:
            del self.data[key]
    
    def __contains__(self, key):
        """Check if the key is in the counter."""
        return key in self.data

    def __sub__(self, other):
        """Subtract counts from another Counter, allowing negative values."""
        result = Counter()
        all_keys = dict.fromkeys(itertools.chain(self.data.keys(), other.data.keys())).keys()
        for key in all_keys:
            result[key] = self[key] - other[key]
        return result

    def __repr__(self):
        """Return a string representation of the Counter."""
        return f"Counter({self.data})"

def GetHashSize(ann_type, ctx=None):
    return (ctx.cfg if ctx is not None else cfg).hash_size
    # if ann_type == EAnnType.ACTIONS_A:
    #     return 10
    # elif ann_type == EAnnType.ACTIONS_D:
    #     return 10
    # elif ann_type == EAnnType.CTRLS:
    #     return 10
    # elif ann_type == EAnnType.DIGITS:
    #     return 10
    # else:
    #     return 10

class ImageHash:
    """
    Hash encapsulation. Can be used for dictionary keys and comparisons.
    Reference: https://github.com/JohannesBuchner/imagehash/blob/master/imagehash/__init__.py
    """

    def _binary_array_to_hex(arr):
        """
        internal function to make a hex string out of a binary array.
        """
        bit_string = ''.join(str(b) for b in 1 * arr.flatten())
        width = int(np.ceil(len(bit_string) / 4))
        return '{:0>{width}x}'.format(int(bit_string, 2), width=width)

    def __init__(self, binary_array):
        self.hash = binary_array

    def __str__(self):
        return ImageHash._binary_array_to_hex(self.hash.flatten())

    def __repr__(self):
        return repr(self.hash)

    def __sub__(self, other):
        # type: (ImageHash) -> int
        if other is None:
            raise TypeError('Other hash must not be None.')
        if self.hash.size != other.hash.size:
            raise TypeError('ImageHashes must be of the same shape.', self.hash.shape, other.hash.shape)
        return np.count_nonzero(self.hash.flatten() != other.hash.flatten())

    def __eq__(self, other):
        # type: (object) -> bool
        if other is None:
            return False
        return np.array_equal(self.hash.flatten(), other.hash.flatten())  # type: ignore

    def __ne__(self, other):
        # type: (object) -> bool
        if other is None:
            return False
        return not np.array_equal(self.hash.flatten(), other.hash.flatten())  # type: ignore

    def __hash__(self):
        # this returns a 8 bit integer, intentionally shortening the information
        return sum([2**(i % 8) for i, v in enumerate(self.hash.flatten()) if v])

    def __len__(self):
        # Returns the bit length of the hash
        return self.hash.size

def AHash(gray_image, hash_size=8, mean=np.median):
    """
    Average Hash computation

    Implementation follows https://www.hackerfactor.com/blog/index.php?/archives/432-Looks-Like-It.html

    Step by step explanation: https://web.archive.org/web/20171112054354/https://www.safaribooksonline.com/blog/2013/11/26/image-hashing-with-python/ # noqa: E501

    Reference: https://github.com/JohannesBuchner/imagehash/blob/master/imagehash/__init__.py
    """
    gray_image = cv2.resize(gray_image, (hash_size, hash_size), interpolation=cv2.INTER_AREA)

    avg = mean(gray_image)
    diff = gray_image > avg
    return ImageHash(diff)

def DHash(gray_image, hash_size=8):
    """
    Difference Hash computation.

    following http://www.hackerfactor.com/blog/index.php?/archives/529-Kind-of-Like-That.html

    Reference: https://github.com/JohannesBuchner/imagehash/blob/master/imagehash/__init__.py

    computes differences horizontally

    """
    gray_image = cv2.resize(gray_image, (hash_size + 1, hash_size), interpolation=cv2.INTER_AREA)
    # compute differences between columns
    diff = gray_image[:, 1:] > gray_image[:, :-1]

    return ImageHash(diff)


def DHashVertical(gray_image, hash_size=8):
    """
    Difference Hash computation.

    following http://www.hackerfactor.com/blog/index.php?/archives/529-Kind-of-Like-That.html

    Reference: https://github.com/JohannesBuchner/imagehash/blob/master/imagehash/__init__.py

    computes differences vertically

    """
    gray_image = cv2.resize(gray_image, (hash_size, hash_size + 1), interpolation=cv2.INTER_AREA)
    # compute differences between rows
    diff = gray_image[1:, :] > gray_image[:-1, :]

    return ImageHash(diff)

def PHash_A(gray_image, hash_size=8):
    """
    Perceptual Hash computation.

    Implementation follows http://www.hackerfactor.com/blog/index.php?/archives/432-Looks-Like-It.html

    Reference: https://github.com/JohannesBuchner/imagehash/blob/master/imagehash/__init__.py

    image: gray image, dtype == float32
    """
    # highfreq_factor = 4
    # img_size = hash_size * highfreq_factor
    # gray_image = cv2.resize(gray_image, (img_size, img_size), interpolation=cv2.INTER_AREA)

    # resize
    gray_image = cv2.resize(gray_image, (hash_size, hash_size), interpolation=cv2.INTER_AREA)
    
    dct = cv2.dct(gray_image)

    dctlowfreq = dct[:hash_size, :hash_size]
    med = np.median(dctlowfreq)
    diff = dctlowfreq > med
    
    return ImageHash(diff)

def PHash_D(gray_image, hash_size=8):
    """
    Perceptual Hash computation.

    Implementation follows http://www.hackerfactor.com/blog/index.php?/archives/432-Looks-Like-It.html

    Reference: https://github.com/JohannesBuchner/imagehash/blob/master/imagehash/__init__.py

    image: gray image, dtype == float32
    """
    # highfreq_factor = 4
    # img_size = hash_size * highfreq_factor
    # gray_image = cv2.resize(gray_image, (img_size, img_size), interpolation=cv2.INTER_AREA)

    # resize
    gray_image = cv2.resize(gray_image, (hash_size, hash_size + 1), interpolation=cv2.INTER_AREA)
    
    dct = cv2.dct(gray_image)

    # dhash vertical
    dctlowfreq = dct[:hash_size + 1, :hash_size]
    diff = dctlowfreq[1:, :] > dctlowfreq[:-1, :]
    
    return ImageHash(diff)

def MultiPHash(gray_image, target_size, hash_size=8):
    """
    Perceptual Hash computation.

    Implementation follows http://www.hackerfactor.com/blog/index.php?/archives/432-Looks-Like-It.html

    Reference: https://github.com/JohannesBuchner/imagehash/blob/master/imagehash/__init__.py

    image: gray image, dtype == float32
    """
    # highfreq_factor = 4
    # img_size = hash_size * highfreq_factor
    # gray_image = cv2.resize(gray_image, (img_size, img_size), interpolation=cv2.INTER_AREA)

    # resize
    w, h = target_size
    interpolation = cv2.INTER_LINEAR if gray_image.shape[0] < h else cv2.INTER_AREA
    gray_image = cv2.resize(gray_image, (w, h), interpolation=interpolation)
    
    dct = cv2.dct(gray_image)

    # ahash
    dctlowfreq = dct[:hash_size, :hash_size]
    med = np.median(dctlowfreq)
    diff = dctlowfreq > med
    ahash = ImageHash(diff)

    # dhash vertical
    dctlowfreq = dct[:hash_size + 1, :hash_size]
    diff = dctlowfreq[1:, :] > dctlowfreq[:-1, :]
    dhash = ImageHash(diff)
    
    return ahash, dhash

class CropBox:
    def __init__(self, left, top, right, bottom):
        self.left   = left
        self.top    = top
        self.right  = right
        self.bottom = bottom
    
    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def center_x(self):
        return self.left + self.width // 2

    @property
    def center_y(self):
        return self.top + self.height // 2

    def __repr__(self):
        return f"CropBox([L={self.left}, T={self.top}, R={self.right}, B={self.bottom}], [W={self.width}, H={self.height}])"

    def Merge(self, other):
        self.left   = min(self.left  , other.left)
        self.top    = min(self.top   , other.top)
        self.right  = max(self.right , other.right)
        self.bottom = max(self.bottom, other.bottom)

    def Inside(self, other):
        """ Check whether this box is inside the other box. """
        return self.left >= other.left and self.top >= other.top and self.right <= other.right and self.bottom <= other.bottom

def ExtractFeature_Control_Grayed(gray_image, ctx=None):
    # binalize
    _, gray_image = cv2.threshold(gray_image, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # cv2.imshow("image", gray_image)
    # cv2.waitKey(0)

    # to float buffer
    gray_image = gray_image.astype(np.float32) / 255.0

    hash_size = GetHashSize(EAnnType.CTRLS, ctx=ctx)
    feature = PHash_D(gray_image, hash_size=hash_size)
    feature = feature.hash.flatten()

    return feature

def ExtractFeature_Control(image, ctx=None):
    # to gray image
    gray_image = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)

    return ExtractFeature_Control_Grayed(gray_image, ctx=ctx)

def ExtractFeature_Control_Single(image, ctx=None):
    return ExtractFeature_Control(image, ctx=ctx)

def ExtractFeature_Digit_Binalized(binary, ctx=None):
    # resize
    binary = cv2.resize(binary, (160, 160), interpolation=cv2.INTER_LANCZOS4)

    # to float buffer
    binary = binary.astype(np.float32) / 255.0

    hash_size = GetHashSize(EAnnType.DIGITS, ctx=ctx)
    feature = AHash(binary, hash_size=hash_size, mean=np.mean)
    feature = feature.hash.flatten()

    return feature

def ExtractFeature_Digit(image, ctx=None):
    # preprocess
    # to gray image
    gray_image = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)

    # binalize
    _, binary = cv2.threshold(gray_image, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    return ExtractFeature_Digit_Binalized(binary, ctx=ctx)

def ExtractFeature_ActionCard(image, ctx=None):
    # preprocess
    # to gray image
    gray_image = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)

    # histogram equalization
    gray_image = cv2.equalizeHist(gray_image)

    # to float buffer
    gray_image = gray_image.astype(np.float32) / 255.0

    hash_size = GetHashSize(EAnnType.ACTIONS_A, ctx=ctx)
    ahash, dhash = MultiPHash(gray_image, target_size=(ctx.cfg if ctx is not None else cfg).feature_image_size, hash_size=hash_size)
    ahash = ahash.hash.flatten()
    dhash = dhash.hash.flatten()

    return ahash, dhash

def ExtractFeature_CharacterCard(image, ctx=None):
    return ExtractFeature_ActionCard(image, ctx=ctx)

def FeatureDistance(feature1, feature2):
    return ImageHash(feature1) - ImageHash(feature2)

def HashToFeature(hash_str):
    binary_string = bin(int(hash_str, 16))[2:]
    expected_length = len(hash_str) * 4
    binary_string = binary_string.zfill(expected_length)
    bool_list = [bit == '1' for bit in binary_string]
    feature = np.array(bool_list, dtype=bool)
    return feature

def CardName(card_id, db, lang="zh-HANS"):
    if card_id < 0:
        return "None"
    if card_id >= EActionCard.NumActions.value:
        extra_id = card_id - EActionCard.NumActions.value
        if extra_id >= len(db["extras"]):
            return "None"
        card_id = db["extras"][extra_id]
    return db["actions"][card_id][lang] if card_id >= 0 else "None"

def CardCost(card_id, db):
    return db["actions"][card_id]["cost"][0] if card_id >= 0 else -1

def ChracterName(card_id, db, lang="zh-HANS", is_short=False):
    if card_id < 0 or card_id >= ECharacterCard.NumCharacters.value:
        return "None"
    key = (lang + "_short") if is_short else lang
    return db["characters"][card_id][key]

class CardHandler:
    def __init__(self, ctx=None, kind="action"):
        self.ctx = ctx
        self.cfg = ctx.cfg if ctx is not None else cfg
        self.kind = kind
        self.event = EGameEvent.Invalid
        self.feature_buffer = None
        self.feature_crops = []
        self.frame_buffer = None
        self.region_buffer = None
        self.crop_box = None
        self.quality = 0.0
        self.details = {}
        self.ann_type_a, self.ann_type_d = self.GetAnnTypes()

    def GetAnnTypes(self):
        if self.kind == "action":
            return EAnnType.ACTIONS_A, EAnnType.ACTIONS_D
        return EAnnType.CHARACTERS_A, EAnnType.CHARACTERS_D

    def ExtractCardFeatures(self):
        self._ExtractRegion(self.frame_buffer)
        return self.ExtractFeatures(self.feature_buffer)

    def ExtractFeatures(self, feature_buffer):
        return extract_l1(feature_buffer, self.kind), extract_l2(feature_buffer, self.kind)

    def _ExtractRegion(self, frame_buffer):
        self.frame_buffer = frame_buffer
        box = self.crop_box
        if box is None or box.left < 0 or box.top < 0 or box.right > frame_buffer.shape[1] or box.bottom > frame_buffer.shape[0]:
            self.region_buffer = None
        else:
            self.region_buffer = frame_buffer[box.top:box.bottom, box.left:box.right]
        self.feature_buffer = self.region_buffer
        return self.region_buffer

    @staticmethod
    def UpdateBatch(handlers, frame_buffer, db, observed_costs=None):
        images = [handler._ExtractRegion(frame_buffer) for handler in handlers]
        results = db.RecognizeCards(images, [handler.kind for handler in handlers],
                                    [handler.event for handler in handlers], observed_costs)
        packed = []
        for handler, result in zip(handlers, results):
            handler.quality = result.quality
            handler.details = result.details
            value = (result.card_id, result.distance, result.details)
            packed.append(value)
            if handler.ctx is not None and handler.ctx.observer is not None:
                handler.ctx.observer.OnCardUpdated(handler, frame_buffer, value)
        return packed

    def Update(self, frame_buffer, db, check_next_dist=True, threshold=None,
               strict_threshold=None, _debug=False, observed_cost=None):
        return self.UpdateBatch([self], frame_buffer, db, [observed_cost])[0]

    def OnResize(self, crop_box):
        self.crop_box = crop_box
        self.feature_crops = [CropBox(0, 0, crop_box.width, crop_box.height)]
        self.feature_buffer = None
        self.quality = 0.0
        self.details = {}


class ActionCardHandler(CardHandler):
    def __init__(self, game_event=EGameEvent.Invalid, ctx=None):
        super().__init__(ctx=ctx, kind="action")
        self.event = game_event


class CharacterCardHandler(CardHandler):
    def __init__(self, ctx=None, kind="char", in_game=False):
        if in_game:
            kind = "char_ingame"
        if kind not in ("char", "char_ingame"):
            raise ValueError("Invalid character recognition kind")
        super().__init__(ctx=ctx, kind=kind)
