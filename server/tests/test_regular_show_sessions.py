from datetime import time, timedelta

import pytest
from sqlalchemy import delete, select

from bianliang.content import models as m, repo
from bianliang.content.show_schedule import CONFLICT, SHOW_KIND, SHOW_NOTE, sessions_on
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.presentation import candidate_days
from scripts.catalog_coverage import catalog_inventory, covered_on
from tests.itinerary_helpers import BASE, confirm
from tests.maintenance_helpers import fact, import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, at, document, enqueue, prepared, worker
from tests.test_multiday import trip_prepared
from tests.test_planning_jobs import candidate
from tests.test_planning_prepare import run
from tests.test_workspace import OWNER


SELECTION = [("place:park", "must"), ("program:show1", "must")]


def evening():
    return document(day_windows={"default": {"start": "14:00", "end": "22:00"}, "overrides": {}})


def rule(**fields):
    return {**fact(regular_rule_id="weekly", program_id="show1", source_id="planning-fixture", valid_from=str(DAY),
                   starts_time="18:30", admission_time="18:25", weekdays=[DAY.isoweekday()]), **fields}


@pytest.fixture
def weekly(client, db_session, planning_catalog, maintainer):
    daily = db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == "show1"))
    previous = DAY - timedelta(days=1)
    daily.business_date, daily.starts_at, daily.ends_at = previous, at("10:00", previous), at("10:30", previous)
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "park"))
    planning_catalog.add(m.RegularOpeningRule, regular_rule_id="park-evening", place_id="park", valid_from=DAY,
                         opens_time=time(9), closes_time=time(22))
    publish(client, validate(client, import_records(client, SHOW_KIND, {"format": "review-bundle/v2", "records": [rule()]})))
    return db_session.get(m.RegularShowSession, "weekly")


def test_evening_plan_and_catalog_agree(db_session, weekly):
    snapshot = prepared(db_session, SELECTION, evening())
    result, checked = run(snapshot)
    assert checked == {"confirmable": True, "issues": []}
    again, _ = run(prepared(db_session, SELECTION, evening()))
    assert again.schedule == result.schedule
    day = candidate_days(snapshot, result.schedule)[0]
    show = next(row for row in day["activities"] if row["kind"] == "session")
    assert (show["start"], show["end"], show["visit_duration"]["basis"]) == (1110, 1140, "program_evidence")
    assert show["schedule_note"] == SHOW_NOTE and show["schedule_basis"] == "regular"
    items = repo.sessions_for_date(db_session, "show1", DAY)["items"]
    assert [row["session_id"] for row in items] == [show["session_id"]]
    assert [row["source_id"] for row in items[0]["sources"]] == ["planning-fixture"]
    brief = repo.dated_program_sessions(db_session, ["show1"], DAY)["show1"][0]
    assert (brief["schedule_basis"], brief["estimated_minutes"]) == ("regular", 30)
    assert any(row["schedule_basis"] == "regular" for row in repo.sessions_at_place(db_session, "park", DAY)["items"])
    facts = Facts(load_facts(db_session))
    counts = covered_on(facts, catalog_inventory(facts), DAY)
    assert "show1" in counts["program_with_regular_session"] and "show2" in counts["program_with_dated_session"]


def test_daily_override_cancellation_and_closed_park(db_session, planning_catalog, weekly):
    dated = planning_catalog.show_session("show1", "11:00", "11:35")
    slots = repo.sessions_for_date(db_session, "show1", DAY)
    assert [(row["session_id"], row["schedule_basis"]) for row in slots["items"]] == [(dated.session_id, "dated")]
    assert not repo.sessions_for_date(db_session, "show1", DAY, "18:00", "20:00")["items"]
    dated.business_status, dated.starts_at, dated.ends_at = "cancelled", None, None
    assert not repo.dated_program_sessions(db_session, ["show1"], DAY)["show1"]
    snap = prepared(db_session, SELECTION, evening())
    assert snap["business_result"] == "proven_conflict" and snap["opening_issues"][0]["days"][0]["reason"] == "session_cancelled"
    db_session.delete(dated)
    planning_catalog.opening("park", identity="s35-closure").business_status = "closed"
    closed = repo.sessions_for_date(db_session, "show1", DAY)
    assert not closed["items"] and closed["availability"] == "park_closed"


