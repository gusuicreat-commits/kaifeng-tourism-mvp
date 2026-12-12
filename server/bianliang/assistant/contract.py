import json
import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from bianliang.calendar_types import CalendarDate, ClockTime, EndTime
from bianliang.planner.contract import StayExtension
from bianliang.time_words import PERIOD_WINDOWS


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Intent(Contract):
    kind: Literal["question", "requirement_update", "interest_change", "planning_request", "feedback", "smalltalk"]
    ref: str | None = None


class Answer(Contract):
    text: str
    basis: Literal["tools", "none"] = "tools"
    evidence: list[Annotated[int, Field(strict=True, ge=0)]] = Field(default_factory=list)


class BudgetPartQuotes(Contract):
    per: str | None = None
    period: str | None = None
    mode: str | None = Field(default=None, description="Current-message excerpt such as 总共, 一共, 总预算 or 还剩")
    amount: str | None = None


class RequirementChange(Contract):
    field: str
    state: Literal["unset", "unlimited", "value"]
    value: Any = None
    strength: Literal["hard", "soft"] | None = None
    quote: str = Field(min_length=1)
    part_quotes: BudgetPartQuotes | None = Field(default=None, description="Budget scope evidence copied from the current user message")

    @model_validator(mode="after")
    def crowd_without_preference_is_unlimited(self):
        # “既不避开人多也不避开排队”就是不限；按不限保存，避免显示成“无偏好（偏好）”。
        if (self.field == "crowd_preferences" and self.state == "value" and isinstance(self.value, dict)
                and self.value.get("avoid_crowds") is False and self.value.get("avoid_queues") is False):
            self.state, self.value, self.strength = "unlimited", None, None
        return self


class InterestTiming(Contract):
    quote: str = Field(min_length=1)
    date_quote: Annotated[str, Field(min_length=1)] | None = None
    period: Annotated[str, Field(pattern=f"^(?:{'|'.join(PERIOD_WINDOWS)})$")] | None = None
    clock: ClockTime | None = None

    @model_validator(mode="after")
    def has_timing_component(self):
        if not (self.date_quote or self.period or self.clock):
            raise ValueError("missing_timing_component")
        return self


class InterestChange(Contract):
    action: Literal["add", "change_priority", "adopt_backup", "remove"]
    item_id: str
    priority: Literal["must", "want", "backup"] | None = None
    rank: int | None = Field(default=None, ge=1, strict=True)
    quote: str = Field(min_length=1)
    timing: InterestTiming | None = None

    @model_validator(mode="after")
    def timing_for_non_removal(self):
        if self.action == "remove" and self.timing is not None:
            raise ValueError("timing_not_allowed")
        return self


class ActionRef(Contract):
    kind: Literal["requirement_changes", "interest_changes"]
    index: int = Field(ge=0, strict=True)


class Premise(Contract):
    kind: Literal["session_exists"]
    item_id: str
    date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    window_start: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    window_end: str = Field(pattern=r"^(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00)$")

    @model_validator(mode="after")
    def valid_window(self):
        date.fromisoformat(self.date)
        if self.window_end <= self.window_start:
            raise ValueError("invalid_window")
        return self


class Group(Contract):
    group_key: str
    premise: Premise
    actions: list[ActionRef] = Field(min_length=1)


class Card(Contract):
    title: str
    options: list[Any] | None = None


class QuestionRequest(Contract):
    fields: list[str] = Field(min_length=1)
    card: Card
    reason: str


class Clarification(Contract):
    about: str
    text: str


class ReplanRequest(Contract):
    dates: list[str] = Field(default_factory=list, max_length=3)
    day_refs: list[Annotated[str, Field(pattern=r"^(today|tomorrow|day:[1-3])$")]] = Field(default_factory=list, max_length=3)
    stay_extension: StayExtension | None = None
    walking: Literal["reduce"] | None = None
    quote: str = Field(min_length=1)

    @field_validator("dates", "day_refs", mode="before")
    @classmethod
    def empty_date_scope(cls, value):
        return [] if value is None else value

    @model_validator(mode="after")
    def single_date_source(self):
        if self.dates and self.day_refs:
            raise ValueError("choose_dates_or_day_refs")
        return self


