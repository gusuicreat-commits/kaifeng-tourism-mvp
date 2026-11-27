from hashlib import sha256
from uuid import UUID

import pytest

from bianliang.assistant.client import ModelReply, ToolCall
from bianliang.assistant.contract import AgentResult
from bianliang.content.models import CatalogItem
from bianliang.workflow.basket_notes import involved_items
from bianliang.workflow.models import AgentTurn
from bianliang.workflow.state import version_refs
from bianliang.workspace import schemas, service as workspace
from tests.assistant_helpers import interest, req, send
from tests.test_workspace import OWNER


OWNER_REF = OWNER["X-BL-Owner"]
PAGODA = "place:iron"
NOTE = "想陪爸爸照着老照片复拍"
REMINDER = f"你在素材篮给「铁塔景区」写过：{NOTE}。"


def add_note(session, trip, item_id, note, **preferences):
    workspace.put_item(session, trip.trip_id, OWNER_REF, item_id,
                       schemas.BasketItemWrite(expected_revision=trip.basket_revision, note=note, **preferences))


def place(catalog, identity, title, *, aliases=()):
    catalog.place(identity).aliases = list(aliases)
    catalog.session.get(CatalogItem, f"place:{identity}").title = title


@pytest.fixture
def note_trip(db_session, planning_catalog):
    place(planning_catalog, "iron", "铁塔景区", aliases=("开封铁塔", "祐国寺塔"))
    place(planning_catalog, "court", "开封府")
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    add_note(db_session, trip, PAGODA, NOTE)
    add_note(db_session, trip, "place:court", None)
    workspace.confirm_interests(db_session, trip.trip_id, OWNER_REF, trip.basket_revision)
    db_session.commit()
    return trip


def answer(text):
    return {"intents": [{"kind": "question"}], "answer": {"text": text, "basis": "none"}}


def audit(session, response):
    return session.get(AgentTurn, UUID(response["turn_id"])).applied.get("basket_note_reminders", [])


@pytest.mark.parametrize(("result", "reason"), [
    ({"interest_changes": [interest("remove", PAGODA, "删掉它")]}, "interest_changes.item_id"),
    ({"requirement_changes": [req("visit_durations", {PAGODA: {"minutes": 60}}, "一小时")]},
     "requirement_changes.visit_durations"),
    ({"requirement_changes": [req("session_preferences", {PAGODA: {}}, "下午")]},
     "requirement_changes.session_preferences"),
    ({"requirement_changes": [req("day_assignments", {PAGODA: "2026-12-01"}, "第一天")]},
     "requirement_changes.day_assignments"),
    ({"groups": [{"group_key": "swap", "premise": {"kind": "session_exists", "item_id": PAGODA,
        "date": "2026-12-01", "window_start": "13:00", "window_end": "14:00"},
        "actions": [{"kind": "interest_changes", "index": 0}]}]}, "groups.premise.item_id"),
])
def test_model_output_item_references(result, reason):
    assert involved_items(AgentResult.model_validate(result), []) == {PAGODA: [reason]}


