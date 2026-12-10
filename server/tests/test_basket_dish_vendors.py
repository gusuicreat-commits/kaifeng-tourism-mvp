"""篮子里的一道菜能去的店太多时只留最顺路的几家（总纲第 6 节）。"""
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from bianliang.content import models as content
from bianliang.jobs import schemas, service as jobs
from bianliang.jobs.models import PlanningJob
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning import prepare as prepare_module
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from bianliang.providers.schemas import Outcome
from bianliang.workflow.models import ChangeProposal
from bianliang.workspace import lodging
from bianliang.workspace.lodging_schemas import CommitmentWrite
from bianliang.workspace.models import FactGap, Trip
from tests.planning_helpers import DAY, at, document, enqueue, prepared, worker
from tests.test_multiday import overnight, trip_document, trip_prepared
from tests.test_multiday_costs import BUDGET, price
from tests.test_system_lodging import Hotels, run_job, hotel as system_hotel
from tests.test_replan_s10 import OWNER_REF, fixed_today, formal, frozen, job_result, saved_candidate  # noqa: F401


def place_at(catalog, place_id, lat, lon):
    row = catalog.session.get(content.Place, place_id)
    row.latitude, row.longitude, row.coordinate_system = lat, lon, "gcj02"
    catalog.session.flush()


@pytest.fixture
def limit(monkeypatch):
    def set_limit(value):
        monkeypatch.setattr(prepare_module, "POLICY", replace(prepare_module.POLICY, basket_dish_vendor_limit=value))
    return set_limit


def cake_vendors(snapshot):
    return {snapshot["activity_details"][row["activity_id"]]["vendor_id"] for row in snapshot["activities"]
            if row["item_id"] == "food:cake"}


def test_keeps_the_shops_on_the_way_not_the_nearest(db_session, planning_catalog, limit):
    # 起终点在西，景点在东。店 1 在正中间（离两头都远但完全顺路），店 2 在起点北边 6 公里多（绕路最多），店 3 在景点旁边。
    for place_id in ("start", "end"):
        place_at(planning_catalog, place_id, 34.79, 114.30)
    place_at(planning_catalog, "park", 34.79, 114.40)
    place_at(planning_catalog, "restaurant1", 34.79, 114.35)
    place_at(planning_catalog, "restaurant2", 34.85, 114.30)
    planning_catalog.place("restaurant3", "restaurant", catalog=False)
    planning_catalog.opening("restaurant3")
    place_at(planning_catalog, "restaurant3", 34.80, 114.40)
    planning_catalog.vendor("vendor3", "restaurant3")
    planning_catalog.add(content.FoodSupply, supply_id="supply:cake:vendor3", food_id="cake", vendor_id="vendor3",
                         evidence_note="synthetic supplier evidence")
    selections = [("place:park", "must"), ("food:cake", "must")]
    assert cake_vendors(prepared(db_session, selections)) == {"vendor1", "vendor2", "vendor3"}

    limit(2)
    snapshot = prepared(db_session, selections)
    assert cake_vendors(snapshot) == {"vendor1", "vendor3"}
    note = next(row for row in snapshot["assumptions"] if row["code"] == "basket_dish_vendors_pruned")
    assert (note["item_id"], note["available_vendors"], note["vendors"]) == ("food:cake", 3, 2)


def test_shops_closed_during_the_day_do_not_take_the_places(db_session, planning_catalog, limit):
    # 最顺路的两家（店 1、店 3）上午 11 点就关门，游客 12 点才出门：名额给当天去得了的店 2。
    for place_id in ("start", "end"):
        place_at(planning_catalog, place_id, 34.79, 114.30)
    place_at(planning_catalog, "park", 34.79, 114.40)
    place_at(planning_catalog, "restaurant1", 34.79, 114.35)
    place_at(planning_catalog, "restaurant2", 34.85, 114.30)
    planning_catalog.place("restaurant3", "restaurant", catalog=False)
    place_at(planning_catalog, "restaurant3", 34.80, 114.40)
    planning_catalog.session.delete(planning_catalog.session.get(content.OpeningRule, f"open:restaurant1:{DAY}"))
    planning_catalog.opening("restaurant1", "08:00", "11:00", identity="open:restaurant1:morning")
    planning_catalog.opening("restaurant3", "08:00", "11:00")
    planning_catalog.vendor("vendor3", "restaurant3")
    planning_catalog.add(content.FoodSupply, supply_id="supply:cake:vendor3", food_id="cake", vendor_id="vendor3",
                         evidence_note="synthetic supplier evidence")
    limit(1)
    doc = document(day_windows={"default": {"start": "12:00", "end": "18:00"}, "overrides": {}})
    snapshot = prepared(db_session, [("place:park", "must"), ("food:cake", "must")], doc)
    assert "vendor2" in cake_vendors(snapshot)
    assert snapshot["planner_input"] is not None


