import asyncio
from contextlib import nullcontext
from datetime import date, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select
import yaml

from bianliang.assistant.client import ModelReply, ScriptedModelClient, ToolCall
from bianliang.assistant import live_check
from bianliang.assistant.dialog_regression import problems
from bianliang.content.legacy_import import import_legacy
from bianliang.content.models import CatalogItem
from bianliang.itinerary.models import ItineraryVersion
from bianliang.jobs.errors import JobError
from bianliang.jobs.models import PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.requirements import service as requirements
from bianliang.requirements.fields import FIELD_REGISTRY
from bianliang.workflow.models import AgentTurn
from bianliang.workspace.models import InterestSnapshot, Trip
from tests.assistant_helpers import interest, req, search_catalog
from tests.planning_helpers import PlanningCatalog, at, document, enqueue


def test_traveler_note_live_checks_reset_conversation_but_keep_trip(planning_sessions, tmp_path):
    cases = yaml.safe_load(Path(live_check.__file__).with_name("live_cases.yaml").read_text())["cases"]
    cases = [row for row in cases if row["name"].startswith("TN1 ")]
    assert len(cases) == 8 and all(set(row["check_turns"]) == {1, 2, 3, 4, 5} for row in cases)
    case = cases[0]
    original, corrected = "一岁半宝宝推婴儿车", "一岁半宝宝改用背带"

    def visible(text):
        return {"intents": [{"kind": "smalltalk"}], "answer": {"text": text, "basis": "none"}}

    def replace(messages, tools):
        note, = json.loads(messages[1]["content"])["traveler_notes"]
        assert note["text"] == original
        return {"traveler_note_removals": [{"note_id": note["note_id"], "quote": "不推婴儿车了"}],
                "traveler_notes": [{"text": corrected, "quote": "改用背带"}]}

    model = ScriptedModelClient([
        {"traveler_notes": [{"text": original, "quote": "我们推婴儿车"}]}, visible("给宝宝留些午睡时间。"),
        visible("这天没有可核对的票价。"), replace, visible("背带可作为随行准备。"),
    ])
    asyncio.run(live_check.run_case(planning_sessions, case, model, dump_dir=tmp_path))
    contexts = [json.loads(call["messages"][1]["content"]) for call in model.calls]
    assert contexts[1]["recent_messages"] == []
    assert [row["text"] for row in contexts[1]["traveler_notes"]] == [original]
    assert [row["text"] for row in contexts[4]["traveler_notes"]] == [corrected]
    dump = json.loads(next(tmp_path.glob("*.04.json")).read_text())
    assert dump["traveler_note_count"] == 1


def scripted_answer(text):
    return {"intents": [{"kind": "smalltalk"}], "answer": {"text": text, "basis": "none"}}


