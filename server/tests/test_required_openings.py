from datetime import time, timedelta

import pytest
from sqlalchemy import delete, select

from bianliang.content import models as content
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.worker import Worker
from bianliang.planning.costs import candidate_costs
from bianliang.planning.handler import make_handler
from bianliang.planning.models import ConflictReport
from bianliang.planning.presentation import candidate_days
from tests.planning_helpers import DAY, at, document, enqueue, prepared
from tests.test_multiday import overnight, solved, trip_document, trip_prepared


class NoQueries:
    def __getattr__(self, name):
        raise AssertionError(f"An unavailable required visit must stop before {name}")


def close(session, place="park"):
    rule = session.scalar(select(content.OpeningRule).where(content.OpeningRule.place_id == place,
                                                           content.OpeningRule.business_date == DAY))
    rule.business_status = "closed"
    return rule


@pytest.mark.parametrize(("second", "expected"), [("missing", "need_facts"), ("closed", "proven_conflict")])
def test_worker_stops_before_all_external_calls_and_does_not_queue_trials(
        planning_sessions, planning_catalog, monkeypatch, second, expected):
    tomorrow = DAY + timedelta(days=1)

    def no_model_or_engine(*args):
        raise AssertionError("Unexpected model or solver call")

    monkeypatch.setattr("bianliang.planning.service.resolve_model_estimates", no_model_or_engine)
    monkeypatch.setattr("bianliang.planning.service.resolve_show_estimates", no_model_or_engine)
    with planning_sessions.begin() as session:
        close(session)
        stops = [("place:park", "must"), ("vendor:vendor1", "want")]
        if second == "closed":
            planning_catalog.opening("park", day=tomorrow).business_status = "closed"
            planning_catalog.session.flush()
            close(session, "otherpark")  # This park is still unknown tomorrow.
            stops.append(("place:otherpark", "must"))
        job = enqueue(session, stops, trip_document())
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler(provider=NoQueries(), weather=NoQueries(), hotels=NoQueries(),
                                           engine=no_model_or_engine))
    assert Worker(planning_sessions, handlers=handlers).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        saved = session.get(PlanningJob, job.job_id)
        assert (saved.status, saved.business_result) == ("succeeded", expected)
        issue, = saved.result_ref["opening_issues"]
        assert issue["item_id"] == "place:park"
        assert [d["reason"] for d in issue["days"]] == ["closed", "unknown" if second == "missing" else "closed"]
        frozen = session.get(PlanningInputSnapshot, saved.input_snapshot_id).fact_snapshot
        assert not frozen["transfers"] and frozen["planner_input"] is None
        if second == "missing":
            pending = [g for g in saved.result_ref["gaps"] if g["requirement"] == "blocking"]
            assert [(g["reason"], g["date"]) for g in pending] == [("dated_rule_missing", str(tomorrow))]
        else:
            report = session.scalar(select(ConflictReport).where(ConflictReport.job_id == saved.job_id))
            assert report.explanation_facts["opening_issues"] == [issue]
            assert report.involved["items"] == ["place:park"] and report.explanation_facts["solve_seconds"] == 0
            assert session.scalar(select(PlanningJob).where(PlanningJob.retry_of_job_id == saved.job_id)) is None


def test_an_open_day_or_supplier_can_still_satisfy_a_must(db_session, planning_catalog):
    tomorrow = DAY + timedelta(days=1)
    close(db_session)
    planning_catalog.opening("park", day=tomorrow)
    stops = [("place:park", "must")]
    result = trip_prepared(db_session, stops, trip_document(), nights=[overnight()])
    assert result["planner_input"] and {a["date"] for a in result["activities"] if a["item_id"] == "place:park"} == {str(tomorrow)}
    assigned = trip_document(day_assignments={"place:park": str(DAY)})
    blocked = trip_prepared(db_session, stops, assigned, nights=[overnight()])
    assert blocked["business_result"] == "proven_conflict"
    assert [d["date"] for d in blocked["opening_issues"][0]["days"]] == [str(DAY)]
    close(db_session, "restaurant1")
    food = prepared(db_session, [("food:cake", "must")])
    assert food["planner_input"] and {d["vendor_id"] for d in food["activity_details"].values()} == {"vendor2"}


