from collections import Counter
from datetime import date, time
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from bianliang.content import models as m
from bianliang.content.maintenance.imports import parse_file
from bianliang.content.maintenance.records import record_schema
from bianliang.content.opening import REGULAR_KIND, REGULAR_NOTE, effective_opening_rules
from bianliang.jobs import schemas as job_schemas, service as jobs
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planning.facts import load_facts
from bianliang.planning.models import CandidatePlan
from bianliang.planning.transfers import FixtureTransferProvider
from bianliang.planning.visit_durations import model_requests
from bianliang.workspace.models import FactGap
from tests.itinerary_helpers import OWNER_REF, confirm
from tests.maintenance_helpers import fact, import_records, maintainer, publish, validate
from tests.planning_helpers import PlanningCatalog, document, enqueue, entries, worker
from tests.test_workspace import OWNER


PATCHES = Path(__file__).resolve().parents[2] / "data/v2-patches"
BUNDLE = PATCHES / "20261118-regular-hours"
SATURDAY = date(2026, 12, 5)
MONDAY = date(2026, 12, 7)
VISITS = {"pl_wb_000001": "清明上河园", "pl_wb_000003": "开封府", "pl_wb_000013": "鼓楼夜市"}


def read_records(directory, kind):
    return [row.get("payload", row) for _, row in parse_file((directory / f"{kind}.json").read_bytes(), kind)]


def regular(identity="regular-first", **overrides):
    return {"regular_rule_id": identity, "place_id": "park", "valid_from": "2026-11-18",
            "weekdays": list(range(1, 8)), "opens_time": "08:00", "closes_time": "20:00", **overrides}


def test_bundle_matches_reviewed_locations_and_is_reproducible(tmp_path):
    rebuilt = tmp_path / "rules.json"
    subprocess.run([sys.executable, str(BUNDLE / "build.py"), "--output", str(rebuilt)], check=True)
    assert rebuilt.read_bytes() == (BUNDLE / f"{REGULAR_KIND}.json").read_bytes()
    d1, d2 = [PATCHES / name for name in ("20261119-city-week", "20261119-city-week-d2")]
    destinations = {row["place_id"] for row in read_records(d1, "opening_rule")}
    vendors = {row["place_id"] for row in read_records(d1, "vendor")}
    source_ids = {row["source_id"] for directory in (d1, d2) for row in read_records(directory, "source")}
    rows = read_records(BUNDLE, REGULAR_KIND)
    assert (len(destinations), len(vendors), len(rows)) == (20, 26, 51)
    assert len({row["regular_rule_id"] for row in rows}) == len(rows)
    coverage = Counter(row["place_id"] for row in rows if row["valid_from"] == "2026-11-18")
    assert coverage == Counter({**dict.fromkeys(destinations | vendors, 1), "pl_wb_000012": 4})
    for row in rows:
        record_schema(REGULAR_KIND).model_validate(row)
        assert row["source_ids"] and row["raw_text"] and row["valid_to"] is None
        assert row["validation_status"] == "unverified" and row["planning_status"] == "reference"
        if row["place_id"] in coverage:
            assert set(row["source_ids"]) <= source_ids
        else:
            assert row["valid_from"] == "2026-10-31" and "依据既有逐日记录归纳" in row["raw_text"]
    yanqing = next(iter(effective_opening_rules("pl_wb_000012", SATURDAY, [], rows)))
    assert (yanqing["opens_at"].time(), yanqing["closes_at"].time(), yanqing["last_entry_at"].time()) == (
        time(8, 30), time(17, 30), time(17, 15))
    for location in ("pl_wb_000015", "place_shudianjie_night_market"):
        rule, = effective_opening_rules(location, SATURDAY, [], rows)
        assert rule["closes_at"].isoformat() == "2026-12-06T02:00:00+08:00"


