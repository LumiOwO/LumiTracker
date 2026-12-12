from watcher.config import cfg
from watcher.enums import EActionCard, ECharacterCard, EGameEvent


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

def CardName(card_id, db, lang="zh-HANS"):
    if card_id < 0:
        return "None"
    if card_id >= EActionCard.NumActions.value:
        extra_id = card_id - EActionCard.NumActions.value
        if extra_id >= len(db["extras"]):
            return "None"
        card_id = db["extras"][extra_id]
    return db["actions"][card_id][lang] if card_id >= 0 else "None"

def CharacterName(card_id, db, lang="zh-HANS", is_short=False):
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
        self.frame_buffer = None
        self.region_buffer = None
        self.crop_box = None
        self.quality = 0.0
        self.details = {}

    def _ExtractRegion(self, frame_buffer):
        self.frame_buffer = frame_buffer
        box = self.crop_box
        if box is None or box.left < 0 or box.top < 0 or box.right > frame_buffer.shape[1] or box.bottom > frame_buffer.shape[0]:
            self.region_buffer = None
        else:
            self.region_buffer = frame_buffer[box.top:box.bottom, box.left:box.right]
        return self.region_buffer

    @staticmethod
    def UpdateBatch(handlers, frame_buffer, db, observed_costs=None, precomputed_l1=None, cost_readers=None):
        images = [handler._ExtractRegion(frame_buffer) for handler in handlers]
        options = {} if precomputed_l1 is None else {"precomputed_l1": precomputed_l1}
        if cost_readers is not None:
            options["cost_readers"] = cost_readers
        results = db.RecognizeCards(images, [handler.kind for handler in handlers],
                                    [handler.event for handler in handlers], observed_costs, **options)
        packed = []
        for handler, result in zip(handlers, results):
            handler.quality = result.quality
            handler.details = result.details
            value = (result.card_id, result.distance, result.details)
            packed.append(value)
            if handler.ctx is not None and handler.ctx.observer is not None:
                handler.ctx.observer.OnCardUpdated(handler, frame_buffer, value)
        return packed

    def Update(self, frame_buffer, db, observed_cost=None):
        return self.UpdateBatch([self], frame_buffer, db, [observed_cost])[0]

    def OnResize(self, crop_box):
        self.crop_box = crop_box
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
