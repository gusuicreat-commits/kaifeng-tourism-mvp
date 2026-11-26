from datetime import date, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select

from bianliang.content import models as m
from bianliang.content.maintenance.records import snapshot
from bianliang.jobs.models import PlanningJob
from bianliang.planning.gap_recheck import recheck_gaps
from bianliang.workspace.fact_gaps import record_gap
from bianliang.workspace.models import FactGap
from tests.maintenance_helpers import fact, import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, PlanningCatalog, document, enqueue, worker
from tests.test_workspace import OWNER

TARGET = date(2026, 11, 20)


def need_facts(sessions, shows=("show1",), *, opening=True):
    with sessions.begin() as session:
        if opening:
            PlanningCatalog(session).opening("park", day=TARGET)
        selections = [("place:park", "must")] + [("program:" + show, "must") for show in shows]
        job = enqueue(session, selections, document(dates={"start_date": str(TARGET), "end_date": str(TARGET)}))
    assert worker(sessions).run_once()
    with sessions() as session:
        assert session.get(PlanningJob, job.job_id).business_result == "need_facts"
    return job


def new_session(show="show1", *, day=TARGET, end="10:30"):
    return fact(session_id=f"new:{show}:{day}", program_id=show, stage_place_id="stage1",
                business_date=str(day), starts_at=f"{day}T10:00:00+08:00",
                ends_at=f"{day}T{end}:00+08:00" if end else None)


