from datetime import UTC, date, datetime, timedelta
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text as sql_text
from sqlalchemy.exc import IntegrityError

from bianliang.assistant.client import ModelReply, ToolCall
from bianliang.content.models import CatalogItem
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.requirements.models import Question, RequirementRevision
from bianliang.requirements.service import ask_question, current_document
from bianliang.workflow.models import AgentTurn, ChangeProposal, Conversation, Message
from bianliang.workflow.state import read_state
from bianliang.workspace import schemas, service as workspace
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.models import BasketItem, InterestSnapshot, Trip
from tests.assistant_helpers import accept, interest, req, search_catalog, send
from tests.planning_helpers import DAY, document, enqueue, worker
from tests.s3_helpers import change, patch, requirements
from tests.test_requirements import VALUES
from tests.test_workspace import OWNER, create_trip

OWNER_REF = OWNER["X-BL-Owner"]


def trip_with_interests(session, selections=None):
    trip = workspace.create_trip(session, OWNER_REF, "kaifeng")
    for identity, priority in selections or [("place:park", "want")]:
        workspace.put_item(session, trip.trip_id, OWNER_REF, identity,
            schemas.BasketItemWrite(expected_revision=trip.basket_revision, priority=priority))
    workspace.confirm_interests(session, trip.trip_id, OWNER_REF, trip.basket_revision)
    session.commit()
    return trip


@pytest.mark.parametrize(("note", "expected"), [
    (None, None), ("", None), ("  ", None), ("想陪爸爸照着老照片复拍", "想陪爸爸照着老照片复拍"),
    ("字" * 200, "字" * 200), ("字" * 201, "字" * 200 + "…"),
], ids=("missing", "empty", "whitespace", "handwritten", "at-limit", "truncated"))
def test_basket_note_only_enriches_model_context(client, db_session, planning_catalog, note, expected):
    trip = trip_with_interests(db_session)
    snapshot = db_session.get(InterestSnapshot, trip.current_interest_snapshot_id)
    entries = list(snapshot.entries)
    revision = trip.basket_revision
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:park",
                       schemas.BasketItemWrite(expected_revision=revision, note=note))
    db_session.commit()

    response, model = send(client, script=[ModelReply(tool_calls=[ToolCall("trip_state", {})]), {}], trip=trip.trip_id)
    prompt = json.loads(model.calls[0]["messages"][1]["content"])
    item, = prompt["basket"]
    assert ("note" in item) == (expected is not None) and item.get("note") == expected
    plain = {key: value for key, value in item.items() if key != "note"}
    assert set(plain) == {"item_id", "title", "priority", "rank"}
    turn = db_session.get(AgentTurn, UUID(response["turn_id"]))
    assert turn.context_digest["basket"] == [plain]
    assert turn.tool_calls[0]["result"]["data"]["basket"] == [plain]
    assert read_state(db_session, trip.trip_id, OWNER_REF)["basket"] == [plain]

    public = client.get(f"/api/v2/trips/{trip.trip_id}", headers=OWNER).json()
    assert public["basket"]["play"]["want"][0]["note"] == note
    assert public["basket_revision"] == revision + (note is not None)
    assert public["needs_interest_confirmation"] is (note is not None)
    assert trip.current_interest_snapshot_id == snapshot.snapshot_id
    assert snapshot.entries == entries == prompt["interest_snapshot"]["entries"]
    assert public["current_interest_snapshot"]["snapshot_id"] == str(snapshot.snapshot_id)
    assert set(public["current_interest_snapshot"]) == {"snapshot_id", "basket_revision", "created_at"}
    assert all("note" not in entry for entry in entries)


def test_recent_messages_use_previous_sixteen_in_conversation_order(client, db_session):
    current = "文字相同也不是同一条消息"
    first, other = Conversation(owner_ref=OWNER_REF), Conversation(owner_ref=OWNER_REF)
    db_session.add_all([first, other])
    db_session.flush()
    start = datetime.now(UTC) - timedelta(days=1)
    history = [{"role": "user" if index % 2 == 0 else "assistant",
                "content": current if index == 18 else f"历史消息 {index}"} for index in range(20)]
    db_session.add_all(Message(conversation_id=first.conversation_id, channel="text",
                               created_at=start + timedelta(seconds=index), **row)
                       for index, row in reversed(list(enumerate(history))))
    db_session.add(Message(conversation_id=other.conversation_id, role="user", channel="text", content="其他会话"))
    db_session.commit()

    response, model = send(client, text=current, conversation=first.conversation_id)
    prompt = json.loads(model.calls[0]["messages"][1]["content"])
    assert prompt["current_message"] == current
    assert prompt["recent_messages"] == history[-16:]
    assert db_session.get(AgentTurn, UUID(response["turn_id"])).context_digest["recent_messages"] == history[-16:]
    _, first_turn = send(client, text=current)
    assert json.loads(first_turn.calls[0]["messages"][1]["content"])["recent_messages"] == []


def conversation_with_quote(session, trip, role, text, *, newer=0):
    conversation = Conversation(owner_ref=OWNER_REF, trip_id=trip.trip_id)
    session.add(conversation)
    session.flush()
    start = datetime.now(UTC) - timedelta(minutes=1)
    source = Message(conversation_id=conversation.conversation_id, channel="text", role=role,
                     content=text, created_at=start)
    session.add(source)
    session.add_all(Message(conversation_id=conversation.conversation_id, channel="text", role="user",
                            content=f"补充消息 {index}", created_at=start + timedelta(seconds=index))
                    for index in range(1, newer + 1))
    session.commit()
    return conversation, source


@pytest.mark.parametrize("mixed", [False, True])
def test_historical_requirement_waits_for_confirmation(client, db_session, mixed):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    conversation, source = conversation_with_quote(db_session, trip, "user", "我妈腿脚 不好，每天走两公里左右。", newer=15)
    changes = [req("walking_limit", {"max_km": 2}, "腿脚不好", strength="soft")]
    if mixed:
        changes.insert(0, req("pace", "relaxed", "轻松点"))
    result, model = send(client, {"requirement_changes": changes}, trip=trip.trip_id,
                         conversation=conversation.conversation_id, text="明天怎么安排轻松点？")
    assert len(model.calls) == 1 and result["rejected"] == []
    assert [row["field"] for row in result["applied"] if row["kind"] == "requirement"] == (["pace"] if mixed else [])
    assert current_document(db_session, trip)["walking_limit"]["state"] == "unset"
    assert trip.requirement_revision == int(mixed)
    proposal, = result["proposals"]
    assert proposal["kind"] == "relax_requirement"
    assert proposal["payload"]["quote_turn"] == "history"
    assert proposal["payload"]["message_id"] == str(source.message_id)
    assert proposal["expected_versions"]["requirement_revision"] == int(mixed)
    assert "提议：将步行上限" in result["display_text"] and "2 公里" in result["display_text"]
    assert "依据你之前说的‘腿脚不好’" in result["display_text"]
    assert result["confirmation_buttons"][0]["enabled"]
    assert accept(client, proposal)["requirement_revision"] == int(mixed) + 1
    condition = current_document(db_session, trip)["walking_limit"]
    assert condition["value"] == {"max_km": 2} and condition["strength"] == "soft"
    assert condition["provenance"] == {"channel": "card", "proposal_id": proposal["proposal_id"]}
    assert db_session.get(ChangeProposal, UUID(proposal["proposal_id"])).status == "accepted"


def test_historical_walking_concern_asks_instead_of_proposing_a_number(client, db_session):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    conversation, _ = conversation_with_quote(db_session, trip, "user", "我妈腿脚不好。")
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 2}, "腿脚不好", strength="hard"),
                                                       req("pace", "relaxed", "轻松点")]},
                       trip=trip.trip_id, conversation=conversation.conversation_id, text="明天怎么安排轻松点？")
    question, = response["questions"]
    assert question["fields"] == ["walking_limit"] and question["card"]["walking_limit_quote"] == "腿脚不好"
    assert response["proposals"] == [] and response["rejected"] == []
    document = current_document(db_session, trip)
    assert document["walking_limit"]["state"] == "unset" and document["pace"]["value"] == "relaxed"


@pytest.mark.parametrize(("role", "newer"), [("assistant", 0), ("user", 16)])
def test_history_quote_rejects_assistant_and_outside_window(client, db_session, role, newer):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    conversation, _ = conversation_with_quote(db_session, trip, role, "腿脚不好", newer=newer)
    result, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 2}, "腿脚不好")]},
                     trip=trip.trip_id, conversation=conversation.conversation_id, text="怎么安排？")
    assert result["proposals"] == [] and trip.requirement_revision == 0
    assert result["rejected"] == [{"kind": "requirement_changes", "index": 0,
                                   "reason": "quote_not_in_message", "field": "walking_limit"}]


def test_current_quote_takes_precedence_over_history(client, db_session):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    conversation, _ = conversation_with_quote(db_session, trip, "user", "步行最多两公里。")
    result, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 2}, "最多两公里")]},
                     trip=trip.trip_id, conversation=conversation.conversation_id, text="还是步行最多两公里。")
    assert result["proposals"] == [] and result["rejected"] == []
    assert current_document(db_session, trip)["walking_limit"]["value"] == {"max_km": 2}


