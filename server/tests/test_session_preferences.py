from copy import deepcopy

import pytest
from sqlalchemy import select

from bianliang.planner.contract import PlannerInput
from bianliang.planner.policy import POLICY
from bianliang.planner.solver import solve
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import review
from bianliang.planning.timing_notices import session_tradeoffs
from bianliang.content.models import ShowSession
from bianliang.requirements.service import apply_changes, current_document
from bianliang.requirements.models import RequirementRevision
from bianliang.workspace.models import InterestSnapshot
from tests.assistant_helpers import accept, req, send
from tests.planning_helpers import DAY, document, prepared
from tests.s3_helpers import change, patch, requirements
from tests.test_assistant_workflow import trip_with_interests


def preference(start="13:00", end="18:00", *, day=str(DAY), item="program:show1"):
    return {item: {"date": day, "window": {"start": start, "end": end}}}


@pytest.mark.parametrize("strength", ["hard", "soft"])
@pytest.mark.parametrize("day", [None, str(DAY)])
def test_program_preference_can_be_saved_before_dates(client, s3_trip, planning_catalog, strength, day):
    value = preference(day=day)
    result = patch(client, s3_trip, [change("session_preferences", value, strength=strength)])
    assert result["fields"]["session_preferences"]["value"] == value
    assert result["fields"]["session_preferences"]["strength"] == strength
    assert "session_preferences" not in result["missing_key_requirements"]
    assert result["needs_recheck"] == []


@pytest.mark.parametrize("value,reason", [
    (preference(item="program:missing"), "invalid_program_item"),
    (preference(item="place:park"), "invalid_program_item"),
    (preference(day="2026-11-18"), "outside_dates"),
    (preference(day="2026-02-30"), "invalid_value"),
    (preference(day=123), "invalid_value"),
    (preference(start="18:00", end="13:00"), "window_crosses_midnight"),
    (preference(start="13:00", end="13:00"), "window_crosses_midnight"),
    (preference(start="25:00"), "invalid_value"),
    ({"program:show1": {"date": str(DAY)}}, "invalid_value"),
])
def test_invalid_preferences_do_not_create_a_revision(client, s3_trip, planning_catalog, value, reason):
    patch(client, s3_trip, [change("dates", {"start_date": str(DAY), "end_date": str(DAY)})])
    before = requirements(client, s3_trip)
    result = patch(client, s3_trip, [change("session_preferences", value, strength="hard")], status=422)
    assert result["rejected"][0]["reason"] == reason
    assert requirements(client, s3_trip) == before


def test_new_dates_preserve_preferences_and_request_recheck(client, s3_trip, planning_catalog):
    result = patch(client, s3_trip, [change("session_preferences", preference(), strength="hard")])
    saved = result["fields"]["session_preferences"]
    result = patch(client, s3_trip, [change("dates", {"start_date": "2026-11-18", "end_date": "2026-11-18"})])
    assert result["fields"]["session_preferences"] == saved
    assert result["needs_recheck"] == [{"field": "session_preferences", "reason": "outside_dates"}]
    assert "session_preferences" not in result["missing_key_requirements"]


def session_document(strength, **kwargs):
    return document(session_preferences={"state": "value", "value": preference(**kwargs), "strength": strength})


def chosen_sessions(snapshot, result):
    identities = {row.activity_id for row in result.schedule or []}
    return [row for row in snapshot["activities"] if row["kind"] == "session" and row["activity_id"] in identities]


@pytest.mark.parametrize("day", [None, str(DAY)])
def test_hard_window_filters_by_start_including_start_but_excluding_end(db_session, planning_catalog, day):
    planning_catalog.show_session("show1", "13:00", "13:30")
    planning_catalog.show_session("show1", "14:00", "14:30")
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")],
                        session_document("hard", start="13:00", end="14:00", day=day))
    options = [row for row in snapshot["activities"] if row["kind"] == "session"]
    assert [row["fixed_start"] for row in options] == [13 * 60]
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible" and review(snapshot, result.schedule)["confirmable"]


def test_hard_window_does_not_require_session_end_inside_window(db_session, planning_catalog):
    planning_catalog.show_session("show1", "13:45", "14:15")
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")],
                        session_document("hard", start="13:00", end="14:00"))
    assert [row["fixed_start"] for row in snapshot["activities"] if row["kind"] == "session"] == [13 * 60 + 45]
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible" and review(snapshot, result.schedule)["confirmable"]


@pytest.mark.parametrize("priority,expected", [("must", "need_facts"), ("want", None)])
def test_no_sessions_in_hard_window_keeps_normal_gap_semantics(db_session, planning_catalog, priority, expected):
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", priority)], session_document("hard"))
    assert snapshot["business_result"] == expected
    assert not any(row["kind"] == "session" for row in snapshot["activities"])
    assert any(gap["reason"] == "no_sessions_in_window" and gap["window"] == {"start": "13:00", "end": "18:00"}
               for gap in snapshot["gaps"])


def test_window_session_still_conflicts_with_day_hard_limit(db_session, planning_catalog):
    planning_catalog.show_session("show1", "17:45", "18:15")
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")], session_document("hard"))
    assert snapshot["business_result"] is None
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "proven_conflict"


def test_soft_window_scores_nested_sessions_and_prefers_matching_option(db_session, planning_catalog):
    planning_catalog.show_session("show1", "14:00", "14:30")
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")], session_document("soft"))
    options = {row["fixed_start"]: row for row in snapshot["activities"] if row["kind"] == "session"}
    assert options[600]["policy_penalties"] == ["session_window_miss"]
    assert options[840]["policy_penalties"] == ["session_window_hit"]
    assert POLICY.policy_version == "s19-v1"
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert [row["fixed_start"] for row in chosen_sessions(snapshot, result)] == [840]
    assert review(snapshot, result.schedule)["confirmable"]