def test_booked_place_only_anchors_its_own_day(db_session, planning_catalog, limit):
    second = DAY + timedelta(days=1)
    for place in ("start", "end"):
        place_at(planning_catalog, place, 34.79, 114.30)
    # 没有东边的景点作锚点时店 2 最近；去东边时店 1 正好在路上。
    for place, lat, lon in (("park", 34.79, 114.40), ("restaurant1", 34.79, 114.35),
                            ("restaurant2", 34.80, 114.30)):
        place_at(planning_catalog, place, lat, lon)
        planning_catalog.opening(place, day=second)
    limit(1)
    booking = {"kind": "booked_activity", "item_id": "place:park", "date": str(second)}
    snapshot = trip_prepared(db_session, [("food:cake", "must"), ("place:park", "must")],
                             commitments=[booking], nights=[overnight()])
    assert {(row["date"], row["dining"]["vendor_id"]) for row in snapshot["activities"]
            if row["item_id"] == "food:cake"} == {(str(DAY), "vendor2"), (str(second), "vendor1")}


@pytest.fixture
def six_shops(planning_catalog):
    catalog = planning_catalog
    for place in ("start", "end"):
        place_at(catalog, place, 34.79, 114.30)
    for index in range(1, 7):
        place, vendor = f"restaurant{index}", f"vendor{index}"
        if index > 2:
            catalog.place(place, "restaurant", catalog=False)
            catalog.opening(place)
            catalog.vendor(vendor, place)
            catalog.add(content.FoodSupply, supply_id=f"supply:cake:{vendor}", food_id="cake", vendor_id=vendor,
                        evidence_note="synthetic supplier evidence")
        place_at(catalog, place, 34.79 + index * .001, 114.30)
    return catalog


def run_and_record(sessions, job, provider=None):
    attempts = []

    def record(problem):
        result = solve(problem)
        attempts.append((problem, result))
        return result

    assert worker(sessions, engine=record, provider=provider).run_once(job_id=job.job_id)
    return attempts


def assert_sixth_shop(sessions, job, attempts, first="proven_conflict"):
    assert [result.status for _, result in attempts][-2:] == [first, "feasible"]
    assert [{row.dining.vendor_id for row in problem.activities if row.item_id == "food:cake"}
            for problem, _ in attempts[-2:]] == [{f"vendor{i}" for i in range(1, n + 1)} for n in (5, 6)]
    snapshot = frozen(sessions, job.job_id)
    assert PlannerInput.model_validate(snapshot["planner_input"]) == attempts[-1][0]
    assert solve(PlannerInput.model_validate(snapshot["planner_input"])).schedule == attempts[-1][1].schedule
    candidate = saved_candidate(sessions, job)
    assert job_result(sessions, job)["business_result"] == "feasible"
    assert candidate.review["confirmable"], (candidate.review, candidate.day["activities"])
    assert any(row["code"] == "basket_dish_vendors_retried" for row in candidate.assumptions)
    cake = next(row for row in candidate.day["activities"] if row["item_id"] == "food:cake")
    assert cake["selected_vendor"]["vendor_id"] == "vendor6"
    return cake


def booked_show_job(sessions, catalog, day_end):
    catalog.place("theatre", "stage", catalog=False)
    catalog.program("morning", "theatre", "09:05", "11:00")
    for index in range(1, 7):
        rule = catalog.session.get(content.OpeningRule, f"open:restaurant{index}:{DAY}")
        if index < 6:
            rule.closes_at = at("10:54")
        else:
            rule.opens_at, rule.closes_at = at("12:00"), at("12:30")
    # 一个缺营业资料的想去项目，借此核对正式任务两轮冻结只留下第二轮的缺口。
    catalog.place("unknown_hours")
    catalog.session.flush()
    selections = [("program:morning", "must"), ("food:cake", "must"), ("place:unknown_hours", "want", 1)]
    doc = document(visit_durations={"food:cake": {"minutes": 30}},
                   day_windows={"default": {"start": "09:00", "end": day_end}, "overrides": {}})
    with sessions.begin() as session:
        job = enqueue(session, selections, doc)
        trip = session.get(Trip, job.trip_id)
        lodging.put_commitment(session, trip.trip_id, OWNER_REF, uuid4(), CommitmentWrite(
            expected_lodging_revision=trip.lodging_revision, kind="booked_session", item_id="program:morning",
            session_id=f"show:morning:{DAY}:09:05", date=DAY, provenance={"channel": "card"}))
        return jobs.create_job(session, trip.trip_id, OWNER_REF, schemas.CreateJob(
            kind="initial", idempotency_key=uuid4().hex))[0]


