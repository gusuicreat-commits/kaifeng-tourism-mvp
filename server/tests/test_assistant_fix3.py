import asyncio
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from bianliang.assistant.client import ModelReply, ScriptedModelClient, ToolCall
from bianliang.assistant.contract import parse_result
from bianliang.assistant.loop import query_loop
from bianliang.assistant.tools import ReadTools, result, tool_schemas
from bianliang.content.models import CatalogItem, Program, ShowSession
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.review import review
from bianliang.requirements import service as requirements
from bianliang.requirements.models import Question, RequirementRevision
from bianliang.workflow.models import AgentTurn, ChangeProposal
from bianliang.workflow.proposals import premise_status
from bianliang.workflow.schemas import SendMessage
from bianliang.workflow.service import send_message
from bianliang.workspace.models import Trip
from tests.assistant_helpers import interest, req, send
from tests.planning_helpers import DAY, document, prepared
from tests.s3_helpers import BUDGET, change, expense, patch, requirements as get_requirements, summary
from tests.test_assistant_workflow import trip_with_interests
from tests.test_workspace import OWNER

OWNER_REF = OWNER["X-BL-Owner"]
UNGROUNDED = {"intents": [{"kind": "question"}], "answer": {"text": "正在查询……", "basis": "none"}}


@pytest.mark.parametrize("text", ["开门是几点", "今晚有啥", "甲乙丙丁"])
def test_query_first_is_structural_and_can_query_in_same_turn(client, db_session, planning_catalog, text):
    response, model = send(client, text=text, script=[UNGROUNDED,
        ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:park", "date": str(DAY)})]),
        {"intents": [{"kind": "question"}], "answer": {"text": "查询资料待核验。", "evidence": [0]}}])
    assert response["stop_reason"] == "final" and response["answer"]["evidence"] == [0]
    assert "正在查询" not in response["display_text"] and len(model.calls) == 3
    assert model.calls[1]["messages"][-1]["role"] == "system"
    assert "你本轮没有调用任何查询工具" in model.calls[1]["messages"][-1]["content"]
    assert model.calls[1]["tools"] and response["trip_id"] is None


def test_query_first_once_for_nonfactual_question_and_logged(planning_sessions):
    final = {"intents": [{"kind": "question"}], "answer": {"text": "请说明希望怎样游玩。", "basis": "none"}}
    model = ScriptedModelClient([ModelReply(final=final, usage={"total_tokens": 3}),
                                 ModelReply(final=final, usage={"total_tokens": 5})])
    diagnostics = {}
    with planning_sessions.begin() as session:
        response = asyncio.run(send_message(session, OWNER_REF, SendMessage(event_id=uuid4().hex, text="给我些方向"),
                                             model, diagnostics=diagnostics))
    assert response["answer"]["text"] == final["answer"]["text"] and len(model.calls) == 2
    assert diagnostics["model_calls"][1]["nudge"] == "query_first"
    with planning_sessions() as session:
        turn = session.get(AgentTurn, UUID(response["turn_id"]))
        assert [call["purpose"] for call in turn.model_calls] == ["normal", "query_first"]
        assert turn.usage == {
            "total_tokens": 8, "corrections": [{"nudge": "query_first", "after_model_call": 0}]}


@pytest.mark.parametrize("budget,expected_calls", [(0, 1), (1, 2)])
def test_query_first_spends_query_budget(budget, expected_calls):
    invoked = []
    async def execute(name, args):
        invoked.append(name)
        return result(data={"found": True})
    model = ScriptedModelClient([UNGROUNDED, ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "x"})])])
    outcome = asyncio.run(query_loop(model, [], [{"type": "function"}], execute, lambda: {}, {}, max_tool_calls=budget))
    assert outcome.stop_reason == "tool_budget" and not invoked and len(model.calls) == expected_calls