@pytest.mark.parametrize("field,value", [("starts_time", "25:00"), ("starts_time", 0), ("starts_time", "10:03:02"), ("weekdays", [0]),
                                        ("weekdays", [1, 1]), ("valid_to", str(DAY-timedelta(days=1))),
                                        ("season_end_md", "12-30"), ("admission_time", "19:00"), ("duration_min", -1)])
def test_import_rejects_invalid_rules(client, planning_catalog, maintainer, field, value):
    change = import_records(client, SHOW_KIND, [rule(**{field: value})])
    assert validate(client, change, expected="draft")["changes"][0]["validation"]["errors"]


@pytest.mark.parametrize("new_clock", ["18:30", "19:30"])
def test_conflicts_surface_in_import_preflight_and_coverage(client, db_session, planning_catalog, weekly, new_clock):
    weekly.duration_min, weekly.stage_place_id = 30, "stage1"
    planning_catalog.add(m.Source, source_id="other", name="Other", source_type="fixture")
    other = rule(regular_rule_id="other-rule", source_id="other", starts_time=new_clock, stage_place_id="stage1", duration_min=40)
    change = validate(client, import_records(client, SHOW_KIND, [other]), expected="draft")
    assert change["changes"][0]["validation"]["errors"][0]["code"] == CONFLICT
    planning_catalog.add(m.RegularShowSession, regular_rule_id="conflict", source_id="other", program_id="show1",
                         starts_time=time.fromisoformat(new_clock), stage_place_id="stage1", duration_min=40, valid_from=DAY)
    assert repo.sessions_for_date(db_session, "show1", DAY)["availability"] == CONFLICT
    snapshot = prepared(db_session, SELECTION, evening())
    assert snapshot["business_result"] == "need_facts" and any(gap["reason"] == CONFLICT for gap in snapshot["gaps"])
    facts = Facts(load_facts(db_session))
    coverage = covered_on(facts, catalog_inventory(facts), DAY)
    assert "show1" in coverage[CONFLICT] and "show1" not in coverage["program_with_session"]


@pytest.mark.parametrize("new_clock,day_offset,expected", [("18:30", 0, "draft"), ("19:30", 0, "validated"),
                                                           ("18:30", 1, "validated")])
def test_new_timetable_keeps_the_id_of_an_unchanged_slot(client, weekly, new_clock, day_offset, expected):
    def update(**payload):
        return {"operation": "update", "base_revision": weekly.revision, "object_id": "weekly",
                "payload": {"regular_rule_id": "weekly", **payload}}

    later = DAY + timedelta(days=7)
    replaced = [update(valid_to=str(later - timedelta(days=1))),
                rule(regular_rule_id="weekly-v2", valid_from=str(later), starts_time=new_clock,
                     weekdays=[(DAY + timedelta(days=day_offset)).isoweekday()])]
    change = validate(client, import_records(client, SHOW_KIND, replaced), expected=expected)
    errors = [error["code"] for row in change["changes"] for error in row["validation"]["errors"]]
    assert errors == (["session_slot_reissued"] if expected == "draft" else [])
    kept = [update(valid_from=str(later)),
            rule(regular_rule_id="weekly-past", valid_to=str(later - timedelta(days=1)))]
    validate(client, import_records(client, SHOW_KIND, kept))


def test_eligibility_calendar_and_multiple_clocks(db_session, planning_catalog, weekly):
    second = planning_catalog.add(m.RegularShowSession, regular_rule_id="late", source_id="planning-fixture", program_id="show1",
                                  starts_time=time(20), valid_from=DAY, season_start_md="11-01", season_end_md="02-28")
    def starts():
        return [row["starts_at"][11:16] for row in sessions_on(Facts(load_facts(db_session)), "show1", DAY)[0]]
    assert starts() == ["18:30", "20:00"]
    weekly.planning_status = "candidate"
    assert starts() == ["20:00"]
    second.season_end_md = "11-01"
    assert starts() == []
    second.season_end_md = "02-28"
    db_session.get(m.Source, "planning-fixture").publish_status = "withdrawn"
    assert starts() == []


def test_confirmed_show_keeps_time_and_reports_change(client, db_session, weekly, planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, SELECTION, evening())
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = candidate(planning_sessions, job.job_id)
    confirm(client, saved)
    url = f"{BASE}/{job.trip_id}/itinerary"
    before = client.get(url, headers=OWNER).json()
    show = next(row for row in before["day"] if row["kind"] == "session")
    assert all(row["reason"] != "regular_show_schedule_changed" for row in before["affected"])
    weekly.starts_time = time(19)
    db_session.flush()
    after = client.get(url, headers=OWNER).json()
    assert next(row for row in after["day"] if row["kind"] == "session") == show
    assert {"activity_id": show["activity_id"], "reason": "regular_show_schedule_changed"} in after["affected"]