def test_historical_requirement_proposal_expires_on_revision_change(client, db_session):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    conversation, _ = conversation_with_quote(db_session, trip, "user", "腿脚不好，每天走两公里左右。")
    result, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 2}, "腿脚不好")]},
                     trip=trip.trip_id, conversation=conversation.conversation_id, text="怎么安排？")
    proposal, = result["proposals"]
    send(client, {"requirement_changes": [req("party", {"size": 3}, "三个人")]}, trip=trip.trip_id, text="我们三个人。")
    assert accept(client, proposal, status=409)["detail"] == "proposal_stale"
    assert current_document(db_session, trip)["walking_limit"]["state"] == "unset"


def test_historical_budget_and_interest_do_not_create_cards(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    conversation, _ = conversation_with_quote(db_session, trip, "user", "加进去，预算一千五。")
    result, _ = send(client, {"requirement_changes": [req("budget", {"amount_minor": 150000}, "预算一千五")],
                             "interest_changes": [interest(action="remove", quote="加进去")]},
                     trip=trip.trip_id, conversation=conversation.conversation_id, text="怎么安排？")
    assert {row["kind"]: row["reason"] for row in result["rejected"]} == {
        "requirement_changes": "quote_not_in_message", "interest_changes": "quote_not_in_message"}
    assert result["proposals"] == [] and trip.requirement_revision == 0
    assert all("budget" not in question["fields"] for question in result["questions"])


def test_historical_day_window_only_proposes_the_quoted_edge(client, db_session):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    conversation, _ = conversation_with_quote(db_session, trip, "user", "早上十点出发。")
    result, _ = send(client, {"requirement_changes": [req("day_windows",
        {"default": {"start": "10:00", "end": "17:00"}}, "早上十点")]}, trip=trip.trip_id,
        conversation=conversation.conversation_id, text="怎么安排？")
    proposal, = result["proposals"]
    assert proposal["payload"]["to"]["value"]["default"] == {"start": "10:00", "end": "21:30"}
    assert trip.requirement_revision == 0


@pytest.mark.parametrize("initial_trip", [False, True])
@pytest.mark.parametrize("remove_timing", [None, {"quote": "晚上", "period": "晚上"}])
def test_spoken_add_and_remove_write_basket_and_snapshot(client, db_session, planning_catalog, initial_trip, remove_timing):
    db_session.get(CatalogItem, "place:park").title = "万岁山武侠城"
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng") if initial_trip else None
    db_session.commit()
    result, _ = send(client, script=[search_catalog("万岁山"), {"interest_changes": [interest(quote="帮我加入")]}],
                     text="我想去万岁山玩，帮我加入", trip=trip.trip_id if trip else None)
    trip = workspace.get_trip(db_session, UUID(result["trip_id"]), OWNER_REF)
    snapshot = db_session.get(InterestSnapshot, trip.current_interest_snapshot_id)
    assert [(row["kind"], row["action"], row["priority"]) for row in result["applied"]] == [("interest", "add", "want")]
    assert not result["proposals"] and db_session.scalar(select(func.count()).select_from(ChangeProposal)) == 0
    assert [(entry["item_id"], entry["priority"]) for entry in snapshot.entries] == [("place:park", "want")]
    assert db_session.scalar(select(BasketItem).where(BasketItem.removed_at.is_(None))).expression == {
        "channel": "text", "quote": "帮我加入"}
    assert result["outcome_lines"] == [{"kind": "saved", "text": "已把「万岁山武侠城」加入想去", "action": "view_basket"}]
    turn = db_session.get(AgentTurn, UUID(result["turn_id"]))
    assert turn.stage == ("interest" if initial_trip else "browse")
    assert not snapshot.is_partial and trip.current_itinerary_version_id is None

    remove_text = "我又不想晚上去了，给我删掉" if remove_timing else "我又不想去了，给我删掉"
    removed, model = send(client, {"interest_changes": [interest("remove", quote="给我删掉", timing=remove_timing)]},
                          text=remove_text, conversation=result["conversation_id"])
    trip = workspace.get_trip(db_session, trip.trip_id, OWNER_REF)
    empty = db_session.get(InterestSnapshot, trip.current_interest_snapshot_id)
    assert empty.entries == [] and empty.snapshot_id != snapshot.snapshot_id
    assert db_session.scalar(select(BasketItem).where(BasketItem.removed_at.is_(None))) is None
    assert removed["outcome_lines"][0]["text"] == "已从素材篮移除「万岁山武侠城」"
    assert len(model.calls) == 1
    if remove_timing:
        assert removed["rejected"] == [
            {"kind": "interest_timing", "item_id": "place:park", "reason": "timing_not_allowed"}]
        assert removed["outcome_lines"][1] == {"kind": "not_applied", "text": "万岁山武侠城的时间未采用：原话里没有这个时间。"}
    else:
        assert not removed["rejected"]

    rejected, _ = send(client, {"interest_changes": [interest("remove", quote="删掉")]},
                       text="删掉", conversation=result["conversation_id"],
                       page_context={"route": "/place/park", "item_id": "place:park"})
    assert [row["reason"] for row in rejected["rejected"]] == ["interest_not_found"]
    assert workspace.get_trip(db_session, trip.trip_id, OWNER_REF).current_interest_snapshot_id == empty.snapshot_id


@pytest.mark.parametrize("conflict", [False, True])
def test_two_spoken_additions_share_one_snapshot_and_transaction(client, db_session, planning_catalog, monkeypatch, conflict):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    db_session.commit()
    if conflict:
        put_item = workspace.put_item

        def conflict_on_second(session, trip_id, owner, item_id, body):
            if item_id == "food:cake":
                raise WorkspaceError(409, "revision_conflict")
            return put_item(session, trip_id, owner, item_id, body)

        monkeypatch.setattr(workspace, "put_item", conflict_on_second)
    raw = {"interest_changes": [interest(quote="加景区"), interest(item="food:cake", quote="加糖糕")],
           "requirement_changes": [req("party", {"size": 2}, "两人")]}
    result, _ = send(client, script=[search_catalog("park"), search_catalog("cake"), raw],
                     text="两人，加景区、加糖糕", trip=trip.trip_id, status=409 if conflict else 200)
    trip = workspace.get_trip(db_session, trip.trip_id, OWNER_REF)
    snapshots = db_session.scalars(select(InterestSnapshot).where(InterestSnapshot.trip_id == trip.trip_id)).all()
    if conflict:
        assert result["detail"] == "revision_conflict"
        assert snapshots == [] and trip.basket_revision == trip.requirement_revision == 0
        for table in (Message, AgentTurn, BasketItem, RequirementRevision, PlanningJob):
            assert db_session.scalar(select(func.count()).select_from(table)) == 0
    else:
        assert len(snapshots) == 1 and trip.current_interest_snapshot_id == snapshots[0].snapshot_id
        assert {entry["item_id"] for entry in snapshots[0].entries} == {"place:park", "food:cake"}
        assert [row["item_id"] for row in result["applied"] if row["kind"] == "interest"] == ["place:park", "food:cake"]


def test_many_conditions_quote_validation_and_item_tolerance(client, db_session):
    result, _ = send(client, {"requirement_changes": [
        req("transport_modes", ["transit"], "公交"), req("party", {"size": 2}, "两个人"),
        req("budget", {"amount_minor": 150000}, "预算一千五"),
        req("pace", "relaxed", "慢点走"), {"field": "rest", "state": "bad"}],
        "questions": [{"fields": ["budget"], "card": {"title": "预算按人还是全体、每日还是全程、总额还是剩余？"}, "reason": "口径未明"}]},
        text="明天公交，两个人，预算一千五", channel="voice")
    trip = db_session.get(Trip, UUID(result["trip_id"]))
    document = current_document(db_session, trip)
    assert document["transport_modes"]["value"] == ["transit"]
    assert document["party"]["value"]["size"] == 2
    assert document["party"]["provenance"] == {"channel": "voice", "quote": "两个人"}
    assert document["budget"]["state"] == "unset"
    assert {r["reason"] for r in result["rejected"]} >= {"malformed_item", "quote_not_in_message"}
    questions = {tuple(question["fields"]): question["card"] for question in result["questions"]}
    assert set(questions) == {("budget",), ("dates",)}
    assert questions[("budget",)]["missing_parts"] == ["per", "period"]
    assert questions[("dates",)]["title"] == "先定时间和人数"
    assert trip.requirement_revision == 1


def test_three_clear_conditions_and_date_applied_in_one_revision(client, db_session):
    budget = {"amount_minor": 150000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total"}
    result, _ = send(client, {"requirement_changes": [req("transport_modes", ["transit"], "公交"),
        req("party", {"size": 2}, "两个人"), req("budget", budget, "全程两人总共一千五",
            part_quotes={"per": "两人", "period": "全程", "mode": "总共"}),
        req("dates", {"start_date": "2026-11-19", "end_date": "2026-11-19"}, "明天")]},
        text="明天公交，两个人，全程两人总共一千五")
    trip = db_session.get(Trip, UUID(result["trip_id"]))
    assert trip.requirement_revision == 1
    assert {row["field"] for row in result["applied"] if row["kind"] == "requirement"} == {
        "dates", "party", "transport_modes", "budget",
    }
    assert [question["fields"] for question in result["questions"]] == [["start_point", "end_point"]]
    assert not result["rejected"]


def test_unspoken_window_stays_unset_and_triggers_first_card(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    result, _ = send(client, {"requirement_changes": [
        req("day_windows", {"default": {"start": "09:00", "end": "18:00"}}, "玩一天"),
    ], "planning_request": True}, text="下周六玩一天，帮我排个行程", trip=trip.trip_id)
    trip = db_session.get(Trip, UUID(result["trip_id"]))
    assert current_document(db_session, trip)["day_windows"]["state"] == "unset"
    assert trip.requirement_revision == 0
    assert any(row.get("reason") == "time_not_in_quote" for row in result["rejected"])
    assert {"kind": "not_applied", "text": "你没有说具体几点，我先不填每日时间。"} in result["outcome_lines"]
    assert result["questions"][0]["fields"] == ["dates", "party"]
    assert result["questions"][0]["card"]["title"] == "先定时间和人数"


@pytest.mark.parametrize(("quote", "window", "expected", "notice"), [
    ("明天十点出发", {"start": "10:00", "end": "24:00"}, {"start": "10:00", "end": "21:30"},
     "已记下 10:00 出发，结束时间按默认 21:30，要改可以直接告诉我。"),
    ("明天晚上八点结束", {"end": "20:00"}, {"start": "09:00", "end": "20:00"},
     "已记下 20:00 结束，出发时间按默认 09:00，要改可以直接告诉我。"),
    ("晚上十点出发", {"start": "22:00"}, None,
     "出发时间晚于默认结束时间 21:30，请告诉我几点结束。"),
    ("早上九点结束", {"end": "09:00"}, None,
     "结束时间等于默认出发时间 09:00，请告诉我几点出发。"),
])
def test_one_spoken_edge_uses_the_default_for_the_other_edge(client, db_session, planning_catalog, quote, window, expected, notice):
    trip = trip_with_interests(db_session)
    result, model = send(client, {"intents": [{"kind": "planning_request"}], "requirement_changes": [
        req("day_windows", {"default": window}, quote),
    ]}, text=f"{quote}，帮我排一下", trip=trip.trip_id)
    trip = db_session.get(Trip, UUID(result["trip_id"]))
    saved = current_document(db_session, trip)["day_windows"]
    if expected is None:
        assert saved["state"] == "unset" and trip.requirement_revision == 0
        assert any(row.get("reason") == "window_crosses_midnight" for row in result["rejected"])
    else:
        assert saved["state"] == "value" and trip.requirement_revision == 1
        assert saved["value"] == {"default": expected, "overrides": {}}
        assert saved["provenance"]["quote"] == quote
        assert not any(row.get("field") == "day_windows" for row in result["rejected"])
    assert {"kind": "not_applied" if expected is None else "saved", "text": notice} in result["outcome_lines"]
    assert notice in result["display_text"]
    assert len(model.calls) == 1
    question, = result["questions"]
    assert question["fields"] == ["dates", "party"]
    assert question["card"]["title"] == "先定时间和人数"


def test_conflicting_default_does_not_start_planning(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    patch(client, {"trip_id": trip.trip_id}, [
        change(field, VALUES[field]) for field in ("dates", "party", "start_point", "end_point", "budget")
    ])
    quote = "晚上十点出发"
    result, _ = send(client, {"planning_request": True, "requirement_changes": [
        req("day_windows", {"default": {"start": "22:00"}}, quote),
    ]}, text=f"{quote}，帮我规划", trip=trip.trip_id)
    assert result["job"] is None and not result["questions"]
    assert current_document(db_session, trip)["day_windows"]["state"] == "unset"


def test_spoken_override_uses_that_days_effective_window(client, db_session):
    default = {"start": "09:00", "end": "21:30"}
    day = "2026-11-23"
    quote = "第三天十点出发"
    result, _ = send(client, {"requirement_changes": [
        req("dates", {"start_date": "2026-11-21", "end_date": day}, "周六到周一"),
        req("day_windows", {"overrides": {day: {"start": "10:00"}}}, quote),
    ]}, text=f"周六到周一，{quote}")
    trip = db_session.get(Trip, UUID(result["trip_id"]))
    assert not result["rejected"]
    assert current_document(db_session, trip)["day_windows"]["value"] == {
        "default": default, "overrides": {day: {"start": "10:00", "end": "21:30"}},
    }
    assert f"{day} 已记下 10:00 出发，结束时间按默认 21:30" in result["display_text"]

    quote = "第三天晚上八点结束"
    result, _ = send(client, {"requirement_changes": [
        req("day_windows", {"overrides": {day: {"end": "20:00"}}}, quote),
    ]}, text=quote, trip=trip.trip_id)
    assert not result["rejected"]
    assert current_document(db_session, trip)["day_windows"]["value"] == {
        "default": default, "overrides": {day: {"start": "10:00", "end": "20:00"}},
    }
    assert "按默认" not in result["display_text"]


def test_spoken_window_saves_and_third_day_change_only_moves_departure(client, db_session):
    default = {"start": "09:00", "end": "18:00"}
    result, _ = send(client, {"requirement_changes": [
        req("dates", {"start_date": "2026-11-21", "end_date": "2026-11-23"}, "周六到周一"),
        req("day_windows", {"default": default}, "早上九点到晚上六点"),
    ]}, text="周六到周一，早上九点到晚上六点")
    trip = db_session.get(Trip, UUID(result["trip_id"]))
    assert not result["rejected"]
    assert current_document(db_session, trip)["day_windows"]["value"] == {"default": default, "overrides": {}}

    quote = "十点出发"
    result, _ = send(client, {"requirement_changes": [
        req("day_windows", {"default": {"start": "10:00", "end": "24:00"}}, quote),
    ]}, text=quote, trip=trip.trip_id)
    assert not result["rejected"]
    default = {"start": "10:00", "end": "18:00"}
    assert current_document(db_session, trip)["day_windows"]["value"] == {"default": default, "overrides": {}}
    assert "按默认" not in result["display_text"]

    quote = "第三天十一点出发"
    day = "2026-11-23"
    windows = {"default": default, "overrides": {day: {"start": "11:00", "end": "24:00"}}}
    result, _ = send(client, {"requirement_changes": [req("day_windows", windows, quote)]}, text=quote, trip=trip.trip_id)
    assert not result["rejected"]
    windows["overrides"][day]["end"] = "18:00"
    assert current_document(db_session, trip)["day_windows"]["value"] == windows


def test_interruption_keeps_budget_question_and_job_current(client, db_session, planning_catalog):
    job = enqueue(db_session, [("place:park", "want")])
    trip = db_session.get(Trip, job.trip_id)
    question = ask_question(db_session, trip.trip_id, ["spiciness"], {"title": "口味"})
    db_session.commit()
    before = (trip.requirement_revision, trip.current_interest_snapshot_id)
    result, _ = send(client, script=[ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:park", "date": "2026-11-17"})]),
        {"intents": [{"kind": "question"}], "answer": {"text": "当天营业资料见查询结果。", "evidence": [0]}}],
        text="清明上河园晚上有什么", trip=trip.trip_id)
    assert result["resume"]["pending_question_ids"] == [str(question.question_id)]
    assert result["stage"] == "preparing" and result["job"]["is_current_input"]
    assert (trip.requirement_revision, trip.current_interest_snapshot_id) == before
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 1
    turn = db_session.get(AgentTurn, UUID(result["turn_id"]))
    assert turn.tool_calls[0]["arguments"]["date"] == "2026-11-17" and turn.tool_calls[0]["status"] == "ok"


def test_collect_budget_question_survives_date_specific_query(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    question = ask_question(db_session, trip.trip_id, ["budget"], {"title": "预算"})
    db_session.commit()
    result, _ = send(client, trip=trip.trip_id, text="晚上有什么节目", script=[
        ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "program:show1", "date": "2026-11-18"})]),
        {"intents": [{"kind": "question"}], "answer": {"text": "缺少这一天的场次。", "evidence": [0]}}])
    assert result["stage"] == "collect" and result["resume"]["pending_question_ids"] == [str(question.question_id)]
    assert trip.requirement_revision == 0
    turn = db_session.get(AgentTurn, UUID(result["turn_id"]))
    data = turn.tool_calls[0]["result"]["data"]
    assert data["sessions"]["items"] == []
    assert data["sessions"]["date"] == "2026-11-18"


def test_background_finish_during_question_resumes_latest_candidate(client, db_session, planning_catalog, planning_sessions):
    job = enqueue(db_session, [("place:park", "want")])
    db_session.commit()

    def finish(messages, tools):
        assert worker(planning_sessions).run_once()
        return {"answer": {"text": "查询结束。", "evidence": []}}

    result, _ = send(client, script=[finish], trip=job.trip_id, text="你好")
    assert result["stage"] == "candidate"
    assert result["job"]["status"] == "succeeded" and result["candidate"]["confirmable"]


def test_question_and_add_in_one_message(client, db_session, planning_catalog):
    result, _ = send(client, text="那里几点关门，明天把它加进去", script=[
        ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:park", "date": "2026-11-17"})]),
        {"intents": [{"kind": "question"}, {"kind": "interest_change"}],
         "answer": {"text": "查询资料记载当天20点关门，仍需注意核验范围。", "evidence": [0]},
         "interest_changes": [interest(quote="明天把它加进去")]}])
    assert result["answer"]["evidence"] == [0] and not result["proposals"]
    assert db_session.scalar(select(func.count()).select_from(BasketItem)) == 1


def group_result(window="13:00", day="2026-11-17"):
    return {"requirement_changes": [req("party", {"size": 3}, "三个人")],
        "interest_changes": [interest("remove", "program:show1", "取消上午场"),
                             interest("add", "program:show2", "换到下午场")],
        "groups": [{"group_key": "switch", "premise": {"kind": "session_exists", "item_id": "program:show2", "date": day,
                   "window_start": window, "window_end": "18:00"},
                    "actions": [{"kind": "interest_changes", "index": 0}, {"kind": "interest_changes", "index": 1}]}]}


@pytest.mark.parametrize("start,day,status", [("13:00", "2026-11-17", "failed"),
                                               ("10:00", "2026-11-17", "satisfied"),
                                               ("13:00", "2026-11-18", "pending")])
def test_group_premise_independent_party_and_atomic_accept(client, db_session, planning_catalog, start, day, status):
    trip = trip_with_interests(db_session, [("program:show1", "want")])
    result, _ = send(client, script=[search_catalog("show2"), group_result(start, day)],
                     trip=trip.trip_id, text="三个人，只有能换到下午场，才取消上午场")
    assert current_document(db_session, trip)["party"]["value"]["size"] == 3
    assert {p["premise_status"] for p in result["proposals"]} == {status}
    assert len({p["group_id"] for p in result["proposals"]}) == 1
    snapshot = db_session.get(InterestSnapshot, trip.current_interest_snapshot_id)
    assert [e["item_id"] for e in snapshot.entries] == ["program:show1"]
    if status == "satisfied":
        receipt = accept(client, result["proposals"][0])
        assert [e["item_id"] for e in receipt["snapshot"]["entries"]] == ["program:show2"]
        assert len(receipt["accepted_proposal_ids"]) == 2
        assert all(row.status == "accepted" for row in db_session.scalars(select(ChangeProposal)))
    else:
        accept(client, result["proposals"][0], status=409)
        assert "关联修改" in result["display_text"]


def test_malformed_group_does_not_release_cancel_action(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session, [("program:show1", "must")])
    raw = group_result()
    raw["groups"][0]["premise"]["kind"] = "unknown"
    result, _ = send(client, raw, trip=trip.trip_id, text="三个人，只有能换到下午场，才取消上午场")
    assert result["proposals"] == []
    assert any(r["reason"] == "malformed_item" for r in result["rejected"])
    assert trip.requirement_revision == 1


@pytest.mark.parametrize("priority", [None, "must", "want", "backup"])
def test_backup_requires_real_priority(client, db_session, planning_catalog, priority):
    trip = trip_with_interests(db_session, [("place:park", "want"), ("food:cake", "backup")])
    result, _ = send(client, {"interest_changes": [interest("adopt_backup", "food:cake", "采用糖糕", priority=priority)]},
                     trip=trip.trip_id, text="采用糖糕")
    if priority not in ("must", "want"):
        assert not result["proposals"] and result["rejected"][0]["reason"] == "priority_required"
    else:
        assert not result["proposals"]
        snapshot = db_session.get(InterestSnapshot, UUID(result["versions"]["interest_snapshot_id"]))
        assert next(e for e in snapshot.entries if e["item_id"] == "food:cake")["priority"] == priority


def test_direct_add_keeps_other_basket_changes_unconfirmed_and_replays(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:otherpark", schemas.BasketItemWrite(expected_revision=trip.basket_revision))
    db_session.commit()
    result, _ = send(client, script=[search_catalog("cake"), {"interest_changes": [interest(item="food:cake")]}],
                     text="加进去", trip=trip.trip_id, event="add-cake")
    assert not result["proposals"]
    snapshot = db_session.get(InterestSnapshot, UUID(result["versions"]["interest_snapshot_id"]))
    assert {e["item_id"] for e in snapshot.entries} == {"place:park", "food:cake"}
    assert snapshot.is_partial
    count = db_session.scalar(select(func.count()).select_from(InterestSnapshot))
    repeated, model = send(client, text="加进去", trip=trip.trip_id, event="add-cake")
    assert repeated == result and not model.calls
    assert db_session.scalar(select(func.count()).select_from(InterestSnapshot)) == count
    confirmed = workspace.confirm_interests(db_session, trip.trip_id, OWNER_REF, trip.basket_revision)[0]
    assert {e["item_id"] for e in confirmed.entries} == {"place:park", "food:cake", "place:otherpark"}
    assert not confirmed.is_partial


def test_proposal_stale_and_owner_checks(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session, [("program:show1", "want")])
    result, _ = send(client, script=[search_catalog("show2"), group_result("10:00")],
                     text="三个人，只有下午有场次才取消上午场并换到下午场", trip=trip.trip_id)
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:otherpark", schemas.BasketItemWrite(expected_revision=trip.basket_revision))
    db_session.commit()
    assert accept(client, result["proposals"][0], status=409)["detail"] == "proposal_stale"
    response = client.get(f"/api/v2/assistant/conversations/{result['conversation_id']}", headers={"X-BL-Owner": "other"})
    assert response.status_code == 404
    assert client.post("/api/v2/assistant/messages", json={"event_id": "x", "text": "hi"}).status_code == 401


def test_event_idempotence_and_append_only_turn(client, db_session, planning_catalog):
    result, _ = send(client, script=[search_catalog("park"), {"interest_changes": [interest()]}], text="加进去", event="event1")
    replay, model = send(client, {}, text="different", event="event1")
    assert replay == result and len(model.calls) == 0
    replay, model = send(client, {}, text="different", event="event1", conversation=result["conversation_id"])
    assert replay == result and len(model.calls) == 0
    assert db_session.scalar(select(func.count()).select_from(AgentTurn)) == 1
    assert db_session.scalar(select(func.count()).select_from(Message)) == 2
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(sql_text("UPDATE agent_turns SET stage='other'"))
    view = client.get(f"/api/v2/assistant/conversations/{result['conversation_id']}", headers=OWNER).json()
    assert len(view["messages"]) == 2 and view["run"]["stage"] == "collect"


@pytest.mark.parametrize("existing_conversation", [False, True])
def test_message_retry_after_lost_response_runs_model_once(client, db_session, existing_conversation):
    conversation = send(client)[0]["conversation_id"] if existing_conversation else None
    text, event = "你好，小汴梁", uuid4().hex
    answer = {"intents": [{"kind": "smalltalk"}], "answer": {"text": "你好！", "basis": "none"}}
    result, model = send(client, answer, text=text, event=event, conversation=conversation)
    replay, retry_model = send(client, answer, text=text, event=event, conversation=conversation)

    assert replay == result
    assert len(model.calls) == 1 and not retry_model.calls
    user_messages = list(db_session.scalars(select(Message).where(
        Message.conversation_id == UUID(result["conversation_id"]), Message.role == "user", Message.content == text,
    )))
    assert len(user_messages) == 1 and user_messages[0].event_id == event


def test_fatigue_question_without_guessing_and_no_repeat_when_answered(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    raw = {"intents": [{"kind": "feedback"}], "questions": [{"fields": ["pace", "walking_limit", "rest"],
        "card": {"title": "想怎么调整？", "options": ["减少步行", "减少站点", "增加休息"]}, "reason": "方向不清"}]}
    result, _ = send(client, raw, text="太累", trip=trip.trip_id)
    assert result["questions"][0]["card"]["options"] == ["减少步行", "减少站点", "增加休息"]
    assert trip.requirement_revision == 0
    repeat, _ = send(client, raw, text="太累", conversation=result["conversation_id"])
    assert repeat["questions"][0]["question_id"] == result["questions"][0]["question_id"]
    changed, _ = send(client, {"requirement_changes": [req("pace", "relaxed", "少排点")], "questions": raw["questions"]},
                      text="少排点", conversation=result["conversation_id"])
    assert trip.requirement_revision == 1
    assert any(q["fields"] == ["walking_limit", "rest"] for q in changed["questions"])


def test_planning_prerequisites_and_idempotent_active_job(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    result, _ = send(client, {"planning_request": True}, text="开始规划", trip=trip.trip_id)
    assert result["job"] is None and result["rejected"][0]["detail"] == "planning_prerequisites_failed"
    job = enqueue(db_session, [], trip_id=trip.trip_id)
    db_session.commit()
    result, _ = send(client, {"planning_request": True}, text="开始规划", trip=trip.trip_id)
    assert result["applied"][0] == {"kind": "job", "job_id": str(job.job_id), "created": False}


EVENING = {"start": "18:00", "end": "22:00", "time_label": "晚上"}


def timed_interest(text, *, timing=None, priority=None, planning_request=False, rank=None):
    return {"intents": [{"kind": "interest_change"}], "answer": None,
            "interest_changes": [interest("add", "place:otherpark", text, priority=priority, rank=rank, timing=timing)],
            "clarifications": [], "planning_request": planning_request}


@pytest.mark.parametrize(("priority", "stored_priority", "stored_rank", "receipt"), [
    (None, "must", 3, "已记下：「万岁山武侠城」安排在晚上（18:00–22:00）"),
    ("want", "want", None, "已把「万岁山武侠城」改为想去，安排在晚上（18:00–22:00）"),
])
def test_existing_interest_saves_soft_timing_without_planning_a_first_candidate(
        client, db_session, planning_catalog, priority, stored_priority, stored_rank, receipt):
    trip = workspace.create_trip(db_session, OWNER_REF, "kaifeng")
    db_session.get(CatalogItem, "place:otherpark").title = "万岁山武侠城"
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:otherpark",
                       schemas.BasketItemWrite(expected_revision=0, priority="must", rank=3))
    db_session.commit()
    text = "晚上去万岁山"
    response, _ = send(client, timed_interest(text, timing={"quote": "晚上", "period": "晚上"}, priority=priority),
                       text=text, trip=trip.trip_id)
    row, = response["applied"]
    assert row["already_present"] is (priority is None)
    snapshot = db_session.get(InterestSnapshot, UUID(response["versions"]["interest_snapshot_id"]))
    entry, = snapshot.entries
    assert (entry["priority"], entry["rank"], entry["expression"]["timing"]) == (stored_priority, stored_rank, EVENING)
    assert row["timing"] == EVENING
    assert response["outcome_lines"] == [{"kind": "saved", "action": "view_basket",
                                          "text": f"{receipt}，排方案时会尽量照办"}]
    assert response["answer"] is None and response["job"] is None
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip.trip_id)) == 0


@pytest.fixture
def initial_timing_candidate(db_session, planning_sessions):
    job = enqueue(db_session, [("place:otherpark", "must", 3)], document(
        day_windows={"default": {"start": "09:00", "end": "21:30"}, "overrides": {}}))
    db_session.commit()
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    db_session.refresh(job)
    assert job.status == "succeeded" and job.result_ref.get("candidate_id")
    return job


@pytest.mark.parametrize("planning_request", [False, True], ids=["automatic", "also-explicit"])
def test_timing_refreshes_an_unconfirmed_candidate_once(
        client, db_session, planning_sessions, initial_timing_candidate, planning_request):
    old_job = initial_timing_candidate
    trip = db_session.get(Trip, old_job.trip_id)
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:park", schemas.BasketItemWrite(
        expected_revision=trip.basket_revision, priority="backup"))
    db_session.commit()
    text = "晚上去那里"
    timing = {"quote": "晚上", "period": "晚上"}
    response, _ = send(client, timed_interest(text, timing=timing, planning_request=planning_request), text=text, trip=trip.trip_id)
    interest_row, job_row = response["applied"]
    assert interest_row["timing"] == EVENING
    assert job_row == {"kind": "job", "job_id": response["job"]["job_id"], "created": True}
    assert response["itinerary_version_id"] is None and not response["rejected"]
    assert "开始为你安排行程，完成后就能预览。" in response["display_text"]
    new_job = db_session.get(PlanningJob, UUID(job_row["job_id"]))
    assert new_job.kind == "initial" and new_job.idempotency_key == response["turn_id"]
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip.trip_id)) == 2
    inputs = db_session.get(PlanningInputSnapshot, new_job.input_snapshot_id)
    snapshot = db_session.get(InterestSnapshot, inputs.interest_snapshot_id)
    assert not snapshot.is_partial and {row["item_id"] for row in snapshot.entries} == {"place:otherpark", "place:park"}
    assert next(row for row in snapshot.entries if row["item_id"] == "place:otherpark")["expression"]["timing"] == EVENING
    assert worker(planning_sessions).run_once(job_id=new_job.job_id)
    from tests.test_replan_s10 import saved_candidate

    candidate = saved_candidate(planning_sessions, new_job)
    assert candidate and any(row["item_id"] == "place:otherpark" and 18 * 60 <= row["start"] < 22 * 60
                             for row in candidate.days[0]["activities"])
    repeat = "就晚上去那里"
    response, _ = send(client, timed_interest(repeat, timing=timing), text=repeat, trip=trip.trip_id)
    assert not response["applied"] and response["candidate"]["candidate_id"] == str(candidate.candidate_id)
    assert response["versions"]["interest_snapshot_id"] == str(snapshot.snapshot_id)
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip.trip_id)) == 2