def test_query_first_and_repair_use_original_time_limit():
    now = [0]
    def slow(messages, tools):
        now[0] += 5
        return {}
    model = ScriptedModelClient([UNGROUNDED, slow])
    outcome = asyncio.run(query_loop(model, [], [], None, lambda: {}, {}, max_seconds=5, clock=lambda: now[0]))
    assert outcome.stop_reason == "time_budget" and outcome.model_calls[1]["timeout_seconds"] == 5


def test_existing_query_receipt_does_not_trigger_query_first():
    async def execute(name, args):
        return result(data={"found": True})
    model = ScriptedModelClient([ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "x"})]), UNGROUNDED])
    outcome = asyncio.run(query_loop(model, [], [], execute, lambda: {}, {}))
    assert outcome.stop_reason == "final" and len(model.calls) == 2 and outcome.corrections == []


@pytest.mark.parametrize("seconds,step,expected", [(40, 0, "final"), (5, 5, "time_budget")])
def test_prevalidation_once_with_original_time_and_usage(seconds, step, expected):
    now, checks = [0], []
    issues = [{"kind": "interest_changes", "index": 0, "reason": "catalog_item_unavailable"}]
    def validate(outcome):
        checks.append(True)
        return issues
    def corrected(messages, tools):
        now[0] += step
        return ModelReply(final={}, usage={"total_tokens": 7})
    model = ScriptedModelClient([ModelReply(final={}, usage={"total_tokens": 3}), corrected])
    outcome = asyncio.run(query_loop(model, [], [], None, lambda: {}, {}, prevalidate=validate,
                                    clock=lambda: now[0], max_seconds=seconds))
    assert outcome.stop_reason == expected and len(model.calls) == 2 and outcome.usage["total_tokens"] == 10
    assert outcome.model_calls[1]["repair"] == outcome.model_calls[1]["purpose"] == "prevalidate"
    assert len(checks) == (2 if expected == "final" else 1)


def test_prevalidation_correction_spends_query_budget():
    model = ScriptedModelClient([{}, ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "x"})])])
    outcome = asyncio.run(query_loop(model, [], [], None, lambda: {}, {}, max_tool_calls=1,
        prevalidate=lambda outcome: [{"kind": "groups", "index": 0, "reason": "invalid_group_reference"}]))
    assert outcome.stop_reason == "tool_budget" and outcome.tool_calls == []


def test_prevalidation_time_counts_even_when_result_is_valid():
    now = [0]
    def validate(outcome):
        now[0] += 5
        return []
    outcome = asyncio.run(query_loop(ScriptedModelClient([{}]), [], [], None, lambda: {}, {},
                                    max_seconds=5, clock=lambda: now[0], prevalidate=validate))
    assert outcome.stop_reason == "time_budget"


def test_prevalidate_repairs_before_any_business_write_and_can_query(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    bad = {"requirement_changes": [req("party", {"size": 0}, "三位")],
           "interest_changes": [interest(item="food:invented", quote="加进去")],
           "groups": [{"group_key": "private-group", "premise": {"kind": "session_exists", "item_id": "program:show1",
                       "date": str(DAY), "window_start": "10:00", "window_end": "24:00"},
                       "actions": [{"kind": "interest_changes", "index": 90}]}]}
    def correction(messages, tools):
        assert trip.requirement_revision == 0
        assert db_session.scalar(select(func.count()).select_from(RequirementRevision)) == 0
        assert db_session.scalar(select(func.count()).select_from(ChangeProposal)) == 0
        assert db_session.scalar(select(func.count()).select_from(Question)) == 0
        content = messages[-1]["content"]
        issues = json.loads(content.split("问题清单：", 1)[1])
        assert {row["reason"] for row in issues} >= {"invalid_value", "catalog_item_unavailable", "invalid_group_reference"}
        assert all(set(row) <= {"kind", "index", "reason", "errors", "s3_reason"} for row in issues)
        assert "private-group" not in content and "私密补充" not in content
        assert tools
        return ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "cake"})])
    good = {"requirement_changes": [req("party", {"size": 3}, "三位")],
            "interest_changes": [interest(item="food:cake", quote="加进去")]}
    response, model = send(client, script=[bad, correction, good], trip=trip.trip_id, text="三位，加进去，私密补充")
    assert response["stop_reason"] == "final" and response["rejected"] == [] and len(model.calls) == 3
    assert trip.requirement_revision == 1 and not response["proposals"]
    assert next(row for row in response["applied"] if row["kind"] == "interest")["item_id"] == "food:cake"