@pytest.mark.parametrize(("case_index", "output", "effect"), list(zip(range(9), [
    scripted_answer("停留时间要看当天行程。"), scripted_answer("可以先聊聊怎么调整节奏。"),
    scripted_answer("记得为复拍准备好旧照。"),
    {"requirement_changes": [req("pace", "relaxed", "轻松点"),
                             req("walking_limit", {"max_km": 2}, "腿脚不好", strength="soft")]},
    scripted_answer("开封府的开放时间还要核对。"), {"intents": [{"kind": "requirement_update"}]},
    {"intents": [{"kind": "question"}], "answer": {"text": "建议选时间宽松的一段，照着老照片慢慢找机位。",
                                                "basis": "tools", "evidence": [0]}},
    {"requirement_changes": [req("walking_limit", {"max_km": 2}, "不能太累", strength="soft")]},
    {"requirement_changes": [req("walking_limit", {"max_km": 2}, "不能太累", strength="soft")]},
], [None, None, None, "mixed", None, None, None, "question", "reject"])))
def test_memory_live_cases_replay_inputs_with_scripted_model(planning_catalog, planning_sessions,
                                                           capsys, tmp_path, case_index, output, effect):
    planning_catalog.place("pl_wb_000006")
    planning_catalog.session.get(CatalogItem, "place:pl_wb_000006").title = "铁塔景区"
    planning_catalog.session.flush()
    cases = yaml.safe_load(Path(live_check.__file__).with_name("live_cases.yaml").read_text())["cases"]
    case = [row for row in cases if row["name"].startswith(("M1 ", "M1b "))][case_index]
    script = [output]
    if case["name"] == "M1b 去铁塔适合什么时间段":
        query = ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:pl_wb_000006"})])
        script = [query, query, output]
    model = ScriptedModelClient(script)
    asyncio.run(live_check.run_case(planning_sessions, case, model, dump_dir=tmp_path))
    context = json.loads(model.calls[0]["messages"][1]["content"])
    assert context["current_message"] == case["messages"][0]
    dumped = json.loads(next(tmp_path.glob("*.json")).read_text())
    if case["name"] == "M1b 去铁塔适合什么时间段":
        assert dumped["stop_reason"] == "final" and len(dumped["tool_calls"]) == 2
        assert dumped["tool_calls"][0]["result"]["data"]["item_id"] == "place:pl_wb_000006"
        assert dumped["tool_calls"][1]["status"] == "duplicate_reminded"
        assert dumped["answer"]["evidence"] == [0] and output["answer"]["text"] in dumped["display_text"]
    if effect:
        assert context["recent_messages"] == case["history"]
        proposal_fields = [row["payload"]["object"] for row in dumped["proposals"]]
        saved = [row["field"] for row in dumped["applied"] if row["kind"] == "requirement"]
        assert proposal_fields == []
        assert saved == (["pace"] if effect == "mixed" else [])
        if effect == "reject":
            assert dumped["rejected"][0]["reason"] == "quote_not_in_message"
        else:
            assert any(row["fields"] == ["walking_limit"] for row in dumped["questions"])
    else:
        assert context["basket"][0]["note"] == "想陪爸爸照着老照片复拍"
        assert bool(dumped["basket_note_reminders"]) is (case_index in (0, 1, 5))
        if case_index in (0, 1, 5):
            assert dumped["display_text"].endswith("你在素材篮给「铁塔景区」写过：想陪爸爸照着老照片复拍。")
    assert "answer_check_passed" in capsys.readouterr().out


@pytest.mark.parametrize(("stop_reason", "answer", "check", "failure"), [
    ("final", "留一个小时。", {"mentions_any": ["复拍"]}, "missing_reference"),
    ("final", "开放时间待核对。记得复拍。", {"omits": ["复拍"]}, "unrelated_reference"),
    ("timeout", "想陪爸爸复拍。", {"mentions_any": ["复拍"]}, "no_final_text"),
])
def test_live_answer_check_rejects_unmet_expectations(stop_reason, answer, check, failure):
    with pytest.raises(ValueError, match=f"answer_check_{failure}"):
        live_check.check_answer({"display_text": answer, "stop_reason": stop_reason}, check)


def test_live_arrange_expectations_check_the_payload():
    response = {"display_text": "先在「帮我安排」卡上选好时间", "stop_reason": "final", "applied": []}
    live_check.check_answer(response, {"arrange_inputs": None})
    with pytest.raises(ValueError, match="arrange_inputs_mismatch"):
        live_check.check_answer(response, {"arrange_inputs": {}})
    response["applied"].append({"kind": "arrange_card", "inputs": {"start": "13:00"}})
    live_check.check_answer(response, {"arrange_inputs": {"start": "13:00"}})
    with pytest.raises(ValueError, match="unexpected_arrange_card"):
        live_check.check_answer(response, {"arrange_inputs": None})
    for expected in ({}, {"start": "09:00"}):
        with pytest.raises(ValueError, match="arrange_inputs_mismatch"):
            live_check.check_answer(response, {"arrange_inputs": expected})