def test_timing_is_saved_when_candidate_refresh_lacks_prerequisites(client, db_session, initial_timing_candidate):
    trip_id = initial_timing_candidate.trip_id
    patch(client, {"trip_id": trip_id}, [change("start_point", state="unset")])
    text = "下午3点去那里"
    timing = {"quote": "下午3点", "period": "下午", "clock": "15:00"}
    response, _ = send(client, timed_interest(text, timing=timing), text=text, trip=trip_id)
    row, question = response["applied"]
    assert question["kind"] == "question" and response["questions"][0]["fields"] == ["start_point"]
    assert row["timing"] == {"start": "15:00", "time_label": "15:00"}
    snapshot = db_session.get(InterestSnapshot, UUID(response["versions"]["interest_snapshot_id"]))
    assert snapshot.entries[0]["expression"]["timing"] == row["timing"]
    assert response["rejected"] == [{"kind": "auto_replan", "detail": "planning_prerequisites_failed",
        "reasons": [{"code": "missing_key_requirements", "fields": ["start_point"]}]}]
    assert "安排在15:00 左右，排方案时会尽量照办" in response["display_text"]
    assert not any(line["kind"] == "not_applied" for line in response["outcome_lines"])
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip_id)) == 1


def test_priority_without_timing_refreshes_a_candidate(client, db_session, initial_timing_candidate):
    trip_id = initial_timing_candidate.trip_id
    text = "那里改为想去"
    response, _ = send(client, {"interest_changes": [interest("change_priority", "place:otherpark", text, priority="want")]},
                       text=text, trip=trip_id)
    row, job = response["applied"]
    assert row["priority"] == "want" and "timing" not in row
    assert job["kind"] == "job" and job["created"]
    assert "已把「otherpark」改为想去" in response["display_text"]
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip_id)) == 2


