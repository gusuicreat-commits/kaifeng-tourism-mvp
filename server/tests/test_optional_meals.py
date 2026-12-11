import pytest

from bianliang.content.models import Vendor
from bianliang.itinerary.confirmation import confirm
from bianliang.planner.contract import InterestTiming
from bianliang.planner.solver import solve
from bianliang.planning.gap_recheck import matching_gaps
from bianliang.planning.input_adjustments import requirement_dates
from bianliang.planning.transfers import Estimate, FixtureTransferProvider, Gap
from tests.itinerary_helpers import frozen_body
from tests.planning_helpers import DAY, PlanningCatalog, at, document, enqueue, lunch, prepared, worker
from tests.test_planner import activity, problem
from tests.test_replan_s10 import OWNER_REF, job_result, saved_candidate


@pytest.mark.parametrize("transfer", [Estimate(25, "walk", {"kind": "fixture"}), Gap("fixture_missing")])
def test_station_to_breakfast_does_not_block_must_visit(planning_sessions, transfer):
    with planning_sessions.begin() as session:
        catalog = PlanningCatalog(session)
        catalog.place("breakfast-shop", "restaurant", catalog=False)
        catalog.opening("breakfast-shop", "07:00", "09:00")
        catalog.vendor("ven_wb_000028", "breakfast-shop").meal_periods = ["breakfast"]
        station = {"place_id": "start", "label": "开封北站", "coordinate_system": "unknown"}
        doc = document(day_windows={"default": {"start": "08:00", "end": "20:30"}},
                       start_point=station, end_point=station, meal_authorizations={"state": "unset"})
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "want")], doc)
    provider = FixtureTransferProvider({("place:start", "place:breakfast-shop"): transfer}, default_minutes=5)
    assert worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)
    assert any((origin, destination) == ("place:start", "place:breakfast-shop")
               for origin, destination, _, _ in provider.calls)
    view = job_result(planning_sessions, job)
    assert view["business_result"] == "feasible"
    saved = saved_candidate(planning_sessions, job)
    assert saved.status == "confirmable"
    breakfast, = [meal for meal in saved.meals if meal["meal"] == "breakfast"]
    assert breakfast["satisfied"] is False and breakfast["reason"] == "meal_not_fit"
    assert "未安排早饭" in breakfast["reason_text"]
    assert any(row["item_id"] == "place:park" for row in saved.day["activities"])
    with planning_sessions() as session:
        receipt, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))
        assert receipt.itinerary_version.content["meals"] == saved.meals


@pytest.mark.parametrize("priority,rank", [("must", None), ("want", 1), ("want", None)])
def test_lunch_priority_and_explanations(planning_sessions, priority, rank):
    with planning_sessions.begin() as session:
        catalog = PlanningCatalog(session)
        catalog.place("lunch-stage", "stage", catalog=False)
        catalog.program("lunch-show", "lunch-stage", "12:00", "13:00")
        doc = document(meal_authorizations=lunch(window={"start": "12:00", "end": "13:00"}, stay=60))
        job = enqueue(session, [("place:park", "must"), ("program:lunch-show", priority, rank)], doc)
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable"
    meal, = saved.meals
    show, = [row for row in saved.interest_outcomes if row["item_id"] == "program:lunch-show"]
    if priority == "must":
        assert show["status"] == "scheduled"
        assert not meal["satisfied"] and meal["reason"] == "meal_displaced_by_must"
        assert meal["reason_text"] == "为保证必去的地方，未安排午饭"
    else:
        assert meal["satisfied"]
        assert show["status"] == "not_selected_soft" and show["reason"] == "displaced_by_meal"
        assert "为安排午饭放不下" in show["reason_text"]


def test_lunch_yields_to_explicit_timing_preference():
    request = problem([
        activity("sight", 60, earliest_start=660, latest_end=720),
        activity("lunch", 60, kind="meal", item_id=None, satisfies_items=[], satisfies_meals=["lunch"], origin="system"),
    ], priorities={"sight": "want"}, participating_groups=[], meal_needs=[
        {"need_id": "lunch", "date": "2026-11-17", "meal": "lunch", "window_start": 660, "window_end": 720, "stay_min": 60},
    ])
    request.interests[0].timing = InterestTiming(start=660)
    result = solve(request)
    assert [row.activity_id for row in result.schedule] == ["sight"]
    assert not result.meal_reasons


def test_equal_total_idle_favors_the_early_first_stop():
    day = problem().day.model_dump(mode="json")
    day["start"]["loc_id"], day["end"]["loc_id"] = "station", "last"
    legs = [("station", "sight", 35), ("sight", "lunch", 5), ("lunch", "last", 65),
            ("station", "lunch", 60), ("lunch", "sight", 5), ("sight", "last", 40)]
    request = problem([
        activity("sight", 90, loc_id="sight"),
        activity("lunch", 60, kind="meal", item_id=None, satisfies_items=[], satisfies_meals=["lunch"],
                 loc_id="lunch", origin="system"),
        activity("last", 30, loc_id="last", fixed_start=860, fixed_end=890),
    ], day=day, priorities={"sight": "want"}, pace="more", transfers=[
        {"from_loc": origin, "to_loc": destination, "minutes": minutes, "mode": "walk", "source_ref": {}}
        for origin, destination, minutes in legs
    ], meal_needs=[{"need_id": "lunch", "date": day["date"], "meal": "lunch", "window_start": 660,
                    "window_end": 750, "stay_min": 60}])
    result = solve(request)
    assert result.stop_reason == "optimal"
    assert [(row.activity_id, row.start, row.end) for row in result.schedule] == [
        ("sight", 575, 665), ("lunch", 670, 730), ("last", 860, 890),
    ]
    late_sight = request.activities[0].model_copy(update={"fixed_start": 725, "fixed_end": 815})
    late = solve(request.model_copy(update={"activities": [late_sight, *request.activities[1:]]}))
    assert [row.activity_id for row in late.schedule] == ["lunch", "sight", "last"]
    assert late.objective == result.objective + 30


