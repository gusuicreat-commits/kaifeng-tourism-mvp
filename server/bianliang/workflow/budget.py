from bianliang.requirements.fields import budget_categories


BUDGET_PARTS = {"per": "每人还是所有人", "period": "全程还是每天", "mode": "总预算还是剩余预算"}
PART_VALUES = {"per": ("person", "group"), "period": ("day", "trip"), "mode": ("total", "remaining")}


def quoted(quote, text):
    normalized = "".join((quote or "").split())
    return bool(normalized) and normalized in "".join(text.split())


def budget_card_title(missing):
    return "预算还要确认：按" + "、".join(BUDGET_PARTS[key] for key in missing)


def resolve_budget(change, text, previous, dates=None):
    """对话理解总纲 v1.4 第 7 节：口径只问真正缺的。没说“剩”就是总额；出行只有一天时全程与每天相同，不问。"""
    if change.field != "budget" or change.state != "value":
        return change, None
    value = change.value if isinstance(change.value, dict) else {}
    saved = previous["value"] if previous["state"] == "value" else {}
    quotes = change.part_quotes.model_dump() if change.part_quotes else {}
    known = {}
    for key, options in PART_VALUES.items():
        if value.get(key) in options and quoted(quotes.get(key), text):
            known[key] = value[key]
        elif saved.get(key) in options:
            known[key] = saved[key]
    known.setdefault("mode", "total")
    if "period" not in known and dates and dates["start_date"] == dates["end_date"]:
        known["period"] = "trip"
    missing = [key for key in BUDGET_PARTS if key not in known]
    if not missing:
        return change.model_copy(update={"value": {**value, **known}}), None
    amount = value.get("amount_minor")
    if type(amount) is int and amount > 0:
        known["amount_minor"] = amount
    if value.get("currency") == "CNY":
        known["currency"] = "CNY"
    categories = value.get("categories")
    known["categories"] = budget_categories(categories if isinstance(categories, list) else None)
    return change, {"title": budget_card_title(missing), "prefill": known, "missing_parts": missing,
                    "strength": change.strength}
