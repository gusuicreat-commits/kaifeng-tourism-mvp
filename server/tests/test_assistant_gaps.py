import json
from datetime import date, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select

from bianliang.content.models import PriceRule
from bianliang.content.repo import list_catalog
from bianliang.requirements.models import Question
from bianliang.requirements.service import ask_question
from bianliang.workflow.gaps import next_gap_group
from bianliang.workflow.models import AgentTurn, Conversation, Message, WorkflowRun
from bianliang.workspace.models import Trip
from scripts import assistant_gaps
from scripts.source_routes import Registry, default_route
from scripts.weekly_freshness import RouteIndex, add_assistant_gaps, markdown, tally
from tests.assistant_helpers import send
from tests.planning_helpers import PlanningCatalog
from tests.s3_helpers import change, patch, requirements
from tests.test_assistant_workflow import trip_with_interests
from tests.test_requirements import VALUES
from tests.test_workspace import OWNER, create_trip, put_item

TIME = ("先定时间和人数", ["dates", "party"])
TRANSPORT = ("从哪出发、到哪结束", ["start_point", "end_point"])
MEALS = ("吃饭和预算", ["meal_authorizations", "budget"])
BUDGET = ("预算", ["budget"])
ALL_FIELDS = TIME[1] + TRANSPORT[1] + BUDGET[1]


@pytest.mark.parametrize("missing, expected", [
    (ALL_FIELDS, TIME),
    (MEALS[1], MEALS),
    (["budget", "party", "day_windows"], (TIME[0], ["party"])),
    (["budget", "transport_modes", "start_point"], (TRANSPORT[0], ["start_point"])),
    (["day_windows", "transport_modes"], None),
    (["budget", "future_field"], BUDGET),
    (["future_field"], ("还有这些出行信息需要你填写", ["future_field"])),
    ([], None),
])
def test_next_gap_group_order_and_fallback(missing, expected):
    assert next_gap_group(missing) == expected