@pytest.mark.parametrize("business_status", ["active", "closed"])
def test_dated_rule_overrides_regular_even_when_closed(business_status):
    base = {"rule_id": "exception", "place_id": "park", "business_date": str(SATURDAY),
            "opens_at": "2026-12-05T11:00:00+08:00", "business_status": business_status}
    chosen, = effective_opening_rules("park", SATURDAY, [base], [regular()])
    assert (chosen["basis"], chosen["rule_ids"], chosen["closed"]) == ("dated", ["exception"], business_status == "closed")


@pytest.mark.parametrize(("day", "matches"), [
    (date(2026, 11, 28), False), (date(2026, 11, 30), False),
    (date(2026, 12, 5), True), (date(2026, 12, 6), False),
    (date(2027, 2, 27), True), (date(2027, 3, 6), False),
])
def test_season_wrap_weekday_and_inclusive_validity(day, matches):
    rule = regular(weekdays=[6], valid_from="2026-12-05", valid_to="2027-02-27",
                   season_start_md="12-01", season_end_md="02-29")
    assert bool(effective_opening_rules("park", day, [], [rule])) is matches
    leap_day = date(2028, 2, 29)
    assert effective_opening_rules("park", leap_day, [], [{**rule, "valid_to": None, "weekdays": [2]}])
    assert not effective_opening_rules("park", date(2028, 3, 7), [], [{**rule, "valid_to": None, "weekdays": [2]}])


def test_overlap_uses_intersection_and_records_each_contributor():
    later = regular("later", opens_time="10:00", closes_time="18:00", last_entry_time="17:00")
    first = regular(last_entry_time="16:00")
    rule, = effective_opening_rules("park", SATURDAY, [], [first, later])
    assert rule["basis"] == "regular" and rule["rule_ids"] == ["later", "regular-first"]
    assert (rule["opens_at"].hour, rule["closes_at"].hour, rule["last_entry_at"].hour) == (10, 18, 16)
    assert "保守" in rule["planning_note"]
    rule, = effective_opening_rules("park", SATURDAY, [], [first, {**later, "closed": True}])
    assert rule["closed"] and rule["opens_at"] is None
    assert not effective_opening_rules("other", SATURDAY, [], [first])


def test_regular_overnight_preserves_next_day_last_entry():
    rule, = effective_opening_rules("park", SATURDAY, [], [regular(
        opens_time="18:30", closes_time="02:00", closes_next_day=True,
        last_entry_time="01:00", last_entry_next_day=True)])
    assert rule["closes_at"].isoformat() == "2026-12-06T02:00:00+08:00"
    assert rule["last_entry_at"].isoformat() == "2026-12-06T01:00:00+08:00"


def day_document(day, places):
    point = {"label": "开封北站", "lat": 34.839203, "lon": 114.261641, "coordinate_system": "gcj02",
             "source": "amap_poi", "poi_id": "B017A0N31O"}
    return document(dates={"start_date": str(day), "end_date": str(day)}, start_point=point, end_point=point,
                    transport_modes=["taxi", "walk"], day_windows={"default": {"start": "09:00", "end": "21:30"}, "overrides": {}},
                    visit_durations={f"place:{identity}": {"minutes": 60} for identity in places})


def run_plan(db_session, selections, requirements):
    job = enqueue(db_session, selections, requirements)
    db_session.commit()
    sessions = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False, join_transaction_mode="create_savepoint")
    assert worker(sessions, provider=FixtureTransferProvider(default_minutes=15)).run_once()
    return job, db_session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))


