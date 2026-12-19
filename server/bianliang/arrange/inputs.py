from copy import deepcopy
from datetime import date as Date, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from bianliang.planning.meals import clock_minute
from bianliang.planning.prepare import value
from bianliang.requirements import fields, pending_periods, service
from bianliang.requirements.defaults import DEFAULT_VALUES, effective_value, window_for_day
from bianliang.requirements.errors import InvalidChange, RequirementError
from bianliang.time_words import DURATION_MINUTES
from bianliang.workspace.schemas import RequestBody

CardId = Annotated[str, Field(pattern=r"^[0-9]{14}\.[0-9a-f]{32}\.[0-9a-f]{32}$")]


class Pick(RequestBody):
    """某一天的推荐：钉住的组合（含换掉的地点），或“换一组”时已看过要跳过的组合。"""
    set_id: str | None = None
    replacements: dict[str, str] = Field(default_factory=dict, max_length=5)
    skip_sets: list[str] = Field(default_factory=list, max_length=40)


TIME_INPUTS = ("date", "return_date", "departure", "duration", "start", "end", "depart_at", "day_starts", "day_ends",
               "arrive_by", "time_date")


class Inputs(RequestBody):
    # date 是出发那天，return_date 是返程那天（缺省同一天，最多连续 3 天）。
    date: fields.CalendarDate | None = None
    return_date: fields.CalendarDate | None = None
    departure: Literal["now", "specified"] | None = None
    # 每天玩多久；start / end 是每天几点开始、结束。
    duration: Literal["2h", "half_day", "day", "custom"] | None = None
    start: fields.ClockTime | None = None
    end: fields.EndTime | None = None
    # 出发那天从几点开始：“现在出发”的卡片回显时记下当时的时刻，之后改别的条件不跟着时间往后挪。
    depart_at: fields.ClockTime | None = None
    # 卡上改“每天 / 第 2 天起”的时间时，页面带上不跟着改的那几天现在的开始、结束（单独定了开始的第一天、
    # 对话里单说的那天），这几天保持不变。
    day_starts: dict[fields.CalendarDate, fields.ClockTime] = Field(default_factory=dict, max_length=3)
    day_ends: dict[fields.CalendarDate, fields.EndTime] = Field(default_factory=dict, max_length=3)
    # 返程那天最晚几点到终点。
    arrive_by: fields.ClockTime | None = None
    # start / end / duration 只管这一天（对话里说“第二天下午”这类已填多天行程里的某一天）；缺省时管每天。
    time_date: fields.CalendarDate | None = None
    # first_stop：从首站开始；same：回到具体起点，起点不固定时在末站结束；last_stop：在末站结束。
    start_point: fields.Endpoint | Literal["first_stop"] | None = None
    end_point: fields.Endpoint | Literal["same", "last_stop"] | None = None
    party_size: Annotated[int, Field(strict=True, ge=1, le=20)] | None = None
    budget: fields.Budget | Literal["unlimited"] | None = None
    budget_strength: Literal["hard", "soft"] | None = None
    meal_authorizations: fields.MealAuthorizations | None = None
    transport_modes: fields.TransportModes | None = None
    focus: Literal["none", "show", "food"] = "none"
    # 每天的推荐，按日期。
    picks: dict[fields.CalendarDate, Pick] = Field(default_factory=dict, max_length=3)


class Preview(RequestBody):
    base_inputs: Inputs | None = None
    inputs: Inputs = Field(default_factory=Inputs)

    def merged(self):
        base = self.base_inputs.model_dump(mode="json", exclude_unset=True) if self.base_inputs else {}
        edits = self.inputs.model_dump(mode="json", exclude_unset=True)
        if "duration" in edits:
            base.pop("end", None)
        # 卡片上改“每天”的时间或改成现在出发，就不再只管对话里说的那一天；只改日期时照旧只管那一天。
        if any(name in edits for name in ("start", "end", "duration")) or edits.get("departure") == "now":
            # 只管那一天的时间不铺到每一天；那天要保留的，页面会用 day_starts / day_ends 带上。
            if base.pop("time_date", None):
                for name in ("start", "end", "duration"):
                    base.pop(name, None)
        if edits.get("departure") == "now":
            for name in ("date", "start", "end", "depart_at"):
                base.pop(name, None)
        elif "date" in edits and "departure" not in edits:
            base["departure"] = "specified"
        # 多天时“现在出发”的首日开始时间单独记着，改“第 2 天起几点开始”不动首日。
        multiday = edits.get("return_date", base.get("return_date")) not in (None, edits.get("date", base.get("date")))
        if any(name in edits for name in ("date", "departure")) or ("start" in edits and not multiday):
            base.pop("depart_at", None)
        # 各天保留的时间只跟着带上它们的那次修改走；这次改了时间却没带（如对话里改），就按每天的时间算。
        if any(name in edits for name in ("start", "end", "duration")) or edits.get("departure") == "now":
            base.pop("day_starts", None)
            base.pop("day_ends", None)
        picks = base.pop("picks", {})
        if "focus" in edits:
            picks = {}
        elif any(name in edits for name in TIME_INPUTS):
            # 改了日期或时间就按新时段从头推荐；游客自己换过地点的那天保留，按新时段重新核对。
            picks = {day: {**pick, "skip_sets": []} for day, pick in picks.items() if pick.get("replacements")}
        picks.update(edits.pop("picks", {}))
        merged = {**base, **edits, "picks": picks}
        if any(name in edits for name in ("date", "departure", "return_date")):
            # 改日期时，移出行程的那几天保留的时间跟着作废，之后再挪回来也不恢复；还在行程里的照旧。
            first = merged.get("date")
            last = merged.get("return_date") or first
            for name in ("day_starts", "day_ends"):
                if merged.get(name):
                    merged[name] = {day: time for day, time in merged[name].items()
                                    if (first is None or first <= day) and (last is None or day <= last)}
        # 多天改成当天往返：留下的那天记着结束，这个结束就是这一天的结束，原来只管第 2 天起的时长不再用；
        # 记着结束的那天已移出行程的不算。
        if not multiday and "duration" not in edits and base.get("day_ends") and merged.get("day_ends"):
            merged["duration"] = "custom"
        return Inputs.model_validate(merged)


