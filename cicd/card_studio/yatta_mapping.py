"""Static enum mappings from Yatta GCG API tags/props to LumiTracker CSV values."""

ELEMENT_TAGS = {
    "GCG_TAG_ELEMENT_ANEMO": "Anemo",
    "GCG_TAG_ELEMENT_CRYO": "Cryo",
    "GCG_TAG_ELEMENT_DENDRO": "Dendro",
    "GCG_TAG_ELEMENT_ELECTRO": "Electro",
    "GCG_TAG_ELEMENT_GEO": "Geo",
    "GCG_TAG_ELEMENT_HYDRO": "Hydro",
    "GCG_TAG_ELEMENT_PYRO": "Pyro",
}

TYPE_TAGS = {
    "GCG_TAG_LEGEND": "ArcaneLegend",
    "GCG_TAG_ARTIFACT": "Artifact",
    "GCG_TAG_WEAPON_BOW": "Bow",
    "GCG_TAG_WEAPON_CATALYST": "Catalyst",
    "GCG_TAG_WEAPON_CLAYMORE": "Claymore",
    "GCG_TAG_ALLY": "Companion",
    "GCG_TAG_FOOD": "Food",
    "GCG_TAG_ITEM": "Item",
    "GCG_TAG_PLACE": "Location",
    "GCG_TAG_WEAPON_POLE": "Polearm",
    "GCG_TAG_RESONANCE": "Resonance",
    "GCG_TAG_WEAPON_SWORD": "Sword",
    "GCG_TAG_TALENT": "Talent",
    "GCG_TAG_VEHICLE": "Technique",
    "GCG_TAG_CARD_BLESSING": "Transfiguration",
}

COST_PROPS = {
    "GCG_COST_DICE_ANEMO": "Anemo",
    "GCG_COST_DICE_CRYO": "Cryo",
    "GCG_COST_DICE_DENDRO": "Dendro",
    "GCG_COST_DICE_ELECTRO": "Electro",
    "GCG_COST_DICE_GEO": "Geo",
    "GCG_COST_DICE_HYDRO": "Hydro",
    "GCG_COST_DICE_PYRO": "Pyro",
    "GCG_COST_DICE_SAME": "Same",
    "GCG_COST_DICE_VOID": "Any",
}

MONSTER_TAGS = [
    "GCG_TAG_CAMP_MONSTER",
]

OBC_TYPE_TAG_MAP = {
    "标签/天赋": "Talent",
    "标签/武器": "Event",
    "标签/圣遗物": "Artifact",
    "标签/场地": "Location",
    "标签/伙伴": "Companion",
    "标签/道具": "Item",
    "标签/秘传": "ArcaneLegend",
    "标签/元素共鸣": "Resonance",
    "标签/料理": "Food",
    "标签/特技": "Technique",
    "标签/元素幻变": "Transfiguration",
}