def test_booked_show_retries_and_freezes_lunch_at_the_sixth_shop(planning_sessions, six_shops):
    job = booked_show_job(planning_sessions, six_shops, "18:00")
    attempts = run_and_record(planning_sessions, job)
    cake = assert_sixth_shop(planning_sessions, job, attempts)
    assert (cake["start"], cake["end"]) == (720, 750)
    gaps = frozen(planning_sessions, job.job_id)["gaps"]
    assert gaps and gaps == job_result(planning_sessions, job)["result_ref"]["gaps"]
    with planning_sessions() as session:
        ids = session.scalars(select(FactGap.gap_id).where(FactGap.job_ref == str(job.job_id)))
        assert {str(identity) for identity in ids} == {row["gap_id"] for row in gaps}


def test_window_extension_trial_retries_with_frozen_routes(planning_sessions, six_shops):
    # 12:30 前必须返程时六家都排不进；试算延长到 13:00，仅第六家可行。
    job = booked_show_job(planning_sessions, six_shops, "12:30")
    attempts = run_and_record(planning_sessions, job)
    assert [result.status for _, result in attempts] == ["proven_conflict", "proven_conflict"]
    with planning_sessions() as session:
        trial_id = next(p.trial_job_id for p in session.scalars(select(ChangeProposal).where(
            ChangeProposal.trip_id == job.trip_id)) if p.payload.get("end") == "13:00")
        trial = session.get(PlanningJob, trial_id)
    attempts = run_and_record(planning_sessions, trial)
    assert_sixth_shop(planning_sessions, trial, attempts)
    with planning_sessions() as session:
        proposal = session.scalar(select(ChangeProposal).where(ChangeProposal.trial_job_id == trial_id))
        assert proposal.validation_status == "verified_feasible"
        assert session.scalar(select(FactGap.gap_id).where(FactGap.job_ref == str(trial_id))) is None


@pytest.mark.parametrize("field", ["budget", "walking_limit"])
def test_hard_limits_retry_for_the_only_compliant_shop(planning_sessions, six_shops, field):
    estimates = {}
    for index in range(1, 7):
        vendor, place = f"vendor{index}", f"place:restaurant{index}"
        price(six_shops, f"price:{vendor}", "vendor", vendor, 500 if index == 6 else 5000)
        for pair in [("place:start", place), (place, "place:end")]:
            estimates[pair] = Estimate(5, "walk", {"walking_m": 300 if index == 6 else 1000})
    cap = {**BUDGET, "amount_minor": 3000, "categories": ["food"]} if field == "budget" else {"max_km": 1.2}
    doc = document(**{field: {"state": "value", "strength": "hard", "value": cap}})
    with planning_sessions.begin() as session:
        job = enqueue(session, [("food:cake", "must")], doc)
    attempts = run_and_record(planning_sessions, job, FixtureTransferProvider(estimates, default_minutes=5))
    assert_sixth_shop(planning_sessions, job, attempts)


def test_unpriced_shop_under_hard_budget_retries_for_a_confirmable_plan(planning_sessions, six_shops):
    # 前五家里最快的第一家缺价：筛店后排得出但复核不能确认（缺价碰上硬预算），不筛店重排选更快的第六家。
    estimates = {}
    for index in range(1, 7):
        if index > 1:
            price(six_shops, f"price:vendor{index}", "vendor", f"vendor{index}", 2000)
        minutes = {1: 6, 6: 1}.get(index, 12)
        for pair in [("place:start", f"place:restaurant{index}"), (f"place:restaurant{index}", "place:end")]:
            estimates[pair] = Estimate(minutes, "walk", {"walking_m": 100})
    doc = document(party={"size": 1, "breakdown": None}, budget={"state": "value", "strength": "hard",
                   "value": {**BUDGET, "amount_minor": 12000, "categories": ["food"]}})
    with planning_sessions.begin() as session:
        job = enqueue(session, [("food:cake", "must")], doc)
    attempts = run_and_record(planning_sessions, job, FixtureTransferProvider(estimates, default_minutes=5))
    first = next(row.dining.vendor_id for row in attempts[0][0].activities
                 if any(slot.activity_id == row.activity_id for slot in attempts[0][1].schedule))
    assert first == "vendor1"
    assert_sixth_shop(planning_sessions, job, attempts, first="feasible")


