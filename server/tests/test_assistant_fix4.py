import asyncio
from datetime import UTC
import json
from uuid import UUID

import pytest
from sqlalchemy import func, select

from bianliang.assistant.client import ModelReply, ToolCall
from bianliang.assistant.tools import ReadTools, tool_schemas
from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion
from bianliang.requirements import service as requirements
from bianliang.workflow.grounding import grounded_items
from bianliang.workflow.models import AgentTurn
from bianliang.workspace import schemas, service as workspace
from bianliang.workspace.models import Trip
from tests.assistant_helpers import interest, req, send
from tests.itinerary_helpers import confirm, generate, s6_candidate
from tests.planning_helpers import DAY, at
from tests.s3_helpers import change
from tests.test_assistant_workflow import trip_with_interests
from tests.test_workspace import OWNER

OWNER_REF = OWNER["X-BL-Owner"]
NOTICE = "这条消息没有确认任何内容。确认方案请点「确认这个方案」；接受提议请点对应按钮。"
BUDGET = {"amount_minor": 50000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total"}


def search(q):
    return ModelReply(tool_calls=[ToolCall("catalog_search", {"q": q})])


@pytest.mark.parametrize("text", ["增加另一个目标", "甲乙丙丁"])
def test_real_but_ungrounded_id_is_repaired_then_rejected(client, db_session, planning_catalog, text):
    raw = {"interest_changes": [interest(item="place:otherpark", quote=text)],
           "requirement_changes": [req("party", {"size": 3}, text)]}
    response, model = send(client, raw, text=text)
    assert len(model.calls) == 2 and model.calls[1]["tools"]
    assert db_session.get(AgentTurn, UUID(response["turn_id"])).model_calls[1]["purpose"] == "prevalidate"
    correction = model.calls[1]["messages"][-1]["content"]
    assert "请先用 catalog_search 查到该对象的真实 ID" in correction
    assert json.loads(correction.split("问题清单：", 1)[1]) == [
        {"kind": "interest_changes", "index": 0, "reason": "item_not_grounded"}]
    assert response["proposals"] == []
    assert response["rejected"] == [{"kind": "interest_changes", "index": 0, "reason": "item_not_grounded"}]
    assert response["applied"][0]["field"] == "party"
    assert workspace.trip_view(db_session, db_session.get(Trip, UUID(response["trip_id"]))).basket.play.want == []


@pytest.mark.parametrize("repair_first", [False, True])
def test_current_tool_result_grounds_id_even_during_repair(client, db_session, planning_catalog, repair_first):
    raw = {"interest_changes": [interest(item="place:otherpark")]}
    response, model = send(client, script=([raw] if repair_first else []) + [search("otherpark"), raw], text="加进去")
    assert len(model.calls) == 2 + int(repair_first)
    assert not response["rejected"] and not response["proposals"]
    assert response["applied"][0]["item_id"] == "place:otherpark"
    turn = db_session.get(AgentTurn, UUID(response["turn_id"]))
    assert bool(turn.usage.get("corrections")) == repair_first


def test_unconfirmed_basket_and_page_objects_ground_ids(client, db_session, planning_catalog):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:otherpark", schemas.BasketItemWrite(expected_revision=0))
    db_session.commit()
    response, model = send(client, {"interest_changes": [interest("change_priority", "place:otherpark", priority="must")]},
                           text="加进去", trip=trip.trip_id)
    assert len(model.calls) == 1 and not response["rejected"] and response["versions"]["interest_snapshot_id"]
    context = json.loads(model.calls[0]["messages"][1]["content"])
    assert context["basket"][0]["item_id"] == "place:otherpark"
    response, model = send(client, {"interest_changes": [interest(item="food:cake")]}, text="加进去",
                           page_context={"route": "/food/cake", "item_id": "food:cake"})
    assert len(model.calls) == 1 and response["applied"][0]["item_id"] == "food:cake"


@pytest.mark.parametrize("root", ["interest_snapshot", "basket", "page_context", "questions", "candidate", "formal"])
def test_only_structured_context_objects_are_grounding_sources(root):
    value = {"item_id": "program:known"}
    context = {root: [value] if root in ("basket", "questions") else {"activities": [value]},
               "recent_messages": [{"content": "program:invented", "item_id": "program:invented"}],
               "current_message": "program:invented"}
    assert grounded_items(context, []) == {"program:known"}


def test_tool_arguments_and_empty_search_do_not_ground_ids(client, db_session, planning_catalog):
    raw = {"interest_changes": [interest(item="place:otherpark")]}
    response, model = send(client, script=[search("place:otherpark"), raw, raw], text="加进去")
    assert len(model.calls) == 3 and not response["proposals"]
    assert response["rejected"][0]["reason"] == "item_not_grounded"
    receipts = [{"status": "invalid_args", "result": {"data": {"item_id": "place:otherpark"}}}]
    assert grounded_items({}, receipts) == set()


@pytest.mark.parametrize("target", ["premise", "preference"])
def test_group_premise_and_session_preference_require_grounding(client, db_session, planning_catalog, target):
    trip = trip_with_interests(db_session, [("program:show1", "want")])
    raw = {"requirement_changes": [req("party", {"size": 3}, "调整")], "groups": []}
    if target == "premise":
        raw["groups"] = [{"group_key": "conditional", "premise": {"kind": "session_exists", "item_id": "program:show2",
            "date": str(DAY), "window_start": "10:00", "window_end": "18:00"},
            "actions": [{"kind": "requirement_changes", "index": 0}]}]
    else:
        raw["requirement_changes"].append(req("session_preferences", {
            "program:show1": {"window": {"start": "09:00", "end": "12:00"}},
            "program:show2": {"window": {"start": "10:00", "end": "12:00"}}}, "调整"))
    response, model = send(client, raw, text="调整", trip=trip.trip_id)
    assert len(model.calls) == 2 and not response["proposals"]
    assert any(row["reason"] == "item_not_grounded" for row in response["rejected"])
    document = requirements.current_document(db_session, trip)
    assert document["session_preferences"]["state"] == "unset"
    assert document["party"]["state"] == ("unset" if target == "premise" else "value")
    fixed, _ = send(client, script=[search("show2"), raw], text="调整", trip=trip.trip_id)
    assert fixed["rejected"] == []
    assert bool(fixed["proposals"]) == (target == "premise")


@pytest.mark.parametrize("formal", [False, True])
def test_candidate_and_formal_summaries_preserve_activity_ids(client, s6_candidate, formal):
    if formal:
        confirm(client, s6_candidate)
    _, model = send(client, {}, trip=s6_candidate.trip_id)
    context = json.loads(model.calls[0]["messages"][1]["content"])
    summary = context["formal" if formal else "candidate"]
    expected = {row["item_id"] for row in s6_candidate.day["activities"] if row["item_id"]}
    assert {row["item_id"] for row in summary["activities"] if row["item_id"]} == expected
    assert expected <= grounded_items({"formal" if formal else "candidate": summary}, [])


def query_sessions(session, item="place:park", **window):
    return asyncio.run(ReadTools(session, OWNER_REF, None, ["sessions_on_date"])(
        "sessions_on_date", {"item_id": item, "date": str(DAY), **window}))


@pytest.mark.parametrize("item", ["place:park", "program:show1"])
def test_sessions_window_uses_local_start_and_half_open_bounds(db_session, planning_catalog, item):
    planning_catalog.show_session("show1", "12:00", "12:30")
    planning_catalog.show_session("show1", "18:00", "18:30")
    late = planning_catalog.show_session("show1", "23:59", None)
    late.starts_at = at("23:59").astimezone(UTC)
    db_session.flush()
    data = query_sessions(db_session, item, window_start="12:00", window_end="18:00")["data"]
    if item.startswith("place"):
        assert data["items"] == [{"item_id": "program:show1", "title": "show1", "starts": ["12:00"], "ends_known": True, "schedule_basis": "dated"}]
        assert data["total_sessions"] == 1 and data["period_counts"] == {"morning": 0, "afternoon": 1, "evening": 0}
    else:
        assert [row["starts_at"][11:16] for row in data["items"]] == ["12:00"]
    evening = query_sessions(db_session, item, window_start="18:00", window_end="24:00")["data"]
    if item.startswith("place"):
        assert evening["items"][0]["starts"] == ["18:00", "23:59"] and not evening["items"][0]["ends_known"]
    else:
        assert [row["starts_at"][11:16] for row in evening["items"]] == ["18:00", "23:59"]


def test_period_counts_include_all_sessions_before_truncating_programs(db_session, planning_catalog):
    for clock in ("11:59", "12:00", "17:59", "18:00", "19:30"):
        planning_catalog.show_session("show1", clock, None)
    for index in range(26):
        planning_catalog.program(f"extra-{index:02}", start=f"{7 + index // 60:02}:{index % 60:02}", end="08:00")
    data = query_sessions(db_session)["data"]
    assert data["truncated"] and len(data["items"]) == 25
    assert data["total_sessions"] == 33 and data["period_counts"] == {"morning": 29, "afternoon": 2, "evening": 2}
    assert data["hint"] == "请用 window_start / window_end 缩小时段"
    assert [row["item_id"] for row in data["items"]] == [f"program:extra-{index:02}" for index in range(25)]
    narrowed = query_sessions(db_session, window_start="18:00", window_end="24:00")["data"]
    assert not narrowed["truncated"] and narrowed["total_sessions"] == 2
    assert narrowed["items"] == [{"item_id": "program:show1", "title": "show1", "starts": ["18:00", "19:30"], "ends_known": False, "schedule_basis": "dated"}]


def test_empty_window_is_distinct_from_missing_date_and_one_sided_window_works(db_session, planning_catalog):
    morning = query_sessions(db_session, window_end="11:00")
    assert morning["data"]["items"][0]["starts"] == ["10:00"] and morning["data"]["total_sessions"] == 1
    empty = query_sessions(db_session, window_start="18:00")
    assert empty["status"] == "empty" and empty["gaps"] == [{"reason": "no_sessions_in_window"}]
    assert empty["data"]["nearest_known_dates"] == [str(DAY)]


@pytest.mark.parametrize("window", [{"window_start": "24:00"}, {"window_end": "24:01"},
                                    {"window_start": "18:00", "window_end": "12:00"},
                                    {"window_start": "12:00", "window_end": "12:00"}])
def test_invalid_session_windows_are_rejected(db_session, planning_catalog, window):
    assert query_sessions(db_session, **window)["status"] == "invalid_args"


@pytest.mark.parametrize("pending", ["candidate", "proposal", "neither"])
@pytest.mark.parametrize("intent", ["feedback", "smalltalk"])
def test_agreement_has_no_confirmation_effect_and_returns_buttons(client, db_session, planning_sessions, s6_candidate, pending, intent):
    trip = db_session.get(Trip, s6_candidate.trip_id)
    confirm(client, s6_candidate)
    if pending == "candidate":
        generate(planning_sessions, trip_id=trip.trip_id)
    elif pending == "proposal":
        requirements.apply_changes(db_session, trip, trip.requirement_revision,
                                   [change("walking_limit", {"max_km": 3}, strength="hard")])
        db_session.commit()
        response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 5}, "最多五公里")]},
                           text="最多五公里", trip=trip.trip_id)
        assert response["proposals"][0]["kind"] == "relax_requirement"
    before = trip.current_itinerary_version_id, trip.requirement_revision, trip.basket_revision
    count = db_session.scalar(select(func.count()).select_from(ConfirmationReceipt))
    response, _ = send(client, {"intents": [{"kind": intent}], "answer": {"text": "好的，已确认当前行程。", "basis": "none"}},
                       text="可以，就这样", trip=trip.trip_id)
    notice = {"kind": "confirmation_required", "text": NOTICE}
    assert notice in response["outcome_lines"]
    assert (response["answer"] is not None) == (intent == "smalltalk")
    assert {row["kind"] for row in response["confirmation_buttons"]} == ({pending} if pending != "neither" else set())
    assert response["applied"] == []
    assert before == (trip.current_itinerary_version_id, trip.requirement_revision, trip.basket_revision)
    assert db_session.scalar(select(func.count()).select_from(ConfirmationReceipt)) == count
    assert db_session.scalar(select(func.count()).select_from(ItineraryVersion)) == 1