def test_closure_without_usable_evidence_is_unknown(db_session, planning_catalog):
    rule = close(db_session)
    db_session.execute(delete(content.FactEvidence).where(content.FactEvidence.object_id == rule.rule_id))
    result = prepared(db_session, [("place:park", "must")], provider=NoQueries())
    assert result["business_result"] == "need_facts"
    assert result["opening_issues"][0]["days"][0]["reason"] == "unknown"
    assert "place_closed" not in {g["reason"] for g in result["gaps"]}


def test_expired_dated_closure_reveals_current_weekly_hours(db_session, planning_catalog):
    rule = close(db_session)
    rule.effective_to = at("23:59", DAY - timedelta(days=1))
    planning_catalog.add(content.RegularOpeningRule, regular_rule_id="weekly-park", place_id="park",
                         valid_from=DAY, opens_time=time(9), closes_time=time(18))
    result = prepared(db_session, [("place:park", "must")])
    assert result["planner_input"]
    assert {detail["opening_rule_id"] for detail in result["activity_details"].values()} == {"weekly-park"}


def test_closing_a_completed_must_does_not_block_the_remaining_trip(db_session, planning_catalog):
    stops = [("place:park", "must"), ("place:otherpark", "must")]
    doc = document()
    prior = prepared(db_session, stops, doc)
    day, = candidate_days(prior, solved(prior).schedule)
    finished = next(row for row in day["activities"] if row["item_id"] == "place:park")
    close(db_session)
    context = {"base": {"days": [day], "costs": candidate_costs(prior, [day])}, "base_preparation": prior,
               "base_document": doc, "scope": {"dates": [str(DAY)]},
               "states": {finished["activity_id"]: {"state": "completed", "at": at("12:00").isoformat()}}}
    result = trip_prepared(db_session, stops, doc, replan=context)
    assert result["planner_input"] and result["covered_items"] == ["place:park"]
    assert {row["item_id"] for row in result["activities"]} == {"place:otherpark"}


def test_user_window_outside_split_hours_and_an_optional_closure(db_session, planning_catalog):
    db_session.execute(delete(content.OpeningRule).where(content.OpeningRule.place_id == "park"))
    for segment, start, end in [(1, 9, 12), (2, 14, 17)]:
        planning_catalog.add(content.RegularOpeningRule, regular_rule_id=f"weekly-{segment}", place_id="park",
                             valid_from=DAY, segment=segment, opens_time=time(start), closes_time=time(end))
    noon = document(day_windows={"default": {"start": "12:00", "end": "14:00"}, "overrides": {}})
    result = prepared(db_session, [("place:park", "must")], noon, NoQueries())
    day = result["opening_issues"][0]["days"][0]
    assert result["business_result"] == "proven_conflict" and day["reason"] == "outside_hours"
    assert [(h["start"], h["end"]) for h in day["places"][0]["hours"]] == [(540, 720), (840, 1020)]
    result = prepared(db_session, [("place:park", "want"), ("vendor:vendor1", "must")], noon)
    assert result["planner_input"] and result["outcomes"]["place:park"]["status"] == "outside_opening_hours"


def test_cancelled_booking_cannot_use_another_session(db_session, planning_catalog):
    row = db_session.scalar(select(content.ShowSession).where(content.ShowSession.program_id == "show1"))
    row.business_status = "cancelled"
    planning_catalog.show_session("show1", "11:00", "11:30", identity="other-session")
    booking = {"kind": "booked_session", "item_id": "program:show1", "date": str(DAY), "session_id": row.session_id}
    result = trip_prepared(db_session, [("place:park", "must"), ("program:show1", "want")], document(),
                           commitments=[booking])
    assert result["business_result"] == "proven_conflict"
    assert result["opening_issues"][0]["days"][0]["reason"] == "session_cancelled"