@pytest.mark.parametrize("status", ["draft", "withdrawn"])
def test_unpublished_interest_gets_one_repair_then_is_rejected(client, db_session, planning_catalog, status):
    db_session.get(CatalogItem, "food:cake").publish_status = status
    db_session.commit()
    raw = {"interest_changes": [interest(item="food:cake")]}
    response, model = send(client, raw, text="加进去")
    assert len(model.calls) == 2 and not response["proposals"]
    assert response["rejected"][0]["reason"] == "catalog_item_unavailable"


@pytest.mark.parametrize("field,value", [("visit_durations", {"place:missing": {"minutes": 60}}),
                                       ("session_preferences", {"program:show1": {"window": {"start": "09:00", "end": "24:00"}}})])
def test_requirement_item_references_must_exist_and_be_published(client, db_session, planning_catalog, field, value):
    db_session.get(CatalogItem, "program:show1").publish_status = "draft"
    db_session.commit()
    response, model = send(client, {"requirement_changes": [req(field, value, "调整")]}, text="调整")
    assert len(model.calls) == 2 and response["stop_reason"] == "final"
    assert response["applied"] == [] and response["rejected"][0]["reason"] == "catalog_item_unavailable"


def test_malformed_group_repair_reports_loc_and_never_releases_actions(client, db_session, planning_catalog):
    raw = {"requirement_changes": [req("party", {"size": 3}, "三人")],
           "groups": [{"group_key": "bad", "premise": {"kind": "session_exists", "item_id": "program:show1", "date": str(DAY),
                       "window_start": "09:00", "window_end": "24:00"},
                       "actions": [{"kind": "requirement_changes", "index": -1},
                                   {"kind": "requirement_changes", "index": 0}]}]}
    response, model = send(client, raw, text="三人")
    issues = json.loads(model.calls[1]["messages"][-1]["content"].split("问题清单：", 1)[1])
    assert issues[0]["errors"] == [{"loc": ["actions", 0, "index"], "type": "greater_than_equal"}]
    assert response["applied"] == [] and response["proposals"] == []


@pytest.mark.parametrize("premise_patch", [{"date": "2026-02-30"}, {"window_start": "24:00"},
                                         {"window_end": "08:00"}, {"item_id": "program:missing"}])
def test_invalid_premise_is_repaired_once_then_rejected(client, db_session, planning_catalog, premise_patch):
    raw = {"requirement_changes": [req("party", {"size": 3}, "三人")],
           "groups": [{"group_key": "conditional", "premise": {"kind": "session_exists", "item_id": "program:show1", "date": str(DAY),
                       "window_start": "09:00", "window_end": "24:00", **premise_patch},
                       "actions": [{"kind": "requirement_changes", "index": 0}]}]}
    response, model = send(client, raw, text="三人")
    assert response["stop_reason"] == "final" and len(model.calls) == 2
    assert response["applied"] == [] and response["proposals"] == []
    assert response["rejected"][0]["reason"] in ("malformed_item", "invalid_premise")