def test_retry_picks_the_system_hotel_again_with_all_shops(planning_sessions, six_shops):
    # 两天行程，餐饮和住宿合计 120 元硬预算：近的五家店各 150 元，只有第六家 20 元能配上 90 元的酒店。
    second = DAY + timedelta(days=1)
    for index in range(1, 7):
        six_shops.opening(f"restaurant{index}", day=second)
        price(six_shops, f"price:vendor{index}", "vendor", f"vendor{index}", 2000 if index == 6 else 15000)
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [
        system_hotel("near", 11000, lon=114.30), system_hotel("cheap", 9000, lon=114.31)]}))
    doc = trip_document(party={"size": 1, "breakdown": None}, budget={"state": "value", "strength": "hard",
                                "value": {**BUDGET, "amount_minor": 12000, "categories": ["food", "lodging"]}})
    with planning_sessions.begin() as session:
        job = enqueue(session, [("food:cake", "must")], doc)
    result, candidate = run_job(planning_sessions, hotels, job.job_id)
    assert job_result(planning_sessions, job)["business_result"] == "feasible", (result.result_ref, hotels.calls)
    assert candidate.review["confirmable"]
    assert any(row["code"] == "basket_dish_vendors_retried" for row in candidate.assumptions)
    assert [row["hotel_id"] for row in frozen(planning_sessions, job.job_id)["overnights"]] == ["cheap"]


def test_hotel_over_budget_with_the_pruned_shops_retries(planning_sessions, six_shops):
    # 前五家店单独吃得起（60 元），加上 90 元的酒店才超 120 元；第六家 20 元配这家酒店正好。
    second = DAY + timedelta(days=1)
    for index in range(1, 7):
        six_shops.opening(f"restaurant{index}", day=second)
        price(six_shops, f"price:vendor{index}", "vendor", f"vendor{index}", 2000 if index == 6 else 6000)
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [system_hotel("only", 9000, lon=114.30)]}))
    estimates = {pair: Estimate(1 if index == 6 else 12, "walk", {"walking_m": 100}) for index in range(1, 7)
                 for pair in [("place:start", f"place:restaurant{index}"), (f"place:restaurant{index}", "place:end")]}
    doc = trip_document(party={"size": 1, "breakdown": None}, budget={"state": "value", "strength": "hard",
                        "value": {**BUDGET, "amount_minor": 12000, "categories": ["food", "lodging"]}})
    with planning_sessions.begin() as session:
        job = enqueue(session, [("food:cake", "must")], doc)
    result, candidate = run_job(planning_sessions, hotels, job.job_id,
                                provider=FixtureTransferProvider(estimates, default_minutes=5))
    assert job_result(planning_sessions, job)["business_result"] == "feasible"
    assert candidate.review["confirmable"]
    assert any(row["code"] == "basket_dish_vendors_retried" for row in candidate.assumptions)
    assert [row["hotel_id"] for row in frozen(planning_sessions, job.job_id)["overnights"]] == ["only"]
    cake = next(row for day in candidate.days for row in day["activities"] if row["item_id"] == "food:cake")
    assert cake["selected_vendor"]["vendor_id"] == "vendor6"


def test_gap_recheck_looks_at_every_shop(planning_sessions, six_shops):
    # 续跑前核对旧缺口时按全部门店：筛掉的店的路段缺口不能被当成已不适用。
    from bianliang.planning.gap_recheck import prepare_current

    with planning_sessions.begin() as session:
        job = enqueue(session, [("food:cake", "must")], document())
        trip = session.get(Trip, job.trip_id)
        snapshot = prepare_current(session, trip)
    assert cake_vendors(snapshot) == {f"vendor{i}" for i in range(1, 7)}


