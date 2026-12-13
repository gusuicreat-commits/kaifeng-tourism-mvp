import json
from pathlib import Path
import re
from uuid import UUID

import pytest
from sqlalchemy import select
import yaml

from bianliang.assistant.client import ModelReply, ToolCall
from bianliang.assistant.contract import AgentResult, parse_result
from bianliang.content.models import CatalogItem
from bianliang.requirements import service as requirements
from bianliang.requirements.fields import FIELD_REGISTRY
from bianliang.workflow import service as workflow
from bianliang.workflow.models import AgentTurn, ChangeProposal, Message
from bianliang.workflow.outcomes import (
    FIELD_TEMPLATES, PROPOSAL_TEMPLATES, field_text, interest_timing_text, outcome_lines, proposal_text,
)
from bianliang.workspace.models import Trip
from tests.assistant_helpers import interest, req, send
from tests.itinerary_helpers import confirm, s6_candidate
from tests.s3_helpers import BUDGET
from tests.test_assistant_workflow import trip_with_interests
from tests.test_requirements import VALUES
from tests.test_workspace import OWNER


def test_templates_cover_every_registered_field_and_persisted_proposal_kind():
    assert set(FIELD_TEMPLATES) == set(FIELD_REGISTRY) == set(VALUES)
    constraint = next(check for check in ChangeProposal.__table__.constraints if check.name == "ck_proposal_kind")
    assert set(PROPOSAL_TEMPLATES) == set(re.findall(r"'([^']+)'", str(constraint.sqltext)))
    unlimited = {"meal_authorizations": "你自己安排用餐", "start_point": "从首个景点开始游玩", "end_point": "在最后一个景点结束"}
    for field, spec in FIELD_REGISTRY.items():
        value = spec.value_model.model_validate(VALUES[field]).model_dump(mode="json")
        text = field_text(field, {"state": "value", "value": value, "strength": "hard"}, lambda _: "目标")
        assert text.startswith(FIELD_TEMPLATES[field][0] + "：") and len(text) > len(FIELD_TEMPLATES[field][0]) + 1
        if field == "meal_authorizations":
            assert field_text(field, {"state": "unset"}) == "交给我们安排的餐次：默认安排早、中、晚三餐"
        else:
            assert "未填写" in field_text(field, {"state": "unset"})
        assert field_text(field, {"state": "unlimited"}) == FIELD_TEMPLATES[field][0] + "：" + unlimited.get(field, "不限")


def test_non_value_condition_with_content_explains_rejection():
    lines = outcome_lines(None, {"questions": []}, [], [],
                          [{"field": "budget", "reason": "value_must_be_null"}], [])
    assert len(lines) == 1 and lines[0]["kind"] == "not_applied"
    assert "清空或选了不限的条件，不能同时带具体内容" in lines[0]["text"]


def test_saved_lines_cover_all_fields_using_actual_saved_values(client, db_session, imported_data):
    text = "平时09:00到18:00，11月18日10:00到17:00，全体全程总额八百元，每天走三公里左右，13:00到14:00之间休息半小时"
    changes = [req(field, value, text, **({"part_quotes": {"per": "全体", "period": "全程", "mode": "总额"}}
                                        if field == "budget" else {})) for field, value in VALUES.items()]
    response, _ = send(client, {"intents": [{"kind": "requirement_update"}], "requirement_changes": changes}, text=text)
    assert response["rejected"] == []
    saved = [row["text"] for row in response["outcome_lines"] if row["kind"] == "saved"]
    assert len(saved) == len(FIELD_REGISTRY)
    assert all(any(label + "：" in line for line in saved) for label, _ in FIELD_TEMPLATES.values())
    assert "人数：2 人" in response["display_text"]
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    assert trip.requirement_revision == 1


