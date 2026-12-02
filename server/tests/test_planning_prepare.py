from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from bianliang.content import models as m
from bianliang.content.legacy_import import import_legacy
from bianliang.planner.contract import PlannerInput
from bianliang.planner.policy import POLICY
from bianliang.planner.solver import solve
from bianliang.planning.review import meal_coverage, review
from bianliang.planning.transfers import FixtureTransferProvider, UnavailableTransferProvider
from tests.planning_helpers import DAY, PlanningCatalog, at, document, lunch, prepared


def run(snapshot):
    assert snapshot["business_result"] is None, snapshot["gaps"]
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible", result
    return result, review(snapshot, result.schedule)


def test_park_two_sessions_and_authorized_lunch_are_confirmable_without_double_count(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "want"), ("program:show2", "want")],
                        document(meal_authorizations=lunch()))
    result, checked = run(snapshot)
    assert checked == {"confirmable": True, "issues": []}
    by_id = {row.activity_id: row for row in result.schedule}
    park = next(row for row in snapshot["activities"] if row["kind"] == "park_visit")
    selected_park = by_id[park["activity_id"]]
    sessions = [row for row in snapshot["activities"] if row["kind"] == "session"]
    assert len(sessions) == 2 and all(row["activity_id"] in by_id for row in sessions)
    assert all(selected_park.start <= by_id[row["activity_id"]].start < by_id[row["activity_id"]].end <= selected_park.end for row in sessions)
    assert selected_park.end - selected_park.start == 180
    assert any(assumption["code"] == "in_park_transition_estimate" and assumption["minutes"] == 15 for assumption in snapshot["assumptions"])
    assert all(not row["cost"]["known"] and row["cost"]["amount_minor"] is None for row in snapshot["activities"])


def test_food_supplier_without_dated_opening_is_excluded_and_other_vendor_is_explicit(db_session, planning_catalog):
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant1"))
    snapshot = prepared(db_session, [("food:cake", "must")])
    result, checked = run(snapshot)
    assert checked["confirmable"]
    selected = snapshot["activity_details"][result.schedule[0].activity_id]
    assert selected["selected_vendor"]["vendor_id"] == "vendor2"
    assert all(row["supply_id"] == "supply:cake:vendor2" for row in snapshot["activity_details"].values())


def test_expired_sessions_are_not_reused_and_nearest_dates_are_reported(db_session, planning_catalog):
    row = db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == "show1"))
    row.business_date = DAY - timedelta(days=2)
    row.starts_at, row.ends_at = at("10:00", row.business_date), at("10:30", row.business_date)
    snapshot = prepared(db_session, [("program:show1", "must")])
    assert snapshot["business_result"] == "need_facts" and snapshot["activities"] == []
    gap = next(gap for gap in snapshot["gaps"] if gap["field"] == "sessions")
    assert gap["nearest_known_dates"] == [str(DAY - timedelta(days=2))]


@pytest.mark.parametrize("priority,expected", [("must", "need_facts"), ("want", None)])
def test_hard_nonspicy_does_not_accept_unknown_vendor(db_session, planning_catalog, priority, expected):
    db_session.get(m.Vendor, "vendor1").spiciness = None
    snapshot = prepared(db_session, [("vendor:vendor1", priority)],
                        document(spiciness={"state": "value", "value": {"max": "none"}, "strength": "hard"}))
    assert snapshot["business_result"] == expected
    assert not snapshot["activities"]
    assert snapshot["outcomes"]["vendor:vendor1"]["status"] == "diet_unverified"


def test_system_lunch_filters_unknown_spice_and_backup_vendors(db_session, planning_catalog):
    db_session.get(m.Vendor, "vendor1").spiciness = None
    snapshot = prepared(db_session, [("place:park", "must")],
                        document(spiciness={"state": "value", "value": {"max": "none"}, "strength": "hard"}, meal_authorizations=lunch()))
    assert snapshot["business_result"] is None
    assert {snapshot["activity_details"][a["activity_id"]]["vendor_id"] for a in snapshot["activities"] if a["kind"] == "meal"} == {"vendor2"}
    snapshot = prepared(db_session, [("place:park", "must"), ("vendor:vendor2", "backup")],
                        document(spiciness={"state": "value", "value": {"max": "none"}, "strength": "hard"}, meal_authorizations=lunch()))
    assert snapshot["business_result"] is None
    assert any(gap["field"] == "meal_vendor" and gap["requirement"] == "advisory" for gap in snapshot["gaps"])
    assert run(snapshot)[1]["confirmable"]