class CoverageExceptionRequest(Contract):
    group: Literal["play", "eat"]
    source_job_id: str
    quote: str = Field(min_length=1)


class TravelerNoteInput(Contract):
    text: str
    quote: str


class TravelerNoteRemoval(Contract):
    note_id: str
    quote: str


class ArrangeRequest(Contract):
    model_config = ConfigDict(extra="ignore")

    date_quote: str | None = None
    day_ref: Annotated[str, Field(pattern=r"^(today|tomorrow|day:[1-3])$")] | None = None
    date: CalendarDate | None = None
    period: Literal["morning", "afternoon", "evening", "day"] | None = None
    duration: Literal["2h", "half_day"] | None = None
    start: ClockTime | None = None
    end: EndTime | None = None
    now: bool | None = False
    quote: str | None = None

    @field_validator("*", mode="wrap")
    @classmethod
    def keep_valid_fields(cls, value, handler):
        try:
            return handler(value)
        except ValidationError:
            return None


class AgentResult(Contract):
    intents: list[Intent] = Field(default_factory=list)
    answer: Answer | None = None
    requirement_changes: list[RequirementChange] = Field(default_factory=list)
    interest_changes: list[InterestChange] = Field(default_factory=list)
    groups: list[Group] = Field(default_factory=list)
    questions: list[QuestionRequest] = Field(default_factory=list)
    clarifications: list[Clarification] = Field(default_factory=list)
    planning_request: bool = False
    arrange_request: ArrangeRequest | None = None
    replan_request: ReplanRequest | None = None
    coverage_exception: CoverageExceptionRequest | None = None
    traveler_notes: list[TravelerNoteInput] = Field(default_factory=list)
    traveler_note_removals: list[TravelerNoteRemoval] = Field(default_factory=list)

    @field_validator("arrange_request", mode="before")
    @classmethod
    def optional_arrange_object(cls, value):
        return value if isinstance(value, (dict, ArrangeRequest)) else None


ITEM_TYPES = {"intents": Intent, "requirement_changes": RequirementChange, "interest_changes": InterestChange,
              "groups": Group, "questions": QuestionRequest, "clarifications": Clarification,
              "traveler_notes": TravelerNoteInput, "traveler_note_removals": TravelerNoteRemoval}


