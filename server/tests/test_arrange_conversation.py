from datetime import date, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select

from bianliang.arrange import api
from bianliang.arrange.conversation import arrange_card_if_eligible, grounded_date, time_inputs
from bianliang.assistant.contract import parse_result
from bianliang.jobs.models import PlanningJob
from bianliang.main import app
from bianliang.requirements.models import Question
from bianliang.workflow.replanning import local_time
from bianliang.workspace import service as workspace
from bianliang.workspace.models import Trip
from tests.assistant_helpers import interest, req, search_catalog, send
from tests.itinerary_helpers import lifecycle
from tests.planning_helpers import enqueue
from tests.s3_helpers import change, patch, requirements
from tests.test_assistant_workflow import trip_with_interests
from tests.test_replan_s10 import formal
from tests.test_workspace import OWNER, create_trip, put_item


@pytest.fixture
def shanghai_clock(monkeypatch):
    instant = datetime.fromisoformat("2026-11-29T23:15:00+00:00")
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: instant)
    monkeypatch.setattr("bianliang.workflow.service.local_today", lambda: local_time(instant).date())
    app.dependency_overrides[api.local_now] = lambda: local_time(instant)


def arrange_message(client, text, *, trip=None, **fields):
    result, model = send(client, {"arrange_request": {"quote": text, **fields}}, text=text, trip=trip)
    assert result["stop_reason"] == "final" and not result["rejected"] and len(model.calls) == 1
    return result


def preview(client, result, inputs):
    response = client.post(f"/api/v2/trips/{result['trip_id']}/arrange/card/preview", headers=OWNER,
                           json={"base_inputs": inputs})
    assert response.status_code == 200, response.text
    return response.json()


def test_arrange_from_browse_with_party_replay_and_preview(client, db_session, shanghai_clock):
    text = "我们俩明天下午想在开封逛半天"
    payload = {"arrange_request": {"day_ref": "tomorrow", "period": "afternoon", "duration": "half_day", "quote": text},
               "requirement_changes": [req("party", {"size": 2}, "我们俩")]}
    result, _ = send(client, payload, text=text, event="arrange-once")
    saved, card = result["applied"]
    assert saved == {"kind": "requirement", "field": "party", "revision": 1}
    assert card == {"kind": "arrange_card", "inputs": {"date": "2026-12-01", "departure": "specified",
                    "duration": "half_day", "start": "13:00"}, "heard": ["12月1日", "下午（半天）"]}
    assert result["outcome_lines"][-1] == {"kind": "arrange_card", "text":
        "我按你说的填好了「帮我安排」卡：12月1日 · 下午（半天）。核对后点「用这些生成行程」。"}
    assert result["job"] is None and result["questions"] == result["rejected"] == []
    repeat, model = send(client, payload, text=text, conversation=result["conversation_id"], event="arrange-once")
    assert repeat == result and not model.calls
    view = preview(client, result, card["inputs"])
    assert view["dates"]["start_date"] == "2026-12-01" and view["days"][0]["window"] == {"start": "13:00", "end": "17:00"}
    assert view["known"]["party"]["value"]["size"] == 2
    # 卡片带出它依据的条件版本：人数是第 1 版存的，没填过的是 0
    assert view["revisions"]["party"] == 1 and view["revisions"]["budget"] == 0
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 0
    assert db_session.scalar(select(func.count()).select_from(Question)) == 0
    assert db_session.get(Trip, UUID(result["trip_id"])).requirement_revision == 1


@pytest.mark.parametrize("trigger", [{"planning_request": True}, {"intents": [{"kind": "planning_request"}]},
                                     {"arrange_request": {}}])
def test_no_prefill_still_opens_card_without_a_trip(client, trigger):
    result, _ = send(client, trigger, text="帮我排")
    assert result["trip_id"] and result["applied"] == [{"kind": "arrange_card", "inputs": {}, "heard": []}]
    assert result["job"] is None and result["questions"] == result["rejected"] == []
    assert result["display_text"] == "先在「帮我安排」卡上选好时间，小汴梁会推荐一组玩和吃的。"


