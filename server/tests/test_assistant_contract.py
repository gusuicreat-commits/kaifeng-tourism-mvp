import json

from pydantic import BaseModel, Field
import pytest

from bianliang.assistant.contract import extract_json_object, parse_result
from bianliang.requirements.fields import FIELD_REGISTRY, FieldSpec
from bianliang.workflow.requirement_hints import requirement_hints


@pytest.mark.parametrize("prefix,suffix", [
    ("  ", " \n"), ("```json\n", "\n```"), ("```\n", "\n```"),
    ("说明如下：\n```JSON\n", "\n```\n以上是结果。"), ("说明如下：", "以上是结果。"),
])
def test_extract_wrapped_json(prefix, suffix):
    data = {"answer": {"text": "保留原意", "evidence": []}, "planning_request": False}
    text = prefix + json.dumps(data, ensure_ascii=False) + suffix
    assert extract_json_object(text) == data
    parsed, rejected, raw = parse_result(text)
    assert parsed.answer.text == "保留原意" and not rejected and raw == data


def test_extract_nested_braces_and_escaped_strings():
    data = {"answer": {"text": '字符串 } { \\ " { }，嵌套仍须完整', "evidence": []}}
    assert extract_json_object("前言" + json.dumps(data) + "后文 {不是结果}") == data


def test_extract_first_complete_object_and_prefer_fence():
    assert extract_json_object('{"first":{"nested":1}} {"second":2}') == {"first": {"nested": 1}}
    assert extract_json_object('{"prose":1}\n```json\n{"fenced":2}\n```') == {"fenced": 2}


@pytest.mark.parametrize("text", ["", "no json", '{"unclosed":{}', '{"bad": }',
                                       '```json\n[]\n```', '```json\n{"a":1} {"b":2}\n```'])
def test_invalid_json_stays_invalid(text):
    with pytest.raises(ValueError):
        extract_json_object(text)


def test_format_extraction_does_not_repair_semantics():
    with pytest.raises(ValueError):
        parse_result('```json\n{"planning_request":"false"}\n```')
    parsed, rejected, raw = parse_result({"requirement_changes": [
        {"field": "party", "state": "value", "value": {"size": 2}, "quote": 42},
    ]})
    assert parsed.requirement_changes == []
    assert rejected == [{"kind": "requirement_changes", "index": 0, "reason": "malformed_item",
                         "errors": [{"loc": ["quote"], "type": "string_type"}]}]
    assert "input" not in json.dumps(rejected)


@pytest.mark.parametrize("note", [None, "x", False])
def test_t9_unknown_item_field_is_ignored_only_if_null(note):
    item = {"field": "day_windows", "state": "value", "value": {"default": {"start": "13:00", "end": "21:30"}},
            "strength": None, "quote": "中午一点才出发", "note": note}
    data = {"intents": [{"kind": "requirement_update", "ref": None}], "answer": None,
            "requirement_changes": [item], "interest_changes": [], "groups": [], "questions": [],
            "clarifications": [], "planning_request": False, "arrange_request": None}
    normalized = []
    parsed, rejected, raw = parse_result(data, normalized=normalized)
    assert raw["requirement_changes"][0]["note"] == item["note"]
    assert not normalized
    if note is None:
        assert not rejected
        change, = parsed.requirement_changes
        assert change.field == "day_windows" and change.value == item["value"]
        assert "strength" in change.model_fields_set
    else:
        assert not parsed.requirement_changes
        assert rejected == [{"kind": "requirement_changes", "index": 0, "reason": "malformed_item",
                             "errors": [{"loc": ["note"], "type": "extra_forbidden"}]}]


def test_explicit_replan_wins_over_misplaced_duplicates():
    data = {"replan_request": {"quote": "今天重排", "day_refs": ["today"], "dates": None},
            "planning_request": {"day_refs": ["tomorrow"]},
            "groups": [{"group_key": "adjust", "actions": [{"kind": "replan_request", "request": {"dates": []}}]}]}
    normalized = []
    parsed, rejected, raw = parse_result(data, normalized=normalized)
    assert not rejected and raw == data
    assert not parsed.planning_request and not parsed.groups
    assert parsed.replan_request.day_refs == ["today"] and parsed.replan_request.dates == []
    assert [row["action"] for row in normalized] == ["discarded_duplicate", "discarded_duplicate", "removed_empty", "null_to_empty"]


@pytest.mark.parametrize("payload", [{"unrelated": True}, {"dates": "not-a-list"}, {"dates": [], "quote": None}])
def test_misplaced_replan_normalization_still_rejects_invalid_content(payload):
    with pytest.raises(ValueError):
        parse_result({"planning_request": payload}, user_text="调整今天")


def test_requirement_hint_covers_registry_and_valid_examples():
    lines = requirement_hints().splitlines()
    assert len(lines) == len(FIELD_REGISTRY)
    for line, (name, spec) in zip(lines, FIELD_REGISTRY.items()):
        assert line.startswith(name + "; state=") and "; value=" in line
        states = line.split("; state=", 1)[1].split(";", 1)[0].split("|")
        assert set(states) == {"unset", "value"} | ({"unlimited"} if spec.allow_unlimited else set())
        value = json.loads(line.split("; example=", 1)[1])
        spec.value_model.model_validate(value)
    assert "$defs" not in requirement_hints() and "$ref" not in requirement_hints()


def test_requirement_hint_follows_registered_model(monkeypatch):
    class NewField(BaseModel):
        minimum: int = Field(ge=7)
    monkeypatch.setitem(FIELD_REGISTRY, "new_field", FieldSpec(NewField, allow_unlimited=False))
    line = requirement_hints().splitlines()[-1]
    assert line.startswith("new_field; state=unset|value; value={minimum:integer>=7}")
    assert json.loads(line.split("; example=", 1)[1]) == {"minimum": 7}