def answer(client, question_id, revision, fields, *, values=VALUES):
    response = client.post(f"/api/v2/questions/{question_id}/answers", headers=OWNER, json={
        "expected_revision": revision,
        "answers": [{"field": field, "state": "value", "value": values[field]} for field in fields],
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def detailed_trip(client, planning_catalog):
    return put_item(client, create_trip(client), "place:park", priority="want")



def test_start_named_in_chat_asks_for_its_location_before_planning(client, db_session, planning_catalog):
    # 12-07: “从开封站出发”只记下名字，小汴梁说条件已齐，规划跑完才报缺起点。
    trip = trip_with_interests(db_session)
    patch(client, {"trip_id": str(trip.trip_id)}, [change(name, VALUES[name]) for name in ("dates", "party", "end_point", "budget")])
    result, _ = send(client, {"intents": [{"kind": "requirement_update"}], "requirement_changes": [
        {"field": "start_point", "state": "value", "value": {"label": "开封站", "coordinate_system": "unknown"},
         "quote": "从开封站出发"}]}, text="从开封站出发", trip=trip.trip_id)
    saved = requirements(client, {"trip_id": str(trip.trip_id)})
    assert saved["fields"]["start_point"]["value"]["label"] == "开封站"
    assert saved["missing_key_requirements"] == ["start_point"]
    question, = result["questions"]
    assert (question["card"]["title"], question["fields"]) == (TRANSPORT[0], ["start_point"])
    assert not any(row.get("action") == "generate_plan" for row in result["outcome_lines"])


@pytest.mark.parametrize("confirmed", [False, True])
def test_answered_conversation_cards_continue_without_model_and_restore_next_step(client, db_session, planning_catalog, confirmed):
    trip_id = (trip_with_interests(db_session).trip_id if confirmed else
               put_item(client, create_trip(client), "place:park", priority="want")["trip_id"])
    result, model = send(client, {"intents": [{"kind": "planning_request"}]}, text="帮我安排",
                         trip=trip_id)
    calls = len(model.calls)
    assert result["job"] is None
    assert {row["kind"] for row in result["outcome_lines"]} == {"question", "next_step"}
    codes = [reason["code"] for reason in result["rejected"][0]["reasons"]]
    assert codes == (["missing_key_requirements"] if confirmed else ["interests_not_confirmed", "missing_key_requirements"])
    conversation = result["conversation_id"]
    question, = result["questions"]
    revision = 0
    for title, fields in (TIME, TRANSPORT, BUDGET):
        assert question["card"]["title"] == title
        assert question["fields"] == fields and question["conversation_ref"] == conversation
        assert requirements(client, result)["open_questions"] == [question]
        receipt = answer(client, question["question_id"], revision, fields)
        assert not receipt["rejected"]
        revision, question = receipt["revision"], receipt["next_question"]
    assert question is None and receipt["missing_key_requirements"] == []
    assert receipt["next_step"] == ({"kind": "next_step", "text": "条件已经齐了，可以生成方案", "action": "generate_plan"}
        if confirmed else {"kind": "next_step", "text": "出行条件已填好，请确认你想玩和想吃的项目", "action": "confirm_interests"})
    assert len(model.calls) == calls
    assert requirements(client, result)["open_questions"] == []
    history = client.get(f"/api/v2/assistant/conversations/{conversation}", headers=OWNER).json()
    assert len(history["messages"]) == 3
    message = history["messages"][-1]
    assert message["message_id"] == receipt["follow_up_message_id"]
    assert message["outcome_lines"] == [receipt["next_step"]] and message["visible_answer"] is None
    planned, _ = send(client, {"planning_request": True}, text="生成方案", conversation=conversation)
    if confirmed:
        assert planned["job"]["status"] == "queued"
    else:
        assert planned["job"] is None
        assert planned["outcome_lines"] == [receipt["next_step"]]


def test_model_key_question_is_replaced_but_feedback_card_is_kept(client, db_session):
    result, _ = send(client, {"intents": [{"kind": "feedback"}], "questions": [
        {"fields": ["dates", "party"], "card": {"title": "模型挑选的条件"}, "reason": "缺条件"},
        {"fields": ["day_windows", "transport_modes"], "card": {"title": "有默认值的条件"}, "reason": "缺条件"},
        {"fields": ["pace"], "card": {"title": "想怎么调整？", "options": ["减少站点"]}, "reason": "方向不清"},
    ]}, text="帮我调整一下")
    assert {row["card"]["title"]: row["fields"] for row in result["questions"]} == {"想怎么调整？": ["pace"], TIME[0]: TIME[1]}
    turn = db_session.get(AgentTurn, UUID(result["turn_id"]))
    assert set(turn.context_digest["missing_key_requirements"]) == set(ALL_FIELDS)
    assert turn.context_digest["next_gap_group"] == TIME[1]


def test_existing_covering_card_is_reused_and_partial_answer_does_not_advance(client, db_session, detailed_trip):
    trip_id = UUID(detailed_trip["trip_id"])
    existing = ask_question(db_session, trip_id, [*TIME[1], "pace"], {"title": "已有的卡片"})
    db_session.commit()
    result, _ = send(client, {"planning_request": True}, text="开始规划", trip=trip_id)
    assert [row["question_id"] for row in result["questions"]] == [str(existing.question_id)]
    assert result["questions"][0]["conversation_ref"] == result["conversation_id"]
    assert db_session.scalar(select(func.count()).select_from(Question)) == 1
    assert not any(row["kind"] == "not_applied" for row in result["outcome_lines"])

    other = patch(client, detailed_trip, [change(field, VALUES[field]) for field in TIME[1] + ["pace"]])
    assert requirements(client, detailed_trip)["open_questions"] == []
    result, _ = send(client, {"planning_request": True}, text="继续规划", conversation=result["conversation_id"])
    question, = result["questions"]
    receipt = answer(client, question["question_id"], other["revision"], ["start_point"])
    assert receipt["next_question"] is None and receipt["next_step"] is None
    assert requirements(client, detailed_trip)["open_questions"][0]["question_id"] == question["question_id"]


def test_condition_page_and_non_conversation_card_do_not_start_followups(client, db_session, s3_trip):
    patch(client, s3_trip, [change("party", VALUES["party"])])
    assert requirements(client, s3_trip)["open_questions"] == []
    existing = ask_question(db_session, UUID(s3_trip["trip_id"]), ["dates"], {"title": "日期"})
    db_session.commit()
    result = answer(client, existing.question_id, 1, ["dates"])
    assert result["next_question"] is None and result["next_step"] is None
    assert requirements(client, s3_trip)["open_questions"] == []


def test_in_progress_conversation_card_does_not_resume_predeparture_questions(client, db_session, s3_trip):
    trip_id = UUID(s3_trip["trip_id"])
    request = {"questions": [{"fields": ["pace"], "card": {"title": "节奏"}, "reason": "方向不清"}]}
    result, _ = send(client, request, text="太累", trip=trip_id)
    db_session.get(Trip, trip_id).lifecycle = "in_progress"
    db_session.commit()
    existing, = result["questions"]
    result = answer(client, existing["question_id"], 0, ["pace"])
    assert result["next_question"] is None and result["next_step"] is None
    assert requirements(client, s3_trip)["open_questions"] == []


def test_stale_meals_are_asked_and_stale_day_windows_remain_flagged(client, detailed_trip):
    patch(client, detailed_trip, [change(field, VALUES[field]) for field in [*ALL_FIELDS, "day_windows", "meal_authorizations"]])
    new_dates = {"start_date": "2026-11-19", "end_date": "2026-11-19"}
    current = patch(client, detailed_trip, [change("dates", new_dates)])
    assert current["missing_key_requirements"] == ["meal_authorizations"]
    assert {row["field"] for row in current["needs_recheck"]} == {"day_windows", "meal_authorizations"}
    result, _ = send(client, {"planning_request": True}, text="帮我安排", trip=detailed_trip["trip_id"])
    first, = result["questions"]
    assert first["fields"] == ["meal_authorizations"]
    receipt = answer(client, first["question_id"], current["revision"], ["meal_authorizations"],
                     values={"meal_authorizations": {"meals": [], "snack_substitutions": []}})
    assert not receipt["rejected"] and receipt["next_question"] is None
    assert receipt["needs_recheck"] == [{"field": "day_windows", "reason": "outside_dates"}]


def test_open_legacy_gap_card_omits_defaulted_fields(client, db_session, detailed_trip):
    trip_id = UUID(detailed_trip["trip_id"])
    existing = ask_question(db_session, trip_id, ["dates", "day_windows", "party"],
                            {"title": TIME[0], "purpose": "requirement_gap"})
    ask_question(db_session, trip_id, ["transport_modes"], {"purpose": "requirement_gap"})
    db_session.commit()
    result, _ = send(client, {"planning_request": True}, text="开始规划", trip=trip_id)
    question, = result["questions"]
    assert question["question_id"] == str(existing.question_id) and question["fields"] == TIME[1]
    assert requirements(client, detailed_trip)["open_questions"] == [question]


AS_OF = date(2026, 11, 27)
DAY = "2026-11-25"
CONVERSATION = UUID("01234567-1234-1234-1234-123456789abc")


def tool(name, status, arguments=None, reason=None):
    return {"name": name, "arguments": arguments or {},
            "result": {"status": status, "gaps": [{"reason": reason}] if reason else []}}


@pytest.fixture
def log_turn(db_session):
    conversation = Conversation(conversation_id=CONVERSATION, owner_ref="private-owner-ref")
    db_session.add(conversation)
    db_session.flush()
    run = WorkflowRun(conversation_id=conversation.conversation_id, stage="collect", waiting_for={}, versions={})
    db_session.add(run)
    db_session.flush()

    def add(content, *calls, intent="question", basis="tools", created=DAY + "T10:00:00+08:00", reply=None):
        created_at = datetime.fromisoformat(created)
        message = Message(conversation_id=conversation.conversation_id, role="user", channel="text", content=content,
                          created_at=created_at)
        db_session.add(message)
        db_session.flush()
        turn = AgentTurn(run_id=run.run_id, message_id=message.message_id, stage=run.stage, allowed_tools=[],
                         context_digest={}, tool_calls=list(calls), applied={}, rejected=[], model_name="fixture",
                         stop_reason="final", latency_ms=0, usage={}, created_at=created_at,
                         result={"answer": {"basis": basis}, "intents": [{"kind": intent}] if intent else []})
        db_session.add(turn)
        db_session.flush()
        if reply is not None:
            message.turn_id = turn.turn_id
            db_session.add(Message(conversation_id=conversation.conversation_id, role="assistant", channel="text",
                                   content=reply, turn_id=turn.turn_id, created_at=created_at + timedelta(seconds=1)))

    return add


def test_three_categories_and_weekly_todos(db_session, log_turn):
    catalog = PlanningCatalog(db_session)
    catalog.vendor("第一楼", catalog.place("寺后街", "restaurant", catalog=False).place_id)
    catalog.place("清明上河园")
    catalog.program("大宋·东京梦华", "清明上河园")
    route = default_route(("program", "大宋·东京梦华", "session"), "https://example.com/show", {}, None, "大宋·东京梦华")

    for kind in ("food", "place"):
        assert not list_catalog(db_session, kind, "第一楼", 10, 0)["items"]
    log_turn("第一楼人均多少钱", *(tool("catalog_search", "empty", {"q": "第一楼", "type": kind})
                             for kind in ("food", "place")))
    log_turn("晚上想去第一楼", tool("catalog_search", "empty", {"q": "开封 晚上 第一楼", "type": "place"}))
    sessions = tool("sessions_on_date", "empty", {"item_id": "program:大宋·东京梦华", "date": DAY}, "no_sessions_for_date")
    log_turn("如果明天晚上有《大宋·东京梦华》就去", sessions, sessions, intent="interest_change")
    log_turn("东京梦华今晚有场次吗", sessions)
    log_turn("你推荐一下开封晚上有什么好玩的", *(tool("catalog_search", "empty", {"q": query})
                                     for query in ("开封 晚上 演出", "开封 夜景", "清明上河园 晚上")), intent=None)
    log_turn("别家新店在哪里", tool("catalog_search", "empty", {"q": "开封 别家新店"}))
    log_turn("工具参数错误", tool("catalog_search", "invalid_args", {"q": "无效参数"}))

    result = assistant_gaps.analyze(db_session, RouteIndex(Registry(routes=[route])), AS_OF)
    assert result["counts"] == {"search_miss": 1, "data_gap": 2, "vague": 1}
    assert result["invalid_args"] == 1
    search, = result["search_miss"]
    assert search["count"] == 2 and [item["item_id"] for item in search["objects"]] == ["vendor:第一楼"]
    generic, = result["vague"]
    assert generic["count"] == 1 and generic["examples"][0]["text"] == "你推荐一下开封晚上有什么好玩的"
    known, = [row for row in result["data_gap"] if row["objects"]]
    assert known["count"] == 2 and known["route_ids"] == [route.route_id]
    assert known["evidence"] == [{"reason": "no_sessions_for_date", "fact_type": "session", "date": DAY}]
    unknown, = [row for row in result["data_gap"] if not row["objects"]]
    assert unknown["keyword"] == "别家新店" and unknown["route_status"] == "new_source_needed"

    original = {"metric": "existing", "route_ids": []}
    weekly = {"summary": {"gap_tasks": tally([original])}, "gap_tasks": [original]}
    add_assistant_gaps(weekly, result)
    assert weekly["assistant_gaps"] == result and weekly["gap_tasks"][0] == original
    assert weekly["summary"]["gap_tasks"] == {"total": 3, "existing_route": 1, "new_source_needed": 2}
    added = [row for row in weekly["gap_tasks"] if row.get("source") == "visitor_question"]
    assert len(added) == 2
    assert any(row["object"].get("item_id") == "program:大宋·东京梦华" and row["dates"] == [DAY] for row in added)


def test_question_basis_partial_and_current_facts(db_session, log_turn):
    catalog = PlanningCatalog(db_session)
    catalog.place("已知园")
    catalog.place("缺营业园")
    catalog.opening("已知园", day=date.fromisoformat(DAY))
    catalog.program("活动甲", "已知园", day=date.fromisoformat(DAY))
    log_turn("已知园几点开门", basis="none")
    log_turn("缺营业园几点开门", basis="none")
    log_turn("晚上可以去缺营业园吗", tool("catalog_detail", "partial",
                                   {"item_id": "place:缺营业园", "date": DAY}, "no_rule_for_date"))
    log_turn("活动甲下午有场次吗", tool("sessions_on_date", "empty", {"item_id": "program:活动甲", "date": DAY},
                                  "no_sessions_in_window"))
    log_turn("先前没查到活动甲", tool("sessions_on_date", "empty", {"item_id": "program:活动甲", "date": DAY},
                                "no_sessions_for_date"))
    log_turn("我目前行程安排怎么样", basis="none")
    log_turn("谢谢", basis="none", intent="smalltalk")
    log_turn("已解释", basis="tools")

    result = assistant_gaps.analyze(db_session, RouteIndex(Registry()), AS_OF)
    assert result["questions_without_basis"] == 3
    assert result["counts"] == {"search_miss": 2, "data_gap": 1, "vague": 2}
    missing, = result["data_gap"]
    assert missing["count"] == 2 and missing["route_status"] == "new_source_needed"
    assert missing["evidence"] == [{"reason": "no_rule_for_date", "fact_type": "opening", "date": DAY}]
    assert {row["evidence"][0]["reason"] for row in result["vague"]} == {"no_sessions_in_window", "answer_without_basis"}


def test_window_is_local_and_excludes_report_day(db_session, log_turn):
    routes = RouteIndex(Registry())
    log_turn("窗口外更早", basis="none", created="2026-11-19T15:59:59+00:00")
    log_turn("窗口内下界", basis="none", created="2026-11-19T16:00:00+00:00")
    log_turn("报告日零时", basis="none", created="2026-11-26T16:00:00+00:00")
    result = assistant_gaps.analyze(db_session, routes, AS_OF)
    assert (result["start"], result["end_exclusive"], result["turns"]) == ("2026-11-20", "2026-11-27", 1)
    empty = assistant_gaps.analyze(db_session, routes, AS_OF, days=1)
    assert empty["turns"] == 0 and empty["counts"] == {"search_miss": 0, "data_gap": 0, "vague": 0}
    assert "近 1 天" in assistant_gaps.markdown(empty)


def test_named_per_capita_question_checks_applicable_rules(db_session, log_turn):
    catalog = PlanningCatalog(db_session)
    place = catalog.place("测试街", "restaurant", catalog=False)
    catalog.vendor("只知单品价", place.place_id)
    catalog.vendor("人均有据", place.place_id)
    for identity, unit in (("只知单品价", "serving"), ("人均有据", "person")):
        catalog.add(PriceRule, price_rule_id="price:" + identity, object_type="vendor", object_id=identity,
                    audience="general", amount_minor=4000, currency="CNY", unit=unit)
        log_turn(identity + "人均多少钱", basis="none")

    route = default_route(("vendor", "只知单品价", "per_capita"), "https://example.com/menu", {}, None, "只知单品价")
    result = assistant_gaps.analyze(db_session, RouteIndex(Registry(routes=[route])), AS_OF)
    miss, = result["search_miss"]
    assert miss["objects"][0]["item_id"] == "vendor:人均有据"
    gap, = result["data_gap"]
    assert gap["evidence"] == [{"reason": "price_rules_missing", "fact_type": "per_capita", "date": DAY}]
    assert gap["route_ids"] == [route.route_id]


@pytest.mark.parametrize("private", ["13800138000", "+86 138-0013-8000", "41020219900101001X", "123456789012345",
                                    "test@example.com", "0371-12345678", "https://example.com/user", str(CONVERSATION)])
def test_redaction_catches_sensitive_spans_crossing_excerpt_limit(private):
    question = "前" * 37 + " " + private + " 截断后的信息"
    scrubbed = assistant_gaps.excerpt(question)
    assert scrubbed == "前" * 35 + "[已隐去]"
    assert len(scrubbed) <= 40


def test_no_private_fields_in_weekly_output(db_session, log_turn):
    log_turn("手机 13800138000 邮箱 test@example.com " + "长" * 80,
             tool("catalog_search", "empty", {"q": "13800138000"}))
    result = assistant_gaps.analyze(db_session, RouteIndex(Registry()), AS_OF)
    weekly = {"as_of": AS_OF.isoformat(), "through": "2026-12-27", "due_through": "2026-12-11",
              "summary": dict.fromkeys(("expiry_window", "due_within_14_days", "gap_tasks"), tally([])),
              "scope": {"catalog": dict.fromkeys(("place", "vendor", "food", "program"), {}), "note": "",
                        "unmatched_program_ids": []}, "expiries": [], "dates": {}, "gap_tasks": []}
    add_assistant_gaps(weekly, result)
    text = markdown(weekly)
    serialized = json.dumps(weekly, ensure_ascii=False)
    for output in (text, serialized):
        assert "13800138000" not in output and "test@example.com" not in output
        assert str(CONVERSATION) not in output and "01234567" in output and "private-owner-ref" not in output
        assert "已隐去" in output
    assert len(result["vague"][0]["examples"][0]["text"]) <= 40
    assert "## 游客问到但查不到（近 7 天）" in text


def test_weekly_memory_followups_match_window_boundary_and_pair_reply(db_session, log_turn):
    start = datetime.fromisoformat(f"{DAY}T10:00:00+08:00")

    def add(role, content, offset):
        db_session.add(Message(conversation_id=CONVERSATION, role=role, channel="text", content=content,
                               created_at=start + timedelta(minutes=offset)))

    add("user", "要在铁塔复拍老照片", -7 * 24 * 60)
    add("user", "我妈腿脚不好", -6 * 24 * 60)
    for index in range(15):
        add("assistant" if index % 2 == 0 else "user", f"闲聊消息 {index}", index)
    log_turn("刚才我说过我妈腿脚不好，能少走吗？手机 13800138000", created=(start + timedelta(minutes=15)).isoformat(),
             reply="记得，给你改为尽量少走路。联系 test@example.com " + "长" * 40)
    log_turn("还记得我之前说的“在铁塔复拍老照片”吗？", created=(start + timedelta(minutes=16)).isoformat())
    add("assistant", "这是独立卡片回执，不是上一条的回答", 17)
    log_turn("上次说的那个呢？", created=(start + timedelta(minutes=18)).isoformat(), reply="你指哪个地点？")
    add("user", "还记得吗？这条在报告日，不纳入统计。", 2 * 24 * 60)
    db_session.flush()

    result = assistant_gaps.analyze(db_session, RouteIndex(Registry()), AS_OF)
    inside, outside, manual = result["memory_followups"]
    assert [(row["window"], row["message_count"]) for row in (inside, outside, manual)] == [
        ("inside", 18), ("outside", 20), ("manual", 22),
    ]
    assert "已隐去" in inside["text"] and "已隐去" in inside["answer"]
    assert len(inside["answer"]) <= 40 and outside["answer"] is None and manual["answer"] == "你指哪个地点？"
    rendered = assistant_gaps.markdown(result)
    assert all(phrase in rendered for phrase in ("窗口内", "窗口外", "需人工看", "未存回复"))
    assert "13800138000" not in rendered and "test@example.com" not in rendered
    assert assistant_gaps.reference_window('我说过“我妈腿脚不好”', ["我妈腿脚不好", "我妈腿脚不好"]) == "manual"


BUDGET_TEXT = "我想花50块在开封玩一天，帮我安排行程"
BUDGET_RAW = {"intents": [{"kind": "requirement_update"}, {"kind": "planning_request"}], "planning_request": True,
              "requirement_changes": [{"field": "budget", "state": "value", "quote": "花50块",
                                       "value": {"amount_minor": 5000, "currency": "CNY", "period": "day"},
                                       "part_quotes": {"amount": "50块", "period": "玩一天"}}]}


@pytest.mark.parametrize("planning", [True, False])
def test_budget_scope_card_holds_planning_until_answered(client, db_session, planning_catalog, planning):
    # 对话理解总纲 v1.4：说了预算又要求安排时先问完预算再排；答完卡片、条件齐了自动开始。
    trip = trip_with_interests(db_session)
    ref = {"trip_id": str(trip.trip_id)}
    patch(client, ref, [change("dates", {"start_date": "2026-11-18", "end_date": "2026-11-18"}),
                        *(change(field, VALUES[field]) for field in ("party", "start_point", "end_point", "meal_authorizations"))])
    raw = BUDGET_RAW if planning else {**BUDGET_RAW, "intents": [{"kind": "requirement_update"}], "planning_request": False}
    result, model = send(client, raw, text=BUDGET_TEXT, trip=trip.trip_id)
    assert result["job"] is None and not any(row["kind"] == "job" for row in result["applied"])
    question, = result["questions"]
    card = question["card"]
    assert card["missing_parts"] == ["per"] and card["title"] == "预算还要确认：按每人还是所有人"
    assert card["prefill"]["mode"] == "total" and card["prefill"]["period"] == "day"
    assert card.get("then_plan", False) is planning
    assert ("答完预算就开始安排。" in result["display_text"]) is planning
    calls = len(model.calls)
    receipt = client.post(f"/api/v2/questions/{question['question_id']}/answers", headers=OWNER, json={
        "expected_revision": requirements(client, ref)["revision"],
        "answers": [{"field": "budget", "state": "value", "strength": "soft", "value": {**card["prefill"], "per": "person"}}]})
    assert receipt.status_code == 200, receipt.text
    step = receipt.json()["next_step"]
    assert len(model.calls) == calls
    if planning:
        assert step["text"] == "条件齐了，开始为你安排行程，完成后就能预览。" and step.get("action") is None
        job = client.get(f"/api/v2/planning-jobs/{step['job_id']}", headers=OWNER).json()
        assert job["trip_id"] == str(trip.trip_id) and job["status"] == "queued"
    else:
        assert step == {"kind": "next_step", "text": "条件已经齐了，可以生成方案", "action": "generate_plan"}


def test_held_planning_starts_after_the_last_gap_card_in_any_order(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    ref = {"trip_id": str(trip.trip_id)}
    patch(client, ref, [change(field, VALUES[field]) for field in ("start_point", "end_point", "meal_authorizations")])
    raw = {**BUDGET_RAW, "requirement_changes": [{**BUDGET_RAW["requirement_changes"][0], "value": {"amount_minor": 5000, "currency": "CNY"},
                                                  "part_quotes": {"amount": "50块"}}]}
    result, _ = send(client, raw, text=BUDGET_TEXT, trip=trip.trip_id)
    assert result["job"] is None and "把上面这些填完就开始安排。" in result["display_text"]
    cards = {tuple(question["fields"]): question for question in result["questions"]}
    assert set(cards) == {("budget",), ("dates", "party")}
    assert all(question["card"]["then_plan"] for question in cards.values())
    gap = answer(client, cards[("dates", "party")]["question_id"], requirements(client, ref)["revision"], ["dates", "party"],
                 values={**VALUES, "dates": {"start_date": "2026-11-18", "end_date": "2026-11-18"}})
    assert gap["next_question"]["question_id"] == cards[("budget",)]["question_id"] and gap["next_step"] is None
    budget = cards[("budget",)]["card"]
    receipt = client.post(f"/api/v2/questions/{cards[('budget',)]['question_id']}/answers", headers=OWNER, json={
        "expected_revision": gap["revision"], "answers": [{"field": "budget", "state": "value", "strength": "soft",
                                                           "value": {**budget["prefill"], "per": "person", "period": "trip"}}]}).json()
    assert receipt["next_step"]["job_id"] and receipt["next_step"]["text"].startswith("条件齐了")