@pytest.mark.parametrize("today", [date(2026, 12, 6), date(2026, 12, 13)])
@pytest.mark.parametrize(("word", "offset"), [
    ("周末", None), ("这周末", None), ("这个周末", None), ("下周末", None), ("下个周末", None),
    ("周日", 0), ("星期天", 0), ("今天", 0), ("明天", 1), ("下周六", 6), ("下周日", 7),
])
def test_sunday_arrange_date_requires_a_specific_day(db_session, today, word, offset):
    text = f"{word}想出去转转，帮我安排"
    request, rejected, _ = parse_result({"arrange_request": {"quote": text, "date_quote": word}})
    assert not rejected
    day = str(today + timedelta(days=offset)) if offset is not None else None
    assert grounded_date(request.arrange_request, text, None, today) == (day, word)
    trip = workspace.create_trip(db_session, OWNER["X-BL-Owner"], "kaifeng")
    card = arrange_card_if_eligible(db_session, trip, request.arrange_request, text,
                                   now=datetime.fromisoformat(f"{today}T10:00:00+08:00"))
    if day is None:
        assert "date" not in card["inputs"]
        assert card["date_unconfirmed"] == word
    else:
        assert card["inputs"]["date"] == day
        assert "date_unconfirmed" not in card


@pytest.mark.parametrize(("text", "fields", "day", "unconfirmed", "heard"), [
    ("后天有半天空，帮我安排安排", {"date_quote": "后天", "duration": "half_day"}, "2026-12-05", None, ["半天"]),
    ("下周一想在开封玩一整天，帮我排一下", {"date_quote": "下周一", "period": "day"}, "2026-12-07", None, ["整天"]),
    ("大后天晚上帮我安排点玩的", {"date_quote": "大后天", "period": "evening"}, "2026-12-06", None, ["晚上"]),
    ("明晚帮我随便安排安排", {"date_quote": "明晚", "period": "evening"}, "2026-12-04", None, ["晚上"]),
    ("周末带孩子出去转转，帮我安排", {"date_quote": "周末"}, None, "周末", []),
    ("这周一帮我安排一下", {"date_quote": "这周一"}, None, "这周一", []),
    ("第二天帮我排半天", {"date_quote": "第二天", "duration": "half_day"}, None, "第二天", ["半天"]),
    ("后天有半天空，帮我安排安排", {"day_ref": "day:2", "duration": "half_day"}, None, "", ["半天"]),
    ("下周一想在开封玩一整天", {"date": "2026-12-07", "period": "day", "quote": None}, None, "", []),
    ("后天有半天空", {"date_quote": "大后天"}, None, "大后天", []),
    ("我们俩明天下午想在开封逛半天", {"day_ref": "tomorrow", "period": "afternoon"}, "2026-12-04", None, ["下午（半天）"]),
    ("下周一想去玩", {"date_quote": "周一"}, None, "周一", []),
    ("12月5日玩", {"date_quote": "5日"}, None, "5日", []),
    ("过些天帮我排一下", {"date_quote": "过些天"}, None, "过些天", []),
    ("帮我安排", {}, None, None, []),
    ("现在出发，后天再说", {"date_quote": "后天", "now": True}, None, None, ["现在出发"]),
])
def test_arrange_card_keeps_confirmed_or_unconfirmed_date(db_session, text, fields, day, unconfirmed, heard):
    trip = workspace.create_trip(db_session, OWNER["X-BL-Owner"], "kaifeng")
    request, rejected, _ = parse_result({"arrange_request": {"quote": text, **fields}})
    assert not rejected
    card = arrange_card_if_eligible(db_session, trip, request.arrange_request, text,
                                   now=datetime.fromisoformat("2026-12-03T10:00:00+08:00"))
    assert card["inputs"].get("date") == day
    assert card["inputs"].get("departure") == ("specified" if day else "now" if fields.get("now") else None)
    assert card.get("date_unconfirmed") == unconfirmed
    assert ("date_unconfirmed" in card) == (unconfirmed is not None)
    assert card["heard"] == ([f"12月{int(day[-2:])}日"] if day else []) + heard
    if fields.get("period") == "evening":
        assert card["inputs"]["start"] == "18:00" and card["inputs"]["end"] == "21:30"