def test_live_checks_history_alternative_and_prohibit_writes_or_proposals():
    proposal = {"proposal_id": "p", "payload": {"object": "walking_limit", "quote_turn": "history",
                                               "change": {"quote": "不能太累"}}}
    response = {"display_text": "提议：依据你之前说的‘不能太累’。", "stop_reason": "final",
                "proposals": [proposal], "applied": [{"kind": "proposal", "proposal_id": "p"}],
                "confirmation_buttons": [{"kind": "proposal", "proposal_id": "p", "enabled": True}]}
    check = {"mentions_any": ["不能太累"], "or_history_proposal_for": ["walking_limit"], "no_direct_requirements": ["*"]}
    live_check.check_answer(response, check)
    with pytest.raises(ValueError, match="answer_check_missing_reference"):
        live_check.check_answer({**response, "applied": []}, check)
    with pytest.raises(ValueError, match="answer_check_missing_reference"):
        live_check.check_answer({**response, "confirmation_buttons": []}, check)
    live_check.check_answer({**response, "applied": [], "visible_answer": "也要照顾爸爸，不能太累。"}, check)
    with pytest.raises(ValueError, match="answer_check_requirement_saved_directly"):
        live_check.check_answer({**response, "applied": [{"kind": "requirement", "field": "walking_limit"}]}, check)
    with pytest.raises(ValueError, match="answer_check_unexpected_proposal"):
        live_check.check_answer(response, {"no_proposals": True})


@pytest.mark.parametrize(("text", "quote", "value", "strength"), [
    ("这次带我妈来，她膝盖做过手术，走不了太远。", "走不了太远", 2, "hard"),
    ("同行有个朋友坐轮椅。", "同行有个朋友坐轮椅", 3, "soft"),
    ("每天最多走三公里。", "走三公里", 3, "hard"),
    ("走三公里左右就行。", "走三公里左右", 3, "hard"),
])
def test_m2_live_cases_replay_with_scripted_model(planning_sessions, tmp_path, text, quote, value, strength):
    cases = yaml.safe_load(Path(live_check.__file__).with_name("live_cases.yaml").read_text())["cases"]
    case = next(row for row in cases if row["name"].startswith("M2 ") and row["messages"] == [text])
    model = ScriptedModelClient([{"requirement_changes": [req("walking_limit", {"max_km": value}, quote, strength=strength)]}])
    asyncio.run(live_check.run_case(planning_sessions, case, model, dump_dir=tmp_path))
    assert not model.script
    dump = json.loads(next(tmp_path.glob("*.json")).read_text())
    if "question_fields" in case["check_answer"]:
        question, = dump["questions"]
        assert question["card"]["purpose"] == "walking_limit"


def test_live_checks_missing_card_or_mismatched_saved_requirement():
    response = {"display_text": "已保存的条件。", "stop_reason": "final", "applied": [], "questions": []}
    with pytest.raises(ValueError, match="answer_check_missing_question: walking_limit"):
        live_check.check_answer(response, {"question_fields": ["walking_limit"]})
    expected = {"direct_requirements": {"walking_limit": {"value": {"max_km": 3}, "strength": "hard"}}}
    with pytest.raises(ValueError, match="answer_check_missing_direct_requirement: walking_limit"):
        live_check.check_answer(response, expected)
    response["applied"] = [{"kind": "requirement", "field": "walking_limit"}]
    with pytest.raises(ValueError, match="answer_check_requirement_value_mismatch: walking_limit"):
        live_check.check_answer(response, expected, conditions={"walking_limit": {"value": {"max_km": 3}, "strength": "soft"}})


def test_live_date_placeholders_resolve_nested_values_across_year_end_without_mutating_case():
    case = {"messages": ["请查{today+1}和{today+33}的场次"],
            "preset": {"requirements": [{"value": {"start_date": "{today+1}", "end_date": "{today+1}"}}]}}
    actual = live_check.resolve_case_dates(case, date(2026, 12, 31))
    assert actual["messages"] == ["请查2027-01-01和2027-02-02的场次"]
    assert actual["preset"]["requirements"][0]["value"] == {"start_date": "2027-01-01", "end_date": "2027-01-01"}
    assert case["preset"]["requirements"][0]["value"]["start_date"] == "{today+1}"


