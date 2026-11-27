import re


WALKING_HARD_CUES = ("必须", "最多", "不能超过", "不超过", "顶多", "一定", "硬性")
CHINESE_DIGITS = "零〇一二两三四五六七八九"
DISTANCE_NUMBER = rf"(?:\d+(?:[.．]\d+)?|[{CHINESE_DIGITS}十百千万亿]+(?:点[{CHINESE_DIGITS}]+)?)(?:个半)?|半"
DISTANCE = re.compile(rf"(?:{DISTANCE_NUMBER})(?:[^\S\r\n]*(?:公里|千米|米|(?:km|m)(?![a-z]))|里(?![面头边]))",
                      re.IGNORECASE)
HARD_CUE = re.compile(r"(?<!不)(?<!不是)(?<!并非)(?<!不用)(?<!无需)(?:" + "|".join(WALKING_HARD_CUES) + ")")
CLAUSE_BREAK = re.compile(r"[，,。！？!?；;\n]")


def has_concrete_distance(text):
    return bool(DISTANCE.search(text))


def walking_limit_card(quote):
    options = [{"label": f"{km} 公里", "state": "value", "value": {"max_km": km}, "strength": "soft"}
               for km in (2, 3, 5)]
    options.append({"label": "不限", "state": "unlimited", "value": None, "strength": None})
    return {"title": "每天大概走多少？", "purpose": "walking_limit", "options": options, "walking_limit_quote": quote}


def resolve_walking_limit(change, source_text):
    if change.field != "walking_limit" or change.state != "value":
        return change, None
    if not (has_concrete_distance(change.quote) or has_concrete_distance(source_text)):
        return change, walking_limit_card(change.quote)
    hard = any(has_concrete_distance(clause) and HARD_CUE.search(clause) for clause in CLAUSE_BREAK.split(source_text))
    return change.model_copy(update={"strength": "hard" if hard else "soft"}), None
