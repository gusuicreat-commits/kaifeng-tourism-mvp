from typing import Literal, get_args

DietKey = Literal["pork", "beef", "lamb", "poultry", "other_meat", "fish", "seafood", "egg", "dairy",
                  "peanut_nut", "wheat", "animal_fat_broth"]
DIET_KEYS = get_args(DietKey)
NAMES = dict(zip(DIET_KEYS, ("猪肉", "牛肉", "羊肉", "禽肉", "其他肉", "鱼", "海鲜", "蛋", "奶", "花生坚果", "面粉面筋", "荤油荤汤"), strict=True))
VEGETARIAN = ("pork", "beef", "lamb", "poultry", "other_meat", "fish", "seafood", "animal_fat_broth")
LEGACY_TAGS = {"vegetarian": VEGETARIAN, "vegan": (*VEGETARIAN, "egg", "dairy"), "seafood": ("seafood",)}
ALLERGY_NOTE = "按菜品常见做法筛选，过敏请到店向店家确认"
BROTH_NOTE = "是否用荤油或荤汤未查到"
NUT_OIL_NOTE = "是否用花生油、芝麻油未查到"


def exclusion_keys(entry):
    keys = entry.get("excludes")
    if not isinstance(keys, list) or not keys:
        tag = entry.get("tag")
        keys = LEGACY_TAGS.get(tag, ()) if isinstance(tag, str) else ()
    return tuple(key for key in DIET_KEYS if key in keys)


class DishDiet:
    def __init__(self, document):
        condition = document.get("dietary_exclusions", {})
        entries = (condition.get("value") or []) if condition.get("state") == "value" else []
        self.soft = condition.get("strength") == "soft"
        self.keys = {key for entry in entries for key in exclusion_keys(entry)}
        self.allergy_keys = {key for entry in entries if entry.get("tag") == "allergy" for key in exclusion_keys(entry)}
        self.general_notes = list(dict.fromkeys(f"忌口『{entry['text']}』没能对应到成分，没有按它筛选"
                                                for entry in entries if not exclusion_keys(entry)))
        if any(entry.get("tag") == "allergy" for entry in entries):
            self.general_notes.append(ALLERGY_NOTE)

    def excludes(self, labels):
        tags = (labels or {}).get("tags", {})
        return not self.soft and any(tags.get(key) != "absent" and not (
            key == "animal_fat_broth" and tags.get(key, "unknown") == "unknown") for key in self.keys)

    def dish_notes(self, labels):
        labels = labels or {}
        tags = labels.get("tags", {})
        if self.soft:
            return [f"{'可能含' if tags[key] == 'may_contain' else '含'}{NAMES[key]}，你说过尽量避免" for key in DIET_KEYS if key in self.keys
                    and tags.get(key) in ("contains", "may_contain")]
        notes = []
        if "animal_fat_broth" in self.keys and tags.get("animal_fat_broth", "unknown") == "unknown":
            notes.append(BROTH_NOTE)
        basis = labels.get("basis", {})
        unverified = [key for key in DIET_KEYS if key in self.allergy_keys and tags.get(key) == "absent"
                      and basis.get(key) == "common_sense"]
        if unverified:
            notes.append(f"{'、'.join(NAMES[key] for key in unverified)}按常识判断不含，未核实")
        if "peanut_nut" in unverified:
            notes.append(NUT_OIL_NOTE)
        return notes