@pytest.mark.parametrize(("today", "expect", "fields"), [
    ("2026-12-03", {"card_inputs": {"date": "{today+2}"}}, {"inputs": {"date": "2026-12-05"}}),
    ("2026-12-03", {"card_inputs": {"date": "{next_week:1}"}}, {"inputs": {"date": "2026-12-07"}}),
    ("2026-12-06", {"card_inputs": {"date": "{next_week:1}"}}, {"inputs": {"date": "2026-12-07"}}),
    ("2026-12-03", {"card_inputs": {"date": "{this_saturday}"}}, {"inputs": {"date": "2026-12-05"}}),
    ("2026-12-06", {"card_inputs": {"date": "{this_saturday}"}}, {"date_unconfirmed": "这周六"}),
    ("2026-12-03", {"date_unconfirmed": True}, {"date_unconfirmed": ""}),
    ("2026-12-03", {"date_unconfirmed": "周末"}, {"date_unconfirmed": "周末"}),
])
def test_dialog_scoring_checks_date_or_unconfirmed_in_the_same_card(today, expect, fields):
    card = {"kind": "arrange_card", "inputs": {}, **fields}
    row = {"stop_reason": "final", "case_today": today, "applied": [card]}
    assert problems(row, expect) == []
    card.pop("date_unconfirmed", None)
    card["inputs"] = {"date": "2026-12-03"}
    assert problems(row, expect)


def test_original_live_cases_replay_with_scripted_model(planning_database, tmp_path, monkeypatch):
    today = live_check.local_today()
    tomorrow = today + timedelta(days=1)
    monkeypatch.setattr(live_check, "local_today", lambda: today)
    with planning_database.begin() as session:
        catalog = PlanningCatalog(session)
        catalog.place("pl_wb_000001")
        catalog.opening("pl_wb_000001", end="22:00", day=tomorrow)
        catalog.program("replay-show")
        catalog.food("replay-food", [])
        for identity, title in {"place:pl_wb_000001": "清明上河园", "place:otherpark": "开封府",
                                "program:replay-show": "王婆说媒", "food:replay-food": "灌汤包"}.items():
            session.get(CatalogItem, identity).title = title
    cases = yaml.safe_load(Path(live_check.__file__).with_name("live_cases.yaml").read_text())["cases"]
    old_cases = [case for case in cases if not case["name"].startswith(("M1 ", "M1b ", "M2 ", "SM4 ", "PF2 ", "TN1 "))
                 and not case.get("preset", {}).get("candidate")]
    scripts = {
        "交通人数预算与不明口径": [
            {"requirement_changes": [req("transport_modes", ["transit"], "公交"), req("party", {"size": 2}, "两个人"),
                                     req("budget", {"amount_minor": 150000}, "预算一千五")]}, {}],
        "插问期间后台完成与普通确认": [{}, {}],
        "连续查询无新证据": [search_catalog(query) for query in ("未知地点一", "未知地点二", "未知地点三")],
        "候补明确采用": [{"interest_changes": [interest("adopt_backup", "food:replay-food", "灌汤包改为必吃",
                                                   priority="must")]}],
        "直接加入保留其他未确认修改": [search_catalog("灌汤包"),
            {"interest_changes": [interest("add", "food:replay-food", "把灌汤包加入想吃", priority="want")]}],
        "太累与放宽硬条件": [{}, {"requirement_changes": [req("budget", {"amount_minor": 150000, "currency": "CNY"},
                                                           "总预算放宽到一千五")]}],
    }
    assert set(scripts) <= {case["name"] for case in old_cases}
    for case in old_cases:
        model = ScriptedModelClient(scripts.get(case["name"], [scripted_answer("当前资料需要进一步核对。")]))
        asyncio.run(live_check.run_case(planning_database, case, model, dump_dir=tmp_path))
        assert not model.script
        contexts = [json.loads(call["messages"][1]["content"])["current_message"] for call in model.calls]
        assert list(dict.fromkeys(contexts)) == live_check.resolve_case_dates(case["messages"], today)
    dumps = [json.loads(path.read_text()) for path in tmp_path.glob("*.json")]
    assert len(old_cases) == 10 and len(dumps) == sum(len(case["messages"]) for case in old_cases)
    assert all(dump["stop_reason"] == ("no_progress" if dump["case_name"] == "连续查询无新证据" else "final")
               for dump in dumps)
    background = next(dump for dump in dumps if dump["case_name"] == "插问期间后台完成与普通确认" and dump["round"] == 1)
    assert background["input_stage"] == "preparing" and background["stage"] == "candidate"