@pytest.mark.parametrize(("text", "fields", "day", "unconfirmed", "receipt"), [
    ("后天有半天空，帮我安排安排", {"date_quote": "后天", "duration": "half_day"}, "2026-12-05", None,
     "我按你说的填好了「帮我安排」卡：12月5日 · 半天。核对后点「用这些生成行程」。"),
    ("周末带孩子出去转转，帮我安排", {"date_quote": "周末"}, None, "周末",
     "你说的“周末”我没对上具体日期，请先在「帮我安排」卡上选好日期，小汴梁会推荐一组玩和吃的。"),
    ("周末有半天空，帮我排一下", {"date_quote": "周末", "duration": "half_day"}, None, "周末",
     "我按你说的填好了「帮我安排」卡：半天。你说的“周末”我没对上具体日期，请在卡上选好日期，再点「用这些生成行程」。"),
    ("后天有半天空，帮我安排安排", {"day_ref": "day:2", "duration": "half_day"}, None, "",
     "我按你说的填好了「帮我安排」卡：半天。日期我没对上，请在卡上选好日期，再点「用这些生成行程」。"),
    ("下周一想在开封玩一整天", {"date": "2026-12-07", "quote": None}, None, "",
     "日期我没对上，请先在「帮我安排」卡上选好日期，小汴梁会推荐一组玩和吃的。"),
])
def test_assistant_response_preserves_card_dates_and_receipts(client, monkeypatch, text, fields, day, unconfirmed, receipt):
    instant = datetime.fromisoformat("2026-12-03T10:00:00+08:00")
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: instant)
    result = arrange_message(client, text, **fields)
    card, = result["applied"]
    assert card["kind"] == "arrange_card" and card["inputs"].get("date") == day
    assert card.get("date_unconfirmed") == unconfirmed
    assert ("date_unconfirmed" in card) == (unconfirmed is not None)
    assert result["outcome_lines"][-1] == {"kind": "arrange_card", "text": receipt}
    assert result["display_text"] == receipt and result["job"] is None


@pytest.mark.parametrize(("text", "day_ref", "period", "inputs"), [
    ("今晚吃完饭想出去转转，给我排个路线", "today", "evening",
     {"start": "18:00", "end": "21:30", "duration": "custom"}),
    ("明早有空", "tomorrow", "morning", {"start": "09:00", "duration": "half_day"}),
    ("午后有空", None, "afternoon", {"start": "13:00", "duration": "half_day"}),
    ("早点出发", None, "morning", {}),
])
def test_arrange_prefills_only_model_period_grounded_in_visitor_words(client, shanghai_clock,
                                                                     text, day_ref, period, inputs):
    result = arrange_message(client, text, day_ref=day_ref, period=period)
    card, = result["applied"]
    assert card["kind"] == "arrange_card" and card["inputs"] == inputs


def test_arrange_card_owns_the_turns_times_but_not_party(client, shanghai_clock):
    text = "我们俩下午三点出发，六点前回来，帮我排排"
    result, _ = send(client, {
        "requirement_changes": [req("day_windows", {"default": {"start": "15:00"}}, "下午三点出发"),
                                req("party", {"size": 2}, "我们俩")],
        "arrange_request": {"quote": text, "start": "15:00", "end": "18:00"},
    }, text=text)
    saved, card = result["applied"]
    assert saved == {"kind": "requirement", "field": "party", "revision": 1}
    assert card == {"kind": "arrange_card", "inputs": {"start": "15:00", "end": "18:00", "duration": "custom"},
                    "heard": ["15:00 出发", "18:00 结束"]}
    assert not result["rejected"]
    assert all("已记下 15:00 出发" not in row["text"] for row in result["outcome_lines"])
    fields = requirements(client, result)["fields"]
    assert fields["day_windows"]["state"] == "unset"
    assert fields["party"]["value"]["size"] == 2


