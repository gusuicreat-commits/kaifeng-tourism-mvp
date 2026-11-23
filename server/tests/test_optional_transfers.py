from datetime import timedelta
from uuid import UUID

import pytest

from bianliang.content.models import OpeningRule
from bianliang.jobs.models import PlanningJob
from bianliang.planning.gap_recheck import matching_gaps
from bianliang.planning.service import interest_outcomes
from bianliang.planning.transfers import FixtureTransferProvider, Gap
from tests.itinerary_helpers import confirm, lifecycle
from tests.maintenance_helpers import fact, import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, at, document, enqueue, lunch, prepared, worker
from tests.test_multiday import overnight, solved, trip_document, trip_prepared
from tests.test_replan_s10 import formal, job_result, replan, saved_candidate
from tests.test_resume_after_facts import resume


@pytest.mark.parametrize("alternate_route", [False, True])
def test_optional_place_transfer_gap_does_not_block_confirmation(
    client, db_session, planning_catalog, planning_sessions, alternate_route,
):
    unavailable = {("place:park", "place:otherpark"): Gap("provider_unavailable")}
    if not alternate_route:
        db_session.get(OpeningRule, f"open:park:{DAY}").closes_at = at("12:15")
        db_session.get(OpeningRule, f"open:otherpark:{DAY}").opens_at = at("13:00")
    db_session.commit()
    provider = FixtureTransferProvider(unavailable, default_minutes=5)
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "want")])

    assert worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)
    view = job_result(planning_sessions, job)
    assert view["business_result"] == "feasible"
    assert len(view["result_ref"]["gaps"]) == len(unavailable)
    assert all(gap["requirement"] == "advisory" for gap in view["result_ref"]["gaps"])
    candidate = saved_candidate(planning_sessions, job)
    assert candidate.review == {"confirmable": True, "issues": []}
    outcomes = {row["item_id"]: row for row in candidate.interest_outcomes}
    assert outcomes["place:park"]["status"] == "scheduled"
    optional = outcomes["place:otherpark"]
    if alternate_route:
        assert optional["status"] == "scheduled"
        assert [row["item_id"] for row in candidate.day["activities"] if row["item_id"]] == ["place:otherpark", "place:park"]
    else:
        assert optional["status"] == "not_selected_soft"
        assert optional["reason"] == "transfer_unavailable"
        assert optional["reason_text"] == "到这里的路线暂时查不到，这次没有安排"
    confirm(client, candidate)


@pytest.mark.parametrize("target,pair", [
    ("place:otherpark", ("place:park", "place:otherpark")),
    (None, ("place:start", "place:park")),
    (None, ("place:park", "place:end")),
    (None, ("place:start", "place:end")),
    ("vendor:vendor1", ("place:park", "place:restaurant1")),
])
def test_required_transfer_gap_keeps_need_facts_and_has_no_candidate(planning_sessions, target, pair):
    selections = [("place:park", "must")] + ([(target, "must")] if target else [])
    with planning_sessions.begin() as session:
        job = enqueue(session, selections)
    provider = FixtureTransferProvider({pair: Gap("provider_unavailable")}, default_minutes=5)
    assert worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)

    view = job_result(planning_sessions, job)
    assert view["business_result"] == "need_facts"
    gap, = view["result_ref"]["gaps"]
    assert (gap["from_loc"], gap["to_loc"], gap["requirement"]) == (*pair, "blocking")
    assert "candidate_id" not in view["result_ref"]
    assert saved_candidate(planning_sessions, job) is None


def test_required_park_entry_inherits_nested_program_priority(db_session, planning_catalog):
    provider = FixtureTransferProvider({("place:start", "place:park"): Gap("provider_unavailable")}, default_minutes=5)
    doc = document(entry_authorizations=[{"place_id": "park", "date": str(DAY), "for_item_id": "program:show1"}])
    snapshot = prepared(db_session, [("program:show1", "must")], doc, provider)
    assert snapshot["business_result"] == "need_facts"
    gap, = snapshot["gaps"]
    assert gap["requirement"] == "blocking"


@pytest.mark.parametrize("system_meal", [False, True])
def test_optional_food_stop_with_route_gap_does_not_prevent_other_meals(db_session, planning_catalog, system_meal):
    unavailable = {(origin, "place:restaurant1"): Gap("provider_unavailable")
                   for origin in ("place:start", "place:park", "place:restaurant2")}
    provider = FixtureTransferProvider(unavailable, default_minutes=5)
    selections = [("place:park", "must")]
    doc = document(meal_authorizations=lunch()) if system_meal else document()
    if not system_meal:
        selections.extend([("vendor:vendor1", "want"), ("vendor:vendor2", "must")])
    snapshot = prepared(db_session, selections, doc, provider)

    assert snapshot["gaps"] and all(gap["requirement"] == "advisory" for gap in snapshot["gaps"])
    result = solved(snapshot)
    restaurants = {snapshot["activity_details"][row.activity_id].get("vendor_id") for row in result.schedule}
    assert restaurants - {None} == {"vendor2"}
    if not system_meal:
        omitted = next(row for row in interest_outcomes(snapshot, result) if row["item_id"] == "vendor:vendor1")
        assert omitted["reason"] == "transfer_unavailable"


