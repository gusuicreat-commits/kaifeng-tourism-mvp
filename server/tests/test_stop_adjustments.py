from datetime import timedelta
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from bianliang.jobs import schemas as job_schemas, service as jobs
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.requirements import service as requirements
from bianliang.workspace import lodging, schemas, service as workspace
from bianliang.workspace.lodging_schemas import OvernightWrite
from bianliang.workspace.models import BasketItem, InterestSnapshot, Trip
from tests.assistant_helpers import interest, req, send
from tests.itinerary_helpers import OWNER, OWNER_REF, confirm
from tests.planning_helpers import DAY, at, document, enqueue, worker
from tests.test_replan_s10 import saved_candidate


SECOND, THIRD = DAY + timedelta(days=1), DAY + timedelta(days=2)
TARGET = "place:park"
PARAMS = {"remove": {}, "move_day": {"date": str(THIRD)}, "duration": {"minutes": 80}, "period": {"period": "afternoon"}}
FIELDS = {"duration": "visit_durations", "move_day": "day_assignments"}


@pytest.fixture
def preview(planning_catalog, planning_sessions, monkeypatch):
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("16:00", DAY - timedelta(days=1)))
    planning_catalog.opening("otherpark", day=SECOND)
    with planning_sessions.begin() as session:
        job = enqueue(session, [(TARGET, "must", 2), ("place:otherpark", "must")], document(
            dates={"start_date": str(DAY), "end_date": str(THIRD)}, day_assignments={"place:otherpark": str(SECOND)},
            visit_durations={TARGET: {"minutes": 60}, "place:otherpark": {"minutes": 90}}))
        trip = session.get(Trip, job.trip_id)
        for night in (DAY, SECOND):
            lodging.put_overnight(session, trip.trip_id, OWNER_REF, night, OvernightWrite(
                expected_lodging_revision=trip.lodging_revision, kind="custom_location",
                place={"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"}, provenance={"channel": "card"}))
        job, _ = jobs.create_job(session, trip.trip_id, OWNER_REF, job_schemas.CreateJob(kind="initial", idempotency_key=uuid4().hex))
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable"
    assert any(TARGET in row["satisfies_items"] for row in candidate.days[0]["activities"])
    planning_catalog.opening("park", day=THIRD)
    planning_catalog.session.commit()
    return candidate


def adjust(client, trip, op, params, *, item_id=TARGET, revision=None, headers=OWNER):
    if revision is None:
        revision = trip.requirement_revision if op in FIELDS else trip.basket_revision
    return client.post(f"/api/v2/trips/{trip.trip_id}/adjustments", headers=headers, json={
        "op": op, "expected_revision": revision, "item_id": item_id, **params})


def speak(client, trip, op):
    if op in FIELDS:
        text = "那座园挪到第三天逛" if op == "move_day" else "那座园多留二十分钟"
        new_value = str(THIRD) if op == "move_day" else {"minutes": 80}
        raw = {"requirement_changes": [req(FIELDS[op], {TARGET: new_value}, text)]}
    else:
        text = "把那座园从行程里删掉" if op == "remove" else "那座园改到下午逛"
        timing = None if op == "remove" else {"quote": "下午", "period": "下午"}
        raw = {"interest_changes": [interest("remove" if op == "remove" else "add", TARGET, text, timing=timing)]}
    response, model = send(client, script=[raw], text=text, trip=trip.trip_id)
    assert len(model.calls) == 1 and not response["rejected"] and not response["proposals"]
    if op == "duration":
        context = json.loads(model.calls[0]["messages"][1]["content"])
        activity, = [row for row in (context["formal"] or context["candidate"])["activities"] if TARGET in row["satisfies_items"]]
        assert activity["end"] - activity["start"] == 60
    effect, = [row for row in response["applied"] if row.get("job_id")]
    return effect["job_id"]