def test_reminder_survives_removal_by_current_turn(client, db_session, note_trip):
    response, _ = send(client, {"interest_changes": [interest("remove", PAGODA, "删掉它")]},
                       trip=note_trip.trip_id, text="删掉它")
    assert response["applied"][0]["action"] == "remove"
    assert response["display_text"].endswith(REMINDER)
    assert audit(db_session, response)[0]["reasons"] == ["interest_changes.item_id"]
    next_response, _ = send(client, answer("停留时间还要核对。"), script=[
        ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": PAGODA})]), answer("停留时间还要核对。")],
        text="铁塔待多久？", conversation=response["conversation_id"])
    assert REMINDER not in next_response["display_text"] and not audit(db_session, next_response)


def test_tool_item_reminder_is_visible_and_audited_without_changes(client, db_session, note_trip):
    before = version_refs(note_trip)
    response, _ = send(client, script=[ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": PAGODA})]),
                       answer("停留时间还要核对。")], trip=note_trip.trip_id, text="这里要待多久？", event="note-tool")
    assert response["visible_answer"] == "停留时间还要核对。"
    assert response["outcome_lines"][-1]["text"] == REMINDER
    assert response["display_text"].endswith(REMINDER)
    assert audit(db_session, response) == [{"item_id": PAGODA, "reasons": ["tool:catalog_detail"],
                                           "note_digest": sha256(NOTE.encode()).hexdigest()}]
    assert response["versions"] == before and not response["applied"]
    history = client.get(f"/api/v2/assistant/conversations/{response['conversation_id']}", headers=OWNER).json()
    assert history["messages"][-1]["outcome_lines"] == response["outcome_lines"]
    assert history["messages"][-1]["content"] == response["display_text"]
    replay, model = send(client, conversation=response["conversation_id"], event="note-tool")
    assert replay == response and not model.calls


@pytest.mark.parametrize(("text", "matched"), [
    ("铁塔待多久？", True), ("开封铁塔待多久？", True), ("祐国寺塔待多久？", True),
    ("开封府几点开门？", False), ("开封适合玩多久？", False),
    ("开封铁塔博物馆几点开门？", False),
])
def test_name_matching_uses_specific_catalog_names(client, db_session, planning_catalog, note_trip, text, matched):
    place(planning_catalog, "city", "开封景区")
    place(planning_catalog, "museum", "开封铁塔博物馆")
    add_note(db_session, note_trip, "place:city", "考虑带望远镜")
    db_session.commit()
    response, _ = send(client, answer("具体时间还要核对。"), trip=note_trip.trip_id, text=text)
    assert (REMINDER in response["display_text"]) is matched
    assert [(entry["item_id"], entry["reasons"]) for entry in audit(db_session, response)] == (
        [(PAGODA, ["message_name"])] if matched else [])


def test_same_conversation_dedupes_original_note_and_changed_note_can_remind(client, db_session, note_trip):
    message = "铁塔待多久？"
    output = answer("建议预留一小时。")
    first, _ = send(client, output, trip=note_trip.trip_id, text=message)
    second, _ = send(client, output, conversation=first["conversation_id"], text=message)
    assert first["display_text"].endswith(REMINDER)
    assert REMINDER not in second["display_text"] and not audit(db_session, second)
    other, _ = send(client, output, trip=note_trip.trip_id, text=message)
    assert other["display_text"].endswith(REMINDER)
    db_session.refresh(note_trip)
    add_note(db_session, note_trip, PAGODA, "把旧底片带上！")
    db_session.commit()
    changed, _ = send(client, output, conversation=first["conversation_id"], text=message)
    assert changed["display_text"].endswith("你在素材篮给「铁塔景区」写过：把旧底片带上！")
    assert audit(db_session, changed)[0]["note_digest"] != audit(db_session, first)[0]["note_digest"]


@pytest.mark.parametrize(("output", "visible"), [
    (answer("记得给复拍预留时间。"), True),
    ({**answer("记得给复拍预留时间。"), "intents": [{"kind": "requirement_update"}]}, False),
    (answer("铁塔景区也可以提前安排拍照时间。"), False),
])
def test_only_visible_note_fragment_suppresses_reminder(client, db_session, note_trip, output, visible):
    response, _ = send(client, output, trip=note_trip.trip_id, text="铁塔待多久？")
    assert (REMINDER not in response["display_text"]) is visible
    assert bool(audit(db_session, response)) is not visible


def test_at_most_two_reminders_follow_basket_order_and_third_can_follow_later(client, db_session, planning_catalog, note_trip):
    place(planning_catalog, "wall", "旧城墙")
    add_note(db_session, note_trip, "place:court", "想找碑记拓印")
    add_note(db_session, note_trip, "place:wall", "留时间看日落", rank=1)
    add_note(db_session, note_trip, PAGODA, NOTE, priority="must")
    db_session.commit()
    before = version_refs(note_trip)
    message = "旧城墙、开封府、铁塔怎么走？"
    output = answer("路线还要核对。")
    first, _ = send(client, output, trip=note_trip.trip_id, text=message)
    second, _ = send(client, output, conversation=first["conversation_id"], text=message)
    assert [entry["item_id"] for entry in audit(db_session, first)] == [PAGODA, "place:wall"]
    assert [entry["item_id"] for entry in audit(db_session, second)] == ["place:court"]
    assert first["versions"] == second["versions"] == before
    assert first["applied"] == second["applied"] == []