@pytest.mark.parametrize("with_target", [False, True])
def test_d2_day_window_follows_arrange_card(client, planning_catalog, shanghai_clock, with_target):
    trip = create_trip(client)
    if with_target:
        trip = put_item(client, trip, "place:park", priority="want")
    quote = "十点出门，下午四点前收工"
    text = f"{quote}，帮我排"
    window = {"start": "10:00", "end": "16:00"}
    result, _ = send(client, {
        "intents": [{"kind": "requirement_update", "ref": None}],
        "requirement_changes": [req("day_windows", {"default": window}, quote, strength=None)],
        "questions": [{"fields": ["dates", "party"], "card": {"title": "出行日期和人数", "options": []},
                       "reason": "排行程还缺日期和同行人数"}],
        "arrange_request": {"quote": text, "period": "day", "start": None, "end": None},
    }, text=text, trip=trip["trip_id"])
    cards = [row for row in result["applied"] if row["kind"] == "arrange_card"]
    saved = requirements(client, trip)["fields"]["day_windows"]
    assert not result["rejected"]
    if with_target:
        assert not cards
        assert saved["value"] == {"default": window, "overrides": {}}
    else:
        assert cards == [{"kind": "arrange_card", "inputs": {**window, "duration": "custom"},
                          "heard": ["10:00 出发", "16:00 结束"]}]
        assert saved["state"] == "unset"


@pytest.mark.parametrize(("quote", "request_fields", "window", "expected"), [
    ("十点或十一点出发，下午四点前收工", {"start": "11:00"}, {"start": "10:00", "end": "16:00"},
     {"start": "11:00", "end": "16:00", "duration": "custom"}),
    ("十点出门", {}, {"start": "10:00", "end": "16:00"}, {"start": "10:00"}),
    ("明天再出去", {}, {"start": "10:00", "end": "16:00"}, {}),
    ("十点出门", None, {"start": "10:00"}, {"start": "10:00"}),
    ("下午五点出发，下午三点也行", {"end": "15:00"}, {"start": "17:00"},
     {"end": "15:00", "duration": "custom"}),
])
def test_arrange_clock_fallback_respects_grounding_and_explicit_times(client, shanghai_clock,
                                                                     quote, request_fields, window, expected):
    text = f"{quote}，帮我排"
    payload = {"requirement_changes": [req("day_windows", {"default": window}, quote)]}
    if request_fields is None:
        payload["planning_request"] = True
    else:
        payload["arrange_request"] = {"quote": text if request_fields else "帮我排", **request_fields}
    result, _ = send(client, payload, text=text)
    card, = [row for row in result["applied"] if row["kind"] == "arrange_card"]
    assert card["inputs"] == expected
    assert requirements(client, result)["fields"]["day_windows"]["state"] == "unset"


@pytest.mark.parametrize("override_dates", [["2026-11-30"], ["2026-11-30", "2026-12-01"]])
def test_arrange_clock_fallback_uses_only_a_single_override(client, shanghai_clock, override_dates):
    text = "今天到明天，下午四点前收工，帮我排"
    result, _ = send(client, {
        "requirement_changes": [
            req("dates", {"start_date": "2026-11-30", "end_date": "2026-12-01"}, "今天到明天"),
            req("day_windows", {"overrides": {day: {"end": "16:00"} for day in override_dates}}, "下午四点前收工"),
        ],
        "arrange_request": {"quote": text},
    }, text=text)
    card, = [row for row in result["applied"] if row["kind"] == "arrange_card"]
    assert card["inputs"] == ({"end": "16:00", "duration": "custom"} if len(override_dates) == 1 else {})
    assert not result["rejected"]
    assert requirements(client, result)["fields"]["day_windows"]["state"] == "unset"