def test_live_dump_preserves_full_output_errors_and_token_details(planning_sessions, tmp_path, monkeypatch):
    secret = "mock-dump-secret"
    monkeypatch.setenv("TOURISM_LLM_API_KEY", secret)
    raw = "前言\n```json\n" + json.dumps({
        "intents": [{"kind": "question"}, {"kind": "requirement_update"}],
        "answer": {"text": "完整回答" * 200 + secret, "evidence": [0]},
        "requirement_changes": [req("party", {"size": 2}, "两人"),
                                req("walking_limit", {"max_km": -1}, "少走"),
                                {"field": "party", "state": "invalid", "quote": "两人"}],
    }, ensure_ascii=False) + "\n```后文"
    model = ScriptedModelClient([
        ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:park", "date": "2026-11-17"})],
                   usage={"total_tokens": 5}),
        ModelReply(final=raw, usage={"total_tokens": 9, "completion_tokens_details": {"reasoning_tokens": 3}}),
        ModelReply(final=raw),
        "first invalid output", "last invalid output",
    ])
    asyncio.run(live_check.run_case(planning_sessions, {"name": "公开用例", "messages": ["两人少走，走三公里", "继续"]}, model,
                                  dump_dir=tmp_path))
    paths = sorted(tmp_path.glob("*.json"))
    assert len(paths) == 2
    first, last = [json.loads(path.read_text()) for path in paths]
    assert first["case_name"] == "公开用例" and first["round"] == 1
    assert first["input_stage"] == "browse" and first["stop_reason"] == "final"
    assert first["raw_final_output"] == raw.replace(secret, "[REDACTED]")
    assert first["model_calls"][1]["usage"]["completion_tokens_details"] == {"reasoning_tokens": 3}
    assert first["model_calls"][2]["repair"] == "prevalidate"
    assert all(row["latency_ms"] >= 0 for row in first["model_calls"])
    assert first["tool_calls"][0]["name"] == "catalog_detail"
    assert first["tool_calls"][0]["arguments"] == {"item_id": "place:park", "date": "2026-11-17"}
    assert first["tool_calls"][0]["status"] == "ok"
    assert any(row.get("field") == "party" for row in first["applied"])
    s3 = next(row for row in first["rejected"] if "s3_reason" in row)
    assert s3["reason"] == s3["s3_reason"] == "invalid_value"
    malformed = next(row for row in first["rejected"] if row["reason"] == "malformed_item")
    assert malformed["errors"] == [{"loc": ["state"], "type": "literal_error"}]
    assert len(first["answer"]["text"]) > 80
    assert first["agent_result"]["answer"]["text"] == first["answer"]["text"]
    assert last["stop_reason"] == "invalid_output" and last["raw_final_output"] == "last invalid output"
    assert len(last["model_calls"]) == 2 and last["model_calls"][1]["repair"]
    assert last["applied"] == [] and "这次没能查到结论" in last["answer"]["text"]
    assert secret not in "".join(path.read_text() for path in paths)
    context = json.loads(model.calls[0]["messages"][1]["content"])
    assert len(context["requirement_schema"].splitlines()) == len(FIELD_REGISTRY)
    with planning_sessions() as session:
        turn = session.scalars(select(AgentTurn).where(AgentTurn.stop_reason == first["stop_reason"])).one()
        assert first["rejected"] == turn.rejected
        assert first["answer"]["text"] == turn.applied["response"]["answer"]["text"].replace(secret, "[REDACTED]")


@pytest.mark.parametrize("stop", ["final", "time_budget", "no_progress"])
def test_dump_uses_safe_distinct_filenames_and_redacts_all_fields(tmp_path, monkeypatch, stop):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "mock-speech-secret")
    response = {"stage": "browse", "stop_reason": stop, "answer": {"text": "mock-speech-secret"},
                "applied": [], "rejected": []}
    diagnostics = {"raw_final_output": "mock-speech-secret", "model_calls": [{"usage": {}}],
                   "tool_calls": [{"arguments": {"q": "mock-speech-secret"}}]}
    paths = [live_check.dump_turn(tmp_path, name, 1, response, diagnostics)
             for name in ("../相同/名字", "../相同:名字", "长" * 200)]
    assert len(set(paths)) == 3 and all(path.parent == tmp_path for path in paths)
    assert all("mock-speech-secret" not in path.read_text() for path in paths)