@pytest.mark.parametrize("action,priority", [
    ("add", "want"), ("remove", None), ("change_priority", "must"), ("adopt_backup", "must"),
])
@pytest.mark.parametrize("item", ["food:cake", "place:park"])
def test_interest_writes_use_real_outcomes_and_hide_model_claim(client, db_session, planning_catalog, action, priority, item):
    if item == "food:cake":
        db_session.get(CatalogItem, item).title = "小笼灌汤包子"
    selections = [(item, "backup" if action == "adopt_backup" else "want")]
    if action == "adopt_backup":
        selections.append(("place:otherpark", "want"))
    trip = trip_with_interests(db_session, selections)
    before = trip.basket_revision, trip.current_interest_snapshot_id, trip.requirement_revision
    claim = "已改为必吃"
    response, _ = send(client, {"intents": [{"kind": "interest_change"}],
        "answer": {"text": claim, "basis": "none"},
        "interest_changes": [interest(action, item, "调整", priority=priority)]}, text="调整", trip=trip.trip_id)
    assert not response["proposals"] and response["applied"][0]["action"] == action
    assert response["answer"] is None and claim not in response["display_text"]
    assert response["visible_answer"] is None
    assert [row["kind"] for row in response["outcome_lines"]] == ["saved"]
    assert response["display_text"] == "\n".join(row["text"] for row in response["outcome_lines"])
    assert response["versions"]["basket_revision"] == before[0] + 1
    assert response["versions"]["interest_snapshot_id"] != str(before[1])
    assert response["versions"]["requirement_revision"] == before[2]
    title = db_session.get(CatalogItem, item).title
    want, must = ("想吃", "必吃") if item == "food:cake" else ("想去", "必去")
    assert response["display_text"] == {
        "add": f"「{title}」已经在{want}里了", "remove": f"已从素材篮移除「{title}」",
        "change_priority": f"已把「{title}」改为{must}", "adopt_backup": f"已把「{title}」改为{must}",
    }[action]


@pytest.mark.parametrize(("quote", "timing", "saved", "reasons", "warning"), [
    ("13:00", {"clock": "13:00", "period": "下午"}, "13:00", [], None),
    ("上午", {"period": "上午", "clock": "10:00"}, "上午", ["clock_not_in_quote"], None),
    ("去园子", {"clock": "10:00"}, None, ["clock_not_in_quote"], "时间未采用"),
    ("上午", {"period": "上午", "date_quote": "明天"}, "上午", ["date_not_in_quote"], "日期未采用"),
])
def test_interest_time_receipt(client, db_session, planning_catalog, quote, timing, saved, reasons, warning):
    trip = trip_with_interests(db_session)
    change = interest(quote=quote, timing={"quote": quote, **timing})
    response, _ = send(client, {"intents": [{"kind": "interest_change"}], "interest_changes": [change]},
                       text=quote, trip=trip.trip_id)
    assert [row["reason"] for row in response["rejected"]] == reasons
    if saved:
        title = db_session.get(CatalogItem, "place:park").title
        assert f"已记下：「{title}」安排在{saved}" in response["display_text"]
    for label in ("时间未采用", "日期未采用"):
        assert (label in response["display_text"]) == (label == warning)


def test_plain_answer_in_receipt_and_history(client):
    text = "### **清明上河园**\n###### __上午__ `10:00`，3*5，#1，**未闭合"
    expected = "清明上河园\n上午 10:00，3*5，#1，**未闭合"
    response, _ = send(client, {"intents": [{"kind": "smalltalk"}], "answer": {"text": text, "basis": "none"}})
    assert response["visible_answer"] == response["display_text"] == expected
    history = client.get(f"/api/v2/assistant/conversations/{response['conversation_id']}", headers=OWNER)
    assert history.json()["messages"][-1]["visible_answer"] == expected