def test_required_lunch_waived_by_diet_after_pruning_retries(planning_sessions, six_shops):
    # 必吃午饭用篮子里不含猪肉的菜代餐：最顺路的五家只在上午营业，第六家午饭时段营业；榜单里的菜都含猪肉。
    from bianliang.content.models import Food
    from tests.planning_helpers import lunch
    for index in range(1, 7):
        rule = six_shops.session.get(content.OpeningRule, f"open:restaurant{index}:{DAY}")
        rule.opens_at, rule.closes_at = (at("11:30"), at("14:00")) if index == 6 else (at("08:00"), at("10:30"))
    # 午饭时段营业的榜单店只卖含猪肉的灌汤包。
    six_shops.place("restaurant7", "restaurant", catalog=False)
    six_shops.opening("restaurant7", "11:30", "14:00")
    six_shops.vendor("vendor7", "restaurant7")
    six_shops.add(content.FoodSupply, supply_id="supply:dumplings:vendor7", food_id="food_wb_000001", vendor_id="vendor7",
                  evidence_note="synthetic supplier evidence")
    place_at(six_shops, "restaurant7", 34.79, 114.301)
    for food in six_shops.session.scalars(select(Food)):
        food.diet_labels = {"tags": {"pork": "absent" if food.food_id == "cake" else "contains"}}
    six_shops.session.flush()
    authorization = lunch(substitute="food:cake")
    authorization["meals"][0]["required"] = True
    doc = document(meal_authorizations=authorization,
                   dietary_exclusions={"state": "value", "strength": "hard",
                                       "value": [{"tag": "dislike", "text": "不吃猪肉", "excludes": ["pork"]}]})
    with planning_sessions.begin() as session:
        job = enqueue(session, [("food:cake", "want")], doc)
    worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.review["confirmable"]
    assert any(row["code"] == "basket_dish_vendors_retried" for row in candidate.assumptions)
    lunch_stop = next(row for row in candidate.day["activities"] if row["satisfies_meals"])
    assert lunch_stop["selected_vendor"]["vendor_id"] == "vendor6"


def test_conflict_without_pruning_solves_once(planning_sessions):
    doc = document(day_windows={"default": {"start": "09:00", "end": "10:00"}, "overrides": {}},
                   visit_durations={"food:cake": {"minutes": 45}, "place:park": {"minutes": 45}})
    with planning_sessions.begin() as session:
        job = enqueue(session, [("food:cake", "must"), ("place:park", "must")], doc)
    assert [result.status for _, result in run_and_record(planning_sessions, job)] == ["proven_conflict"]
    assert job_result(planning_sessions, job)["business_result"] == "proven_conflict"


@pytest.mark.parametrize("booked", [True, False])
def test_replan_keeps_the_shop_a_dish_is_planned_at(planning_sessions, planning_catalog, limit, booked):
    # 已约好的、或只是原行程里排在这家店的（延长停留等操作都指向它），重排筛店时都保留。
    candidate, _ = formal(planning_sessions, [("food:cake", "must")], document(),
                          commitments=[("food:cake", DAY)] if booked else ())
    cake = next(row for row in candidate.day["activities"] if row["item_id"] == "food:cake")
    original_vendor = cake["selected_vendor"]["vendor_id"]
    other = {"vendor1": "restaurant2", "vendor2": "restaurant1"}[original_vendor]
    booked_place = {"vendor1": "restaurant1", "vendor2": "restaurant2"}[original_vendor]
    # 重排时另一家店正好在路上、约好的那家变得最绕；只留一家时也必须留约好的那家。
    with planning_sessions.begin() as session:
        for place_id, lat, lon in (("start", 34.79, 114.30), ("end", 34.79, 114.30), ("park", 34.79, 114.30),
                                   (other, 34.79, 114.30), (booked_place, 34.95, 114.60)):
            row = session.get(content.Place, place_id)
            row.latitude, row.longitude, row.coordinate_system = lat, lon, "gcj02"
    limit(1)
    with planning_sessions.begin() as session:
        job, _ = jobs.create_job(session, candidate.trip_id, OWNER_REF, schemas.CreateJob(
            kind="replan", idempotency_key=uuid4().hex,
            scope={"dates": [str(DAY)], "anchor": {"time": "09:00", "place_id": "start"},
                   "stay_extensions": [{"activity_id": cake["activity_id"], "minutes": 30, "quote": "多待半小时"}]}))
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)["business_result"]
    kept = next(row for row in saved.day["activities"] if row["item_id"] == "food:cake")
    assert kept["selected_vendor"]["vendor_id"] == original_vendor
    assert kept["end"] - kept["start"] == cake["end"] - cake["start"] + 30