@pytest.mark.parametrize(("field", "value", "text", "strength", "explicit"), [
    ("pace", "relaxed", "走慢点别排太满", "soft", False),
    ("pace", "relaxed", "走慢点别排太满，帮我排", "soft", True),
    ("walking_limit", {"max_km": 3}, "每天最多走3公里", "hard", False),
    ("visit_durations", {"place:otherpark": {"minutes": 180}}, "那座园子给三个小时", None, False),
    ("dietary_exclusions", [{"text": "羊肉过敏", "tag": "allergy", "excludes": ["lamb"]}], "我对羊肉过敏", "hard", False),
    ("transport_modes", ["transit", "walk"], "只坐公交和走路", None, False),
    ("free_days", [str(DAY)], "当天不用安排了", "soft", False),
])
def test_saved_condition_refreshes_a_candidate_once(client, db_session, initial_timing_candidate,
                                                     field, value, text, strength, explicit):
    trip_id = initial_timing_candidate.trip_id
    response, _ = send(client, {"requirement_changes": [req(field, value, text, strength=strength)],
                               "planning_request": explicit}, text=text, trip=trip_id)
    assert not response["rejected"]
    condition, effect = response["applied"]
    assert condition["field"] == field and effect["kind"] == "job" and effect["created"]
    job = db_session.get(PlanningJob, UUID(effect["job_id"]))
    assert job.kind == "initial" and job.idempotency_key == response["turn_id"]
    inputs = db_session.get(PlanningInputSnapshot, job.input_snapshot_id)
    expected = {**document()[field]["value"], **value} if field == "visit_durations" else value
    assert inputs.requirement_document[field]["value"] == expected
    assert "开始为你安排行程" in response["display_text"]
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip_id)) == 2