def test_vendor_taste_tags_do_not_establish_absence_of_ingredient(db_session, planning_catalog):
    db_session.get(m.Vendor, "vendor1").taste_tags = ["no_peanut"]
    snapshot = prepared(db_session, [("vendor:vendor1", "must")], document(
        dietary_exclusions={"state": "value", "value": [{"text": "no peanut", "excludes": ["peanut_nut"]}], "strength": "hard"}))
    assert run(snapshot)[1]["confirmable"]
    assert snapshot["outcomes"]["vendor:vendor1"]["reason"] == "excluded_by_diet"


def test_soft_diet_only_adds_note(db_session, planning_catalog):
    db_session.get(m.Vendor, "vendor1").spiciness = None
    snapshot = prepared(db_session, [("vendor:vendor1", "must")], document(
        spiciness={"state": "value", "value": {"max": "none"}, "strength": "soft"}))
    assert run(snapshot)[1]["confirmable"]
    assert any(note["code"] == "soft_diet_note" for note in snapshot["assumptions"])


def test_authorized_lunch_adds_system_vendor_while_basket_vendor_can_cover_it(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch()))
    result, checked = run(snapshot)
    assert checked["confirmable"]
    selected = {row.activity_id for row in result.schedule}
    assert len([a for a in snapshot["activities"] if a["kind"] == "meal" and a["activity_id"] in selected]) == 1
    snapshot = prepared(db_session, [("vendor:vendor1", "must")], document(meal_authorizations=lunch()))
    result, checked = run(snapshot)
    assert checked["confirmable"] and len(result.schedule) == 1
    assert snapshot["activity_details"][result.schedule[0].activity_id]["vendor_id"] == "vendor1"


@pytest.mark.parametrize("selection", ["place:p1", "vendor:v1"])
def test_authorized_lunch_uses_imported_chinese_meal_periods(db_session, legacy_data, selection):
    path, media, _ = legacy_data
    import_legacy(path, media, apply=True, session=db_session)
    catalog = PlanningCatalog(db_session)
    catalog.opening("restaurant")
    catalog.food("food_wb_000001", ["v1"])
    endpoint = {"place_id": "p1", "label": "Start", "coordinate_system": "unknown"}
    snapshot = prepared(db_session, [(selection, "must")], document(
        start_point=endpoint, end_point=endpoint, meal_authorizations=lunch(),
        visit_durations={"place:p1": {"minutes": 60}, "vendor:v1": {"minutes": 45}}))
    result, checked = run(snapshot)
    assert checked == {"confirmable": True, "issues": []}
    assert not any(gap["field"] == "meal_vendor" for gap in snapshot["gaps"])
    meals = [activity for activity in snapshot["activities"]
             if activity["activity_id"] in {row.activity_id for row in result.schedule} and activity["satisfies_meals"]]
    assert len(meals) == 1
    assert snapshot["activity_details"][meals[0]["activity_id"]]["vendor_id"] == "v1"
    assert meals[0]["origin"] == ("system" if selection == "place:p1" else "basket")


def test_late_night_vendors_do_not_cover_authorized_lunch(db_session, planning_catalog):
    for identity in ("vendor1", "vendor2"):
        db_session.get(m.Vendor, identity).meal_periods = ["late_night"]
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch()))
    assert snapshot["business_result"] is None
    gap, = [gap for gap in snapshot["gaps"] if gap["field"] == "meal_vendor"]
    assert (gap["reason"], gap["requirement"]) == ("no_usable_meal_vendor", "advisory")
    assert not any(activity["kind"] == "meal" for activity in snapshot["activities"])
    result, checked = run(snapshot)
    assert checked["confirmable"]
    meal, = meal_coverage(snapshot, result.schedule)
    assert not meal["satisfied"] and meal["reason"] == "meal_no_vendor"