@pytest.mark.parametrize("op", PARAMS)
@pytest.mark.parametrize("formal", [False, True], ids=["preview", "formal"])
@pytest.mark.parametrize("via", ["button", "dialog"])
def test_stop_inputs_and_replan(client, db_session, planning_sessions, preview, op, formal, via):
    if formal:
        confirm(client, preview)
    trip = workspace.get_trip(db_session, preview.trip_id, OWNER_REF)
    previous_version = trip.current_itinerary_version_id
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, TARGET, schemas.BasketItemWrite(
        expected_revision=trip.basket_revision, note="带相机", priority="must"))
    count = select(func.count()).select_from(PlanningJob).where(PlanningJob.trip_id == trip.trip_id)
    previous_jobs = db_session.scalar(count)
    if via == "button":
        response = adjust(client, trip, op, PARAMS[op])
        assert response.status_code == 200, response.text
        assert "park" in response.json()["applied"]
        job_id = response.json()["job_id"]
    else:
        job_id = speak(client, trip, op)
    db_session.refresh(trip)
    assert trip.current_itinerary_version_id == previous_version and db_session.scalar(count) == previous_jobs + 1
    job = db_session.get(PlanningJob, UUID(job_id))
    assert job.kind == ("replan" if formal else "initial")
    inputs = db_session.get(PlanningInputSnapshot, job.input_snapshot_id)
    snapshot = db_session.get(InterestSnapshot, inputs.interest_snapshot_id)
    assert not workspace.needs_interest_confirmation(trip, snapshot)
    active = db_session.scalar(select(BasketItem).where(BasketItem.trip_id == trip.trip_id, BasketItem.item_id == TARGET,
                                                        BasketItem.removed_at.is_(None)))
    targets = {row["item_id"]: row for row in snapshot.entries}
    assert (TARGET in targets) == (active is not None) == (op != "remove")
    conditions = inputs.requirement_document
    if op == "remove":
        assert TARGET not in conditions["visit_durations"]["value"]
        assert TARGET not in conditions["day_assignments"]["value"]
    assert conditions["day_assignments"]["value"].get("place:otherpark") == str(SECOND)
    assert conditions["visit_durations"]["value"]["place:otherpark"] == {"minutes": 90}
    if op == "move_day":
        assert conditions["day_assignments"]["value"][TARGET] == str(THIRD)
    if op == "duration":
        assert conditions["visit_durations"]["value"][TARGET] == {"minutes": 80}
    if op == "period":
        assert active.note == "带相机" and (active.priority, active.rank) == ("must", 2)
        assert targets[TARGET]["expression"]["timing"] == {"start": "12:00", "end": "18:00", "time_label": "下午"}
    if formal:
        assert job.scope["dates"] == ([str(DAY), str(THIRD)] if op == "move_day" else [str(DAY)])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable"
    if formal:
        assert candidate.days[1] == preview.days[1]
    scheduled = [(day["date"], row) for day in candidate.days for row in day["activities"] if TARGET in row["satisfies_items"]]
    if op == "remove":
        assert not scheduled
    else:
        (day, row), = scheduled
        if op == "move_day":
            assert day == str(THIRD)
        if op == "duration":
            assert row["end"] - row["start"] == 80
        if op == "period":
            assert 720 <= row["start"] < 1080


def test_invalid_stop_adjustments_and_revision_conflicts(client, db_session, preview, monkeypatch):
    trip = db_session.get(Trip, preview.trip_id)
    revisions = trip.requirement_revision, trip.basket_revision
    for op, params, item in [("remove", {}, "vendor:vendor2"), ("remove", {"minutes": 50}, TARGET),
                             ("move_day", {}, TARGET), ("move_day", {"date": "bad"}, TARGET),
                             ("period", {"period": "afternoon", "date": str(THIRD + timedelta(days=1))}, TARGET),
                             ("period", {"period": "noon"}, TARGET), ("duration", {"minutes": 9}, TARGET),
                             ("duration", {"minutes": 601}, TARGET), ("duration", {"minutes": "20"}, TARGET)]:
        response = adjust(client, trip, op, params, item_id=item)
        assert response.status_code == 422 and any("\u4e00" <= char <= "\u9fff" for char in response.text), response.text
    for op, params in PARAMS.items():
        response = adjust(client, trip, op, params, revision=0)
        assert response.status_code == 409
        assert response.json()["current_revision"] == revisions[0 if op in FIELDS else 1]
    assert adjust(client, trip, "remove", {}, headers={"X-BL-Owner": "other"}).status_code == 404
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "0")
    assert adjust(client, trip, "remove", {}, headers={}).status_code == 403
    db_session.refresh(trip)
    assert (trip.requirement_revision, trip.basket_revision) == revisions