def test_stage_only_venue_respects_park_closure(db_session, planning_catalog, weekly):
    db_session.get(m.Program, "show1").place_id = None
    weekly.stage_place_id = "stage1"
    snapshot = prepared(db_session, SELECTION, evening())
    result, checked = run(snapshot)
    assert checked["confirmable"]
    show = next(row for row in result.schedule if snapshot["activity_details"][row.activity_id].get("session_id"))
    assert snapshot["activity_details"][show.activity_id]["parent_place_id"] == "park"
    planning_catalog.opening("park", identity="stage-only-closed").business_status = "closed"
    assert repo.sessions_for_date(db_session, "show1", DAY)["availability"] == "park_closed"
    assert prepared(db_session, SELECTION, evening())["business_result"] == "proven_conflict"


def test_matching_sources_merge_and_preserve_stage_slots(db_session, planning_catalog, weekly):
    weekly.stage_place_id = "stage1"
    planning_catalog.add(m.Source, source_id="second", name="Other fixture", source_type="fixture")
    for source, stage in [("second", "stage1"), ("second", "stage2"), ("planning-fixture", "stage2")]:
        planning_catalog.add(m.RegularShowSession, regular_rule_id=f"{source}:{stage}", source_id=source,
                             program_id="show1", starts_time=time(18, 30), stage_place_id=stage, valid_from=DAY)
    rows = repo.sessions_for_date(db_session, "show1", DAY)["items"]
    assert len(rows) == 2 and {row["stage_place_id"] for row in rows} == {"stage1", "stage2"}
    assert all(len(row["sources"]) == 2 for row in rows)


def test_withdrawn_booked_session_is_not_substituted(db_session, planning_catalog, weekly):
    booked = planning_catalog.show_session("show1", "17:00", "17:30")
    commitment = {"kind": "booked_session", "date": str(DAY), "item_id": "program:show1", "session_id": booked.session_id}
    first = trip_prepared(db_session, SELECTION, evening(), commitments=[commitment])
    result, checked = run(first)
    assert checked["confirmable"] and any(first["activity_details"][row.activity_id].get("session_id") == booked.session_id
                                        for row in result.schedule)
    booked.publish_status = "withdrawn"
    assert repo.sessions_for_date(db_session, "show1", DAY)["items"][0]["schedule_basis"] == "regular"
    unavailable = trip_prepared(db_session, SELECTION, evening(), commitments=[commitment])
    assert unavailable["business_result"] == "need_facts"
    assert unavailable["opening_issues"][0]["days"][0]["session_id"] == booked.session_id


def test_changed_regular_before_confirmation_requires_new_candidate(client, db_session, weekly, planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, SELECTION, evening())
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = candidate(planning_sessions, job.job_id)
    weekly.admission_time = time(18, 10)
    db_session.flush()
    error = confirm(client, saved, status=409)
    assert "facts_changed" in str(error)


def test_registered_duration_is_not_described_as_published_times(client, db_session, planning_catalog, maintainer):
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "park"))
    planning_catalog.add(m.RegularOpeningRule, regular_rule_id="park-evening", place_id="park", valid_from=DAY,
                         opens_time=time(9), closes_time=time(22))
    daily = db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == "show1"))
    previous = DAY - timedelta(days=1)
    daily.business_date, daily.starts_at, daily.ends_at = previous, at("10:00", previous), at("10:30", previous)
    publish(client, validate(client, import_records(client, SHOW_KIND, {
        "format": "review-bundle/v2", "records": [rule(regular_rule_id="timed", duration_min=15)]})))
    snapshot = prepared(db_session, SELECTION, evening())
    result, checked = run(snapshot)
    assert checked == {"confirmable": True, "issues": []}
    day = candidate_days(snapshot, result.schedule)[0]
    show = next(row for row in day["activities"] if row["kind"] == "session")
    assert show["end"] - show["start"] == 15 and show["schedule_basis"] == "regular"
    assert show["visit_duration"]["basis"] == "session"
    assert show["visit_duration"]["explanation"] == "按常规场次登记的时长计算，时长仅供参考，出发前核实。"
    assert "公布" not in show["visit_duration"]["explanation"]