def test_no_meal_authorization_produces_no_meal(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must")])
    assert all(a["kind"] != "meal" for a in snapshot["activities"])
    assert snapshot["planner_input"]["meal_needs"] == []


@pytest.mark.parametrize("substitute,expected_count", [(None, 2), ("food:cake", 1)])
def test_cake_only_covers_lunch_after_explicit_snack_substitution(db_session, planning_catalog, substitute, expected_count):
    snapshot = prepared(db_session, [("food:cake", "must")], document(meal_authorizations=lunch(substitute=substitute)))
    result, checked = run(snapshot)
    assert checked["confirmable"] and len(result.schedule) == expected_count
    if substitute is None:
        assert all(not a["satisfies_meals"] for a in snapshot["activities"] if a["kind"] == "food")


def test_both_groups_need_interest_coverage_but_only_eat_group_does_not_need_play(db_session, planning_catalog):
    doc = document(day_windows={"default": {"start": "12:00", "end": "13:00"}, "overrides": {}})
    snapshot = prepared(db_session, [("place:park", "want"), ("vendor:vendor1", "want")], doc)
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "proven_conflict" and "coverage:play" in result.conflict.constraints
    snapshot = prepared(db_session, [("vendor:vendor1", "want"), ("place:park", "backup")], doc)
    assert run(snapshot)[1]["confirmable"]


def test_backup_park_requires_program_specific_entry_and_stays_backup(db_session, planning_catalog):
    selections = [("place:park", "backup"), ("program:show1", "must")]
    snapshot = prepared(db_session, selections)
    assert snapshot["business_result"] == "need_user_info"
    assert any(gap["field"] == "entry_authorizations" and gap["place_id"] == "park" and gap["for_item_id"] == "program:show1"
               for gap in snapshot["needs"])
    snapshot = prepared(db_session, selections, document(entry_authorizations=[{
        "place_id": "park", "date": str(DAY), "for_item_id": "program:show1"}]))
    result, checked = run(snapshot)
    assert checked["confirmable"]
    parent = next(a for a in snapshot["activities"] if a["kind"] == "park_visit")
    assert parent["entry_only"] and parent["origin"] == "system" and parent["satisfies_items"] == []
    selected = next(row for row in result.schedule if row.activity_id == parent["activity_id"])
    assert selected.end - selected.start == 30 + POLICY.entry_overhead_min
    assert snapshot["outcomes"]["place:park"]["status"] == "backup_not_used"


def test_missing_duration_uses_default_but_transfer_remains_a_fact_gap(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must")], document(visit_durations={}), UnavailableTransferProvider())
    assert snapshot["business_result"] == "need_facts"
    activity, = snapshot["activities"]
    assert activity["duration_min"] == 90
    assert snapshot["activity_details"][activity["activity_id"]]["visit_duration"]["basis"] == "type_default"
    assert not snapshot["needs"]
    assert any(gap["field"] == "transfer" for gap in snapshot["gaps"])


def test_missing_duration_for_want_remains_a_plannable_option(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "want"), ("vendor:vendor1", "must")], document(
        visit_durations={"vendor:vendor1": {"minutes": 45}}))
    assert snapshot["business_result"] is None
    assert "place:park" not in snapshot["outcomes"]
    assert any(row["item_id"] == "place:park" and row["duration_min"] == 90 for row in snapshot["activities"])


def test_missing_session_end_uses_default_then_program_evidence(db_session, planning_catalog):
    row = db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == "show1"))
    row.ends_at = None
    selections = [("place:park", "must"), ("program:show1", "must")]
    snapshot = prepared(db_session, selections)
    assert snapshot["gaps"] == []
    assert run(snapshot)[1]["confirmable"]
    estimate = next(detail["visit_duration"] for detail in snapshot["activity_details"].values()
                    if detail.get("session_id") == row.session_id)
    assert (estimate["basis"], estimate["minutes"]) == ("type_default", 20)
    planning_catalog.show_session("show1", "10:45", "11:15", identity="valid-second")
    snapshot = prepared(db_session, selections)
    result, checked = run(snapshot)
    assert checked["confirmable"]
    estimates = {detail["session_id"]: detail["visit_duration"] for detail in snapshot["activity_details"].values()
                 if detail.get("session_id")}
    assert estimates[row.session_id]["basis"] == "program_evidence"
    assert estimates[row.session_id]["minutes"] == 30
    assert estimates["valid-second"]["basis"] == "session"
    assert row.ends_at is None


def test_in_park_session_pairs_do_not_query_city_transfer_provider(db_session, planning_catalog):
    provider = FixtureTransferProvider(default_minutes=5)
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "want"), ("program:show2", "want")], provider=provider)
    assert snapshot["business_result"] is None
    assert not any("place:stage1" in (origin, destination) or "place:stage2" in (origin, destination)
                   for origin, destination, _, _ in provider.calls)


def test_one_lunch_is_feasible_without_direct_routes_between_its_system_candidates(db_session, planning_catalog):
    provider = FixtureTransferProvider(default_minutes=5)
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch()), provider=provider)
    restaurants = {"place:restaurant1", "place:restaurant2"}
    meal_ids = {row["activity_id"] for row in snapshot["activities"] if row["kind"] == "meal" and row["loc_id"] in restaurants}
    assert {row["loc_id"] for row in snapshot["activities"] if row["activity_id"] in meal_ids} == restaurants
    assert not any({origin, destination} == restaurants for origin, destination, _, _ in provider.calls)
    assert not any(gap["field"] == "transfer" for gap in snapshot["gaps"])
    result, checked = run(snapshot)
    assert checked["confirmable"]
    assert len(meal_ids.intersection(row.activity_id for row in result.schedule)) == 1