def test_regular_hours_keep_estimated_stay_for_basket_visits(client, db_session, maintainer):
    seed = PlanningCatalog(db_session)
    seed.place("park")
    seed.place("restaurant", kind="restaurant", catalog=False)
    seed.vendor("lunch", "restaurant", meals=["lunch"])
    rows = [fact(**regular(f"regular-{place_id}", place_id=place_id)) for place_id in ("park", "restaurant")]
    publish(client, validate(client, import_records(client, REGULAR_KIND, rows)))
    requirements = day_document(SATURDAY, [])
    selections = [("place:park", "must"), ("vendor:lunch", "must")]
    requests = model_requests(entries(db_session, selections), requirements, load_facts(db_session), "fixture")
    assert requests["park"][1]["opening_windows_minutes"] == [(480, 1200)]
    _, candidate = run_plan(db_session, selections, requirements)

    assert candidate is not None and candidate.status == "confirmable"
    activities = {activity["item_id"]: activity for activity in candidate.day["activities"]}
    assert {item_id: activity["visit_duration"]["basis"] for item_id, activity in activities.items()} == {
        "place:park": "type_default", "vendor:lunch": "meal_default",
    }
    assert all(any(ref.get("object_type") == REGULAR_KIND for ref in activity["evidence"])
               for activity in activities.values())
    assert {"code": "regular_opening_hours", "detail": REGULAR_NOTE} in candidate.assumptions
    confirm(client, candidate)


@pytest.mark.parametrize("changed", [None, "revision", "dated_override"])
def test_december_candidate_and_confirmation_recheck(client, db_session, maintainer, changed):
    seed = PlanningCatalog(db_session)
    vendor_place = "pl_wb_vendor_000008"
    for place_id, name in VISITS.items():
        seed.place(place_id).name = name
        db_session.get(m.CatalogItem, f"place:{place_id}").title = name
    seed.place(vendor_place, kind="restaurant", catalog=False).name = "兴盛德花生老店（中山路店）"
    seed.vendor("zhongshan", vendor_place, meals=["lunch"])
    seed.food("food_wb_000001", ["zhongshan"])
    raw = [row for row in read_records(BUNDLE, REGULAR_KIND) if row["place_id"] in (VISITS.keys() | {vendor_place})]
    rows = [{**row, "source_ids": ["planning-fixture"]} for row in raw]
    publish(client, validate(client, import_records(client, REGULAR_KIND, rows)))
    requirements = day_document(SATURDAY, VISITS)
    requirements["meal_authorizations"] = {"state": "value", "strength": None, "value": {
        "meals": [{"date": str(SATURDAY), "meal": "lunch", "window": {"start": "11:30", "end": "13:30"}, "stay_min": 45}],
        "snack_substitutions": []}}
    job, candidate = run_plan(db_session, [(f"place:{place_id}", "must") for place_id in VISITS], requirements)
    assert candidate is not None and candidate.status == "confirmable"
    activities = candidate.day["activities"]
    assert {row["title"] for row in activities} == set(VISITS.values()) | {"兴盛德花生老店（中山路店）"}
    meal, = [row for row in activities if row["kind"] == "meal"]
    assert meal["selected_vendor"]["vendor_id"] == "zhongshan" and 690 <= meal["start"] < meal["end"] <= 810
    for activity in activities:
        assert any(line.get("object_type") == REGULAR_KIND and line["revision"] == 1 for line in activity["evidence"])
        assert any(line.get("source_id") == "planning-fixture" for line in activity["evidence"])
    assert {"code": "regular_opening_hours", "detail": REGULAR_NOTE} in candidate.assumptions
    frozen = db_session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
    assert len(frozen["facts"][REGULAR_KIND]) == 4
    if changed == "revision":
        row = rows[0]
        publish(client, validate(client, import_records(client, REGULAR_KIND, [
            {"payload": {**row, "planning_note": "时间运营说明修订"}, "operation": "update", "base_revision": 1}])))
    if changed == "dated_override":
        publish(client, validate(client, import_records(client, "opening_rule", [fact(
            rule_id="closed-exception", place_id=rows[0]["place_id"], business_date=str(SATURDAY), business_status="closed")])))
    if changed:
        assert confirm(client, candidate, status=409)["detail"] == "facts_changed"
    else:
        result = confirm(client, candidate)
        assert any(ref["type"] == REGULAR_KIND for ref in result["itinerary_version"]["fact_refs"])
        assert any(row["code"] == "regular_opening_hours" for row in result["itinerary_version"]["content"]["assumptions"])
        revise = job_schemas.CreateJob(kind="replan", idempotency_key=uuid4().hex, scope={
            "dates": [str(SATURDAY)], "anchor": {"time": "10:00", **requirements["start_point"]["value"]},
        })
        replan_job, _ = jobs.create_job(db_session, job.trip_id, OWNER_REF, revise, today=SATURDAY)
        db_session.commit()
        sessions = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False, join_transaction_mode="create_savepoint")
        assert worker(sessions, provider=FixtureTransferProvider(default_minutes=15)).run_once(job_id=replan_job.job_id)
        replanned = db_session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == replan_job.job_id))
        assert replanned is not None and replanned.status == "confirmable"
        assert all(row["start"] >= 600 and any(ref.get("object_type") == REGULAR_KIND for ref in row["evidence"])
                   for row in replanned.day["activities"])
        assert any(row["code"] == "regular_opening_hours" for row in replanned.assumptions)