def test_feedback_with_an_applied_change_does_not_add_confirmation_notice(client):
    response, _ = send(client, {"intents": [{"kind": "feedback"}, {"kind": "smalltalk"}],
        "answer": {"text": "已保存", "basis": "none"}, "requirement_changes": [req("party", {"size": 3}, "三位")]}, text="三位")
    assert response["answer"] is None and response["applied"][0]["field"] == "party"
    assert all(row["text"] != NOTICE for row in response["outcome_lines"])


@pytest.mark.parametrize("quotes,overrides,expected", [
    ({}, {"per": "person", "period": "day", "mode": "remaining"}, {}),
    ({}, {}, {}),
    ({"per": "每位"}, {"per": "person", "period": "day"}, {"per": "person"}),
])
def test_budget_inherits_saved_scope_and_only_proposes_hard_relaxation(client, db_session, planning_catalog, quotes, overrides, expected):
    trip = trip_with_interests(db_session)
    requirements.apply_changes(db_session, trip, 0, [change("budget", BUDGET, strength="hard")])
    db_session.commit()
    value = {"amount_minor": 100000, "currency": "CNY", **overrides}
    response, _ = send(client, {"requirement_changes": [req("budget", value, "一千块", part_quotes=quotes)]},
                       text="预算每位可以放到一千块", trip=trip.trip_id)
    assert response["questions"] == [] and response["rejected"] == []
    proposal = response["proposals"][0]
    assert proposal["kind"] == "relax_requirement" and proposal["payload"]["to"]["strength"] == "hard"
    adopted = proposal["payload"]["to"]["value"]
    assert {key: adopted[key] for key in ("amount_minor", "per", "period", "mode")} == {
        "amount_minor": 100000, "per": "group", "period": "trip", "mode": "total", **expected}
    assert requirements.current_document(db_session, trip)["budget"]["value"]["amount_minor"] == 50000


