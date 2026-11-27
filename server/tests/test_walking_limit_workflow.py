from uuid import UUID

import pytest

from bianliang.assistant.contract import RequirementChange
from bianliang.requirements.service import ask_question, current_document
from bianliang.workflow.walking_limit import has_concrete_distance, resolve_walking_limit
from bianliang.workspace.models import Trip
from tests.assistant_helpers import req, send
from tests.test_workspace import OWNER


@pytest.mark.parametrize("text", [
    "走三公里左右", "走两千米", "走半公里", "走一个半公里", "走四五公里", "走两点五公里",
    "走 2.5 KM", "走２．５公里", "走500m", "走 600 M", "走七百米", "走2里", "走半里",
])
def test_concrete_walking_distances(text):
    assert has_concrete_distance(text)


@pytest.mark.parametrize("text", [
    "清明上河园里面", "第一里面", "二里头", "走个公里", "三个人", "下午 2 点", "5 月",
    "怀孕五个月", "七十多了", "一岁半", "走一万步", "每天 5000 步", "9 mins", "2 miles",
])
def test_non_distances_not_converted_into_walking_limits(text):
    assert not has_concrete_distance(text)


@pytest.mark.parametrize("cue", ["必须", "最多", "不能超过", "不超过", "顶多", "一定", "硬性"])
def test_walking_hard_cues(cue):
    source = f"每天{cue}走三公里。"
    change = RequirementChange.model_validate(req("walking_limit", {"max_km": 3}, "走三公里"))
    resolved, card = resolve_walking_limit(change, source)
    assert resolved.strength == "hard" and card is None


@pytest.mark.parametrize(("text", "expected"), [
    ("每天走三公里左右就行。", "soft"),
    ("一定要去铁塔，每天走三公里左右就行。", "soft"),
    ("每天不一定要走三公里。", "soft"),
    ("每天最多走三公里。", "hard"),
])
def test_walking_strength_uses_traveler_message_not_only_quote_or_model(client, db_session, text, expected):
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 3}, "走三公里",
                                                         strength="hard" if expected == "soft" else None)]}, text=text)
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    condition = current_document(db_session, trip)["walking_limit"]
    assert (condition["state"], condition["value"], condition["strength"]) == ("value", {"max_km": 3}, expected)
    assert response["questions"] == [] and response["proposals"] == []


def test_vague_walking_change_asks_without_saving_but_pace_is_saved(client, db_session):
    model_result = {
        "requirement_changes": [req("walking_limit", {"max_km": 2}, "走不了太远", strength="hard"),
                                req("pace", "relaxed", "轻松点")],
        "questions": [{"fields": ["walking_limit"], "card": {"title": "走几公里？"}, "reason": "没有具体距离"}],
    }
    text = "走不了太远，行程排轻松点。"
    response, _ = send(client, model_result, text=text)
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    question, = response["questions"]
    assert question["fields"] == ["walking_limit"]
    assert question["card"]["purpose"] == "walking_limit"
    assert [row["label"] for row in question["card"]["options"]] == ["2 公里", "3 公里", "5 公里", "不限"]
    assert {row["kind"] for row in response["applied"]} == {"requirement", "question"}
    assert [row["field"] for row in response["applied"] if row["kind"] == "requirement"] == ["pace"]
    document = current_document(db_session, trip)
    assert document["walking_limit"]["state"] == "unset" and document["pace"]["value"] == "relaxed"
    assert response["proposals"] == [] and response["rejected"] == []
    assert {"kind": "question", "text": "你提到‘走不了太远’，每天大概走多少合适？"} in response["outcome_lines"]

    again, _ = send(client, model_result, text=text, trip=trip.trip_id, conversation=response["conversation_id"])
    assert [row["question_id"] for row in again["questions"]] == [question["question_id"]]
    assert not any(row["kind"] == "question" for row in again["applied"])


@pytest.mark.parametrize("km", [2, 3, 5, None])
def test_walking_card_saves_soft_distance_or_unlimited(client, db_session, km):
    quote = "同行有个朋友坐轮椅"
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 2}, quote)]}, text=f"{quote}。")
    question, = response["questions"]
    label = f"{km} 公里" if km else "不限"
    option = next(option for option in question["card"]["options"] if option["label"] == label)
    answer = {"field": "walking_limit", **{key: option[key] for key in ("state", "value", "strength")}}
    if km:
        answer["strength"] = "hard"
    saved = client.post(f"/api/v2/questions/{question['question_id']}/answers", headers=OWNER, json={
        "expected_revision": response["versions"]["requirement_revision"], "answers": [answer],
    })
    assert saved.status_code == 200, saved.text
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    condition = current_document(db_session, trip)["walking_limit"]
    assert (condition["state"], condition["value"], condition["strength"]) == (
        ("value", {"max_km": km}, "soft") if km else ("unlimited", None, None))
    assert condition["provenance"] == {"channel": "card", "question_id": question["question_id"]}


def test_already_open_group_card_covers_walking_limit_without_duplication(client, db_session, s3_trip):
    trip_id = UUID(s3_trip["trip_id"])
    fields = ["walking_limit", "rest"]
    pending = ask_question(db_session, trip_id, fields, {"title": "补充步行和休息"})
    db_session.commit()
    quote = "走不了太远"
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 2}, quote)]}, text=quote, trip=trip_id)
    question, = response["questions"]
    assert question["question_id"] == str(pending.question_id) and question["fields"] == fields
    assert question["card"]["walking_limit_quote"] == quote
    assert response["applied"] == []
