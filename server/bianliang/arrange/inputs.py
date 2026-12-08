from copy import deepcopy
from datetime import date as Date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from bianliang.planning.meals import clock_minute
from bianliang.planning.prepare import value
from bianliang.requirements import fields, pending_periods, service
from bianliang.requirements.defaults import effective_value, window_for_day
from bianliang.requirements.errors import InvalidChange, RequirementError
from bianliang.time_words import DURATION_MINUTES
from bianliang.workspace.schemas import RequestBody

CardId = Annotated[str, Field(pattern=r"^\d{14}\.[0-9a-f]{32}\.[0-9a-f]{32}$")]


class Inputs(RequestBody):
    date: fields.CalendarDate | None = None
    dates: fields.Dates | None = None
    departure: Literal["now", "specified"] | None = None
    duration: Literal["2h", "half_day", "day", "custom"] | None = None
    start: fields.ClockTime | None = None
    end: fields.EndTime | None = None
    arrive_by: fields.ClockTime | None = None
    # "first_stop" / "same": start at the first stop / end where the day starts, instead of a saved point. A start
    # or end named in chat without a location waits for a picked point or one of these.
    start_point: fields.Endpoint | Literal["first_stop"] | None = None
    end_point: fields.Endpoint | Literal["same"] | None = None
    party_size: Annotated[int, Field(strict=True, ge=1, le=20)] | None = None
    budget: fields.Budget | Literal["unlimited"] | None = None
    budget_strength: Literal["hard", "soft"] | None = None
    meal_authorizations: fields.MealAuthorizations | None = None
    transport_modes: fields.TransportModes | None = None
    focus: Literal["none", "show", "food"] = "none"
    set_id: str | None = None
    replacements: dict[str, str] = Field(default_factory=dict, max_length=5)
    # “换一组”：已看过、要跳过的起步组合。改日期、时间、时长或方向后重新从头推荐。
    skip_sets: list[str] = Field(default_factory=list, max_length=40)


class Preview(RequestBody):
    base_inputs: Inputs | None = None
    inputs: Inputs = Field(default_factory=Inputs)

    def merged(self):
        base = self.base_inputs.model_dump(mode="json", exclude_unset=True) if self.base_inputs else {}
        edits = self.inputs.model_dump(mode="json", exclude_unset=True)
        if "duration" in edits:
            base.pop("end", None)
        if edits.get("departure") == "now":
            for name in ("date", "dates", "start", "end"):
                base.pop(name, None)
        elif ("date" in edits or "dates" in edits) and "departure" not in edits:
            base["departure"] = "specified"
        if "dates" in edits:
            base.pop("date", None)
        if "focus" in edits or "set_id" in edits or "skip_sets" in edits:
            base.pop("set_id", None)
            base.pop("replacements", None)
        if "skip_sets" not in edits and any(name in edits for name in
                                             ("date", "dates", "departure", "duration", "start", "end", "arrive_by", "focus")):
            base.pop("skip_sets", None)
        if "end" in edits:
            base.pop("arrive_by", None)
        return Inputs.model_validate({**base, **edits})


class Alternatives(Preview):
    item_id: str


class Submit(RequestBody):
    card_id: CardId
    submission_id: UUID
    inputs: Inputs = Field(default_factory=Inputs)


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

    def prepare(self, inputs, now, *, ready=False):
        dates = value(self.document, "dates")
        if inputs.dates:
            dates = inputs.dates.model_dump(mode="json")
            self.set("dates", dates)
        default_day = dates["end_date" if inputs.arrive_by else "start_date"] if dates else str(now.date())
        self.day = inputs.date or Date.fromisoformat(default_day)
        if inputs.departure == "now":
            self.day = now.date()
        day = str(self.day)
        if not dates or not dates["start_date"] <= day <= dates["end_date"]:
            if dates and (inputs.dates or dates["start_date"] != dates["end_date"]):
                raise RequirementError(422, "arrange_day_outside_trip")
            dates = {"start_date": day, "end_date": day}
            self.set("dates", dates)
        if inputs.arrive_by and day != dates["end_date"]:
            # The end point is where the trip ends: earlier days end where the night is spent, so a latest arrival set
            # there would be applied to the hotel instead of the station.
            raise RequirementError(422, "arrive_by_last_day_only")
        windows = effective_value(self.document, "day_windows")
        pending = (service.pending_free_periods(service.current_revision(self.session, self.trip))
                   if service.dates_value(self.previous) is None else {})
        card_windows, adopted, _ = pending_periods.resolve(self.document, pending) if pending else (windows, [], [])
        if adopted:
            self.document["day_windows"] = {**self.document["day_windows"], "state": "value", "value": card_windows}
        previous = window_for_day(card_windows, day)
        has_windows = self.previous["day_windows"]["state"] == "value" or bool(adopted)
        is_now = inputs.departure == "now" or (not value(self.previous, "dates") and not inputs.dates
                                                and not inputs.date and inputs.departure != "specified")
        start = clock_minute(previous["start"])
        if is_now and (not has_windows or inputs.departure == "now"):
            start = min(1380, (now.hour * 60 + now.minute + bool(now.second or now.microsecond) + 14) // 15 * 15)
        keep_window = has_windows or ready or dates["start_date"] != dates["end_date"]
        if inputs.start:
            start = clock_minute(inputs.start)
        end = clock_minute(previous["end"]) if keep_window else start + DURATION_MINUTES["2h"]
        if inputs.duration in DURATION_MINUTES:
            end = start + DURATION_MINUTES[inputs.duration]
        if inputs.end or inputs.arrive_by:
            end = clock_minute(inputs.arrive_by or inputs.end)
        edited_window = any((inputs.departure, inputs.start, inputs.end, inputs.arrive_by, inputs.duration))
        if end > 1380 and (edited_window and end != clock_minute(previous["end"]) or not has_windows and not ready):
            end = 1380
            self.notes.append("结束时间已截到 23:00。")
        self.window = {"start": clock(start), "end": clock(end)}
        self.valid_window = start < end
        if not self.valid_window and (inputs.start or inputs.end or inputs.arrive_by) and not (start == end == 1380):
            raise RequirementError(422, "invalid_arrange_window")
        if self.valid_window and (not keep_window or previous != self.window or service.outside_dates(windows["overrides"], dates)):
            overrides = {key: val for key, val in windows["overrides"].items() if dates["start_date"] <= key <= dates["end_date"]}
            if not adopted or not keep_window or previous != self.window:
                overrides[day] = self.window
            self.set("day_windows", {"default": windows["default"], "overrides": overrides})
            if adopted:
                updated, _, _ = pending_periods.resolve(self.document, pending, overrides)
                self.document["day_windows"] = {**self.document["day_windows"], "value": updated}
        for name in ("start_point", "end_point", "transport_modes", "meal_authorizations"):
            if (field := getattr(inputs, name)) is not None and not isinstance(field, str):
                self.set(name, field.model_dump(mode="json"))
        if inputs.end_point == "same" and (start := value(self.document, "start_point")):
            self.set("end_point", start)
        if inputs.arrive_by and not value(self.document, "end_point"):
            raise RequirementError(422, "arrive_by_requires_endpoint")
        party = value(self.document, "party")
        if not party or inputs.party_size is not None and inputs.party_size != party["size"]:
            self.set("party", {"size": inputs.party_size or 1})
        if self.document["budget"]["state"] == "unset" or inputs.budget is not None:
            if isinstance(inputs.budget, fields.Budget):
                self.set("budget", inputs.budget.model_dump(mode="json"), inputs.budget_strength or self.document["budget"]["strength"] or "hard")
            else:
                self.set("budget", None)