def test_dated_period_then_dialog_edit_replaces_queued_preview(client, db_session, preview):
    trip = db_session.get(Trip, preview.trip_id)
    response = adjust(client, trip, "period", {"period": "afternoon", "date": str(THIRD)})
    assert response.status_code == 200, response.text
    first = db_session.get(PlanningJob, UUID(response.json()["job_id"]))
    event = workspace.active_item(db_session, trip.trip_id, TARGET).expression
    assert event["timing"]["date"] == str(THIRD) and event["timing_quote"] == f"{THIRD.month}月{THIRD.day}日下午"
    second = speak(client, trip, "move_day")
    db_session.refresh(first)
    assert second != str(first.job_id) and first.status == "invalidated"


def test_last_preview_target_is_removed_and_explains_missing_job(client, db_session, preview):
    trip = db_session.get(Trip, preview.trip_id)
    assert adjust(client, trip, "remove", {}, item_id="place:otherpark").json()["job_id"]
    response = adjust(client, trip, "remove", {})
    assert response.status_code == 200 and response.json()["job_id"] is None
    assert "请先选择想去或想吃的目标" in response.json()["applied"]
    assert db_session.get(InterestSnapshot, trip.current_interest_snapshot_id).entries == []


def test_today_without_anchor_saves_change_and_asks_location(client, db_session, preview, monkeypatch):
    confirm(client, preview)
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("12:30"))
    trip = db_session.get(Trip, preview.trip_id)
    response = adjust(client, trip, "duration", {"minutes": 35})
    assert response.status_code == 200 and response.json()["job_id"] is None
    assert "告诉小汴梁你现在在哪里" in response.json()["applied"]


def test_a_stop_that_also_counts_a_basket_dish_removes_or_moves_both(client, db_session, planning_catalog, planning_sessions):
    # 在篮子里的店吃篮子里的菜时一站算两项（总纲第 6 节）：删掉、挪天连同这道菜一起处理。
    planning_catalog.opening("restaurant1", day=SECOND)
    planning_catalog.session.commit()
    with planning_sessions.begin() as session:
        job = enqueue(session, [("vendor:vendor1", "want"), ("food:cake", "want"), ("place:park", "want")],
                      document(dates={"start_date": str(DAY), "end_date": str(SECOND)}))
        trip = session.get(Trip, job.trip_id)
        lodging.put_overnight(session, trip.trip_id, OWNER_REF, DAY, OvernightWrite(
            expected_lodging_revision=trip.lodging_revision, kind="custom_location",
            place={"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"}, provenance={"channel": "card"}))
        job, _ = jobs.create_job(session, trip.trip_id, OWNER_REF, job_schemas.CreateJob(kind="initial", idempotency_key=uuid4().hex))
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    stop, = [row for day in candidate.days for row in day["activities"] if row.get("item_id") == "vendor:vendor1"]
    assert stop["satisfies_items"] == ["vendor:vendor1", "food:cake"]
    trip = workspace.get_trip(db_session, job.trip_id, OWNER_REF)
    together = {"with_item_ids": ["food:cake"]}

    assert adjust(client, trip, "duration", {"minutes": 50, **together}, item_id="vendor:vendor1").status_code == 422
    # 不在这一站里的项目不能顺带删掉或挪走。
    assert adjust(client, trip, "remove", {"with_item_ids": ["place:park"]}, item_id="vendor:vendor1").status_code == 422

    moved_to = str(SECOND) if stop["date"] == str(DAY) else str(DAY)
    response = adjust(client, trip, "move_day", {"date": moved_to, **together}, item_id="vendor:vendor1")
    assert response.status_code == 200, response.text
    db_session.expire_all()
    trip = workspace.get_trip(db_session, job.trip_id, OWNER_REF)
    assignments = requirements.current_document(db_session, trip)["day_assignments"]["value"]
    assert assignments == {"vendor:vendor1": moved_to, "food:cake": moved_to}

    response = adjust(client, trip, "remove", together, item_id="vendor:vendor1")
    assert response.status_code == 200, response.text
    assert response.json()["applied"].startswith("已从素材篮移除vendor1、cake")
    db_session.expire_all()
    active = db_session.scalars(select(BasketItem.item_id).where(BasketItem.trip_id == job.trip_id,
                                                                 BasketItem.removed_at.is_(None))).all()
    assert sorted(active) == ["place:park"]