@pytest.mark.parametrize(("initial_priority", "basket_action", "trigger", "opens_card"), [
    ("want", None, "arrange_request", False),
    (None, "add", "arrange_request", False),
    ("backup", "change_priority", "arrange_request", False),
    ("want", "remove", "arrange_request", True),
    (None, None, "planning_request", True),
    (None, None, None, False),
])
def test_day_window_follows_arrange_card_eligibility(client, planning_catalog, shanghai_clock,
                                                    initial_priority, basket_action, trigger, opens_card):
    trip = create_trip(client)
    if initial_priority:
        trip = put_item(client, trip, "place:park", priority=initial_priority)

    quote, start = ("下午三点出发", "15:00") if trigger else ("我们九点出发", "09:00")
    text = f"{quote}，六点前回来，帮我排排" if trigger else quote
    payload = {"requirement_changes": [req("day_windows", {"default": {"start": start}}, quote)]}
    if trigger == "arrange_request":
        payload[trigger] = {"quote": text, "start": start, "end": "18:00"}
    elif trigger:
        payload[trigger] = True
    if basket_action:
        basket_quote = "不去 park" if basket_action == "remove" else "想去 park"
        text = f"{text}，{basket_quote}"
        priority = {} if basket_action == "remove" else {"priority": "want"}
        payload["interest_changes"] = [interest(basket_action, quote=basket_quote, **priority)]

    result, _ = send(client, payload, text=text, trip=trip["trip_id"],
                     script=[search_catalog("park"), payload] if basket_action == "add" else None)
    assert not result["rejected"]
    assert any(row["kind"] == "arrange_card" for row in result["applied"]) == opens_card
    assert any(row.get("field") == "day_windows" for row in result["applied"]) != opens_card
    window = requirements(client, trip)["fields"]["day_windows"]
    if opens_card:
        assert window["state"] == "unset"
    else:
        assert window["value"] == {"default": {"start": start, "end": "21:30"}, "overrides": {}}


@pytest.mark.parametrize(("text", "fields", "expected"), [
    ("明天帮我排", {"day_ref": "tomorrow", "period": "evening", "start": "15:00", "end": "18:00"},
     {"date": "2026-12-01", "departure": "specified"}),
    ("我们下午走", {"day_ref": "tomorrow", "date": "2026-12-30", "period": "afternoon", "now": True},
     {"duration": "half_day", "start": "13:00"}),
    ("安排吧", {"quote": "明天下午安排吧", "day_ref": "tomorrow", "period": "afternoon"}, {}),
    ("现在走，玩两个钟头", {"now": True, "duration": "2h"}, {"departure": "now", "duration": "2h"}),
    ("玩十二小时", {"duration": "2h"}, {}),
    ("早上逛两小时", {"period": "morning", "duration": "2h"}, {"start": "09:00", "duration": "2h"}),
    ("今天晚上逛逛", {"day_ref": "today", "period": "evening"},
     {"departure": "specified", "date": "2026-11-30", "start": "18:00", "end": "21:30", "duration": "custom"}),
    ("12月1日逛一天", {"date_quote": "12月1日", "period": "day"},
     {"date": "2026-12-01", "departure": "specified", "duration": "day"}),
    ("1月1日玩", {"date_quote": "1月1日"}, {"date": "2027-01-01", "departure": "specified"}),
    ("后天去逛逛", {"date_quote": "后天"}, {"date": "2026-12-02", "departure": "specified"}),
    ("12月1日玩", {"date": "2028-12-01"}, {}),
    ("下午三点出发，六点前回来，帮我排排", {"start": "15:00", "end": "18:00"},
     {"start": "15:00", "end": "18:00", "duration": "custom"}),
    ("明天十五点出发", {"day_ref": "tomorrow", "start": "15:00"},
     {"date": "2026-12-01", "departure": "specified", "start": "15:00"}),
    ("明天18:00出发，16:00结束", {"day_ref": "tomorrow", "start": "18:00", "end": "16:00"},
     {"date": "2026-12-01", "departure": "specified"}),
    ("明天上午", {"day_ref": "tomorrow", "period": "morning", "start": 900, "end": [], "now": "yes",
                 "duration": "4h", "date": "2026-02-30", "unknown_field": True},
     {"date": "2026-12-01", "departure": "specified", "duration": "half_day", "start": "09:00"}),
])
def test_individually_ground_and_preview_fields(client, shanghai_clock, text, fields, expected):
    result = arrange_message(client, text, **fields)
    card, = result["applied"]
    assert card["inputs"] == expected
    assert card["kind"] == "arrange_card" and bool(card["heard"]) == bool(expected)
    view = preview(client, result, card["inputs"])
    if "start" in expected:
        assert view["days"][0]["window"]["start"] == expected["start"]
    if "end" in expected:
        assert view["days"][0]["window"]["end"] == expected["end"]