def test_same_location_pair_uses_each_days_activity_priorities(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("restaurant1", day=second)
    selections = [("vendor:vendor1", "must"), ("food:cake", "want")]
    doc = trip_document(day_assignments={"vendor:vendor1": str(DAY), "food:cake": str(second)})
    provider = FixtureTransferProvider({("place:start", "place:restaurant1"): Gap("provider_unavailable")}, default_minutes=5)
    snapshot = trip_prepared(db_session, selections, doc, nights=[overnight()], provider=provider)

    assert [(gap["date"], gap["requirement"]) for gap in snapshot["gaps"] if gap["field"] == "transfer"] == [
        (str(DAY), "blocking"), (str(second), "advisory"),
    ]
    assert snapshot["business_result"] == "need_facts"


def test_booked_stop_does_not_make_its_location_required_on_other_days(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("restaurant1", day=second)
    doc = trip_document(day_assignments={"food:cake": str(DAY)})
    commitments = [{"kind": "booked_activity", "item_id": "vendor:vendor1", "date": str(second)}]
    provider = FixtureTransferProvider({("place:start", "place:restaurant1"): Gap("provider_unavailable")}, default_minutes=5)
    snapshot = trip_prepared(db_session, [("food:cake", "want")], doc, nights=[overnight()],
                             commitments=commitments, provider=provider)
    assert [(gap["date"], gap["requirement"]) for gap in snapshot["gaps"] if gap["field"] == "transfer"] == [
        (str(DAY), "advisory"), (str(second), "blocking"),
    ]


def test_transfer_gap_does_not_replace_omission_reason_when_the_stop_cannot_fit(db_session, planning_catalog):
    db_session.get(OpeningRule, f"open:otherpark:{DAY}").closes_at = at("09:30")
    provider = FixtureTransferProvider({("place:park", "place:otherpark"): Gap("provider_unavailable")}, default_minutes=5)
    snapshot = prepared(db_session, [("place:park", "must"), ("place:otherpark", "want")], provider=provider)
    result = solved(snapshot)
    omitted = next(row for row in interest_outcomes(snapshot, result) if row["item_id"] == "place:otherpark")
    assert omitted["reason"] == "no_feasible_time"


def test_replan_omits_an_optional_stop_then_recovers_when_the_route_returns(
    client, db_session, planning_sessions, monkeypatch,
):
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: DAY)
    db_session.get(OpeningRule, f"open:park:{DAY}").closes_at = at("12:15")
    db_session.get(OpeningRule, f"open:otherpark:{DAY}").opens_at = at("13:00")
    db_session.commit()
    initial, version = formal(planning_sessions, [("place:park", "must"), ("place:otherpark", "want")])
    lifecycle(client, initial.trip_id, "start")

    anchor = {"anchor": "09:00", "location": {"place_id": "start"}}
    job = replan(planning_sessions, initial.trip_id, **anchor)
    provider = FixtureTransferProvider({("place:park", "place:otherpark"): Gap("provider_unavailable")}, default_minutes=5)
    assert worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate.status == "confirmable"
    omitted = next(row for row in candidate.interest_outcomes if row["item_id"] == "place:otherpark")
    assert omitted["reason"] == "transfer_unavailable"
    assert candidate.diff["soft_tradeoffs"] == [{
        "item_id": "place:otherpark", "reason": omitted["reason"], "text": omitted["reason_text"],
    }]

    retry = replan(planning_sessions, initial.trip_id, **anchor)
    assert worker(planning_sessions).run_once(job_id=retry.job_id)
    recovered = saved_candidate(planning_sessions, retry)
    assert all(row["status"] == "scheduled" for row in recovered.interest_outcomes)
    confirm(client, recovered, base=version.itinerary_version_id)


def test_resuming_after_required_opening_recheck_ignores_optional_transfer_gap(
    client, db_session, planning_sessions, maintainer,
):
    db_session.delete(db_session.get(OpeningRule, f"open:park:{DAY}"))
    db_session.get(OpeningRule, f"open:otherpark:{DAY}").opens_at = at("13:00")
    db_session.commit()
    with planning_sessions.begin() as session:
        original = enqueue(session, [("place:park", "must"), ("place:otherpark", "want")])
    provider = FixtureTransferProvider({("place:park", "place:otherpark"): Gap("provider_unavailable")}, default_minutes=5)
    assert worker(planning_sessions, provider=provider).run_once(job_id=original.job_id)
    assert job_result(planning_sessions, original)["business_result"] == "need_facts"

    opening = fact(rule_id="f35-park-opening", place_id="park", business_date=str(DAY),
                   opens_at=at("08:00").isoformat(), closes_at=at("12:15").isoformat())
    rechecked = publish(client, validate(client, import_records(client, "opening_rule", [opening])))
    assert rechecked["gap_recheck"]["resolved"] == 1
    job_id = UUID(resume(client, original)["job"]["job_id"])
    assert worker(planning_sessions, provider=provider).run_once(job_id=job_id)
    with planning_sessions() as session:
        job = session.get(PlanningJob, job_id)
    assert job.business_result == "feasible"
    candidate = saved_candidate(planning_sessions, job)
    assert candidate.status == "confirmable"
    confirm(client, candidate)


def test_resume_does_not_match_a_blocking_transfer_to_another_day_or_priority():
    old = {"field": "transfer", "object_type": "location_pair", "object_id": "place:park->place:otherpark",
           "date": str(DAY), "requirement": "blocking"}
    prepared = {"gaps": [{**old, "date": str(DAY + timedelta(days=1))}, {**old, "requirement": "advisory"}]}
    assert matching_gaps(prepared, old) == []
    prepared["gaps"].append({**old, "reason": "transfer_not_rechecked"})
    assert matching_gaps(prepared, old) == [prepared["gaps"][-1]]