def test_coverage_of_both_days_can_use_a_system_meal():
    first = problem().day.model_dump(mode="json")
    second = {**first, "date": "2026-11-18"}
    request = problem([
        activity("first-visit", date=first["date"]),
        activity("first-food", date=first["date"], kind="food", item_id="food", satisfies_items=["food"],
                 earliest_start=660, latest_end=720, satisfies_meals=["lunch"]),
        activity("second-food", date=second["date"], kind="food", item_id="food", satisfies_items=["food"]),
        activity("lunch", date=first["date"], kind="meal", item_id=None, satisfies_items=[],
                 satisfies_meals=["lunch"], origin="system"),
    ], day=first, days=[first, second], meal_needs=[
        {"need_id": "lunch", "date": first["date"], "meal": "lunch", "window_start": 660,
         "window_end": 720, "stay_min": 60},
    ])
    result = solve(request)
    assert {row.activity_id for row in result.schedule} == {"first-visit", "lunch", "second-food"}


def test_waiting_before_opening_is_still_feasible():
    result = solve(problem([activity("sight", earliest_start=600)]))
    assert result.status == "feasible"
    assert result.schedule[0].start == 600
    assert result.objective == 60


def test_missing_vendor_gaps_are_tracked_by_meal(db_session, planning_catalog):
    for identity in ("vendor1", "vendor2"):
        db_session.get(Vendor, identity).meal_periods = []
    doc = document(meal_authorizations={"state": "unset"}, day_windows={"default": {"start": "08:00", "end": "20:30"}})
    snapshot = prepared(db_session, [("place:park", "must")], doc)
    gaps = [gap for gap in snapshot["gaps"] if gap["field"] == "meal_vendor"]
    assert sorted((gap["meal"], gap["requirement"]) for gap in gaps) == [
        ("breakfast", "advisory"), ("dinner", "advisory"), ("lunch", "advisory"),
    ]
    for gap in gaps:
        assert matching_gaps(snapshot, gap) == [gap]


def test_changing_authorization_for_an_unfittable_meal_marks_day_for_adjustment():
    meals = lunch()
    breakfast = {"date": str(DAY), "meal": "breakfast", "window": {"start": "07:00", "end": "08:30"}, "stay_min": 30}
    day_windows = {"default": {"start": "09:00", "end": "18:00"}, "overrides": {}}
    before = document(meal_authorizations=meals, day_windows=day_windows)
    after = document(meal_authorizations={**meals, "meals": [*meals["meals"], breakfast]}, day_windows=day_windows)
    assert requirement_dates(before, after, [str(DAY)], at("09:00")) == ({str(DAY)}, False)


def _meal_plan(planning_sessions, selections, doc, setup=None):
    with planning_sessions.begin() as session:
        catalog = PlanningCatalog(session)
        if setup:
            setup(catalog)
        job = enqueue(session, selections, doc)
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable"
    return saved


def test_default_meals_outside_the_day_are_not_listed(planning_sessions):
    # 中午 12:15 才出发：默认早饭整段在出发前，不列为“未安排”；默认午饭到 13:30，仍能吃上。
    doc = document(day_windows={"default": {"start": "12:15", "end": "18:00"}, "overrides": {}},
                   meal_authorizations={"state": "unset"})
    saved = _meal_plan(planning_sessions, [("place:park", "must")], doc)
    assert "breakfast" not in [meal["meal"] for meal in saved.meals]
    lunch_row, = [meal for meal in saved.meals if meal["meal"] == "lunch"]
    assert lunch_row["satisfied"]


def test_explicit_meal_outside_the_day_says_why(planning_sessions):
    doc = document(day_windows={"default": {"start": "13:00", "end": "18:00"}, "overrides": {}},
                   meal_authorizations=lunch(window={"start": "11:00", "end": "12:00"}, stay=45))
    saved = _meal_plan(planning_sessions, [("place:park", "must")], doc)
    meal, = saved.meals
    assert not meal["satisfied"] and meal["reason"] == "meal_outside_window"
    assert meal["reason_text"] == "不在这天的出游时间里，未安排午饭"


def test_basket_dining_outside_meal_times_is_marked_as_a_snack(planning_sessions):
    def setup(catalog):
        catalog.place("tea-house", "restaurant", catalog=False)
        catalog.opening("tea-house", "14:30", "16:30")
        catalog.vendor("ven_tea", "tea-house")

    doc = document(meal_authorizations={"state": "unset"})
    saved = _meal_plan(planning_sessions, [("place:park", "must"), ("vendor:ven_tea", "must")], doc, setup)
    row, = [row for row in saved.day["activities"] if row["item_id"] == "vendor:ven_tea"]
    assert row["satisfies_meals"] == [] and "不算正餐，算加餐" in row["meal_note"]
    assert all(row["activity_id"] not in meal["activity_ids"] for meal in saved.meals)


def test_default_meal_partly_inside_the_day_is_still_listed(planning_sessions):
    # 17:30 收尾：晚饭和出游时间还重叠 17:00–17:30，只是放不下一顿，仍要提示。
    doc = document(day_windows={"default": {"start": "09:00", "end": "17:30"}, "overrides": {}},
                   meal_authorizations={"state": "unset"})
    saved = _meal_plan(planning_sessions, [("place:park", "must")], doc)
    dinner, = [meal for meal in saved.meals if meal["meal"] == "dinner"]
    assert not dinner["satisfied"] and dinner["reason"] == "meal_not_fit"