@pytest.mark.parametrize("mode,quote", [("total", "总共"), ("total", "一共"), ("total", "总预算"),
                                     ("remaining", "还剩"), ("total", "此处原话")])
def test_budget_mode_quote_is_checked_as_a_fragment_only(client, db_session, mode, quote):
    raw = req("budget", {**BUDGET, "mode": mode}, "五百元", part_quotes={"per": "全体", "period": "全程", "mode": quote})
    response, _ = send(client, {"requirement_changes": [raw]}, text=f"全体全程，{quote}五百元")
    assert response["rejected"] == []
    assert [row["fields"] for row in response["questions"]] == [["dates", "party"]]
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    assert requirements.current_document(db_session, trip)["budget"]["value"]["mode"] == mode


def test_opening_queries_use_dated_rules_and_missing_rules_stay_missing(db_session, planning_catalog):
    tools = ReadTools(db_session, OWNER_REF, None, ["catalog_detail"])
    data = asyncio.run(tools("catalog_detail", {"item_id": "place:park", "date": str(DAY)}))["data"]
    assert data["opening"]["items"][0]["opens_at"][11:16] == "08:00"
    missing = asyncio.run(tools("catalog_detail", {"item_id": "place:park", "date": "2026-11-18"}))
    assert missing["status"] == "partial" and missing["data"]["opening"]["items"] == []
    assert missing["gaps"] == [{"reason": "no_rule_for_date", "date": "2026-11-18"}]
    descriptions = {row["function"]["name"]: row["function"]["description"] for row in tool_schemas(["catalog_detail", "sessions_on_date"])}
    assert "开放规则" in descriptions["catalog_detail"] and "该日开放时间待补" in descriptions["catalog_detail"]
    assert all(period in descriptions["sessions_on_date"] for period in ("00:00–12:00", "12:00–18:00", "18:00–24:00"))