def test_weekly_closure_and_publication_recheck(client, db_session, maintainer):
    seed = PlanningCatalog(db_session)
    seed.place("park")
    seed.place("museum")
    seed.opening("park", day=MONDAY)
    selections = [("place:park", "must"), ("place:museum", "want")]
    doc = day_document(MONDAY, ["park", "museum"])
    job, _ = run_plan(db_session, selections, doc)
    closure = fact(**regular("museum-monday", place_id="museum", weekdays=[1], closed=True,
                             opens_time=None, closes_time=None))
    holiday = fact(**regular("museum-other", place_id="museum", weekdays=list(range(2, 8))))
    result = publish(client, validate(client, import_records(client, REGULAR_KIND, [closure, holiday])))
    assert result["gap_recheck"] == {"checked": 1, "resolved": 1}
    gap = db_session.scalar(select(FactGap).where(FactGap.job_ref == str(job.job_id),
                                                  FactGap.field == "opening_rules", FactGap.object_id == "museum"))
    assert gap.status == "resolved" and not gap.resolution["available"]
    assert gap.resolution["reasons"] == ["place_closed"]
    detail = client.get(f"/api/v2/catalog/place:museum?date={MONDAY}", headers=OWNER).json()["opening"]
    closed, = detail["items"]
    assert closed["closed"] and closed["basis"] == "regular" and closed["rule_ids"] == ["museum-monday"]
    assert closed["sources"][0]["source_id"] == "planning-fixture"
    second_job, candidate = run_plan(db_session, selections, doc)
    assert {row["title"] for row in candidate.day["activities"]} == {"park"}
    frozen = db_session.get(PlanningInputSnapshot, second_job.input_snapshot_id).fact_snapshot
    assert not any(row.get("item_id") == "place:museum" for row in frozen["gaps"])
    assert frozen["outcomes"]["place:museum"]["status"] == "outside_opening_hours"
    updated = {**closure, "closed": False, "opens_time": "09:00", "closes_time": "18:00"}
    result = publish(client, validate(client, import_records(client, REGULAR_KIND, [
        {"payload": updated, "operation": "update", "base_revision": 1}])))
    assert result["gap_recheck"] == {"checked": 0, "resolved": 0}
    _, reopened = run_plan(db_session, selections, doc)
    assert {row["title"] for row in reopened.day["activities"]} == {"park", "museum"}


def test_maintenance_rejects_invalid_regular_hours(client, db_session, maintainer):
    seed = PlanningCatalog(db_session)
    seed.place("park")
    seed.opening("park", day=SATURDAY)
    invalid = fact(**regular(weekdays=[0, 8], opens_time="20:00", closes_time="02:00",
                             season_start_md="02-30"))
    result = validate(client, import_records(client, REGULAR_KIND, [invalid]), expected="draft")
    assert {error["code"] for error in result["errors"]} == {
        "invalid_weekdays", "end_must_follow_start", "season_bounds_required", "invalid_month_day"}