@pytest.mark.parametrize("formal", [False, True], ids=["preview", "formal"])
def test_free_time_suggestion_is_added_into_that_period_and_replanned(client, db_session, planning_catalog,
                                                                    planning_sessions, preview, formal):
    # 空闲时段推荐“加进这段时间”：不在素材篮的地方以想去加入，时段偏好为那天这段空闲，然后重排（总纲第 5 节第 1 层）。
    planning_catalog.place("extra")
    planning_catalog.opening("extra")
    planning_catalog.session.commit()
    if formal:
        confirm(client, preview)
    trip = workspace.get_trip(db_session, preview.trip_id, OWNER_REF)
    response = adjust(client, trip, "free_time", {"date": str(DAY), "start": "14:00", "end": "17:00"}, item_id="place:extra")
    assert response.status_code == 200, response.text
    day = f"{DAY.month}月{DAY.day}日"
    assert response.json()["applied"].startswith(f"已加入extra，尽量排在{day} 14:00–17:00")
    db_session.expire_all()
    trip = workspace.get_trip(db_session, preview.trip_id, OWNER_REF)
    job = db_session.get(PlanningJob, UUID(response.json()["job_id"]))
    assert job.kind == ("replan" if formal else "initial")
    inputs = db_session.get(PlanningInputSnapshot, job.input_snapshot_id)
    snapshot = db_session.get(InterestSnapshot, inputs.interest_snapshot_id)
    assert not workspace.needs_interest_confirmation(trip, snapshot)
    added = {row["item_id"]: row for row in snapshot.entries}["place:extra"]
    assert (added["priority"], added["rank"]) == ("want", None)
    assert added["expression"]["timing"] == {"date": str(DAY), "date_label": day, "start": "14:00", "end": "17:00",
                                             "time_label": "14:00–17:00"}
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable"
    (date, row), = [(day["date"], row) for day in candidate.days for row in day["activities"]
                    if "place:extra" in row["satisfies_items"]]
    assert date == str(DAY) and 840 <= row["start"] <= 1020


def test_free_time_keeps_basket_priority_and_rejects_bad_windows(client, db_session, preview):
    trip = db_session.get(Trip, preview.trip_id)
    for params, item in [({"date": str(DAY), "start": "15:00", "end": "14:00"}, TARGET),
                         ({"date": str(DAY), "start": "14:00"}, TARGET),
                         ({"date": str(DAY), "start": "25:00", "end": "26:00"}, TARGET),
                         ({"date": str(DAY), "start": "19:00", "end": "1\uff11:00"}, TARGET),
                         ({"date": str(THIRD + timedelta(days=1)), "start": "14:00", "end": "16:00"}, TARGET),
                         ({"date": str(DAY), "start": "14:00", "end": "16:00"}, "place:missing")]:
        response = adjust(client, trip, "free_time", params, item_id=item)
        assert response.status_code == 422 and any("一" <= char <= "鿿" for char in response.text), response.text
    response = adjust(client, trip, "free_time", {"date": str(SECOND), "start": "13:00", "end": "24:00"})
    assert response.status_code == 200, response.text
    entry = workspace.active_item(db_session, trip.trip_id, TARGET)
    db_session.refresh(entry)
    assert (entry.priority, entry.rank) == ("must", 2)
    assert entry.expression["timing"]["date"] == str(SECOND) and entry.expression["timing"]["end"] == "24:00"