def test_soft_window_never_blocks_required_session_outside_window(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")], session_document("soft"))
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    result = solve(problem)
    assert result.status == "feasible"
    assert [row["fixed_start"] for row in chosen_sessions(snapshot, result)] == [600]
    assert review(snapshot, result.schedule)["confirmable"]
    unpenalized = deepcopy(problem)
    for activity in unpenalized.activities:
        activity.policy_penalties = []
    assert solve(unpenalized).objective == result.objective
    notice, = session_tradeoffs(snapshot, candidate_days(snapshot, result.schedule))
    assert notice["reason"] == "session_preference_unmet" and "本次安排在 10:00" in notice["text"]


def test_preference_for_other_date_does_not_filter_or_penalize_today(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")],
                        session_document("hard", day="2026-11-18"))
    options = [row for row in snapshot["activities"] if row["kind"] == "session"]
    assert len(options) == 1 and options[0]["policy_penalties"] == []


def test_review_rechecks_hard_window_against_original_session(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")], session_document("soft"))
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    snapshot["document"]["session_preferences"]["strength"] = "hard"
    checked = review(snapshot, result.schedule)
    assert not checked["confirmable"]
    assert any(issue["code"] == "session_preferences" for issue in checked["issues"])


@pytest.mark.parametrize("start,day,status", [("09:00", str(DAY), "satisfied"), ("13:00", str(DAY), "failed"),
                                            ("13:00", "2026-11-18", "pending")])
def test_same_program_switch_is_one_requirement_proposal(client, db_session, planning_catalog, start, day, status):
    trip = trip_with_interests(db_session, [("program:show1", "must")])
    snapshot_id, basket_revision = trip.current_interest_snapshot_id, trip.basket_revision
    value = preference(start=start, day=day)
    raw = {"intents": [{"kind": "requirement_update"}],
        "requirement_changes": [req("party", {"size": 3}, "三位"), req("session_preferences", value, "按时段换场", strength="hard")],
        "groups": [{"group_key": "switch", "premise": {"kind": "session_exists", "item_id": "program:show1", "date": day,
                    "window_start": start, "window_end": "18:00"}, "actions": [{"kind": "requirement_changes", "index": 1}]}]}
    response, _ = send(client, raw, text="三位，按时段换场", trip=trip.trip_id)
    assert current_document(db_session, trip)["party"]["value"]["size"] == 3
    assert current_document(db_session, trip)["session_preferences"]["state"] == "unset"
    assert len(response["proposals"]) == 1
    proposal = response["proposals"][0]
    assert proposal["kind"] == "relax_requirement" and proposal["premise_status"] == status
    if status == "satisfied":
        receipt = accept(client, proposal)
        assert receipt["snapshot"] is None and receipt["requirement_revision"] == 2
        assert current_document(db_session, trip)["session_preferences"]["value"] == value
        revision = db_session.scalar(select(RequirementRevision).where(RequirementRevision.trip_id == trip.trip_id,
                                                                       RequirementRevision.revision_no == 1))
        assert revision.document["session_preferences"]["state"] == "unset"
        assert accept(client, proposal, key="already-accepted", status=409)["detail"] == "proposal_not_open"
    else:
        assert accept(client, proposal, status=409)["detail"] == "premise_not_satisfied"
        assert trip.requirement_revision == 1
        assert current_document(db_session, trip)["session_preferences"]["state"] == "unset"
    assert trip.current_interest_snapshot_id == snapshot_id and trip.basket_revision == basket_revision
    assert db_session.get(InterestSnapshot, snapshot_id).entries[0]["item_id"] == "program:show1"


def test_session_premise_is_rechecked_when_accepting(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session, [("program:show1", "must")])
    raw = {"requirement_changes": [req("session_preferences", preference(start="09:00"), "换场", strength="hard")],
           "groups": [{"group_key": "switch", "premise": {"kind": "session_exists", "item_id": "program:show1", "date": str(DAY),
                       "window_start": "09:00", "window_end": "18:00"}, "actions": [{"kind": "requirement_changes", "index": 0}]}]}
    response, _ = send(client, raw, text="换场", trip=trip.trip_id)
    assert response["proposals"][0]["premise_status"] == "satisfied"
    db_session.get(ShowSession, "show:show1:2026-11-17:10:00").business_status = "cancelled"
    db_session.commit()
    assert accept(client, response["proposals"][0], status=409)["detail"] == "premise_not_satisfied"
    assert trip.requirement_revision == 0


@pytest.mark.parametrize("replacement,strength", [
    (preference(start="08:00"), "hard"), ({}, "hard"), (preference(start="09:00"), "soft"),
    ({"program:show1": {"window": {"start": "09:00", "end": "18:00"}}}, "hard"),
])
def test_relaxing_existing_hard_session_preference_waits_for_acceptance(client, db_session, planning_catalog, replacement, strength):
    trip = trip_with_interests(db_session, [("program:show1", "must")])
    original = preference(start="09:00")
    apply_changes(db_session, trip, 0, [change("session_preferences", original, strength="hard")])
    db_session.commit()
    response, _ = send(client, {"intents": [{"kind": "requirement_update"}], "requirement_changes": [
        req("session_preferences", replacement, "放宽场次", strength=strength)]}, text="放宽场次", trip=trip.trip_id)
    assert response["rejected"] == [] and response["proposals"][0]["kind"] == "relax_requirement"
    assert current_document(db_session, trip)["session_preferences"]["value"] == original
    assert trip.requirement_revision == 1 and "需要你点击接受" in response["display_text"]
    receipt = accept(client, response["proposals"][0])
    assert receipt["requirement_revision"] == 2