def test_trip_day_and_outside_multiday_span(client, shanghai_clock):
    trip = create_trip(client)
    patch(client, trip, [change("dates", {"start_date": "2026-12-05", "end_date": "2026-12-07"})])
    result = arrange_message(client, "第二天玩", trip=trip["trip_id"], date_quote="第二天")
    assert result["applied"][0]["inputs"] == {"date": "2026-12-06", "departure": "specified", "time_date": "2026-12-06"}
    # 说第一天下午：只改第一天的时间，后面两天不动。
    result = arrange_message(client, "第一天下午逛逛", trip=trip["trip_id"], date_quote="第一天", period="afternoon")
    inputs = result["applied"][0]["inputs"]
    assert inputs["date"] == inputs["time_date"] == "2026-12-05"
    view = preview(client, result, inputs)
    assert view["days"][0]["window"]["start"] == "13:00"
    assert [row["window"] for row in view["days"][1:]] == [{"start": "09:00", "end": "21:30"}] * 2
    result = arrange_message(client, "明天下午逛逛", trip=trip["trip_id"], day_ref="tomorrow", period="afternoon")
    assert result["applied"][0] == {"kind": "arrange_card", "heard": [], "inputs": {}, "date_unconfirmed": "明天"}


@pytest.mark.parametrize(("dates_quote", "date_quote", "inputs", "unconfirmed"), [
    # 同一句里存了日期的那段话：卡片沿用两天，回执不再说没对上。
    ("时间12.29到12.30两天", "12.29到12.30",
     {"date": "2026-12-29", "return_date": "2026-12-30", "departure": "specified"}, None),
    # 卡片说的日期不出自存日期的那段话：照旧让游客选。
    ("时间12.29到12.30两天", "过些天", {}, "过些天"),
    # 只说了整段里的一天：不把整段当成这一天的安排。
    ("时间12.29到12.30两天", "12.30", {}, "12.30"),
])
def test_arrange_card_uses_dates_saved_from_the_same_words(client, shanghai_clock, dates_quote, date_quote,
                                                          inputs, unconfirmed):
    text = "我没什么想法，你给我安排两个人的行程，时间12.29到12.30两天，12.30下午过些天再说"
    result, _ = send(client, {
        "requirement_changes": [req("dates", {"start_date": "2026-12-29", "end_date": "2026-12-30"}, dates_quote)],
        "arrange_request": {"quote": text, "date_quote": date_quote}}, text=text)
    assert result["stop_reason"] == "final" and not result["rejected"]
    card = result["applied"][-1]
    assert card["kind"] == "arrange_card" and card["inputs"] == inputs
    assert card.get("date_unconfirmed") == unconfirmed
    receipt = result["outcome_lines"][-1]["text"]
    assert ("没对上" in receipt) == (unconfirmed is not None)
    if inputs:
        assert card["heard"] == ["12月29日至12月30日"] and "12月29日至12月30日" in receipt
        assert preview(client, result, inputs)["days"][1]["date"] == "2026-12-30"


