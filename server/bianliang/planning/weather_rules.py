import re
from dataclasses import dataclass

from bianliang.planner.contract import Rest
from bianliang.planning.transfers import TAXI_WAIT_MIN, peak_extra_minutes
from bianliang.requirements.defaults import effective_value

SEVERE_TEXT = ("暴雨", "雷暴", "冰雹", "暴雪", "沙尘暴", "台风")
RAIN_TAXI_MIN_M = 500
HOT_REST_WINDOW = (720, 900)
HOT_REST_MINUTES = 60
HOT_REST_HINT = "尽量安排 12:00–15:00 的午间休息"
WEATHER_CODES = {"weather_rain", "weather_hot", "weather_severe", "weather_unavailable"}


@dataclass(frozen=True)
class WeatherRule:
    kind: str
    hot: bool = False
    severe_condition: str = ""

    @property
    def rainy(self):
        return self.kind in ("rain", "severe")


def at_least(value, minimum):
    try:
        return type(value) is not bool and float(value) >= minimum
    except (TypeError, ValueError):
        return False


def classify_weather(row):
    if row["status"] != "ok":
        return WeatherRule("unavailable")
    data = row.get("data") or {}
    text = str(data.get("text_day") or "")
    hot = at_least(data.get("temp_max"), 35)
    wind = data.get("wind_scale_day")
    if any(term in text for term in SEVERE_TEXT):
        return WeatherRule("severe", hot, text)
    if max((int(scale) for scale in re.findall(r"\d+", str(wind))), default=0) >= 6:
        return WeatherRule("severe", hot, f"风力 {wind} 级")
    if "雨" in text or "雪" in text or at_least(data.get("precip"), 1.0):
        return WeatherRule("rain", hot)
    return WeatherRule("hot" if hot else "normal", hot)


def rest_is_unset(document):
    return document.get("rest", {}).get("state", "unset") == "unset"


def hot_rest_id(day):
    return f"rest:default:{day.date}:weather"


def hot_rest(day):
    start, end = HOT_REST_WINDOW
    return Rest(rest_id=hot_rest_id(day), date=day.date, window_start=start, window_end=end,
                duration_min=HOT_REST_MINUTES, optional=True)


def prefer_taxi(leg):
    if leg["mode"] != "walk" or leg["walking_m"] is None or leg["walking_m"] < RAIN_TAXI_MIN_M:
        return False
    source = leg["source_ref"]
    taxi = (source.get("modes") or {}).get("taxi")
    if not taxi or type(taxi.get("minutes")) is not int or taxi["minutes"] < 0 or not taxi.get("source_ref"):
        return False
    leg.update(mode="taxi", minutes=taxi["minutes"] + TAXI_WAIT_MIN, walking_m=0, source_ref={
        **{key: value for key, value in source.items() if key not in ("cost", "distance_m", "walking_m")},
        "snapshot_id": taxi["source_ref"],
        "taxi_wait_min": TAXI_WAIT_MIN,
    })
    if extra := peak_extra_minutes(leg["mode"], leg["minutes"], leg["source_ref"]):
        leg["peak_extra_min"] = extra
    return True


def apply_weather(snapshot):
    document = snapshot["document"]
    modes = effective_value(document, "transport_modes")
    for row in snapshot["weather"]:
        rule = classify_weather(row)
        legs = [leg for leg in snapshot["transfers"] if leg["date"] == row["date"]]
        changed = sum(prefer_taxi(leg) for leg in legs) if rule.rainy and "taxi" in modes else 0
        note = weather_assumption(row, rule, document, modes, changed, legs)
        if note:
            snapshot["assumptions"].append(note)


def weather_assumption(row, rule, document, modes, changed, legs):
    day = row["date"]
    note = {"code": f"weather_{rule.kind}", "date": day}
    if rule.kind == "normal":
        return None
    if rule.kind == "unavailable":
        reason = row["reason"]
        detail = ("出发前 7 天内才有预报，临近出发时可重新生成方案。"
                  if reason in ("out_of_range", "date_out_of_range") else "天气资料不可用，未据此取消活动。")
        return {**note, "reason": reason, "detail": detail}
    data = row["data"]
    forecast = rule.severe_condition or (data.get("text_day") or "有降水" if rule.rainy else "")
    if rule.kind == "rain" and "雨" not in forecast and "雪" not in forecast:
        forecast = f"降水 {data['precip']} 毫米"
    if rule.kind == "severe":
        note["warning"] = f"预报 {day[5:]} {forecast}，建议考虑改日期或减少当天行程。"
    if rule.hot:
        forecast = "，".join(filter(None, (forecast, f"最高 {data['temp_max']}℃")))
    actions = []
    if changed:
        actions.append(f"{RAIN_TAXI_MIN_M} 米以上的步行段改为打车")
    elif rule.rainy and modes == ["walk"]:
        actions.append("你只选了步行")
    walking = document.get("walking_limit", {})
    if walking.get("strength") == "hard" and walking.get("state") == "value":
        actions.append("遵守你设定的步行上限")
    elif any(leg["walking_m"] is None for leg in legs):
        actions.append("部分步行距离未知，出发前请再看一下路线")
    else:
        actions.append("尽量少走路")
    if rule.hot and rest_is_unset(document):
        actions.append(HOT_REST_HINT)
    advice = ["记得带伞"] if rule.kind == "rain" else []
    if rule.hot:
        advice.append("注意防晒补水")
    detail = "，".join(actions) + ("；" + "、".join(advice) if advice else "")
    return {**note, "detail": f"预报 {day[5:]} {forecast}：{detail}。"}


def candidate_assumptions(snapshot, days):
    scheduled = {row["activity_id"] for day in days for row in day["activities"]}
    omitted = {row["date"] for row in snapshot["rests"] if row.get("optional") and row["rest_id"] not in scheduled}
    notes = [{**row, "detail": row["detail"].replace(HOT_REST_HINT, "高温日未能安排午间休息")}
             if row["code"] in WEATHER_CODES and row.get("date") in omitted else row
             for row in snapshot["assumptions"]]
    if context := snapshot.get("replan"):
        dates = set(context["scope"]["dates"])
        notes = [row for row in context["base"].get("assumptions", [])
                 if row["code"] in WEATHER_CODES and row.get("date") not in dates] + notes
    return notes
