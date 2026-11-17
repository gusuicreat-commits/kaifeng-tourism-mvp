import json
import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from bianliang.planner.contract import StayExtension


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


class InterestChange(Contract):
    action: Literal["add", "change_priority", "adopt_backup", "remove"]
    item_id: str
    priority: Literal["must", "want", "backup"] | None = None
    rank: int | None = Field(default=None, ge=1, strict=True)
    quote: str = Field(min_length=1)


class ActionRef(Contract):
    kind: Literal["requirement_changes", "interest_changes"]
    index: int = Field(ge=0, strict=True)


class Premise(Contract):
    kind: Literal["session_exists"]
    item_id: str
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    window_start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    window_end: str = Field(pattern=r"^(?:(?:[01]\d|2[0-3]):[0-5]\d|24:00)$")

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

    @model_validator(mode="after")
    def single_date_source(self):
        if self.dates and self.day_refs:
            raise ValueError("choose_dates_or_day_refs")
        return self


class CoverageExceptionRequest(Contract):
    group: Literal["play", "eat"]
    source_job_id: str
    quote: str = Field(min_length=1)


class AgentResult(Contract):
    intents: list[Intent] = Field(default_factory=list)
    answer: Answer | None = None
    requirement_changes: list[RequirementChange] = Field(default_factory=list)
    interest_changes: list[InterestChange] = Field(default_factory=list)
    groups: list[Group] = Field(default_factory=list)
    questions: list[QuestionRequest] = Field(default_factory=list)
    clarifications: list[Clarification] = Field(default_factory=list)
    planning_request: bool = False
    replan_request: ReplanRequest | None = None
    coverage_exception: CoverageExceptionRequest | None = None


ITEM_TYPES = {"intents": Intent, "requirement_changes": RequirementChange, "interest_changes": InterestChange,
              "groups": Group, "questions": QuestionRequest, "clarifications": Clarification}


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


def parse_result(raw: Any) -> tuple[AgentResult, list[dict], dict]:
    data = extract_json_object(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        raise ValueError("result_must_be_object")
    cleaned, rejected, indexes = dict(data), [], {}
    for name, model in ITEM_TYPES.items():
        values = data.get(name, [])
        if not isinstance(values, list):
            raise ValueError("result_list_required")
        cleaned[name], indexes[name] = [], {}
        for index, item in enumerate(values):
            try:
                parsed = model.model_validate(item)
            except ValidationError as error:
                errors = [{"loc": list(entry["loc"]), "type": entry["type"]}
                          for entry in error.errors(include_input=False, include_context=False, include_url=False)]
                rejected.append({"kind": name, "index": index, "reason": "malformed_item", "errors": errors})
            else:
                indexes[name][index] = len(cleaned[name])
                cleaned[name].append(parsed)
    # Keep references in the original index space even when an earlier item was discarded.
    for group in cleaned["groups"]:
        for ref in group.actions:
            ref.index = indexes[ref.kind].get(ref.index, -1)
    return AgentResult.model_validate(cleaned), rejected, data