def extract_json_object(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json\b)?\s*(.*?)```", text, re.IGNORECASE | re.DOTALL)
    if fence:
        fragment = fence.group(1).strip()
    else:
        start = text.find("{")
        if start < 0:
            raise ValueError("result_must_be_object")
        depth, in_string, escaped = 0, False, False
        for end in range(start, len(text)):
            char = text[end]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    fragment = text[start:end + 1]
                    break
        else:
            raise ValueError("incomplete_json_object")
    data = json.loads(fragment)
    if not isinstance(data, dict):
        raise ValueError("result_must_be_object")
    return data


def normalize_replan(data, user_text, normalized):
    def promote(request, source, **position):
        adopted = data.get("replan_request") is None
        if adopted:
            data["replan_request"] = request
        normalized.append({"source": source, "action": "promoted" if adopted else "discarded_duplicate", **position})

    misplaced = data.get("planning_request")
    if isinstance(misplaced, dict) and misplaced.keys() & ReplanRequest.model_fields.keys():
        promote(misplaced, "planning_request")
        data["planning_request"] = False
    groups = data.get("groups", [])
    if isinstance(groups, list):
        groups = list(groups)
        data["groups"] = groups
        for index, group in enumerate(groups):
            if not isinstance(group, dict) or not isinstance(group.get("actions"), list):
                continue
            kept = []
            for action_index, action in enumerate(group["actions"]):
                if (isinstance(action, dict) and action.get("kind") == "replan_request"
                        and isinstance(action.get("request"), dict)):
                    promote(action["request"], "groups.actions", group_index=index, action_index=action_index)
                else:
                    kept.append(action)
            if len(kept) != len(group["actions"]):
                groups[index] = {**group, "actions": kept} if kept else None
                if not kept:
                    normalized.append({"source": "groups", "action": "removed_empty", "group_index": index})
    request = data.get("replan_request")
    if isinstance(request, dict):
        data["replan_request"] = normalize_replan_request(request, user_text, normalized)


def normalize_replan_request(request, user_text, normalized):
    request = dict(request)
    empty_fields = [field for field in ("dates", "day_refs") if field in request and request[field] is None]
    if empty_fields:
        request.update({field: [] for field in empty_fields})
        normalized.append({"source": "replan_request", "action": "null_to_empty", "fields": empty_fields})
    if user_text and "quote" not in request:
        request["quote"] = user_text
        normalized.append({"source": "replan_request", "action": "filled_quote"})
    extension = request.get("stay_extension")
    if not isinstance(extension, dict):
        return request
    extension = dict(extension)
    request["stay_extension"] = extension
    source = "replan_request.stay_extension"
    quote = request.get("quote")
    if extension.get("quote", "") == "" and isinstance(quote, str) and quote:
        extension["quote"] = quote
        normalized.append({"source": source, "action": "filled_quote"})
    minutes = extension.get("minutes")
    if isinstance(minutes, str) and minutes.isdecimal():
        try:
            extension["minutes"] = int(minutes)
        except ValueError:
            pass
        else:
            normalized.append({"source": source, "action": "minutes_to_int"})
    return request


def parse_interest_timing(raw, change, rejected):
    def reject(reason):
        rejected.append({"kind": "interest_timing", "item_id": change.item_id, "reason": reason})

    if change.action == "remove":
        reject("timing_not_allowed")
        return
    if not isinstance(raw, dict):
        reject("malformed_timing")
        return
    timing = {key: value for key, value in raw.items() if value is not None}
    try:
        change.timing = InterestTiming.model_validate(timing)
    except ValidationError as error:
        components = {"date_quote": "invalid_date_quote", "period": "invalid_period", "clock": "invalid_clock"}
        locations = [entry["loc"] for entry in error.errors()]
        if any(len(loc) != 1 or loc[0] not in components for loc in locations):
            reject("malformed_timing")
            return
        for (field,) in locations:
            reject(components[field])
            timing.pop(field)
        if timing.keys() & components.keys():
            change.timing = InterestTiming.model_validate(timing)


def parse_result(raw: Any, *, user_text=None, normalized=None) -> tuple[AgentResult, list[dict], dict]:
    data = extract_json_object(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        raise ValueError("result_must_be_object")
    cleaned, rejected, indexes = dict(data), [], {}
    notes = normalized if normalized is not None else []
    normalize_replan(cleaned, user_text, notes)
    removed_groups = {entry["group_index"] for entry in notes if entry["action"] == "removed_empty"}
    for name, model in ITEM_TYPES.items():
        values = cleaned.get(name, [])
        indexes[name] = {}
        if not isinstance(values, list):
            if model in (TravelerNoteInput, TravelerNoteRemoval):
                cleaned[name] = []
                if values is not None:
                    rejected.append({"kind": name, "reason": "malformed_list"})
            continue
        cleaned[name] = []
        for index, item in enumerate(values):
            if name == "groups" and index in removed_groups:
                continue
            timing = None
            if isinstance(item, dict):
                item = {key: value for key, value in item.items() if value is not None or key in model.model_fields}
                if model is InterestChange:
                    timing = item.pop("timing", None)
            try:
                parsed = model.model_validate(item)
            except ValidationError as error:
                errors = [{"loc": list(entry["loc"]), "type": entry["type"]}
                          for entry in error.errors(include_input=False, include_context=False, include_url=False)]
                rejected.append({"kind": name, "index": index, "reason": "malformed_item", "errors": errors})
            else:
                if timing is not None:
                    parse_interest_timing(timing, parsed, rejected)
                indexes[name][index] = len(cleaned[name])
                cleaned[name].append(parsed)
    # Keep references in the original index space even when an earlier item was discarded.
    groups = cleaned["groups"]
    for group in groups if isinstance(groups, list) else ():
        for ref in group.actions:
            ref.index = indexes[ref.kind].get(ref.index, -1)
    return AgentResult.model_validate(cleaned), rejected, data