@pytest.mark.parametrize("missing,part_quote", [(None, "全程"), ("period", None), ("period", "每天"), ("per", "隔壁四人")])
def test_budget_scope_needs_current_message_evidence(client, db_session, missing, part_quote):
    quotes = {"per": "每人", "period": "全程", "mode": "总额"}
    if missing:
        quotes[missing] = part_quote
    value = {"amount_minor": 40000, "currency": "CNY", "per": "person", "period": "trip", "mode": "total"}
    response, _ = send(client, {"requirement_changes": [req("budget", value, "每人全程总额四百元", part_quotes=quotes)]},
                       text="每人全程总额四百元")
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    field = requirements.current_document(db_session, trip)["budget"]
    if missing is None:
        assert field["value"]["amount_minor"] == 40000
        assert [row["fields"] for row in response["questions"]] == [["dates", "party"]]
        assert field["value"]["per"] == "person" and not response["rejected"]
    else:
        assert field["state"] == "unset" and trip.requirement_revision == 0
        card = response["questions"][0]["card"]
        assert card["missing_parts"] == [missing] and missing not in card["prefill"]
        assert card["prefill"]["amount_minor"] == 40000
        assert "还需要你确认预算按" in response["display_text"]


@pytest.mark.parametrize("text,quotes,missing", [
    ("预算一千五", {}, ["per", "period"]),
    ("每人四百块以内", {"per": "每人"}, ["period"]),
])
def test_invented_budget_defaults_are_not_saved(client, db_session, text, quotes, missing):
    raw = req("budget", {"amount_minor": 40000 if quotes else 150000, "currency": "CNY", "per": "person" if quotes else "group",
                         "period": "trip", "mode": "total"}, text, part_quotes=quotes)
    response, model = send(client, {"requirement_changes": [raw]}, text=text)
    assert len(model.calls) == 1 and response["questions"][0]["card"]["missing_parts"] == missing
    assert requirements.current_document(db_session, db_session.get(Trip, UUID(response["trip_id"])))["budget"]["state"] == "unset"


def test_budget_amount_still_requires_quote_in_message(client, db_session):
    response, _ = send(client, {"requirement_changes": [req("budget", {"amount_minor": 40000}, "不存在的金额依据")]}, text="预算未定")
    assert response["questions"] == [] and response["applied"] == []
    assert response["rejected"][0]["reason"] == "quote_not_in_message"


def test_budget_question_prefill_excludes_intercity_transport(client):
    value = {"amount_minor": 80000, "categories": ["tickets", "food", "intercity_transport"]}
    response, _ = send(client, {"requirement_changes": [req("budget", value, "预算八百元")]}, text="预算八百元")
    card = next(row["card"] for row in response["questions"] if row["fields"] == ["budget"])
    assert card["prefill"]["categories"] == ["tickets", "food"]


@pytest.mark.parametrize("via_assistant", [True, False], ids=["assistant", "requirements"])
def test_resaving_legacy_hard_budget_preserves_remaining_allowance(client, db_session, s3_trip, via_assistant):
    trip = db_session.get(Trip, UUID(s3_trip["trip_id"]))
    expense(client, s3_trip)
    budget = {**BUDGET, "mode": "remaining", "categories": ["tickets", "food"]}
    old_budget = {**budget, "categories": [*budget["categories"], "intercity_transport"],
                  "baseline_expense_revision": 1}
    db_session.add(RequirementRevision(trip_id=trip.trip_id, revision_no=1, base_revision_no=0, changes=[], rejected=[],
        document={"budget": {"state": "value", "value": old_budget, "strength": "hard",
                             "updated_revision": 1, "provenance": {"channel": "text"}}}))
    trip.requirement_revision = 1
    db_session.commit()
    expense(client, s3_trip)

    if via_assistant:
        text = "全程两人还剩八百元，门票和餐饮不能超过这个数"
        raw = req("budget", budget, "还剩八百元", strength="hard",
                  part_quotes={"per": "两人", "period": "全程", "mode": "还剩"})
        response, _ = send(client, {"requirement_changes": [raw]}, text=text, trip=trip.trip_id)
        assert response["proposals"] == []
        assert any(row["kind"] == "requirement" and row["field"] == "budget" for row in response["applied"])
    else:
        patch(client, s3_trip, [change("budget", budget, strength="hard")])

    saved = get_requirements(client, s3_trip)["fields"]["budget"]
    assert saved["strength"] == "hard"
    assert saved["value"] == {**budget, "baseline_expense_revision": 1}
    assert summary(client, s3_trip)["remaining_minor"] == 70000