@pytest.mark.parametrize("action", ["add", "remove", "change_priority"])
def test_untimed_basket_edit_refreshes_a_candidate(client, db_session, initial_timing_candidate, action):
    trip = db_session.get(Trip, initial_timing_candidate.trip_id)
    if action == "remove":
        workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:park",
                           schemas.BasketItemWrite(expected_revision=trip.basket_revision, priority="want"))
        db_session.commit()
    text = {"add": "把另一座园子加入想去", "remove": "移除这座园子", "change_priority": "这座园子排第一"}[action]
    item = "place:park" if action == "add" else "place:otherpark"
    options = {"priority": "must", "rank": 1} if action == "change_priority" else {}
    raw = {"interest_changes": [interest(action, item, text, **options)]}
    script = [search_catalog("park"), raw] if action == "add" else None
    response, _ = send(client, raw, script=script, text=text, trip=trip.trip_id)
    saved, job = response["applied"]
    assert saved["kind"] == "interest" and "timing" not in saved
    assert job["kind"] == "job" and job["created"]
    assert response["job"]["kind"] == "initial"
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip.trip_id)) == 2


@pytest.mark.parametrize("effect", ["question", "proposal", "rejected", "same-condition", "same-interest", "patch"])
def test_no_actual_conversation_change_does_not_refresh(client, db_session, initial_timing_candidate, effect):
    trip_id = initial_timing_candidate.trip_id
    if effect in ("proposal", "patch"):
        patch(client, {"trip_id": trip_id}, [change("walking_limit", {"max_km": 2}, strength="hard")])
    if effect != "patch":
        text, raw = {
            "question": ("走不了太远", {"questions": [{"fields": ["walking_limit"], "card": {"title": "步行上限"},
                                                          "reason": "游客未说步行距离"}]}),
            "proposal": ("最多走五公里", {"requirement_changes": [req("walking_limit", {"max_km": 5}, "最多走五公里", strength="hard")]}),
            "rejected": ("多安排些", {"requirement_changes": [req("pace", "relaxed", "慢一点")]}),
            "same-condition": ("保持均衡", {"requirement_changes": [req("pace", "balanced", "保持均衡", strength="soft")]}),
            "same-interest": ("它还是必去", {"interest_changes": [interest("add", "place:otherpark", "它还是必去", priority="must")]}),
        }[effect]
        response, _ = send(client, raw, text=text, trip=trip_id)
        assert all(row["kind"] != "job" for row in response["applied"])
        if effect in ("question", "proposal"):
            assert any(row["kind"] == effect for row in response["applied"])
        elif effect == "rejected":
            assert response["rejected"] and not response["applied"]
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip_id)) == 1