def trip_view(client, trip_id):
    response = client.get(f"/api/v2/trips/{trip_id}", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def test_publishing_dated_session_resolves_gap_and_ready_without_starting_job(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions)
    before = trip_view(client, original.trip_id)["facts_resume"]
    assert before == {"state": "none", "resolved": 0, "open_blocking": 1, "job_id": str(original.job_id)}
    published = publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    assert published["gap_recheck"] == {"checked": 1, "resolved": 1}
    view = trip_view(client, original.trip_id)
    assert view["facts_resume"] == {"state": "ready", "resolved": 1, "open_blocking": 0, "job_id": str(original.job_id)}
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 1
    gap = db_session.scalar(select(FactGap).where(FactGap.job_ref == str(original.job_id)))
    assert gap.status == "resolved" and gap.resolution["change_set_id"] == published["change_set_id"]
    assert any(row["object_type"] == "show_session" and row["revision"] == 1 for row in gap.resolution["objects"])


def test_session_without_end_resolves_gap_and_preserves_missing_fact(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions)
    incomplete = publish(client, validate(client, import_records(client, "show_session", [new_session(end=None)])))
    assert incomplete["gap_recheck"] == {"checked": 1, "resolved": 1}
    gap = db_session.scalar(select(FactGap).where(FactGap.job_ref == str(original.job_id)))
    assert gap.status == "resolved" and gap.resolution["change_set_id"] == incomplete["change_set_id"]
    row = db_session.get(m.ShowSession, new_session()["session_id"])
    assert row.ends_at is None
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 1
    assert trip_view(client, original.trip_id)["facts_resume"]["state"] == "ready"


def test_only_relevant_date_is_rechecked_and_partial_completion_is_reported(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions, ("show1", "show2"))
    wrong_date = publish(client, validate(client, import_records(client, "show_session", [new_session(day=date(2026, 11, 21))])))
    assert wrong_date["gap_recheck"] == {"checked": 0, "resolved": 0}
    assert all(gap.resolution is None for gap in db_session.scalars(select(FactGap)))
    publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    assert trip_view(client, original.trip_id)["facts_resume"] == {
        "state": "partial", "resolved": 1, "open_blocking": 1, "job_id": str(original.job_id)}
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 1


def test_opening_rules_use_the_same_s5_window_and_source_check(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions, (), opening=False)
    rule = fact(rule_id="new-rule", place_id="park", business_date=str(TARGET),
                opens_at=f"{TARGET}T08:00:00+08:00", closes_at=None)
    assert publish(client, validate(client, import_records(client, "opening_rule", [rule])))["gap_recheck"]["resolved"] == 0
    gap = db_session.scalar(select(FactGap).where(FactGap.field == "opening_rules"))
    assert gap.status == "open" and gap.resolution["reasons"]
    row = db_session.get(m.OpeningRule, "new-rule")
    update = {**snapshot(row), "closes_at": f"{TARGET}T20:00:00+08:00", "operation": "update", "base_revision": 1}
    assert publish(client, validate(client, import_records(client, "opening_rule", [update])))["gap_recheck"]["resolved"] == 1
    assert trip_view(client, original.trip_id)["facts_resume"]["state"] == "ready"
    detail = client.get(f"/api/v2/catalog/place:park?date={TARGET}").json()
    assert detail["opening"]["items"][0]["sources"][0]["source_id"] == "planning-fixture"


def test_another_supplier_cannot_resolve_a_named_shops_hours_on_recheck(planning_sessions, db_session):
    with planning_sessions.begin() as session:
        session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant1"))
        job = enqueue(session, [("food:cake", "must")])
    assert worker(planning_sessions).run_once()
    assert db_session.get(PlanningJob, job.job_id).business_result == "feasible"
    gap = db_session.scalar(select(FactGap).where(FactGap.job_ref == str(job.job_id),
                                                  FactGap.field == "opening_rules", FactGap.object_id == "vendor1"))
    assert gap.requirement == "advisory" and gap.target_date == DAY
    vendor = db_session.get(m.Vendor, "vendor1")
    event = {"object_type": "vendor", "object_id": "vendor1", "revision": vendor.revision, "after": snapshot(vendor)}
    publication = uuid4()
    # Replaying this publication also corrects a previous, overly broad match to the dish.
    gap.status, gap.resolution = "resolved", {"change_set_id": str(publication)}
    db_session.flush()
    assert recheck_gaps(db_session, [event], change_set_id=publication) == {"checked": 1, "resolved": 0}
    assert gap.status == "open" and gap.resolution["reasons"] == ["vendor_dated_rule_missing"]


def test_supply_publication_resolves_food_gap(client, planning_sessions, maintainer, db_session):
    with planning_sessions.begin() as session:
        session.execute(delete(m.FoodSupply))
        job = enqueue(session, [("food:cake", "must")])
    assert worker(planning_sessions).run_once()
    assert trip_view(client, job.trip_id)["facts_resume"]["open_blocking"] == 1
    publish(client, validate(client, import_records(client, "food_supply", [fact(supply_id="new-supply", food_id="cake", vendor_id="vendor1")])))
    assert trip_view(client, job.trip_id)["facts_resume"]["state"] == "ready"


def test_unknown_price_stays_missing_and_price_with_source_can_resolve(client, planning_sessions, maintainer, db_session):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
        gap = record_gap(session, job.trip_id, object_type="place", object_id="park", field="price",
                         reason="price_unknown", requirement="blocking", target_date=TARGET)
    price = fact(price_rule_id="new-price", object_type="place", object_id="park", amount_minor=None, currency="CNY", unit="person")
    publish(client, validate(client, import_records(client, "price_rule", [price])))
    assert db_session.get(FactGap, gap.gap_id).status == "open"
    update = {**snapshot(db_session.get(m.PriceRule, "new-price")), "amount_minor": 2000, "operation": "update", "base_revision": 1}
    publish(client, validate(client, import_records(client, "price_rule", [update])))
    assert db_session.get(FactGap, gap.gap_id).status == "resolved"


@pytest.mark.parametrize("source_change", [{"is_demo": True}, {"effective_to": "2026-11-19T23:59:00+08:00"}])
def test_fact_source_must_be_usable_not_just_exist(client, planning_sessions, maintainer, db_session, source_change):
    original = need_facts(planning_sessions)
    source = db_session.get(m.Source, "planning-fixture")
    for field, value in source_change.items():
        if field == "effective_to":
            value = datetime.fromisoformat(value)
        setattr(source, field, value)
    db_session.commit()
    result = publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    assert result["gap_recheck"]["resolved"] == 0
    assert trip_view(client, original.trip_id)["facts_resume"]["state"] == "none"