def test_hard_budget_proposal_does_not_claim_amount_saved(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    requirements.apply_changes(db_session, trip, 0, [{"field": "budget", "state": "value", "value": BUDGET,
                                                  "strength": "hard", "provenance": {"channel": "text"}}])
    db_session.commit()
    response, _ = send(client, {"intents": [{"kind": "requirement_update"}],
        "answer": {"text": "已记录总预算调整为1500元", "basis": "none"},
        "requirement_changes": [req("budget", {**BUDGET, "amount_minor": 150000}, "全体全程总额放宽到1500元",
                                    part_quotes={"per": "全体", "period": "全程", "mode": "总额"})]},
        trip=trip.trip_id, text="全体全程总额放宽到1500元")
    assert "已记录" not in response["display_text"] and "1500 元" in response["display_text"]
    assert "需要你点击接受" in response["display_text"]
    assert all(row["kind"] != "confirmation_required" for row in response["outcome_lines"])
    assert response["proposals"][0]["kind"] == "relax_requirement"
    assert requirements.current_document(db_session, trip)["budget"]["value"]["amount_minor"] == BUDGET["amount_minor"]


@pytest.mark.parametrize("field", ["start_point", "end_point"])
def test_chat_cannot_drop_a_saved_endpoint_without_confirmation(client, db_session, planning_catalog, field):
    trip = trip_with_interests(db_session)
    station = {"label": "开封北站", "lon": 114.35, "lat": 34.8, "coordinate_system": "gcj02"}
    requirements.apply_changes(db_session, trip, 0, [{"field": field, "state": "value", "value": station,
                                                  "strength": None, "provenance": {"channel": "text"}}])
    db_session.commit()
    text = "不能在最后一个景点结束，我得回开封北站"
    response, _ = send(client, {"intents": [{"kind": "requirement_update"}],
        "answer": {"text": "好的", "basis": "none"},
        "requirement_changes": [{"field": field, "state": "unlimited", "value": None, "quote": "在最后一个景点结束"}]},
        trip=trip.trip_id, text=text)
    assert response["proposals"][0]["kind"] == "relax_requirement"
    db_session.expire_all()
    assert requirements.current_document(db_session, trip)[field]["value"]["label"] == "开封北站"


@pytest.mark.parametrize("kind,clarifications,shown", [
    ("question", [], True), ("smalltalk", [], True), ("feedback", [], False),
    ("requirement_update", [], False), ("interest_change", [], False), ("planning_request", [], False),
    ("feedback", [{"about": "调整方向", "text": "希望怎样调整？"}], True),
])
def test_basis_none_and_intent_control_text_visibility(client, kind, clarifications, shown):
    response, _ = send(client, {"intents": [{"kind": kind}], "answer": {"text": "请说明你的想法。", "basis": "none"},
                                "clarifications": clarifications})
    if kind == "planning_request":
        assert [row["kind"] for row in response["outcome_lines"]] == ["arrange_card"]
    assert not response["rejected"]
    assert ("请说明你的想法。" in response["display_text"]) == shown
    assert bool(response["answer"]) == shown
    assert response["visible_answer"] == ("请说明你的想法。" if shown else None)
    assert any(row["kind"] == "confirmation_required" for row in response["outcome_lines"]) == (kind == "feedback")
    history = client.get(f"/api/v2/assistant/conversations/{response['conversation_id']}", headers=OWNER)
    assert history.status_code == 200
    assistant = history.json()["messages"][-1]
    assert assistant["visible_answer"] == response["visible_answer"]
    assert assistant["outcome_lines"] == response["outcome_lines"]
    assert assistant["content"] == response["display_text"]


@pytest.mark.parametrize("shown", [True, False])
def test_existing_turn_history_and_replay_use_saved_filtered_answer(client, monkeypatch, shown):
    message_response = workflow.message_response

    def legacy_response(*args):
        response = message_response(*args)
        response.pop("visible_answer")
        return response

    monkeypatch.setattr(workflow, "message_response", legacy_response)
    intents = [{"kind": "requirement_update"}] + ([{"kind": "question"}] if shown else [])
    response, _ = send(client, {"intents": intents, "answer": {"text": "请继续提问。", "basis": "none"},
        "requirement_changes": [req("party", {"size": 2}, "两位")]}, text="两位", event="legacy-event")
    expected = "请继续提问。" if shown else None
    replay, model = send(client, {}, event="legacy-event", conversation=response["conversation_id"])
    assert not model.calls
    assert replay == {**response, "visible_answer": expected}
    history = client.get(f"/api/v2/assistant/conversations/{response['conversation_id']}", headers=OWNER).json()
    assistant = history["messages"][-1]
    assert assistant["visible_answer"] == expected
    assert assistant["outcome_lines"] == response["outcome_lines"]
    assert assistant["content"] == response["display_text"]


@pytest.mark.parametrize("route_state", ["candidate", "invalidated", "formal"])
def test_ordinary_message_does_not_offer_confirmation_notice(client, db_session, s6_candidate, route_state):
    trip = db_session.get(Trip, s6_candidate.trip_id)
    if route_state == "formal":
        confirm(client, s6_candidate)
    elif route_state == "invalidated":
        requirements.apply_changes(db_session, trip, trip.requirement_revision, [
            {"field": "party", "state": "value", "value": {"size": 3}, "provenance": {"channel": "text"}}])
        db_session.commit()
    response, _ = send(client, {"intents": [{"kind": "smalltalk"}],
        "answer": {"text": "你好。", "basis": "none"}}, trip=trip.trip_id)
    assert all(row["kind"] != "confirmation_required" for row in response["outcome_lines"])
    assert any(row["kind"] == "candidate" for row in response["confirmation_buttons"]) == (route_state == "candidate")
    assert bool(response["itinerary_version_id"]) == (route_state == "formal")


@pytest.mark.parametrize("answer", [
    {"text": "工具事实", "evidence": []}, {"text": "工具事实", "basis": "tools", "evidence": []},
    {"text": "工具事实", "basis": "tools", "evidence": [0]},
    {"text": "引导", "basis": "none", "evidence": [1]},
])
def test_tools_basis_requires_nonempty_valid_evidence(client, answer):
    response, _ = send(client, {"intents": [{"kind": "question"}], "answer": answer})
    assert response["answer"] is None
    assert response["visible_answer"] is None
    assert response["rejected"] == [{"kind": "answer", "reason": "invalid_evidence"}]
    assert "查询依据不足" in response["display_text"] and "invalid_evidence" not in response["display_text"]


def test_feedback_card_is_displayed_without_fact_evidence(client, db_session):
    options = ["减少步行", "减少站点", "增加休息"]
    response, _ = send(client, {"intents": [{"kind": "feedback"}], "answer": None, "questions": [
        {"fields": ["pace", "walking_limit", "rest"], "card": {"title": "想如何调整？", "options": options}, "reason": "方向未明"}]}, text="太累。")
    assert response["questions"][0]["card"]["options"] == options and response["rejected"] == []
    assert response["outcome_lines"][0]["kind"] == "question"
    assert all(option in response["display_text"] for option in options)
    assert db_session.get(Trip, UUID(response["trip_id"])).requirement_revision == 0


def test_query_plus_change_displays_facts_and_receipts_and_persists_display(client, db_session, planning_catalog):
    response, _ = send(client, text="三位，也加进去", script=[
        ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:park", "date": "2026-11-17"})]),
        {"intents": [{"kind": "question"}, {"kind": "requirement_update"}, {"kind": "interest_change"}],
         "answer": {"text": "查询资料尚未核验。", "basis": "tools", "evidence": [0]},
         "requirement_changes": [req("party", {"size": 3}, "三位")],
         "interest_changes": [interest(quote="加进去")]}])
    assert response["display_text"] == "查询资料尚未核验。\n\n" + "\n".join(row["text"] for row in response["outcome_lines"])
    assert response["visible_answer"] == "查询资料尚未核验。"
    assert "人数：3 人" in response["display_text"] and "已把「park」加入想去" in response["display_text"]
    saved = db_session.scalar(select(Message).where(Message.turn_id == UUID(response["turn_id"]), Message.role == "assistant"))
    assert saved.content == response["display_text"]
    history = client.get(f"/api/v2/assistant/conversations/{response['conversation_id']}", headers=OWNER).json()
    assistant = history["messages"][-1]
    assert assistant["visible_answer"] == response["visible_answer"]
    assert assistant["outcome_lines"] == response["outcome_lines"]
    assert assistant["content"] == response["display_text"]


def test_invalid_requirement_reports_chinese_reason(client):
    response, _ = send(client, {"requirement_changes": [req("party", {"size": 0}, "零人")]}, text="零人")
    assert response["outcome_lines"] == [{"kind": "not_applied", "text": "未采用的人数：条件值不符合要求。"}]
    assert "invalid_value" not in response["display_text"]


@pytest.mark.parametrize("status", ["pending", "failed"])
def test_unavailable_premise_does_not_offer_acceptance(status):
    proposal = {"kind": "add_interest", "payload": {"object": "place:park", "to": {"priority": "want"}, "change": {}}, "premise_status": status}
    text = proposal_text(proposal, lambda _: "测试园")
    assert "这几项都还没改" in text and "点击接受" not in text


@pytest.mark.parametrize("adjustment, payload, expected", [
    ("extend_window", {"date": "2026-11-25", "start": "08:30"}, "把 11月25日 的出发时间提前到 08:30"),
    ("extend_window", {"date": "2026-11-25", "end": "22:30"}, "把 11月25日 的结束时间推迟到 22:30"),
    ("extend_window", {"date": "2026-11-25", "start": "08:30", "end": "22:30"}, "把 11月25日 的游玩时间改为 08:30–22:30"),
    ("move_to_other_day", {"date": "2026-11-28", "item_id": "program:prg_wb_000009"}, "把「测试演出」改到 11月28日"),
    ("add_day", {"date": "2026-11-22", "needs_overnight": "2026-11-21"}, "增加一天（11月22日），需要在 11月21日 晚上住一晚"),
    ("add_day", {"date": "2026-11-22"}, "增加一天（11月22日）"),
    ("downgrade_must", {"item_id": "place:pl_wb_000003", "priority": "backup"}, "把「开封府」从必去改为候补"),
    ("cancel_free_day", {"date": "2026-11-21"}, "取消 11月21日 的留空，这天也安排行程"),
    ("shorten_stay", {"item_id": "place:pl_wb_000003", "minutes": 45}, "把「开封府」的停留时间缩短到 45 分钟"),
    ("shorten_rest", {"minutes": 30}, "把每段休息缩短到最多 30 分钟"),
    ("close_default_rest", {}, "关闭默认休息"),
    ("relax_condition", {"field": "budget", "direction": "increase_limit"}, "放宽「预算」的上限"),
    ("extend_window", {"dates": ["2026-11-05"], "end": "22:00"}, "把 11月5日 的结束时间推迟到 22:00"),
    ("extend_window", {"dates": ["2026-11-21", "2026-11-22"], "start": "08:30"}, "把 11月21日等 2 天 的出发时间提前到 08:30"),
    ("extend_window", {"date": "2026-11-25"}, "调整当日时间"),
    ("extend_window", {"start": "08:30"}, "调整当日时间"),
    ("extend_window", {"date": "2026-11-31", "start": "08:30"}, "调整当日时间"),
    ("move_to_other_day", {"date": "2026-11-28", "item_id": "program:missing"}, "调整目标日期"),
    ("add_day", {"needs_overnight": "2026-11-21"}, "增加一天"),
    ("downgrade_must", {"item_id": "food:fixture", "priority": "want"}, "把「灌汤包」从必吃改为想吃"),
    ("downgrade_must", {"item_id": "place:pl_wb_000003", "priority": "remove"}, "把「开封府」从必去中移除"),
    ("downgrade_must", {"item_id": "place:pl_wb_000003"}, "把必去改为想去，或把必吃改为想吃"),
    ("cancel_free_day", {"dates": ["2026-11-21", "2026-11-22"]}, "取消 11月21日等 2 天 的留空，这些天也安排行程"),
    ("cancel_free_day", {}, "取消留空"),
    ("shorten_stay", {"item_id": "place:pl_wb_000003"}, "缩短停留时间"),
    ("shorten_stay", {"item_id": "place:missing", "minutes": 45}, "少停留一会儿"),
    ("shorten_rest", {}, "缩短休息时间"),
    ("relax_condition", {"field": "unknown", "direction": "increase_limit"}, "调整必须满足的条件"),
    ("relax_condition", {"field": "budget"}, "调整必须满足的条件"),
])
def test_conflict_adjustment_proposal_text(adjustment, payload, expected):
    proposal = {"kind": "conflict_adjustment", "payload": {"adjustment": adjustment, **payload}, "premise_status": "not_needed"}
    titles = {"program:prg_wb_000009": "测试演出", "place:pl_wb_000003": "开封府", "food:fixture": "灌汤包"}
    assert proposal_text(proposal, titles.get) == f"提议：{expected}——需要你点击接受"


def test_conflict_adjustment_lines_resolve_catalog_program_titles(db_session, planning_catalog):
    db_session.get(CatalogItem, "program:show1").title = "测试演出"
    proposals = [
        {"kind": "conflict_adjustment", "premise_status": "not_needed",
         "payload": {"adjustment": "move_to_other_day", "item_id": item_id, "date": "2026-11-28"}}
        for item_id in ("program:show1", "program:missing")
    ]
    assert outcome_lines(db_session, {"questions": []}, [], proposals, [], []) == [
        {"kind": "proposal", "text": "提议：把「测试演出」改到 11月28日——需要你点击接受"},
        {"kind": "proposal", "text": "提议：调整目标日期——需要你点击接受"},
    ]


@pytest.mark.parametrize(("timing", "text"), [
    ({"date": "2026-12-01", "date_label": "12月1日"}, "12月1日"),
    ({"start": "15:00", "time_label": "15:00"}, "15:00 左右"),
    ({"start": "15:00", "end": "16:00", "time_label": "15:00"}, "15:00–16:00"),
    ({"date_label": "第二天", "start": "08:00", "end": "12:00", "time_label": "上午"}, "第二天上午（08:00–12:00）"),
])
def test_interest_timing_text(timing, text):
    assert interest_timing_text(timing) == text


def test_prompt_examples_are_valid_structures_and_avoid_public_case_inputs():
    path = Path(__file__).parents[1] / "bianliang/assistant/prompts/xiaobianliang.md"
    prompt = path.read_text()
    examples = re.findall(r"```json\n(.*?)\n```", prompt, re.DOTALL)
    assert len(examples) == 17
    parsed = []
    for example in examples:
        result, rejected, _ = parse_result(json.loads(example))
        assert not rejected
        assert result == AgentResult.model_validate_json(example)
        parsed.append(result)
    assert parsed[0].intents[0].kind == "feedback" and parsed[0].questions and parsed[0].answer is None
    assert parsed[1].requirement_changes and parsed[1].answer is None
    assert parsed[2].groups[0].actions[0].kind == "requirement_changes"
    assert parsed[2].requirement_changes[0].field == "session_preferences"
    assert {intent.kind for intent in parsed[3].intents} == {"question", "requirement_update"}
    assert parsed[4].requirement_changes[0].part_quotes.model_dump() == {
        "per": "全体", "period": "这趟", "mode": "总共", "amount": "六百元"}
    timing, = parsed[5].interest_changes
    assert timing.action == "add" and timing.item_id == "place:example_park" and timing.priority is None
    assert timing.quote == "晚上去那里" and not parsed[5].clarifications and not parsed[5].planning_request
    assert timing.timing.model_dump(exclude_none=True) == {"quote": "晚上去那里", "period": "晚上"}
    rest, = parsed[6].requirement_changes
    assert rest.field == "rest" and rest.value["windows"][0]["duration_min"] == 40
    windows, = parsed[7].requirement_changes
    assert windows.field == "day_windows" and windows.value == {"overrides": {"2026-10-28": {"end": "18:00"}}}
    scoped = parsed[8]
    assert not scoped.planning_request and scoped.arrange_request is None
    assert scoped.replan_request.day_refs == ["today"] and not scoped.replan_request.dates
    assert scoped.replan_request.stay_extension.model_dump() == {
        "activity_id": "activity:example_courtyard", "minutes": 30, "quote": "多待半小时"}
    identity = parsed[9]
    assert [intent.kind for intent in identity.intents] == ["smalltalk"]
    assert "小汴梁" in identity.answer.text and identity.answer.basis == "none" and not identity.answer.evidence
    cases = yaml.safe_load(path.parent.parent.joinpath("live_cases.yaml").read_text())["cases"]
    expected_diets = {
        "vegetarian": {"pork", "beef", "lamb", "poultry", "other_meat", "fish", "seafood", "animal_fat_broth"},
        "allergy": {"seafood"},
    }
    for result, (tag, keys) in zip(parsed[10:12], expected_diets.items(), strict=True):
        change, = result.requirement_changes
        entry, = FIELD_REGISTRY[change.field].value_model.model_validate(change.value).root
        assert change.field == "dietary_exclusions" and change.strength == "hard"
        assert entry.tag == tag and set(entry.excludes) == set(change.value[0]["excludes"]) == keys
    move, duration = (result.requirement_changes[0] for result in parsed[14:16])
    assert move.field == "day_assignments" and move.value == {"place:example_gallery": "2026-10-28"}
    assert duration.field == "visit_durations" and duration.value == {"place:example_gallery": {"minutes": 120}}
    assert parsed[16].interest_changes[0].timing.model_dump(exclude_none=True) == {
        "quote": "后天傍晚六点半", "date_quote": "后天", "period": "傍晚", "clock": "18:30"}
    arrange = parsed[12]
    assert arrange.arrange_request.date_quote == "明天" and arrange.requirement_changes[0].value == {"size": 2}
    for case in cases:
        for message in case["messages"]:
            if case["name"] == "SM4 两人半天":
                assert message == arrange.arrange_request.quote
            elif case["name"] == "PF2 五十元安排一天":
                assert message == "我想花50块在开封玩一天，帮我安排行程" and message in prompt
            else:
                assert message not in prompt
    assert all(word not in "".join(examples) for word in ("太累", "灌汤包", "王婆说媒", "一千五"))


def test_prompt_period_table_matches_dialog_rules():
    server = Path(__file__).parents[1]
    rules = (server.parent / "docs/DIALOG_RULES.md").read_text().split("## 6. ", 1)[1].split("## 7. ", 1)[0]
    prompt = (server / "bianliang/assistant/prompts/xiaobianliang.md").read_text()

    def table_rows(text):
        return [line.strip("| ").split(" | ") for line in text.splitlines() if line.startswith("| ")]

    header, *rows = table_rows(rules)
    columns = [header.index(label) for label in ("时段词", "用于“X 去某地 / X 休息”", "用于“X 空出来 / 自己逛”", "查演出场次")]
    prompt_header, *prompt_rows = table_rows(prompt)
    assert prompt_header == ["时段词", "去某地 / 休息", "空出来 / 自己逛", "查演出场次"]
    assert prompt_rows == [[row[index] for index in columns] for row in rows]


def test_prompt_walking_example_with_unconfirmed_candidate(client, db_session, s6_candidate):
    path = Path(__file__).parents[1] / "bianliang/assistant/prompts/xiaobianliang.md"
    text = "节奏放慢些，少走些路，给我重新安排。"
    section = path.read_text().split(f'“{text}”', 1)[1]
    example = re.search(r"```json\n(.*?)\n```", section, re.DOTALL).group(1)
    result = AgentResult.model_validate_json(example)
    assert result.planning_request and result.arrange_request is None and result.replan_request is None
    walking, = (change for change in result.requirement_changes if change.field == "walking_limit")
    assert (walking.state, walking.value, walking.quote) == ("value", None, "少走些路")
    response, model = send(client, script=[result.model_dump()], text=text, trip=s6_candidate.trip_id)
    assert response["stop_reason"] == "final" and len(model.calls) == 1
    assert response["rejected"] == [] and any(row["kind"] == "job" for row in response["applied"])
    card, = (row["card"] for row in response["questions"] if row["fields"] == ["walking_limit"])
    assert card["walking_limit_quote"] == walking.quote
    assert [option["label"] for option in card["options"]] == ["2 公里", "3 公里", "5 公里", "不限"]
    document = requirements.current_document(db_session, db_session.get(Trip, s6_candidate.trip_id))
    assert document["walking_limit"]["state"] == "unset" and document["pace"]["value"] == "relaxed"


def test_prompt_budget_planning_example_prefills_amount_without_lookup(client, db_session, planning_catalog):
    path = Path(__file__).parents[1] / "bianliang/assistant/prompts/xiaobianliang.md"
    text = "我想花50块在开封玩一天，帮我安排行程"
    section = path.read_text().split(f'输入：“{text}”', 1)[1]
    example = re.search(r"```json\n(.*?)\n```", section, re.DOTALL).group(1)
    result = AgentResult.model_validate_json(example)
    change, = result.requirement_changes
    assert result.planning_request and result.answer is None and result.arrange_request is None
    assert change.field == "budget" and change.value == {"amount_minor": 5000, "currency": "CNY", "period": "day"}
    assert change.part_quotes.model_dump(exclude_none=True) == {"amount": "50块", "period": "玩一天"}
    trip = trip_with_interests(db_session, [("place:park", "want")])
    response, model = send(client, script=[result.model_dump()], text=text, trip=trip.trip_id)
    assert response["stop_reason"] == "final" and len(model.calls) == 1
    assert not db_session.get(AgentTurn, UUID(response["turn_id"])).tool_calls
    # 总纲 v1.4：要问预算口径时先不排；没说“剩”就是总额，只剩“每人还是所有人”要问。
    assert response["rejected"] == [] and not any(row["kind"] == "job" for row in response["applied"])
    assert "把上面这些填完就开始安排。" in response["display_text"]
    card = next(row["card"] for row in response["questions"] if row["fields"] == ["budget"])
    assert card["prefill"]["amount_minor"] == 5000 and card["missing_parts"] == ["per"]
    assert card["prefill"]["mode"] == "total" and card["prefill"]["period"] == "day" and card["then_plan"] is True
    assert requirements.current_document(db_session, trip)["budget"]["state"] == "unset"


@pytest.mark.parametrize("kind,text", [
    ("interest_change", "素材篮没有变化：没找到要改的项目，它可能不在素材篮里。"),
    ("requirement_update", "这条消息没有改动任何内容，可以换个说法再试一次。"),
])
def test_turn_without_answer_or_changes_is_never_blank(client, kind, text):
    response, _ = send(client, {"intents": [{"kind": kind}]}, text="把龙亭删掉")
    assert response["outcome_lines"][-1]["text"] == text and response["display_text"]
    assert ("view_basket" == response["outcome_lines"][-1].get("action")) == (kind == "interest_change")


@pytest.mark.parametrize("basis,shown", [("tools", True), ("none", False)])
def test_change_turn_without_changes_shows_only_tool_backed_answer(client, planning_catalog, basis, shown):
    text = "明天晚上没有《大宋·东京梦华》场次，因此不执行替换。"
    final = {"intents": [{"kind": "interest_change"}],
             "answer": {"text": text, "basis": basis, "evidence": [0] if basis == "tools" else []}}
    response, _ = send(client, text="如果明晚有东京梦华就把铁塔换成清明上河园", script=[
        ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:park", "date": "2026-11-17"})]), final, final])
    assert (response["visible_answer"] == text) == shown
    assert (text in response["display_text"]) == shown
    assert bool(response["outcome_lines"]) == (not shown)