def test_case_presets_preserve_priorities_and_registered_requirements(planning_sessions):
    preset = {"interests": [{"query": "start", "type": "place", "priority": "must"},
                            {"query": "end", "type": "place", "priority": "want"},
                            {"query": "cake", "type": "food", "priority": "backup"}],
              "confirm_interests": True,
              "requirements": [req("crowd_preferences", {"avoid_crowds": True, "avoid_queues": False}, "预置"),
                               req("dietary_exclusions", [{"text": "peanut", "tag": "allergy"}], "预置", strength="hard")]}
    # Presets use the S3 contract rather than AgentResult quotes.
    for raw in preset["requirements"]:
        raw.pop("quote")
    with planning_sessions.begin() as session:
        trip_id = live_check.prepare_case(session, {"preset": preset})
        trip = session.get(Trip, trip_id)
        snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id)
        assert {row["item_id"]: row["priority"] for row in snapshot.entries} == {
            "place:start": "must", "place:end": "want", "food:cake": "backup"}
        document = requirements.current_document(session, trip)
        assert document["crowd_preferences"]["value"] == {"avoid_crowds": True, "avoid_queues": False}
        assert document["dietary_exclusions"]["strength"] == "hard"


def test_preset_rejected_requirement_does_not_silently_continue(planning_sessions):
    case = {"preset": {"requirements": [
        {"field": "party", "state": "value", "value": {"size": 2}},
        {"field": "missing_field", "state": "unlimited"},
    ]}, "messages": ["你好"]}
    model = ScriptedModelClient([{}])
    with pytest.raises(ValueError, match="preset_requirements_rejected"):
        asyncio.run(live_check.run_case(planning_sessions, case, model))
    assert not model.calls


def test_overnight_preset_uses_declared_boundary(planning_sessions):
    from bianliang.workspace.lodging import choices

    preset = {"requirements": [{"field": "dates", "state": "value", "value": {
        "start_date": "2026-11-17", "end_date": "2026-11-18"}}], "overnights": {
        "2026-11-17": {"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"}}}
    with planning_sessions.begin() as session:
        trip_id = live_check.prepare_case(session, {"preset": preset})
        boundary, = choices(session, trip_id)
        assert str(boundary.night_date) == "2026-11-17" and boundary.place["place_id"] == "start"


@pytest.mark.realdata
@pytest.mark.parametrize("itinerary", [False, True])
def test_garden_candidate_and_itinerary_presets_use_worker_and_confirmation(db_session, planning_sessions,
                                                                             tmp_path, monkeypatch, itinerary,
                                                                             legacy_snapshot):
    today = live_check.local_today()
    tomorrow = today + timedelta(days=1)
    monkeypatch.setattr(live_check, "local_today", lambda: today)
    monkeypatch.setattr("bianliang.itinerary.confirmation.current_time", lambda: at("09:00", today))
    root = Path(__file__).resolve().parents[2]
    import_legacy(legacy_snapshot, root / "data/legacy-import", apply=True, session=db_session)
    PlanningCatalog(db_session).opening("pl_wb_000001", end="22:00", day=tomorrow, identity="replay-future-opening")
    db_session.commit()
    cases = yaml.safe_load(Path(live_check.__file__).with_name("live_cases.yaml").read_text())["cases"]
    case = next(row for row in cases if row.get("preset", {}).get("itinerary", False) == itinerary
                and row.get("preset", {}).get("candidate"))
    model = ScriptedModelClient([{}])
    asyncio.run(live_check.run_case(planning_sessions, case, model, dump_dir=tmp_path))
    context = json.loads(model.calls[0]["messages"][1]["content"])
    conditions = context["requirements"]["fields"]
    assert conditions["dates"]["value"] == {"start_date": tomorrow.isoformat(), "end_date": tomorrow.isoformat()}
    assert all(conditions[key]["value"]["place_id"] == "pl_wb_000001" for key in ("start_point", "end_point"))
    assert conditions["visit_durations"]["value"] == {"place:pl_wb_000001": {"minutes": 240}}
    assert conditions["transport_modes"]["value"] == ["walk"]
    assert conditions["day_windows"]["value"]["default"] == {"start": "09:00", "end": "22:00"}
    assert all(conditions[key]["state"] == "unlimited" for key in ("meal_authorizations", "budget"))
    assert context["job"]["status"] in ("succeeded", "invalidated")
    if itinerary:
        assert context["candidate"] is None
        assert context["versions"]["lifecycle"] == "confirmed"
    else:
        assert context["candidate"]["status"] == "confirmable" and context["candidate"]["confirmable"]
    assert bool(context.get("formal")) == itinerary
    with planning_sessions() as session:
        versions = list(session.scalars(select(ItineraryVersion)))
        assert len(versions) == int(itinerary)
        candidate = session.scalar(select(CandidatePlan))
        park = next(row for row in candidate.day["activities"] if row["kind"] == "park_visit")
        assert park["end"] - park["start"] >= 240
    dumped = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert dumped["stop_reason"] == "final" and dumped["applied"] == []
    assert dumped["preset"]["review"] == {"confirmable": True, "issues": []}
    assert dumped["preset"]["business_result"] == "feasible" and dumped["preset"]["gaps"] is not None


