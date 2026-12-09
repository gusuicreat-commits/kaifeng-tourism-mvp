from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from ortools.sat.python import cp_model

from bianliang.planner.contract import PlannerInput, default_rests
from bianliang.planner.policy import ranked_key
from bianliang.planner import scoring, solver
from bianliang.planner.scoring import Stages
from bianliang.planner.solver import solve
from bianliang.planning.review import Review, review
from bianliang.planning.service import omission_text
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from bianliang.workflow.adjustments import apply_hypotheses, changes_for
from tests.planning_helpers import DAY, document, prepared
from tests.test_multiday_costs import BUDGET, price
from tests.test_planner import activity, problem


def fixed(identity, start, end, **kwargs):
    return activity(identity, end - start, fixed_start=start, fixed_end=end, **kwargs)


def leg(source, target, minutes, walking=None):
    return {"from_loc": source, "to_loc": target, "minutes": minutes, "mode": "taxi",
            "source_ref": {"kind": "fixture"}, "walking_m": walking}


def ids(result):
    assert result.status == "feasible"
    return {row.activity_id for row in result.schedule}


@pytest.mark.parametrize("pace,delta,include", [
    ("relaxed", 60, False), ("balanced", 60, True), ("more", 60, True),
    ("balanced", 55, True), ("balanced", 70, False),
    ("relaxed", 15, True), ("relaxed", 25, False), ("more", 120, True),
])
def test_pace_boundaries_include_round_trip_and_use_inclusive_limit(pace, delta, include):
    request = problem([fixed("required", 540, 570), activity("detour", 30, loc_id="away")],
                      priorities={"detour": "want"}, pace=pace, default_rest=False,
                      transfers=[leg("here", "away", delta // 2), leg("away", "here", delta - delta // 2)])
    request.interests[1].rank = 1
    result = solve(request)
    assert ("detour" in ids(result)) is include
    if not include:
        assert result.interest_reasons["detour"] == {"reason": "pace_cost_exceeded", "delta_minutes": delta}



@pytest.mark.parametrize("ranked", [True, False])
@pytest.mark.parametrize("delta,include", [(55, True), (70, False)])
def test_unproven_pace_baseline_still_includes_a_want_within_the_threshold(monkeypatch, ranked, delta, include):
    """Dense trips seldom prove the pace baseline; the found plans still decide against the threshold (总纲 5、5.2)."""
    original = Stages.run

    def unproven(stages, objective, **options):
        solver, status = original(stages, objective, **options)
        if stages.active_stage in ("pace_cost", "rank:detour") and status == cp_model.OPTIMAL:
            return solver, cp_model.FEASIBLE
        return solver, status

    monkeypatch.setattr(Stages, "run", unproven)
    request = problem([fixed("required", 540, 570), activity("detour", 30, loc_id="away")],
                      priorities={"detour": "want"}, pace="balanced", default_rest=False,
                      transfers=[leg("here", "away", delta // 2), leg("away", "here", delta - delta // 2)])
    if ranked:
        request.interests[1].rank = 1
    result = solve(request)
    assert ("detour" in ids(result)) is include
    stage = next(row for row in result.stage_report if row.name == "rank:detour")
    # The baseline is unproven, so neither choice is certified and no "too tiring" reason is claimed.
    assert (stage.status, stage.value, stage.retained_incumbent) == ("feasible", int(include), not include)
    assert "detour" not in result.interest_reasons


def test_unranked_want_admitted_against_unproven_baseline_survives_a_fruitless_count_search(monkeypatch):
    original = Stages.run

    def unproven(stages, objective, **options):
        solver, status = original(stages, objective, **options)
        if stages.active_stage in ("pace_cost", "rank:detour") and status == cp_model.OPTIMAL:
            return solver, cp_model.FEASIBLE
        if stages.active_stage == "unranked_count":
            return solver, cp_model.UNKNOWN
        return solver, status

    monkeypatch.setattr(Stages, "run", unproven)
    request = problem([fixed("required", 540, 570), activity("detour", 30, loc_id="away")],
                      priorities={"detour": "want"}, pace="balanced", default_rest=False,
                      transfers=[leg("here", "away", 27), leg("away", "here", 28)])
    result = solve(request)
    assert "detour" in ids(result)
    assert [(row.status, row.value) for row in result.stage_report if row.name == "unranked_count"] == [("optimal", 1)]


def test_count_search_that_finds_only_a_smaller_plan_keeps_the_admissible_incumbent(monkeypatch):
    """A and B fit together; C passes the threshold but clashes with both. A worse count must not replace A + B."""
    monkeypatch.setattr(solver, "POLICY", replace(solver.POLICY, dense_route_pairs=0))
    monkeypatch.setattr(scoring, "pattern_solution", lambda stages, **options: None)
    original = Stages.run

    def steered(stages, objective, **options):
        picked = stages.model.selected
        if stages.active_stage == "pace_cost":
            found, status = original(stages, objective, **{**options, "extra": [picked["a"], picked["b"]]})
            return found, cp_model.FEASIBLE if status == cp_model.OPTIMAL else status
        if stages.active_stage == "rank:c":
            found, status = original(stages, objective, **options)
            return found, cp_model.FEASIBLE if status == cp_model.OPTIMAL else status
        if stages.active_stage == "unranked_count":
            found, status = original(stages, objective, **{**options, "extra": [picked["c"]]})
            return found, cp_model.FEASIBLE if status == cp_model.OPTIMAL else status
        return original(stages, objective, **options)

    monkeypatch.setattr(Stages, "run", steered)
    request = problem([fixed("required", 540, 570), fixed("a", 600, 630), fixed("b", 640, 670),
                       fixed("c", 600, 670, loc_id="away")],
                      priorities=dict.fromkeys(["a", "b", "c"], "want"), pace="balanced", default_rest=False,
                      transfers=[leg("here", "away", 20), leg("away", "here", 20)])
    result = solve(request)
    assert ids(result) == {"required", "a", "b"}
    assert [(row.status, row.value) for row in result.stage_report if row.name == "unranked_count"] == [("feasible", 2)]

@pytest.mark.parametrize("walking_m,expected", [(5, 25), (150, 25), (350, 30)])
def test_relaxed_omission_minutes_round_up_above_inclusive_limit(walking_m, expected):
    request = problem([fixed("required", 540, 570), activity("detour", 30, loc_id="away")],
                      priorities={"detour": "want"}, pace="relaxed", default_rest=False, reduce_walking_dates=[DAY],
                      transfers=[leg("here", "away", 10, walking_m), leg("away", "here", 10, 0)])
    request.interests[1].rank = 1
    result = solve(request)
    assert ids(result) == {"required"}
    detail = result.interest_reasons["detour"]
    assert detail == {"reason": "pace_cost_exceeded", "delta_minutes": expected}
    entry = {"item_id": "detour", "title": "万岁山武侠城"}
    snapshot = {"entries": [entry], "planner_input": request.model_dump(mode="json")}
    assert omission_text(snapshot, entry, detail) == '这次按你的节奏没排。'


def test_rank_one_beats_four_and_five_unranked_cannot_displace_ranked():
    request = problem([fixed("first", 540, 640), fixed("fourth", 550, 580), fixed("fifth", 590, 620),
                       fixed("unranked", 560, 620)],
                      priorities=dict.fromkeys(["first", "fourth", "fifth", "unranked"], "want"), pace="more")
    for row, rank in zip(request.interests, [1, 4, 5, None]):
        row.rank = rank
    result = solve(request)
    assert ids(result) == {"first"}
    for item in ("fourth", "fifth", "unranked"):
        assert result.interest_reasons[item] == {"reason": "displaced_by_higher_rank", "related_items": ["first"]}


def test_interleaves_play_and_eat_with_focus_only_breaking_same_rank():
    request = problem([activity(identity) for identity in ["eat1", "play1", "play2", "eat2", "unranked"]])
    for row, rank in zip(request.interests, [1, 1, 2, 2, None]):
        row.rank = rank
        row.group = "eat" if row.item_id.startswith("eat") else "play"
    assert [row.item_id for row in sorted(request.interests, key=lambda row: ranked_key(row, "play"))] == [
        "play1", "eat1", "play2", "eat2", "unranked"]
    assert [row.item_id for row in sorted(request.interests, key=lambda row: ranked_key(row, "balanced"))] == [
        "eat1", "play1", "eat2", "play2", "unranked"]


def test_relaxed_fifth_stop_omitted_and_system_meal_exempt():
    records = [activity(f"stop{index}", 30) for index in range(5)]
    records.append(activity("meal", 30, kind="meal", item_id=None, satisfies_items=[], origin="system",
                            satisfies_meals=["need"]))
    request = problem(records, priorities={"stop4": "want"}, pace="relaxed", default_rest=False,
                      meal_needs=[{"need_id": "need", "date": str(DAY), "meal": "lunch",
                                   "window_start": 720, "window_end": 780, "stay_min": 30}])
    result = solve(request)
    assert ids(result) == {"stop0", "stop1", "stop2", "stop3", "meal"}
    assert result.interest_reasons["stop4"]["reason"] == "relaxed_stop_cap"


def test_relaxed_cap_explains_excluding_fifth_of_five_ranked_wants():
    identities = [f"stop{index}" for index in range(5)]
    request = problem([activity(item, 30) for item in identities], priorities=dict.fromkeys(identities, "want"),
                      pace="relaxed", default_rest=False)
    for index, interest in enumerate(request.interests, start=1):
        interest.rank = index
    result = solve(request)
    assert ids(result) == set(identities[:4])
    assert result.interest_reasons[identities[-1]]["reason"] == "relaxed_stop_cap"


def test_relaxed_four_stop_diagnosis_reconsiders_omitted_intermediate_stop():
    ranks = ["longting", "iron-tower", "wansuishan", "hanyuan", "baogong"]
    request = problem([
        activity("kaifengfu", 100, latest_end=1200), activity("diyilou", 60, kind="food", latest_end=1200),
        activity("longting", 150, latest_end=1200), activity("iron-tower", 150, latest_end=1200),
        activity("wansuishan", 220, loc_id="wansuishan", latest_end=1200),
        activity("hanyuan", 30, loc_id="hanyuan", latest_end=1200),
        activity("baogong", 90, loc_id="baogong", latest_end=1200),
    ], priorities=dict.fromkeys(["diyilou", *ranks], "want"), pace="relaxed",
        day={**problem().day.model_dump(mode="json"), "date": "2026-11-20", "window_end": 1200},
        budget={"max_seconds": 5, "workers": 1}, participating_groups=["play", "eat"],
        transfers=[leg("here", "wansuishan", 50), leg("wansuishan", "here", 50),
                   leg("here", "hanyuan", 10), leg("hanyuan", "here", 10),
                   leg("here", "baogong", 60), leg("baogong", "here", 5), leg("hanyuan", "baogong", 5)])
    for interest in request.interests:
        if interest.item_id == "diyilou":
            interest.group, interest.rank = "eat", 1
        elif interest.item_id in ranks:
            interest.rank = ranks.index(interest.item_id) + 1

    result = solve(request)
    assert {identity for identity in ids(result) if not identity.startswith("rest:")} == {
        "kaifengfu", "diyilou", "longting", "iron-tower"}
    assert result.interest_reasons["hanyuan"]["reason"] == "relaxed_stop_cap"
    assert result.interest_reasons["baogong"]["reason"] == "relaxed_stop_cap"
    assert result.interest_reasons["wansuishan"]["reason"] == "displaced_by_higher_rank"
    assert "baogong" in ids(solve(request.model_copy(update={"pace": "balanced"})))


@pytest.mark.parametrize("visits,expected", [
    ([fixed("start", 540, 570)], [60]),
    ([fixed("before", 540, 720), fixed("middle", 750, 990)], [30, 30]),
])
def test_relaxed_default_rest_is_afternoon_and_can_split_or_disable(visits, expected):
    result = solve(problem(visits, pace="relaxed"))
    rests = [row for row in result.schedule if row.activity_id.startswith("rest:default:")]
    assert [row.end - row.start for row in rests] == expected
    assert all(720 <= row.start < row.end <= 1020 for row in rests)
    if len(rests) == 2:
        assert rests[0].end < rests[1].start
    assert ids(solve(problem(visits, pace="relaxed", default_rest=False))) == {row["activity_id"] for row in visits}


def test_adjacent_default_rests_use_one_interval_that_passes_route_review():
    request = problem([fixed("morning", 540, 769), fixed("afternoon", 829, 1020)], pace="relaxed")
    request.rests = default_rests(request.day)
    result = solve(request)
    assert result.status == "feasible"
    rest, = [row for row in result.schedule if row.activity_id.startswith("rest:default:")]
    assert (rest.start, rest.end) == (769, 829)
    checked = Review({"planner_input": request.model_dump(mode="json"), "facts": {}, "document": document(pace="relaxed"),
                      "activity_details": {}}, result.schedule)
    checked.check_route()
    assert checked.issues == []


def test_timing_date_and_evening_override_rank_and_pace():
    first, second = str(DAY), str(DAY + timedelta(days=1))
    day = problem().model_dump(mode="json")["day"] | {"window_end": 1320}
    request = problem([fixed("required", 540, 580, date=first), fixed("competing", 1150, 1200, date=second, latest_end=1320),
                       fixed("market-evening", 1150, 1200, date=second, item_id="market", satisfies_items=["market"], latest_end=1320),
                       fixed("market-other-day", 1150, 1200, date=first, item_id="market", satisfies_items=["market"], latest_end=1320)],
                      priorities={"competing": "want", "market": "want"}, days=[day, day | {"date": second}], day=day,
                      pace="relaxed", default_rest=False)
    payload = request.model_dump(mode="json")
    payload["interests"][1]["rank"] = 1
    payload["interests"][2].update(rank=2, timing={"date": second, "start": 1080, "end": 1320})
    result = solve(PlannerInput.model_validate(payload))
    assert ids(result) == {"required", "market-evening"}
    assert result.interest_reasons["competing"] == {"reason": "displaced_by_stated_preference", "related_items": ["market"]}


def test_preferred_session_beats_600_additional_walking_meters():
    request = problem([fixed("early", 660, 690, kind="session", item_id="show", satisfies_items=["show"]),
                       fixed("late", 720, 750, kind="session", item_id="show", satisfies_items=["show"], loc_id="away",
                             policy_penalties=["session_window_hit"])], reduce_walking_dates=[DAY], walking_limit_m=300,
                      transfers=[leg("here", "away", 0, 300), leg("away", "here", 0, 300)])
    assert ids(solve(request)) == {"late"}


def test_coverage_can_force_eat_at_shared_0930_slot_and_review_passes(db_session, planning_catalog):
    planning_catalog.opening("otherpark", "09:30", "10:00", identity="short-play")
    planning_catalog.opening("restaurant1", "09:30", "10:00", identity="short-eat")
    doc = document(play_eat_focus="play")
    snapshot = prepared(db_session, [("place:park", "must"), ("place:otherpark", "want", 1), ("vendor:vendor1", "want", 1)], doc)
    for row in snapshot["planner_input"]["activities"]:
        if row["item_id"] in ("place:otherpark", "vendor:vendor1"):
            row.update(fixed_start=570, fixed_end=570 + row["duration_min"])
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    selected = {row["item_id"] for row in snapshot["activities"] if row["activity_id"] in ids(result)}
    assert selected == {"place:park", "vendor:vendor1"}
    assert review(snapshot, result.schedule)["confirmable"]


def test_budget_selects_affordable_route_then_conflicts_when_only_expensive_remains(db_session, planning_catalog):
    price(planning_catalog, "expensive", "vendor", "vendor1", 6000)
    price(planning_catalog, "cheap", "vendor", "vendor2", 1000)
    doc = document(budget={"state": "value", "value": {**BUDGET, "amount_minor": 2500, "categories": ["food"]}, "strength": "hard"})
    snapshot = prepared(db_session, [("food:cake", "must")], doc)
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert any("vendor2" in identity for identity in ids(result))
    assert review(snapshot, result.schedule)["confirmable"]
    expensive = prepared(db_session, [("vendor:vendor1", "must")], doc)
    result = solve(PlannerInput.model_validate(expensive["planner_input"]))
    assert result.status == "proven_conflict" and "budget:known_cost" in result.conflict.constraints


@pytest.mark.parametrize("strength", ["soft", "hard"])
def test_walking_condition_missing_reports_advisory_gap_without_inventing_distance(db_session, planning_catalog, strength):
    doc = document(walking_limit={"state": "value", "value": {"max_km": 1}, "strength": strength})
    snapshot = prepared(db_session, [("place:park", "must")], doc)
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible" and review(snapshot, result.schedule)["confirmable"]
    assert any(row["reason"] == "walking_data_missing" for row in snapshot["gaps"])
    assert any(row["code"] == "walking_data_missing" for row in snapshot["assumptions"])


def test_walking_cap_rejects_only_option_and_preference_chooses_shorter_walk():
    request = problem([activity("long", loc_id="far", item_id="target", satisfies_items=["target"]),
                       activity("short", loc_id="near", item_id="target", satisfies_items=["target"])],
                      transfers=[leg("here", "far", 10, 800), leg("far", "here", 10, 800),
                                 leg("here", "near", 10, 100), leg("near", "here", 10, 100)],
                      reduce_walking_dates=[DAY], walking_limit_m=500)
    assert ids(solve(request)) == {"short"}
    request.activities.pop()
    request.walking_hard = True
    result = solve(request)
    assert result.status == "proven_conflict" and f"walking_limit:{DAY}" in result.conflict.constraints


def test_walking_review_enforces_known_selected_legs_even_if_an_unused_leg_is_unknown(db_session, planning_catalog):
    provider = FixtureTransferProvider({
        ("place:start", "place:park"): Estimate(5, "walk", {"kind": "fixture", "walking_m": 700}),
        ("place:park", "place:end"): Estimate(5, "walk", {"kind": "fixture", "walking_m": 700}),
    }, default_minutes=5)
    doc = document(walking_limit={"state": "value", "value": {"max_km": 1}, "strength": "hard"})
    snapshot = prepared(db_session, [("place:park", "must")], doc, provider)
    request = PlannerInput.model_validate(snapshot["planner_input"])
    assert request.walking_unknown(DAY)
    assert solve(request).status == "proven_conflict"
    relaxed = solve(request.model_copy(update={"walking_hard": False}))
    assert relaxed.status == "feasible"
    assert [issue["code"] for issue in review(snapshot, relaxed.schedule)["issues"]] == ["walking_limit_exceeded"]


def test_default_rest_remainder_uses_a_new_id_after_a_preserved_half_hour():
    request = problem([activity("required", 60)], pace="relaxed", default_rest=False)
    used = f"rest:default:{DAY}:0"
    request.rests = default_rests(request.day, 30, {used})
    result = solve(request)
    rest, = [row for row in result.schedule if row.activity_id.startswith("rest:default:")]
    assert rest.activity_id != used and rest.end - rest.start == 30


def test_declared_second_day_stays_free_with_zero_route_cost():
    day = problem().model_dump(mode="json")["day"]
    second = DAY + timedelta(days=1)
    request = problem([activity("first", date=DAY),
                       activity("target-first", date=DAY, satisfies_items=["target"], item_id="target"),
                       activity("target-second", date=second, satisfies_items=["target"], item_id="target")],
                      days=[day | {"date": DAY}, day | {"date": second}], free_days=[second])

    result = solve(request)

    assert ids(result) == {"first", "target-first"}
    assert {row.date for row in result.schedule} == {DAY}
    assert result.stop_reason == "optimal" and result.objective == 0


def test_free_day_is_skipped_and_required_item_conflict_offers_cancellation():
    day = problem().model_dump(mode="json")["day"]
    dates = [str(DAY + timedelta(days=index)) for index in range(3)]
    days = [day | {"date": item} for item in dates]
    options = [activity(f"option{index}", date=item, item_id="target", satisfies_items=["target"])
               for index, item in enumerate(dates)]
    request = problem(options, days=days, free_days=[dates[1]])
    assert not any(str(row.date) == dates[1] for row in solve(request).schedule)
    request.activities = [request.activities[1]]
    result = solve(request)
    assert result.status == "proven_conflict" and f"free_day:{dates[1]}" in result.conflict.constraints
    doc = document(dates={"start_date": dates[0], "end_date": dates[2]}, free_days=dates[1:2])
    snapshot = {"document": doc, "days": days, "entries": [], "activities": []}
    report = SimpleNamespace(constraints=result.conflict.constraints, involved={"items": ["target"]})
    change = next(ch for ch in changes_for(snapshot, report) if ch["adjustment"] == "cancel_free_day")
    changed, _, fields = apply_hypotheses(doc, [], [change])
    assert fields == ["free_days"] and changed["free_days"]["value"] == []


def test_default_rest_conflict_offers_both_adjustments():
    request = problem([activity("required", 450)], pace="relaxed")
    result = solve(request)
    assert result.status == "proven_conflict" and f"default_rest:{DAY}" in result.conflict.constraints
    snapshot = {"document": document(pace="relaxed"), "days": [request.day.model_dump(mode="json")],
                "entries": [], "activities": []}
    report = SimpleNamespace(constraints=result.conflict.constraints, involved={"items": ["required"]})
    proposals = {ch["adjustment"]: ch for ch in changes_for(snapshot, report)}
    for key, needed in [("close_default_rest", False), ("shorten_rest", True)]:
        updated, _, _ = apply_hypotheses(snapshot["document"], [], [proposals[key]])
        assert updated["rest"]["value"]["needed"] is needed


@pytest.mark.parametrize("count", [6, 8, 10])
def test_two_day_park_session_performance(count):
    day = problem().model_dump(mode="json")["day"]
    dates = [str(DAY), str(DAY + timedelta(days=1))]
    parks = [activity(f"park-{index}", 45, date=current, kind="park_visit", item_id="park", satisfies_items=["park"],
                      park_base_min=45, park_empty_min=90) for index, current in enumerate(dates)]
    projects = [fixed(f"show-{index}", 630 + index * 75, 660 + index * 75, date=current, kind="session",
                      item_id=f"show-{index}", satisfies_items=[f"show-{index}"], parent_activity_id=f"park-{day_index}")
                for day_index, current in enumerate(dates) for index in range(3)]
    for index, row in enumerate(projects):
        row["activity_id"] += f"-{index // 3}"
    visits = [activity(f"stop-{index}-{day_index}", 30, date=current, loc_id=f"site-{index % 3}",
                       item_id=f"stop-{index}", satisfies_items=[f"stop-{index}"])
              for index in range(count - 4) for day_index, current in enumerate(dates)]
    locations = ["here", "site-0", "site-1", "site-2"]
    transfers = [leg(left, right, 8, 200) | {"date": current} for current in dates
                 for left in locations for right in locations if left != right]
    request = problem(parks + projects + visits, days=[day, day | {"date": dates[1]}], transfers=transfers,
                      priorities={row["item_id"]: "want" for row in projects + visits},
                      reduce_walking_dates=dates, walking_limit_m=2000, budget={"workers": 1, "max_seconds": 19})
    for index, row in enumerate(request.interests[1:], start=1):
        row.rank = index
    result = solve(request)
    print(f"S19 {count} interests, {len(request.activities)} options: {result.solve_seconds:.3f}s ({result.stop_reason})")
    assert result.status == "feasible" and result.stop_reason == "optimal" and result.solve_seconds <= 20