class Alternatives(Preview):
    item_id: str
    date: fields.CalendarDate


class Submit(RequestBody):
    card_id: CardId
    submission_id: UUID
    inputs: Inputs = Field(default_factory=Inputs)


DAY_END = clock_minute(DEFAULT_VALUES["day_windows"]["default"]["end"])


def window_end(start, duration):
    # 全天：玩到默认的每日结束时间（21:30），开始得晚时至少留 2 小时。
    if duration == "day":
        return max(DAY_END, start + DURATION_MINUTES["2h"])
    return start + DURATION_MINUTES[duration]


def clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


class Conditions:
    def __init__(self, session, trip, previous):
        self.session, self.trip, self.previous = session, trip, previous
        self.document = deepcopy(previous)
        self.changes = []
        self.notes = []

    def set(self, name, proposed, strength=None):
        raw = {"field": name, "state": "value" if proposed is not None else "unlimited", "value": proposed,
               "strength": strength, "provenance": {"channel": "card"}}
        try:
            _, field = service.preview_change(self.session, self.trip, raw, self.document, arrange_card=True)
        except InvalidChange as error:
            raise RequirementError(422, "invalid_arrange_input", field=name, reason=error.reason) from error
        if any(field[key] != self.document[name][key] for key in ("state", "strength", "value")):
            self.document[name] = field
            self.changes.append(raw)

    def prepare(self, inputs, now, *, ready=False, waiting=()):
        saved = value(self.document, "dates")
        today = now.date()
        if inputs.departure == "now":
            first = today
        else:
            first = inputs.date or (today if saved is None else Date.fromisoformat(saved["start_date"]))
        last = inputs.return_date
        self.time_date = inputs.time_date
        if (last is None and inputs.departure != "now" and saved and saved["start_date"] != saved["end_date"]
                and saved["start_date"] <= str(first) <= saved["end_date"]):
            # 对话里说“第二天”这类已填多天行程里的某一天：整趟日期不变，卡片照常列出每一天，说的时间只管那一天
            # （对话会明着传 time_date，第一天也一样；没传时后面的某一天也按这样算）。
            if str(first) != saved["start_date"]:
                self.time_date = self.time_date or first
            first = Date.fromisoformat(saved["start_date"])
        if last is None:
            # 没说返程：出发那天在已填的日期里就沿用已填的返程日，否则当天往返。
            # 已填的是多天行程、说的那天又不在里面时（多半是对话里没对上日期），不擅自改成当天往返。
            inside = saved and saved["start_date"] <= str(first) <= saved["end_date"]
            if saved and not inside and saved["start_date"] != saved["end_date"]:
                raise RequirementError(422, "arrange_day_outside_trip")
            last = Date.fromisoformat(saved["end_date"]) if inside else first
        if last < first:
            raise RequirementError(422, "arrange_return_before_departure")
        if (last - first).days > 2:
            raise RequirementError(422, "arrange_trip_too_long")
        dates = {"start_date": str(first), "end_date": str(last)}
        if dates != saved:
            self.set("dates", dates)
        self.days = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
        # 说的那一天已不在新日期里：那天的时间也一起作废，不铺到每一天。
        self.time_dropped = self.time_date is not None and self.time_date not in self.days
        if self.time_dropped:
            self.time_date = None
        windows = effective_value(self.document, "day_windows")
        pending = (service.pending_free_periods(service.current_revision(self.session, self.trip))
                   if service.dates_value(self.previous) is None else {})
        card_windows, adopted, _ = pending_periods.resolve(self.document, pending) if pending else (windows, [], [])
        if adopted:
            self.document["day_windows"] = {**self.document["day_windows"], "state": "value", "value": card_windows}
        has_windows = self.previous["day_windows"]["state"] == "value" or bool(adopted)
        is_now = inputs.departure == "now" or (not saved and not inputs.date and inputs.departure != "specified")
        keep_window = has_windows or ready or len(self.days) > 1
        edited_window = any((inputs.departure, inputs.start, inputs.end, inputs.depart_at, inputs.arrive_by, inputs.duration))
        self.windows, previous, self.departed_at = {}, {}, None
        for day in self.days:
            previous[day] = window_for_day(card_windows, day)
            start = clock_minute(previous[day]["start"])
            if day == first and is_now and (not has_windows or inputs.departure == "now") and not inputs.start:
                start = min(1380, (now.hour * 60 + now.minute + bool(now.second or now.microsecond) + 14) // 15 * 15)
                self.departed_at = clock(start)
            timed = not self.time_dropped and self.time_date in (None, day)
            if inputs.start and timed:
                start = clock_minute(inputs.start)
            if day in inputs.day_starts:
                start = clock_minute(inputs.day_starts[day])
            if day == first and inputs.depart_at:
                start = clock_minute(inputs.depart_at)
                self.departed_at = inputs.depart_at
            # 没填过时段时，出发时间往后挪了（现在出发）就按全天重算结束，不沿用默认的 21:30。
            moved = not has_windows and start != clock_minute(previous[day]["start"])
            derived = not keep_window or moved
            end = window_end(start, "day") if derived else clock_minute(previous[day]["end"])
            if inputs.duration in ("2h", "half_day", "day") and timed:
                end = window_end(start, inputs.duration)
            if inputs.end and timed:
                end, derived = clock_minute(inputs.end), False
            if day in inputs.day_ends:
                end, derived = clock_minute(inputs.day_ends[day]), False
            if day == last and inputs.arrive_by:
                end, derived = clock_minute(inputs.arrive_by), False
            if end > 1380 and (edited_window and end != clock_minute(previous[day]["end"]) or derived
                               or not has_windows and not ready):
                end = 1380
                if "结束时间已截到 23:00。" not in self.notes:
                    self.notes.append("结束时间已截到 23:00。")
            self.windows[day] = {"start": clock(start), "end": clock(end)}
        self.valid_window = all(clock_minute(row["start"]) < clock_minute(row["end"]) for row in self.windows.values())
        if not self.valid_window and (inputs.start or inputs.end or inputs.arrive_by or inputs.depart_at) and not any(
                row["start"] == row["end"] == "23:00" for row in self.windows.values()):
            raise RequirementError(422, "invalid_arrange_window")
        changed = [day for day in self.days if previous[day] != self.windows[day]]
        if self.valid_window and (not keep_window or changed or service.outside_dates(windows["overrides"], dates)):
            overrides = {key: val for key, val in windows["overrides"].items() if dates["start_date"] <= key <= dates["end_date"]}
            for day in self.days:
                if not adopted or not keep_window or day in changed:
                    overrides[str(day)] = self.windows[day]
            self.set("day_windows", {"default": windows["default"], "overrides": overrides})
            if adopted:
                updated, _, _ = pending_periods.resolve(self.document, pending, overrides)
                self.document["day_windows"] = {**self.document["day_windows"], "value": updated}
        for name in ("start_point", "end_point", "transport_modes", "meal_authorizations"):
            if (field := getattr(inputs, name)) is not None and not isinstance(field, str):
                self.set(name, field.model_dump(mode="json"))
        if inputs.start_point == "first_stop" or (self.document["start_point"]["state"] == "unset" and "start_point" not in waiting):
            self.set("start_point", None)
        arrival_field = "start_point" if inputs.end_point == "same" else "end_point"
        if inputs.arrive_by and not value(self.document, arrival_field):
            raise RequirementError(422, "arrive_by_requires_endpoint")
        default_end = self.document["end_point"]["state"] == "unset" and "end_point" not in waiting
        if inputs.end_point == "last_stop":
            self.set("end_point", None)
        elif (inputs.end_point == "same" or default_end) and self.document["start_point"]["state"] != "unset":
            self.set("end_point", value(self.document, "start_point"))
        party = value(self.document, "party")
        if not party or inputs.party_size is not None and inputs.party_size != party["size"]:
            self.set("party", {"size": inputs.party_size or 1})
        if self.document["budget"]["state"] == "unset" or inputs.budget is not None:
            if isinstance(inputs.budget, fields.Budget):
                self.set("budget", inputs.budget.model_dump(mode="json"), inputs.budget_strength or self.document["budget"]["strength"] or "hard")
            else:
                self.set("budget", None)