def test_candidate_preset_missing_conditions_stops_before_model(planning_sessions):
    model = ScriptedModelClient([{}])
    case = {"preset": {"candidate": True, "confirm_interests": True,
                        "interests": [{"query": "otherpark", "type": "place"}],
                        "requirements": []}, "messages": ["你好"]}
    with pytest.raises(JobError, match="planning_prerequisites_failed"):
        asyncio.run(live_check.run_case(planning_sessions, case, model))
    assert model.calls == []
    with planning_sessions() as session:
        assert list(session.scalars(select(ItineraryVersion))) == []


def test_preset_runs_its_own_job_with_other_cases_still_queued(planning_sessions):
    with planning_sessions.begin() as session:
        previous = enqueue(session, [("place:park", "must")])
    endpoint = {"place_id": "otherpark", "label": "Other park", "coordinate_system": "unknown"}
    conditions = document(start_point=endpoint, end_point=endpoint)
    case = {"name": "candidate-with-queue", "preset": {"candidate": True, "confirm_interests": True,
        "interests": [{"item_id": "place:otherpark", "priority": "must"}],
        "requirements": [{"field": key, **value} for key, value in conditions.items() if value["state"] != "unset"]},
        "messages": ["可以，就这样。"]}
    model = ScriptedModelClient([{}])
    asyncio.run(live_check.run_case(planning_sessions, case, model))
    context = json.loads(model.calls[0]["messages"][1]["content"])
    assert context["candidate"]["confirmable"]
    with planning_sessions() as session:
        assert session.get(PlanningJob, previous.job_id).status == "queued"


def test_candidate_preset_missing_transfer_facts_is_not_promoted(planning_sessions, tmp_path):
    model = ScriptedModelClient([{}])
    changes = [{"field": name, **condition} for name, condition in document().items() if condition["state"] != "unset"]
    case = {"preset": {"candidate": True, "confirm_interests": True,
                        "interests": [{"query": "otherpark", "type": "place"}],
                        "requirements": changes}, "messages": ["你好"]}
    with pytest.raises(ValueError, match="preset_candidate_not_confirmable") as raised:
        asyncio.run(live_check.run_case(planning_sessions, case, model))
    payload = json.loads(live_check.dump_failure(tmp_path, "missing-facts", raised.value).read_text())
    assert payload["preset"]["business_result"] == "need_facts" and payload["preset"]["review"] is None
    assert any(gap["field"] == "transfer" for gap in payload["preset"]["gaps"])
    assert model.calls == []
    with planning_sessions() as session:
        assert list(session.scalars(select(ItineraryVersion))) == []


def test_cli_filters_case_names_before_running(tmp_path, monkeypatch):
    path = tmp_path / "cases.yaml"
    path.write_text(yaml.safe_dump({"cases": [{"name": "甲候选", "messages": ["一"]},
                                            {"name": "乙问答", "messages": ["二"]},
                                            {"name": "丙候选", "messages": ["三"]}]}))
    monkeypatch.setattr("sys.argv", ["live_check", "--cases", str(path), "--only", "候选", "--dump-dir", str(tmp_path)])
    for key in ("TOURISM_LLM_BASE_URL", "TOURISM_LLM_API_KEY", "TOURISM_LLM_MODEL"):
        monkeypatch.setenv(key, "mock-config")
    monkeypatch.setattr(live_check, "temporary_database", lambda: nullcontext(object()))
    monkeypatch.setattr(live_check, "copy_public_catalog", lambda *args: None)
    monkeypatch.setattr(live_check, "Settings", lambda: SimpleNamespace(database_url="unused"))
    monkeypatch.setattr(live_check, "sessionmaker", lambda *args, **kwargs: object())
    received = []
    async def fake_run(sessions, case, client, *, dump_dir):
        received.append((case["name"], dump_dir))
    monkeypatch.setattr(live_check, "run_case", fake_run)
    live_check.main()
    assert received == [("甲候选", tmp_path), ("丙候选", tmp_path)]