@pytest.mark.parametrize("explicit", [False, True])
def test_candidate_refresh_failure_classifies_explicit_request(client, db_session, initial_timing_candidate, explicit):
    trip_id = initial_timing_candidate.trip_id
    patch(client, {"trip_id": trip_id}, [change("start_point", state="unset")])
    text = "走慢一点，帮我排" if explicit else "走慢一点"
    response, _ = send(client, {"requirement_changes": [req("pace", "relaxed", "走慢一点")],
                               "planning_request": explicit}, text=text, trip=trip_id)
    rejected, = response["rejected"]
    assert rejected["kind"] == ("planning_request" if explicit else "auto_replan")
    assert rejected["detail"] == "planning_prerequisites_failed"
    assert response["questions"][0]["fields"] == ["start_point"]
    assert any(row["kind"] == "next_step" for row in response["outcome_lines"]) is explicit
    assert not any(row["kind"] == "not_applied" for row in response["outcome_lines"])
    assert current_document(db_session, db_session.get(Trip, trip_id))["pace"]["value"] == "relaxed"
    assert db_session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip_id)) == 1


def test_partial_crowd_preference_and_explicit_page_patch(client, db_session):
    text = "避开人多的地方"
    response, _ = send(client, {"requirement_changes": [req("crowd_preferences", {"avoid_crowds": True}, text, strength="soft")]},
                       text=text)
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    assert not response["rejected"]
    assert current_document(db_session, trip)["crowd_preferences"]["value"] == {"avoid_crowds": True, "avoid_queues": False}
    assert response["display_text"] == "已保存的条件：客流偏好：避开人多（偏好）"
    value = {"avoid_crowds": False, "avoid_queues": True}
    result = patch(client, {"trip_id": trip.trip_id}, [change("crowd_preferences", value, strength="soft")])
    assert result["fields"]["crowd_preferences"]["value"] == value


@pytest.mark.parametrize(("text", "windows", "expected"), [
    ("中午想找地方歇一个小时", [{"start": "11:00", "end": "14:00", "duration_min": 60}], 1),
    ("下午三点休息半小时", [{"start": "15:00", "end": "18:00", "duration_min": 30}], 1),
    ("下午三点到四点之间歇半小时", [{"start": "15:00", "end": "16:00", "duration_min": 30}], 1),
    ("傍晚六点休息半小时", [{"start": "18:00", "end": "19:30", "duration_min": 30},
                         {"start": "06:00", "end": "19:30", "duration_min": 30}], 2),
    ("中午睡一小时", [{"start": "11:00", "end": "14:00", "duration_min": 60}], 1),
    ("下午三点歇半小时", [{"start": "15:00", "end": "18:00", "duration_min": 30}], 1),
    ("傍晚五点半歇二十分钟", [{"start": "17:30", "end": "19:30", "duration_min": 20}], 1),
    ("中午一点休息半小时", [{"start": "13:00", "end": "14:00", "duration_min": 30}], 1),
    ("中午歇1小时", [{"start": "15:00", "end": "16:00", "duration_min": 60}], 0),
    ("中午歇30分钟", [{"start": "11:00", "end": "14:00", "duration_min": 30},
                    {"start": "11:00", "end": "14:00", "duration_min": 40}], 1),
    ("上午歇四十分钟", [{"start": "08:00", "end": "12:00", "duration_min": 40}], 1),
    ("中午歇一会儿", [{"start": "11:00", "end": "14:00", "duration_min": 60}], 0),
    ("想在中午休息", None, 0),
    ("吃完午饭歇四十分钟", [{"start": "11:00", "end": "14:00", "duration_min": 40}], 0),
    ("吃完午饭歇四十分钟", None, 0),
    ("吃完午饭歇一会儿", None, 0),
    ("饭后休息四十分钟", None, 0),
])
def test_rest_saves_only_windows_supported_by_the_message(client, db_session, text, windows, expected):
    value = {"needed": True} if windows is None else {"needed": True, "windows": windows}
    response, model = send(client, {"requirement_changes": [req("rest", value, text)]}, text=text)
    assert response["stop_reason"] == "final" and len(model.calls) == 1
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    accepted = (windows or [])[:expected]
    assert current_document(db_session, trip)["rest"]["value"] == {"needed": True, "windows": accepted}
    rejected = windows is not None and len(windows) > expected
    assert bool(response["rejected"]) is rejected
    assert ("休息时段未采用：原话里没有这个时间。" in response["display_text"]) is rejected
    saved = "需要休息，时段待补充"
    if accepted:
        window = accepted[0]
        saved = f"{window['start']}–{window['end']} 内休息 {window['duration_min']} 分钟"
    assert "已保存的条件：固定休息：" + saved in response["display_text"]


@pytest.mark.parametrize(("text", "day", "edge", "boundary", "expected", "suffix"), [
    ("第二天下午空出来自由活动", "2026-12-02", "end", "12:00", {"start": "09:00", "end": "12:00"}, "之后"),
    ("明天上午不用安排", "2026-12-01", "start", "12:00", {"start": "12:00", "end": "21:30"}, "之前"),
    ("12月2日晚上自己逛", "2026-12-02", "end", "18:00", {"start": "09:00", "end": "18:00"}, "之后"),
    ("12月1日晚上我们自己逛", "2026-12-01", "end", "18:00", {"start": "09:00", "end": "18:00"}, "之后"),
    ("12月1日下午就不用再安排了", "2026-12-01", "end", "12:00", {"start": "09:00", "end": "12:00"}, "之后"),
    ("第一天上午自由活动", "2026-12-01", "start", "12:00", {"start": "12:00", "end": "21:30"}, "之前"),
    ("后天下午不安排", "2026-12-02", "end", "12:00", {"start": "09:00", "end": "12:00"}, "之后"),
    ("明天上午留给我们自己", "2026-12-01", "start", "12:00", {"start": "12:00", "end": "21:30"}, "之前"),
    ("明天下午自己逛", "2026-12-01", "end", "12:00", {"start": "09:00", "end": "12:00"}, "之后"),
    ("明天想把早上留给家人", "2026-12-01", "start", "12:00", {"start": "12:00", "end": "21:30"}, "之前"),
    ("第一天下午不安排这座园子", "2026-12-01", "end", "12:00", {"start": "09:00", "end": "12:00"}, "之后"),
])
def test_dated_free_period_saves_a_day_override(client, db_session, monkeypatch, text, day, edge, boundary, expected, suffix):
    monkeypatch.setattr("bianliang.workflow.service.local_today", lambda: date(2026, 11, 30))
    dates = {"start_date": "2026-12-01", "end_date": "2026-12-02"}
    date_quote = "12月1日到2日"
    response, _ = send(client, {"requirement_changes": [req("dates", dates, date_quote),
        req("day_windows", {"overrides": {day: {edge: boundary}}}, text)]}, text=f"{date_quote}，{text}")
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    assert not response["rejected"]
    document = current_document(db_session, trip)
    assert document["day_windows"]["value"] == {"default": {"start": "09:00", "end": "21:30"},
                                                   "overrides": {day: expected}}
    assert document["free_days"]["state"] == "unset"
    assert f"12月{int(day[-2:])}日 {expected['start']}–{expected['end']}，{suffix}自由活动" in response["display_text"]