def test_backup_and_old_gap_do_not_interrupt_arrange_turn(client, planning_catalog):
    trip = put_item(client, create_trip(client), "place:park", priority="backup")
    first, _ = send(client, {"requirement_changes": [req("party", {"size": 2}, "两个人")]},
                    trip=trip["trip_id"], text="两个人")
    assert first["questions"]
    result = arrange_message(client, "帮我排", trip=trip["trip_id"])
    assert [row["kind"] for row in result["outcome_lines"]] == ["arrange_card"]
    assert result["questions"] == [] and requirements(client, trip)["open_questions"] == first["questions"]


def test_wanted_target_ignores_arrange_request_and_keeps_planning_path(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    job = enqueue(db_session, [], trip_id=trip.trip_id)
    db_session.commit()
    for planning in (False, True):
        rows = []
        for extra in ({}, {"arrange_request": {"quote": "帮我排"}}):
            result, _ = send(client, {"planning_request": planning, **extra}, text="帮我排", trip=trip.trip_id)
            rows.append((result["applied"], result["rejected"], result["job"], result["outcome_lines"]))
        assert rows[0] == rows[1]
        assert rows[0][0] == ([{"kind": "job", "job_id": str(job.job_id), "created": False}] if planning else [])
        assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 1


@pytest.mark.parametrize("started", [False, True])
def test_formal_itinerary_with_empty_basket_ignores_request(client, planning_sessions, started):
    candidate, _ = formal(planning_sessions)
    if started:
        lifecycle(client, candidate.trip_id, "start")
    with planning_sessions.begin() as session:
        trip = session.get(Trip, candidate.trip_id)
        for target in ("place:park", "vendor:vendor1"):
            workspace.remove_item(session, trip.trip_id, OWNER["X-BL-Owner"], target, trip.basket_revision)
    original, _ = send(client, {}, text="帮我安排", trip=candidate.trip_id)
    result = arrange_message(client, "帮我安排", trip=candidate.trip_id)
    assert result["applied"] == original["applied"] == []
    assert result["job"] == original["job"] and result["outcome_lines"] == original["outcome_lines"]


def test_old_and_partially_malformed_contract():
    assert parse_result({"planning_request": True})[0].arrange_request is None
    result, rejected, _ = parse_result({"arrange_request": {"date": "2026-12-01", "day_ref": "yesterday",
                                         "start": "noon", "quote": ["别猜"]}, "planning_request": True})
    assert result.planning_request and not rejected
    assert result.arrange_request.date == date(2026, 12, 1)
    assert result.arrange_request.start is result.arrange_request.day_ref is result.arrange_request.quote is None


@pytest.mark.parametrize(("text", "fields", "inputs", "heard"), [
    ("下午三点出发，06:00前回来", {"start": "15:00", "end": "18:00"},
     {"start": "15:00", "end": "18:00", "duration": "custom"}, ["15:00 出发", "18:00 结束"]),
    ("下午三点出发，06:10前回来", {"start": "15:00", "end": "18:00"},
     {"start": "15:00"}, ["15:00 出发"]),
    ("现在出发，打算玩一天", {"now": True, "period": "day"},
     {"departure": "now", "duration": "day"}, ["现在出发", "一天"]),
    ("不玩全天，只逛两个小时", {"period": "day", "duration": "2h"},
     {"duration": "2h"}, ["两小时"]),
])
def test_only_adopted_clock_and_duration_are_reported(text, fields, inputs, heard):
    request = parse_result({"arrange_request": {"quote": text, **fields}})[0].arrange_request
    assert time_inputs(request, text, text) == (inputs, heard)