def test_cli_no_match_does_not_create_database(tmp_path, monkeypatch, capsys):
    path = tmp_path / "cases.yaml"
    path.write_text('cases: [{name: only, messages: [hello]}]')
    monkeypatch.setattr("sys.argv", ["live_check", "--cases", str(path), "--only", "不存在"])
    with pytest.raises(SystemExit) as error:
        live_check.main()
    assert error.value.code == 2 and "no_cases_matched" in capsys.readouterr().err


def test_cli_dumps_preset_exception_type_and_exact_location(planning_sessions, tmp_path, monkeypatch, capsys):
    path = tmp_path / "cases.yaml"
    case = {"name": "预置缺条件", "preset": {"candidate": True, "confirm_interests": True,
        "interests": [{"query": "otherpark", "type": "place"}]}, "messages": ["你好"]}
    path.write_text(yaml.safe_dump({"cases": [case]}))
    monkeypatch.setattr("sys.argv", ["live_check", "--cases", str(path), "--dump-dir", str(tmp_path)])
    for key in ("TOURISM_LLM_BASE_URL", "TOURISM_LLM_API_KEY", "TOURISM_LLM_MODEL"):
        monkeypatch.setenv(key, "mock-preset-config")
    monkeypatch.setattr(live_check, "temporary_database", lambda: nullcontext(object()))
    monkeypatch.setattr(live_check, "copy_public_catalog", lambda *args: None)
    monkeypatch.setattr(live_check, "Settings", lambda: SimpleNamespace(database_url="unused"))
    monkeypatch.setattr(live_check, "sessionmaker", lambda *args, **kwargs: planning_sessions)
    live_check.main()
    assert "preset_or_check_failed" in capsys.readouterr().out
    payload = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert payload["stop_reason"] == "preset_or_check_failed" and payload["round"] == 0
    assert payload["error"]["type"] == "JobError" and payload["error"]["message"] == "planning_prerequisites_failed"
    location = payload["error"]["locations"][-1]
    assert location["file"].endswith("bianliang/jobs/service.py") and location["line"] > 0
    assert location["function"] == "_check_inputs"


def test_failure_dump_redacts_exception_and_preserves_location(tmp_path, monkeypatch):
    monkeypatch.setenv("TOURISM_LLM_API_KEY", "mock-error-secret")
    try:
        raise ValueError("preset mock-error-secret")
    except ValueError as error:
        path = live_check.dump_failure(tmp_path, "候选预置失败", error)
    payload = json.loads(path.read_text())
    assert payload["error"]["type"] == "ValueError"
    assert payload["error"]["message"] == "preset [REDACTED]"
    assert payload["error"]["locations"][-1]["function"] == "test_failure_dump_redacts_exception_and_preserves_location"
    assert "mock-error-secret" not in path.read_text()


def test_self_referencing_rows_insert_parents_first():
    from bianliang.assistant.live_check import self_reference_batches
    from bianliang.content.models import Place

    rows = [{"place_id": "child", "parent_place_id": "park", "superseded_by": None},
            {"place_id": "old", "parent_place_id": None, "superseded_by": "park"},
            {"place_id": "park", "parent_place_id": None, "superseded_by": None},
            {"place_id": "outside", "parent_place_id": "elsewhere", "superseded_by": None}]
    batches = self_reference_batches(Place.__table__, rows)
    order = [row["place_id"] for batch in batches for row in batch]
    assert order.index("park") < order.index("child") and order.index("park") < order.index("old")
    assert sorted(order) == sorted(row["place_id"] for row in rows)