@pytest.mark.parametrize("in_span", [True, False])
def test_required_trip_dates_scope_next_monday_free_period(client, monkeypatch, in_span):
    monkeypatch.setattr("bianliang.workflow.service.local_today", lambda: date(2026, 12, 3))
    date_quote = "12月6日到下周一" if in_span else "12月6日"
    dates = {"start_date": "2026-12-06", "end_date": "2026-12-07" if in_span else "2026-12-06"}
    time_quote = "下周一下午我们自己逛"
    response, _ = send(client, {"requirement_changes": [req("dates", dates, date_quote),
        req("day_windows", {"overrides": {"2026-12-07": {"end": "12:00"}}}, time_quote)]},
        text=f"{date_quote}去开封，{time_quote}")
    fields = requirements(client, response)["fields"]
    assert fields["dates"]["value"] == dates
    if in_span:
        assert not response["rejected"]
        assert fields["day_windows"]["value"]["overrides"]["2026-12-07"] == {"start": "09:00", "end": "12:00"}
    else:
        assert fields["day_windows"]["state"] == "unset"
        assert any(row.get("s3_reason") == "time_not_in_quote" for row in response["rejected"])


@pytest.mark.parametrize(("text", "day", "edge", "asks_for_dates"), [
    ("明天下午我们自己随便转转，不用排", "2026-12-02", "end", True),
    ("后天上午留给我们自己", "2026-12-03", "start", True),
    ("第二天下午空出来", "2026-12-02", "end", False),
])
def test_free_period_without_trip_dates_finishes_without_model_repair(
        client, db_session, monkeypatch, text, day, edge, asks_for_dates):
    monkeypatch.setattr("bianliang.workflow.service.local_today", lambda: date(2026, 12, 1))
    raw = {"requirement_changes": [req("day_windows", {"overrides": {day: {edge: "12:00"}}}, text)]}
    response, model = send(client, script=[raw], text=text)
    assert response["stop_reason"] == "final" and len(model.calls) == 1
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    assert current_document(db_session, trip)["day_windows"]["state"] == "unset"
    view = requirements(client, response)
    if asks_for_dates:
        period = "上午" if edge == "start" else "下午"
        label = f"12月{int(day[-2:])}日{period}"
        assert view["revision"] == 1
        assert [(row["date"], row["label"], row["window"][edge]) for row in view["pending_free_periods"]] == [(day, label, "12:00")]
        assert f"已记下 {label}自己安排，填好出行日期后生效" in response["display_text"]
        assert [question["fields"] for question in response["questions"]] == [["dates"]]
        assert not response["rejected"]
    else:
        assert view["revision"] == 0 and view["pending_free_periods"] == []
        assert not response["questions"]
        assert response["rejected"][0]["reason"] == "time_not_in_quote"


def defer_tomorrow_afternoon(client, monkeypatch, trip=None):
    monkeypatch.setattr("bianliang.workflow.service.local_today", lambda: date(2026, 12, 1))
    text = "明天下午我们自己随便转转，不用排"
    result, _ = send(client, {"requirement_changes": [req("day_windows", {"overrides": {
        "2026-12-02": {"end": "12:00"}}}, text)]}, text=text, trip=trip and trip["trip_id"])
    return result


@pytest.mark.parametrize(("start", "end", "applies"), [
    ("2026-12-01", "2026-12-03", True), ("2026-12-03", "2026-12-03", False),
])
def test_patch_dates_resolves_deferred_period_once(client, monkeypatch, start, end, applies):
    trip = defer_tomorrow_afternoon(client, monkeypatch)
    patch(client, trip, [change("day_windows", {"default": {"start": "10:00", "end": "20:00"}})])
    dates = change("dates", {"start_date": start, "end_date": end})
    saved = patch(client, trip, [dates])
    window = saved["fields"]["day_windows"]["value"]
    assert window["default"] == {"start": "10:00", "end": "20:00"}
    assert window["overrides"] == ({"2026-12-02": {"start": "09:00", "end": "12:00"}} if applies else {})
    expected = ("按你之前说的，12月2日下午不安排。" if applies else
                "你之前说的 12月2日下午自己安排不在这次的日期里，没有采用。")
    assert saved["free_period_notices"] == [expected]
    assert saved["pending_free_periods"] == requirements(client, trip)["pending_free_periods"] == []
    assert patch(client, trip, [dates])["free_period_notices"] == []


def test_patch_names_a_sent_field_it_changed_while_saving(client, monkeypatch):
    # 条件页靠它分辨：存下的每天时间里多了记下的自由时段，不是照着页面发出的内容存的。
    trip = defer_tomorrow_afternoon(client, monkeypatch)
    dates = change("dates", {"start_date": "2026-12-01", "end_date": "2026-12-03"})
    saved = patch(client, trip, [dates, change("day_windows", {"default": {"start": "10:00", "end": "20:00"}})])
    assert saved["adjusted_fields"] == ["day_windows"]
    assert saved["fields"]["day_windows"]["value"]["overrides"] == {"2026-12-02": {"start": "09:00", "end": "12:00"}}
    assert patch(client, trip, [change("pace", "more")])["adjusted_fields"] == []


def test_deferred_period_inherits_default_instead_of_stale_override(client, monkeypatch):
    trip = create_trip(client)
    day = "2026-12-02"
    dates = change("dates", {"start_date": day, "end_date": day})
    patch(client, trip, [dates, change("day_windows", {"default": {"start": "09:00", "end": "20:00"},
                                                       "overrides": {day: {"start": "10:00", "end": "18:00"}}})])
    patch(client, trip, [change("dates", state="unset")])
    defer_tomorrow_afternoon(client, monkeypatch, trip)
    saved = patch(client, trip, [dates])
    assert saved["fields"]["day_windows"]["value"]["overrides"][day] == {"start": "09:00", "end": "12:00"}


@pytest.mark.parametrize("entry", ["text", "card", "same_turn", "same_day_edit"])
def test_conversation_and_card_date_saves_resolve_deferred_period(client, monkeypatch, entry):
    trip = defer_tomorrow_afternoon(client, monkeypatch) if entry != "same_turn" else None
    date_quote = "12月2日到3日"
    dates = {"start_date": "2026-12-02", "end_date": "2026-12-03"}
    expected = {"start": "09:00", "end": "12:00"}
    if entry == "card":
        response = client.post(f"/api/v2/questions/{trip['questions'][0]['question_id']}/answers", headers=OWNER,
                               json={"expected_revision": 1, "answers": [{"field": "dates", "state": "value", "value": dates}]})
        assert response.status_code == 200, response.text
        assert response.json()["free_period_notices"] == ["按你之前说的，12月2日下午不安排。"]
    else:
        changes, text = [req("dates", dates, date_quote)], date_quote
        if entry in ("same_turn", "same_day_edit"):
            time_quote = "2日下午自己逛" if entry == "same_turn" else "2日上午十点到下午五点"
            if entry == "same_day_edit":
                expected = {"start": "10:00", "end": "17:00"}
            override = {"end": "12:00"} if entry == "same_turn" else expected
            changes.append(req("day_windows", {"overrides": {"2026-12-02": override}}, time_quote))
            text += "，" + time_quote
        reply, model = send(client, {"requirement_changes": changes}, text=text, trip=trip["trip_id"] if trip else None)
        assert not reply["rejected"] and len(model.calls) == 1
        assert ("按你之前说的，12月2日下午不安排" in reply["display_text"]) == (entry == "text")
        if entry == "same_turn":
            assert "填好出行日期后生效" not in reply["display_text"]
        trip = reply
    view = requirements(client, trip)
    assert view["pending_free_periods"] == []
    assert view["fields"]["day_windows"]["value"]["overrides"] == {"2026-12-02": expected}


def test_remove_pending_period_without_saving_dates(client, monkeypatch):
    trip = defer_tomorrow_afternoon(client, monkeypatch)
    endpoint = f"/api/v2/trips/{trip['trip_id']}/requirements"
    revision = client.get(f"{endpoint}/revisions/1", headers=OWNER)
    assert revision.status_code == 200 and "_free_periods" not in revision.json()["document"]
    deletion = {"expected_revision": 1, "changes": [], "remove_pending_free_periods": ["2026-12-02"]}
    assert client.patch(endpoint, headers=OWNER, json={**deletion, "expected_revision": 0}).status_code == 409
    response = client.patch(endpoint, headers=OWNER, json=deletion)
    assert response.status_code == 200, response.text
    assert response.json()["pending_free_periods"] == requirements(client, trip)["pending_free_periods"] == []
    saved = patch(client, trip, [change("dates", {"start_date": "2026-12-02", "end_date": "2026-12-02"})])
    assert saved["free_period_notices"] == [] and saved["fields"]["day_windows"]["state"] == "unset"


def test_confirmed_date_proposal_reports_deferred_period(client, db_session, monkeypatch):
    result = defer_tomorrow_afternoon(client, monkeypatch)
    trip = db_session.get(Trip, UUID(result["trip_id"]))
    quote = "12月2日到3日"
    conversation, _ = conversation_with_quote(db_session, trip, "user", quote)
    dates = {"start_date": "2026-12-02", "end_date": "2026-12-03"}
    reply, _ = send(client, {"requirement_changes": [req("dates", dates, quote)]}, text="接着说",
                    trip=trip.trip_id, conversation=conversation.conversation_id)
    proposal, = reply["proposals"]
    receipt = accept(client, proposal)
    assert receipt["free_period_notices"] == ["按你之前说的，12月2日下午不安排。"]
    view = requirements(client, result)
    assert view["pending_free_periods"] == []
    assert view["fields"]["day_windows"]["value"]["overrides"] == {"2026-12-02": {"start": "09:00", "end": "12:00"}}


