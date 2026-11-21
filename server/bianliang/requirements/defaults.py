from copy import deepcopy


DEFAULT_VALUES = {
    "day_windows": {"default": {"start": "09:00", "end": "21:30"}, "overrides": {}},
    "transport_modes": ["walk", "taxi"],
}
TRANSPORT_LABELS = {"walk": "步行", "taxi": "打车", "transit": "公交", "drive": "自驾", "bike": "骑行"}


def uses_default(document, field):
    return document.get(field, {}).get("state", "unset") == "unset"


def effective_value(document, field):
    if uses_default(document, field):
        return deepcopy(DEFAULT_VALUES[field])
    return document[field]["value"]


def window_for_day(windows, day):
    return windows.get("overrides", {}).get(str(day), windows["default"])


def daily_window(document, day):
    return window_for_day(effective_value(document, "day_windows"), day)


def default_assumptions(document):
    result = []
    if uses_default(document, "day_windows"):
        window = DEFAULT_VALUES["day_windows"]["default"]
        result.append({"code": "default_day_window",
                       "detail": f"未填写每日时间，按 {window['start']}–{window['end']} 安排"})
    if uses_default(document, "transport_modes"):
        modes = "和".join(TRANSPORT_LABELS[mode] for mode in DEFAULT_VALUES["transport_modes"])
        result.append({"code": "default_transport_modes", "detail": f"未填写交通方式，按{modes}安排"})
    return result