def test_budget_inherits_saved_period_without_requestioning(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    old = {"amount_minor": 100000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total"}
    requirements.apply_changes(db_session, trip, 0, [change("budget", old, strength="hard")])
    db_session.commit()
    raw = req("budget", {**old, "amount_minor": 40000, "per": "person"}, "每人总额四百元",
              part_quotes={"per": "每人", "mode": "总额"}, strength="hard")
    response, _ = send(client, {"requirement_changes": [raw]}, trip=trip.trip_id, text="每人总额四百元")
    assert response["questions"] == [] and response["rejected"] == []
    proposal = response["proposals"][0]
    assert proposal["payload"]["to"]["value"]["period"] == "trip"
    assert proposal["payload"]["to"]["value"]["per"] == "person"
    assert proposal["payload"]["to"]["strength"] == "hard"
    assert requirements.current_document(db_session, trip)["budget"]["value"]["amount_minor"] == 100000


@pytest.mark.parametrize("field", ["day_windows", "session_preferences"])
def test_window_end_accepts_24_and_start_rejects_it(client, s3_trip, planning_catalog, field):
    def value(start, end):
        window = {"start": start, "end": end}
        return {"default": window} if field == "day_windows" else {"program:show1": {"window": window}}
    saved = patch(client, s3_trip, [change(field, value("20:00", "24:00"))])
    window = saved["fields"][field]["value"]
    assert (window["default"] if field == "day_windows" else window["program:show1"]["window"])["end"] == "24:00"
    before = get_requirements(client, s3_trip)
    patch(client, s3_trip, [change(field, value("24:00", "24:00"))], status=422)
    assert get_requirements(client, s3_trip) == before


def test_end_of_day_is_1440_in_planner_and_premise(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")], document(
        day_windows={"default": {"start": "09:00", "end": "24:00"}},
        session_preferences={"state": "value", "strength": "hard", "value": {
            "program:show1": {"date": None, "window": {"start": "09:00", "end": "24:00"}}}}))
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    assert problem.day.window_end == 1440
    solved = solve(problem)
    assert solved.status == "feasible" and review(snapshot, solved.schedule)["confirmable"]
    parsed, rejected, _ = parse_result({"groups": [{"group_key": "switch", "premise": {"kind": "session_exists",
        "item_id": "program:show1", "date": str(DAY), "window_start": "09:00", "window_end": "24:00"},
        "actions": [{"kind": "requirement_changes", "index": 0}]}]})
    assert not rejected and premise_status(db_session, parsed.groups[0].premise.model_dump())[0] == "satisfied"


def query_sessions(session, item, day=str(DAY)):
    return asyncio.run(ReadTools(session, OWNER_REF, None, ["sessions_on_date"])("sessions_on_date", {"item_id": item, "date": day}))


def test_place_sessions_include_descendants_and_group_programs(db_session, planning_catalog):
    show = db_session.get(Program, "show1")
    stage = planning_catalog.place("inner-stage", "stage", "park", catalog=False)
    stage.name = "园内舞台"
    show.place_id = "inner-stage"
    db_session.get(ShowSession, "show:show1:2026-11-17:10:00").stage_place_id = "inner-stage"
    db_session.flush()
    data = query_sessions(db_session, "place:park")
    assert data["status"] == "ok" and data["data"]["total_sessions"] == 2
    groups = {row["item_id"]: row for row in data["data"]["items"]}
    assert set(groups) == {"program:show1", "program:show2"}
    assert groups["program:show1"] == {"item_id": "program:show1", "title": "show1", "starts": ["10:00"], "ends_known": True, "schedule_basis": "dated"}
    assert "place" in tool_schemas(["sessions_on_date"])[0]["function"]["description"]


def test_place_sessions_groups_all_starts_and_empty_nearest_dates_without_reusing_them(db_session, planning_catalog):
    for index in range(55):
        planning_catalog.show_session("show1", f"{12 + index // 60:02}:{index % 60:02}", "14:00")
    data = query_sessions(db_session, "place:park")["data"]
    assert data["total_sessions"] == 57 and sum(len(row["starts"]) for row in data["items"]) == 57
    assert not data["truncated"] and len(data["items"]) == 2
    empty = query_sessions(db_session, "place:park", "2026-11-18")
    assert empty["status"] == "empty" and empty["data"]["items"] == [] and empty["data"]["total_sessions"] == 0
    assert empty["data"]["nearest_known_dates"] == [str(DAY)] and empty["scope"]["date"] == "2026-11-18"
    original = query_sessions(db_session, "program:show2")["data"]
    assert len(original["items"]) == 1 and original["items"][0]["program_id"] == "show2"


def test_place_sessions_excludes_unpublished_and_other_places(db_session, planning_catalog):
    planning_catalog.place("outside-stage", "stage", "otherpark", catalog=False)
    planning_catalog.program("outside", "outside-stage", "13:00", "13:30")
    db_session.get(CatalogItem, "program:show1").publish_status = "withdrawn"
    db_session.flush()
    data = query_sessions(db_session, "place:park")["data"]
    assert data["total_sessions"] == 1 and [row["item_id"] for row in data["items"]] == ["program:show2"]


def test_stopped_query_names_objects_and_omits_pending_generic_question(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    requirements.ask_question(db_session, trip.trip_id, ["budget"], {"title": "请补充条件"})
    db_session.commit()
    query = ModelReply(tool_calls=[ToolCall("sessions_on_date", {"item_id": "place:park", "date": "2026-12-30"})])
    response, _ = send(client, script=[query, query, query], trip=trip.trip_id)
    assert response["stop_reason"] == "no_progress"
    assert response["answer"]["text"] == "这次没能查到结论（没有查到更多信息），已查询：节目场次（park、2026-12-30）。可以换个说法或指定日期再问。"
    assert response["answer"]["evidence"] == [0] and len(response["answer"]["queries"]) == 1
    turn = db_session.get(AgentTurn, UUID(response["turn_id"]))
    assert len(turn.tool_calls) == 2 and turn.tool_calls[0]["status"] == response["answer"]["queries"][0]["status"]
    assert turn.tool_calls[1]["status"] == "duplicate_reminded"
    assert turn.tool_calls[1]["result"]["previous_tool_call_id"] == "call_0"
    assert "请补充" not in response["display_text"] and len(response["questions"]) == 1


def test_question_outcome_uses_workflow_group_fields_instead_of_model_title(client):
    response, _ = send(client, {"questions": [{"fields": ["dates", "start_point", "end_point"],
        "card": {"title": "请补充条件"}, "reason": "missing"}]})
    assert response["display_text"] == "请补充：出发日期、人数"
    assert [row["card"]["title"] for row in response["questions"]] == ["先定时间和人数"]


def test_unknown_query_at_nonfinal_stop_still_returns_chinese_explanation(client):
    query = ModelReply(tool_calls=[ToolCall("invented_tool", {})])
    response, _ = send(client, script=[query, query, query])
    assert response["stop_reason"] == "no_progress" and "已查询：其他查询" in response["display_text"]


@pytest.mark.parametrize("strength,explained", [("hard", True), (None, False)])
def test_hard_budget_receipt_explains_quote_and_consequence(client, db_session, strength, explained):
    quotes = {"per": "每人", "period": "全程", "mode": "最多"}
    value = {"amount_minor": 40000, "currency": "CNY", "per": "person", "period": "trip", "mode": "total"}
    response, _ = send(client, {"requirement_changes": [req("budget", value, "每人全程最多四百元，不能超", part_quotes=quotes,
                                                            strength=strength)]}, text="每人全程最多四百元，不能超")
    note = "预算按“不能超”记：你说了“每人全程最多四百元，不能超”。超出就排不出方案"
    assert (note in response["display_text"]) is explained