@pytest.mark.parametrize(("text", "end"), [
    ("第二天下午空出来", "12:00"), ("下午自由活动", "12:00"), ("第一天傍晚自由活动", "12:00"),
    ("明天晚上", "20:00"), ("第一天上午，第二天下午", "12:00"),
])
def test_free_period_cannot_supply_an_unspoken_date_or_period(client, db_session, monkeypatch, text, end):
    monkeypatch.setattr("bianliang.workflow.service.local_today", lambda: date(2026, 11, 30))
    dates = {"start_date": "2026-12-01", "end_date": "2026-12-02"}
    date_quote = "12月1日到2日"
    response, model = send(client, {"requirement_changes": [req("dates", dates, date_quote),
        req("day_windows", {"overrides": {"2026-12-01": {"end": end}}}, text)]}, text=f"{date_quote}，{text}")
    assert response["stop_reason"] == "final" and len(model.calls) == 1
    assert response["rejected"][0]["reason"] == "time_not_in_quote"
    trip = db_session.get(Trip, UUID(response["trip_id"]))
    assert current_document(db_session, trip)["day_windows"]["state"] == "unset"
    vague, _ = send(client, {"clarifications": [{"about": "day_windows", "text": "哪天的哪个时段？"}]},
                    text="留半天自由时间", trip=trip.trip_id)
    assert not vague["applied"] and "哪天的哪个时段" in vague["display_text"]


@pytest.mark.parametrize("text", ["改天去那里", "下午去那里"])
def test_existing_null_priority_add_without_timing_is_not_a_write(client, db_session, initial_timing_candidate, text):
    trip = db_session.get(Trip, initial_timing_candidate.trip_id)
    before = trip.basket_revision, trip.current_interest_snapshot_id
    response, _ = send(client, timed_interest(text, rank=1), text=text, trip=trip.trip_id)
    assert not response["applied"] and not response["rejected"]
    assert response["versions"]["basket_revision"] == before[0]
    assert response["versions"]["interest_snapshot_id"] == str(before[1])
    assert [row["kind"] for row in response["outcome_lines"]] == ["not_applied"]
    assert "已经在" not in response["display_text"]


def test_new_timed_interest_defaults_to_want_and_does_not_apply_malformed_priority(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    text = "晚上去另一座园子"
    raw = timed_interest(text, timing={"quote": "晚上", "period": "晚上"})
    raw["interest_changes"].insert(0, interest("add", "place:park", text, priority="必去"))
    response, _ = send(client, script=[search_catalog("otherpark"), raw, raw], text=text, trip=trip.trip_id)
    row, = response["applied"]
    assert row["item_id"] == "place:otherpark" and row["priority"] == "want" and row["timing"] == EVENING
    assert any(rejected["reason"] == "malformed_item" for rejected in response["rejected"])
    assert "已把「otherpark」加入想去，安排在晚上（18:00–22:00），排方案时会尽量照办" in response["display_text"]
    assert response["job"] is None


@pytest.mark.parametrize(("timing", "reasons", "saved_timing", "receipt"), [
    ({"quote": "去另一座园子", "date_quote": "明天", "period": "晚上", "clock": "19:00"},
     ["date_not_in_quote", "period_not_in_quote", "clock_not_in_quote"], None,
     "otherpark的时间未采用：原话里没有这个时间。"),
    ({"quote": "31号晚上", "date_quote": "31号", "period": "晚上"}, ["date_unresolved"], EVENING,
     "otherpark的日期未采用：不在这次行程日期里或说法不明确。"),
    ({"quote": "晚上", "period": "晚上", "clock": "7:00"}, ["invalid_clock"], EVENING,
     "otherpark的时间未采用：原话里没有这个时间。"),
])
def test_rejected_timing_does_not_reject_interest(client, db_session, planning_catalog, timing, reasons, saved_timing, receipt):
    trip = trip_with_interests(db_session)
    text = "31号晚上去另一座园子"
    raw = timed_interest(text, timing=timing)
    response, model = send(client, script=[search_catalog("otherpark"), raw, raw], text=text, trip=trip.trip_id)
    assert len(model.calls) == 2
    row, = response["applied"]
    assert (row["kind"], row["item_id"], row.get("timing")) == ("interest", "place:otherpark", saved_timing)
    snapshot = db_session.get(InterestSnapshot, UUID(response["versions"]["interest_snapshot_id"]))
    entry = next(item for item in snapshot.entries if item["item_id"] == row["item_id"])
    assert entry["expression"].get("timing") == saved_timing
    assert response["rejected"] == [{"kind": "interest_timing", "item_id": row["item_id"], "reason": reason}
                                    for reason in reasons]
    assert [line["text"] for line in response["outcome_lines"] if line["kind"] == "not_applied"] == [receipt]


def test_other_unconfirmed_note_remains_pending(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:park", schemas.BasketItemWrite(expected_revision=trip.basket_revision, note="待确认备注"))
    db_session.commit()
    result, _ = send(client, script=[search_catalog("cake"), {"interest_changes": [interest(item="food:cake")]}], text="加进去", trip=trip.trip_id)
    assert db_session.get(InterestSnapshot, UUID(result["versions"]["interest_snapshot_id"])).is_partial


def test_malformed_first_action_keeps_original_group_indices(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session, [("program:show1", "want")])
    raw = group_result("10:00")
    raw["interest_changes"].insert(0, {"bad": True})
    raw["groups"][0]["actions"] = [{"kind": "interest_changes", "index": 1}, {"kind": "interest_changes", "index": 2}]
    result, _ = send(client, script=[search_catalog("show2"), raw, raw], text="三个人，只有能换到下午场，才取消上午场", trip=trip.trip_id)
    assert len(result["proposals"]) == 2
    assert len(accept(client, result["proposals"][0])["accepted_proposal_ids"]) == 2


def test_group_with_invalid_action_does_not_create_partial_proposal(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session, [("program:show1", "want")])
    raw = group_result("10:00")
    raw["interest_changes"][1]["quote"] = "不在原话中"
    result, _ = send(client, raw, text="三个人，只有能换到下午场，才取消上午场", trip=trip.trip_id)
    assert not result["proposals"]
    assert {row["reason"] for row in result["rejected"]} >= {"quote_not_in_message", "group_item_rejected"}


def test_group_requirement_dependencies_accept_one_revision(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    raw = {"requirement_changes": [req("meal_authorizations", {"meals": [{"date": "2026-11-17", "meal": "lunch"}]}, "当天午餐"),
            req("dates", {"start_date": "2026-11-17", "end_date": "2026-11-17"}, "十一月十七日")],
        "groups": [{"group_key": "conditional", "premise": {"kind": "session_exists", "item_id": "program:show2", "date": "2026-11-17",
                "window_start": "10:00", "window_end": "18:00"},
                "actions": [{"kind": "requirement_changes", "index": 0}, {"kind": "requirement_changes", "index": 1}]}]}
    result, _ = send(client, script=[search_catalog("show2"), raw], text="十一月十七日有节目才去，安排当天午餐", trip=trip.trip_id)
    assert trip.requirement_revision == 0 and len(result["proposals"]) == 2
    receipt = accept(client, result["proposals"][0])
    assert receipt["requirement_revision"] == 1 and len(receipt["accepted_proposal_ids"]) == 2
    assert current_document(db_session, trip)["meal_authorizations"]["value"]["meals"][0]["date"] == "2026-11-17"


def test_proposal_accept_rechecks_changed_public_premise(client, db_session, planning_catalog):
    from bianliang.content.models import ShowSession
    trip = trip_with_interests(db_session, [("program:show1", "want")])
    result, _ = send(client, script=[search_catalog("show2"), group_result("10:00")], text="三个人，只有能换到下午场，才取消上午场", trip=trip.trip_id)
    session_row = db_session.scalar(select(ShowSession).where(ShowSession.program_id == "show2"))
    session_row.business_status = "cancelled"
    db_session.commit()
    assert accept(client, result["proposals"][0], status=409)["detail"] == "premise_not_satisfied"
    assert db_session.get(InterestSnapshot, trip.current_interest_snapshot_id).entries[0]["item_id"] == "program:show1"


def test_unchanged_priority_preserves_unspecified_rank(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:park", schemas.BasketItemWrite(expected_revision=trip.basket_revision, rank=2))
    workspace.confirm_interests(db_session, trip.trip_id, OWNER_REF, trip.basket_revision)
    db_session.commit()
    result, _ = send(client, {"interest_changes": [interest("change_priority", "place:park", "保留想去", priority="want")]}, text="保留想去", trip=trip.trip_id)
    snapshot = db_session.get(InterestSnapshot, UUID(result["versions"]["interest_snapshot_id"]))
    assert snapshot.entries[0]["rank"] == 2
    assert "在同一等级里排第 2 位" in result["outcome_lines"][0]["text"]