def test_missing_meal_parameters_use_defaults(db_session, planning_catalog):
    authorization = lunch()
    authorization["meals"][0]["window"] = None
    authorization["meals"][0]["stay_min"] = None
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=authorization))
    assert snapshot["business_result"] is None
    assert not snapshot["needs"]
    meal, = snapshot["planner_input"]["meal_needs"]
    assert (meal["window_start"], meal["window_end"], meal["stay_min"]) == (660, 750, 60)


@pytest.mark.parametrize("field", ["start_point", "end_point"])
def test_named_but_unlocated_endpoint_requires_user_info(db_session, planning_catalog, field):
    snapshot = prepared(db_session, [("place:park", "must")], document(**{field: {"label": "somewhere", "coordinate_system": "unknown"}}))
    assert snapshot["business_result"] == "need_user_info"
    assert any(gap["field"] == field and gap["reason"] == "location_unresolved" for gap in snapshot["gaps"])


def test_undated_opening_text_is_not_a_dated_rule(db_session, planning_catalog):
    db_session.scalar(select(m.OpeningRule).where(m.OpeningRule.place_id == "park")).business_date = None
    db_session.get(m.Place, "park").business_hours_text = "always open"
    snapshot = prepared(db_session, [("place:park", "must")])
    assert snapshot["business_result"] == "need_facts"
    assert any(gap["field"] == "opening_rules" for gap in snapshot["gaps"])


def test_standalone_session_uses_stage_and_missing_location_is_a_gap(db_session, planning_catalog):
    db_session.get(m.Program, "show1").place_id = None
    snapshot = prepared(db_session, [("program:show1", "must")])
    assert run(snapshot)[1]["confirmable"]
    assert all(a["parent_activity_id"] is None for a in snapshot["activities"])
    db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == "show1")).stage_place_id = None
    snapshot = prepared(db_session, [("program:show1", "must")])
    assert snapshot["business_result"] == "need_facts"
    assert any(gap["field"] == "location" for gap in snapshot["gaps"])


def test_early_last_entry_can_extend_park_interval_until_a_late_session(db_session, planning_catalog):
    rule = db_session.scalar(select(m.OpeningRule).where(m.OpeningRule.place_id == "park"))
    rule.last_entry_at = at("09:30")
    session = db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == "show1"))
    session.starts_at, session.ends_at = at("16:00"), at("16:30")
    selections = [("place:park", "must"), ("program:show1", "must")]
    snapshot = prepared(db_session, selections, document(visit_durations={}))
    result, checked = run(snapshot)
    assert checked["confirmable"]
    parent = next(row for row in result.schedule if row.activity_id.startswith("visit:"))
    assert parent.start <= 570 and parent.end >= 990 and parent.end - parent.start > 60
    fixed = prepared(db_session, selections, document(visit_durations={"place:park": {"minutes": 60}}))
    assert solve(PlannerInput.model_validate(fixed["planner_input"])).status == "proven_conflict"


def test_food_dependency_on_backup_vendor_requires_exact_necessary_entry_choice(db_session, planning_catalog):
    db_session.execute(delete(m.FoodSupply).where(m.FoodSupply.vendor_id == "vendor2"))
    selections = [("food:cake", "must"), ("vendor:vendor1", "backup")]
    snapshot = prepared(db_session, selections)
    assert snapshot["business_result"] == "need_user_info"
    assert any(gap["reason"] == "backup_vendor_requires_choice" for gap in snapshot["needs"])
    snapshot = prepared(db_session, selections, document(entry_authorizations=[{
        "place_id": "restaurant1", "date": str(DAY), "for_item_id": "food:cake"}]))
    result, checked = run(snapshot)
    assert checked["confirmable"] and len(result.schedule) == 1
    activity = next(a for a in snapshot["activities"] if a["activity_id"] == result.schedule[0].activity_id)
    assert activity["satisfies_items"] == ["food:cake"]
    assert snapshot["outcomes"]["vendor:vendor1"]["status"] == "backup_not_used"
    snapshot["document"]["entry_authorizations"]["value"] = []
    assert any(issue["code"] == "backup_vendor_used" for issue in review(snapshot, result.schedule)["issues"])