@pytest.mark.parametrize("op", ["free_time", "period", "remove"])
def test_single_adjustment_does_not_confirm_other_basket_changes(client, db_session, planning_catalog, preview,
                                                                 monkeypatch, op):
    # 审查发现：素材篮里别的项还有没确认的改动（如把必去改成候补）时，单点一项调整不能把它一起生效。
    planning_catalog.place("extra")
    planning_catalog.opening("extra")
    planning_catalog.session.commit()
    trip = workspace.get_trip(db_session, preview.trip_id, OWNER_REF)
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, "place:otherpark", schemas.BasketItemWrite(
        expected_revision=trip.basket_revision, priority="backup"))
    db_session.commit()
    snapshot_id, revision = trip.current_interest_snapshot_id, trip.basket_revision
    params = {"free_time": {"date": str(DAY), "start": "14:00", "end": "17:00"}, "period": {"period": "afternoon"},
              "remove": {}}[op]
    response = adjust(client, trip, op, params, item_id="place:extra" if op == "free_time" else TARGET)
    assert response.status_code == 409 and response.json()["detail"] == "basket_unconfirmed", response.text
    db_session.expire_all()
    trip = workspace.get_trip(db_session, preview.trip_id, OWNER_REF)
    assert (trip.current_interest_snapshot_id, trip.basket_revision) == (snapshot_id, revision)
    assert workspace.active_item(db_session, trip.trip_id, "place:extra") is None


def test_free_time_that_already_passed_is_rejected(client, db_session, preview, monkeypatch):
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("15:00"))
    trip = db_session.get(Trip, preview.trip_id)
    response = adjust(client, trip, "free_time", {"date": str(DAY), "start": "13:00", "end": "15:00"})
    assert response.status_code == 422 and "已经过去" in response.json()["detail"], response.text
    db_session.refresh(trip)
    assert "timing" not in (workspace.active_item(db_session, trip.trip_id, TARGET).expression or {})


@pytest.mark.parametrize("op", ["duration", "move_day", "period", "free_time"])
def test_adjusting_a_stop_does_not_confirm_its_own_basket_downgrade(client, db_session, preview, op):
    # 第二轮审查：把这一站在素材篮改成候补但没确认，再改它的时长 / 天 / 时段，不能把候补一起生效。
    trip = workspace.get_trip(db_session, preview.trip_id, OWNER_REF)
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, TARGET, schemas.BasketItemWrite(
        expected_revision=trip.basket_revision, priority="backup"))
    db_session.commit()
    snapshot_id = trip.current_interest_snapshot_id
    params = {**PARAMS, "free_time": {"date": str(DAY), "start": "14:00", "end": "17:00"}}[op]
    response = adjust(client, trip, op, params)
    assert response.status_code == 409 and response.json()["detail"] == "basket_unconfirmed", response.text
    db_session.expire_all()
    assert workspace.get_trip(db_session, preview.trip_id, OWNER_REF).current_interest_snapshot_id == snapshot_id


def test_removing_a_stop_with_its_own_unconfirmed_edit_is_allowed(client, db_session, preview):
    trip = workspace.get_trip(db_session, preview.trip_id, OWNER_REF)
    workspace.put_item(db_session, trip.trip_id, OWNER_REF, TARGET, schemas.BasketItemWrite(
        expected_revision=trip.basket_revision, priority="backup"))
    db_session.commit()
    response = adjust(client, trip, "remove", {})
    assert response.status_code == 200 and response.json()["job_id"], response.text


def test_free_time_on_a_free_day_is_rejected(client, db_session, preview):
    # 自由活动日不排素材篮的目标（总纲第 10 节），加进去也排不进这天。
    trip = workspace.get_trip(db_session, preview.trip_id, OWNER_REF)
    requirements.apply_changes(db_session, trip, trip.requirement_revision, [
        {"field": "free_days", "state": "value", "value": [str(SECOND)], "strength": None,
         "provenance": {"channel": "text"}}])
    db_session.commit()
    response = adjust(client, trip, "free_time", {"date": str(SECOND), "start": "14:00", "end": "16:00"})
    assert response.status_code == 422 and "自由活动" in response.json()["detail"], response.text
