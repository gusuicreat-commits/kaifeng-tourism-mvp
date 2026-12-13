from copy import deepcopy
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from bianliang.content import models as content
from bianliang.itinerary.confirmation import confirm
from bianliang.itinerary.errors import ItineraryError
from bianliang.itinerary.models import ItineraryVersion, ProgressEvent
from bianliang.jobs import schemas, service as jobs
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planner.capabilities import capabilities
from bianliang.planner.solver import solve
from bianliang.planning.models import CandidatePlan, ConflictReport
from bianliang.planning.replan import check_preserved, review_schedule
from bianliang.planning.review import review
from bianliang.requirements import service as requirements
from bianliang.requirements.models import RequirementRevision
from bianliang.workflow.models import ChangeProposal
from bianliang.workspace import lodging
from bianliang.workspace.lodging_schemas import OvernightWrite, CommitmentWrite
from bianliang.workspace.models import BasketItem, InterestSnapshot, Trip
from bianliang.workspace.service import put_item
from bianliang.workspace.schemas import BasketItemWrite
from tests.assistant_helpers import req, send
from tests.itinerary_helpers import frozen_body, lifecycle, post_event
from tests.planning_helpers import DAY, at, document, enqueue, lunch, worker
from tests.s3_helpers import change
from tests.test_workspace import OWNER

OWNER_REF = OWNER["X-BL-Owner"]
BASE = "/api/v2/trips"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch, db_session, planning_catalog):
    db_session.commit()
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: DAY)


def job_result(sessions, job):
    with sessions() as session:
        row = session.get(PlanningJob, job.job_id)
        return jobs.job_view(session, row).model_dump(mode="json")


def saved_candidate(sessions, job):
    with sessions() as session:
        return session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))


def frozen(sessions, job_id):
    with sessions() as session:
        return session.get(PlanningInputSnapshot, session.get(PlanningJob, job_id).input_snapshot_id).fact_snapshot


def candidate_ids(sessions, job, item_id):
    return [row["activity_id"] for row in frozen(sessions, job.job_id)["planner_input"]["activities"] if row["item_id"] == item_id]


def formal(sessions, selections=None, doc=None, *, nights=0, commitments=()):
    with sessions.begin() as session:
        job = enqueue(session, selections or [("place:park", "must"), ("vendor:vendor1", "must")], doc or document())
        trip = session.get(Trip, job.trip_id)
        for index in range(nights):
            lodging.put_overnight(session, trip.trip_id, OWNER_REF, DAY + timedelta(days=index), OvernightWrite(
                expected_lodging_revision=trip.lodging_revision, kind="user_booked",
                place={"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"},
                quote={"amount_minor": 10000, "known": True}, provenance={"channel": "card"}))
        for item_id, day in commitments:
            lodging.put_commitment(session, trip.trip_id, OWNER_REF, uuid4(), CommitmentWrite(
                expected_lodging_revision=trip.lodging_revision, kind="booked_activity", item_id=item_id,
                date=day, provenance={"channel": "card"}))
        if nights or commitments:
            job, _ = jobs.create_job(session, trip.trip_id, OWNER_REF, schemas.CreateJob(kind="initial", idempotency_key=uuid4().hex))
    assert worker(sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(sessions, job)
    assert candidate and candidate.status == "confirmable", job_result(sessions, job)
    with sessions() as session:
        result, _ = confirm(session, candidate.trip_id, OWNER_REF, frozen_body(session, candidate))
    return candidate, result.itinerary_version


def replan(sessions, trip_id, dates=None, *, anchor="13:00", location=None, kind="replan"):
    scope = {"dates": dates or [str(DAY)]}
    if anchor:
        scope["anchor"] = {"time": anchor, **(location or {"place_id": "park"})}
    with sessions.begin() as session:
        return jobs.create_job(session, trip_id, OWNER_REF, schemas.CreateJob(
            kind=kind, idempotency_key=uuid4().hex, scope=scope))[0]


def proposal_body(proposal, **kwargs):
    versions = proposal.expected_versions
    return {"idempotency_key": uuid4().hex, "expected_basket_revision": versions["basket_revision"],
            "expected_interest_snapshot_id": versions["interest_snapshot_id"],
            "expected_requirement_revision": versions["requirement_revision"], **kwargs}


def accept(client, proposal, *, body=None, status=200, **kwargs):
    result = client.post(f"{BASE}/{proposal.trip_id}/proposals/{proposal.proposal_id}/confirm", headers=OWNER,
                         json=body or proposal_body(proposal, **kwargs))
    assert result.status_code == status, result.text
    return result.json()


def conflict(sessions, *, budget=None, unconfirmed_edit=False):
    doc = document(day_windows={"default": {"start": "09:00", "end": "17:00"}, "overrides": {}},
        visit_durations={"place:park": {"minutes": 300}, "place:otherpark": {"minutes": 240}})
    if budget:
        doc["budget"] = budget
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "must")], doc)
        if unconfirmed_edit:
            trip = session.get(Trip, job.trip_id)
            put_item(session, trip.trip_id, OWNER_REF, "vendor:vendor1", BasketItemWrite(
                expected_revision=trip.basket_revision, priority="want"))
    worker(sessions).run_once(job_id=job.job_id)
    with sessions() as session:
        report = session.scalar(select(ConflictReport).where(ConflictReport.job_id == job.job_id))
        assert report, job_result(sessions, job)
        proposals = list(session.scalars(select(ChangeProposal).where(ChangeProposal.conflict_report_id == report.report_id)
                                       .order_by(ChangeProposal.created_at, ChangeProposal.proposal_id)))
        return job, report, proposals


def test_scope_requires_formal_version_and_today_anchor(client, planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    path = f"{BASE}/{job.trip_id}/planning-jobs"
    result = client.post(path, headers=OWNER, json={"kind": "replan", "scope": {"dates": [str(DAY)]}, "idempotency_key": "none"})
    assert result.status_code == 422 and result.json()["detail"] == "no_itinerary"
    _, version = formal(planning_sessions)
    result = client.post(f"{BASE}/{version.trip_id}/planning-jobs", headers=OWNER,
        json={"kind": "replan", "scope": {"dates": [str(DAY)]}, "idempotency_key": "anchor"})
    assert result.status_code == 422 and result.json()["detail"] == "anchor_required" and result.json()["fields"]


@pytest.mark.parametrize("dates", [["2026-11-16"], ["2026-11-20"], [str(DAY), str(DAY)]])
def test_scope_rejects_past_outside_and_duplicate_dates(client, planning_sessions, dates):
    candidate, _ = formal(planning_sessions)
    result = client.post(f"{BASE}/{candidate.trip_id}/planning-jobs", headers=OWNER,
        json={"kind": "replan", "scope": {"dates": dates, "anchor": {"time": "12:00", "place_id": "park"}}, "idempotency_key": "invalid"})
    assert result.status_code == 422


def test_late_anchor_preserves_completed_and_confirmed_history(client, planning_sessions):
    candidate, old = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    park = next(row for row in candidate.day["activities"] if row["item_id"] == "place:park")
    post_event(client, candidate, park["activity_id"], "completed")
    job = replan(planning_sessions, candidate.trip_id)
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert park["start"] > 540
    assert next(row for row in saved.day["activities"] if row["activity_id"] == park["activity_id"]) == {
        **park, "start": 540, "end": 540,
    }
    assert all(row["start"] >= 780 for row in saved.day["activities"] if row["activity_id"] != park["activity_id"])
    with planning_sessions() as session:
        result, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))
        assert result.itinerary_version.version_no == 2
        assert session.get(Trip, saved.trip_id).progress_version == 1
        assert session.scalar(select(func.count()).select_from(ProgressEvent)) == 1
        assert session.get(ItineraryVersion, old.itinerary_version_id).content == old.content


def test_skipped_must_gets_new_instance_and_old_event_is_retained(client, planning_sessions):
    candidate, _ = formal(planning_sessions, [("place:park", "must")])
    lifecycle(client, candidate.trip_id, "start")
    original = candidate.day["activities"][0]
    post_event(client, candidate, original["activity_id"], "skipped")
    job = replan(planning_sessions, candidate.trip_id)
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert {row["activity_id"] for row in saved.day["activities"]} == {original["activity_id"], original["activity_id"] + "#r1"}
    assert next(row for row in saved.day["activities"] if row["activity_id"] == original["activity_id"]) == original
    with planning_sessions() as session:
        result, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))
        assert session.scalar(select(ProgressEvent.activity_id)) == original["activity_id"]
        assert result.itinerary_version.version_no == 2
    view = client.get(f"{BASE}/{candidate.trip_id}/itinerary", headers=OWNER).json()
    skipped = next(row for row in view["day"] if row["activity_id"] == original["activity_id"])
    assert skipped["progress"]["state"] == "skipped"
    assert (skipped["start"], skipped["end"]) == (original["start"], original["end"])


@pytest.mark.parametrize(("corrected_kind", "expected_window"), [("completed", (540, 540)), ("void", None)])
def test_replan_uses_effective_completion_event(client, planning_sessions, corrected_kind, expected_window):
    candidate, _ = formal(planning_sessions, [("place:park", "must")])
    lifecycle(client, candidate.trip_id, "start")
    original = candidate.day["activities"][0]
    completed = post_event(client, candidate, original["activity_id"], "completed", occurred_at=at("08:55").isoformat())
    post_event(client, candidate, original["activity_id"], "correction", version=1, corrects_event_id=completed["event_id"],
               corrected_kind=corrected_kind, occurred_at=at("09:00").isoformat())
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00", location={"place_id": "start"})
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    start, end = expected_window or (original["start"], original["end"])
    assert saved.day["activities"] == [{**original, "start": start, "end": end}]


def test_new_anchor_invalidates_prior_replan_and_its_candidate(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    old = replan(planning_sessions, candidate.trip_id, anchor="12:00")
    worker(planning_sessions).run_once(job_id=old.job_id)
    saved = saved_candidate(planning_sessions, old)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, old)
    new = replan(planning_sessions, candidate.trip_id, anchor="12:30")
    assert new.job_id != old.job_id and not job_result(planning_sessions, old)["is_current_input"]
    result = client.post(f"{BASE}/{candidate.trip_id}/itinerary/confirm", headers=OWNER, json={
        "candidate_id": str(saved.candidate_id), "idempotency_key": "stale", "expected_base_itinerary_version_id": str(
            job_result(planning_sessions, old)["input"]["base_itinerary_version_id"]), "expected_progress_version": 0})
    assert result.status_code == 409


def test_replan_with_basket_dish_served_by_two_vendors(planning_sessions):
    # 12-07: a dish sold by several vendors made every vendor's candidate inherit the confirmed ID (duplicate_identity).
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("food:cake", "must")])
    cake = next(row for row in candidate.day["activities"] if row["item_id"] == "food:cake")
    confirmed_vendor = frozen(planning_sessions, candidate.job_id)["activity_details"][cake["activity_id"]]["vendor_id"]
    job = replan(planning_sessions, candidate.trip_id, anchor="12:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    snapshot = frozen(planning_sessions, job.job_id)
    vendors = {snapshot["activity_details"][row["activity_id"]]["vendor_id"]: row["activity_id"]
               for row in snapshot["planner_input"]["activities"] if row["item_id"] == "food:cake"}
    assert set(vendors) == {"vendor1", "vendor2"}
    assert vendors[confirmed_vendor] == cake["activity_id"]
    assert vendors[({"vendor1", "vendor2"} - {confirmed_vendor}).pop()] != cake["activity_id"]


@pytest.mark.parametrize("case", ["split_opening", "vendor_meals"])
def test_replan_gives_a_confirmed_activity_to_one_candidate_per_day(planning_sessions, planning_catalog, case):
    # A place open in two spans, or a vendor visited as lunch or at any time, has several candidates on one day.
    if case == "split_opening":
        planning_catalog.session.get(content.OpeningRule, f"open:park:{DAY}").closes_at = at("12:00")
        planning_catalog.opening("park", "13:00", "20:00", identity="open:park:afternoon")
        item, selections, doc = "place:park", [("place:park", "must")], document(visit_durations={"place:park": {"minutes": 60}})
    else:
        item, selections = "vendor:vendor1", [("place:park", "must"), ("vendor:vendor1", "must")]
        doc = document(visit_durations={"place:park": {"minutes": 180}}, meal_authorizations=lunch())
    candidate, _ = formal(planning_sessions, selections, doc)
    confirmed = next(row["activity_id"] for row in candidate.day["activities"] if row["item_id"] == item)
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    identities = candidate_ids(planning_sessions, job, item)
    assert len(identities) == 2 and identities.count(confirmed) == 1


def booked_dish(planning_sessions):
    doc = document(visit_durations={"place:park": {"minutes": 180}}, meal_authorizations=lunch(substitute="food:cake"))
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("food:cake", "must")], doc, commitments=[("food:cake", DAY)])
    cake = next(row for row in candidate.day["activities"] if row["item_id"] == "food:cake")
    return candidate, cake, frozen(planning_sessions, candidate.job_id)["activity_details"][cake["activity_id"]]


@pytest.mark.parametrize("anchor", ["before", "after"])
def test_booked_dish_keeps_its_time_and_shop_when_its_meal_is_dropped(planning_sessions, anchor):
    # The booked dish was confirmed as lunch at one shop. Without lunch no candidate is that same activity: the same
    # shop's candidate takes over its ID and every candidate there keeps the booked time. The other shop selling the
    # dish is not the booking (12-08 review), and a booked time already past is a conflict, never a move.
    candidate, cake, vendor = booked_dish(planning_sessions)
    assert vendor["estimated_meal"] == "lunch"
    with planning_sessions.begin() as session:
        trip = session.get(Trip, candidate.trip_id)
        requirements.apply_changes(session, trip, trip.requirement_revision, [change("meal_authorizations", {"meals": []})])
    minute = cake["end"] + 15 if anchor == "after" else 9 * 60
    job = replan(planning_sessions, candidate.trip_id, anchor=f"{minute // 60:02d}:{minute % 60:02d}")
    worker(planning_sessions).run_once(job_id=job.job_id)
    snapshot = frozen(planning_sessions, job.job_id)
    rows = [row for row in snapshot["planner_input"]["activities"] if row["item_id"] == "food:cake"]
    assert {(row["fixed_start"], row["fixed_end"]) for row in rows} == {(cake["start"], cake["end"])}
    assert {snapshot["activity_details"][row["activity_id"]]["vendor_id"] for row in rows} == {vendor["vendor_id"]}
    assert cake["activity_id"] in {row["activity_id"] for row in rows}
    saved = saved_candidate(planning_sessions, job)
    if anchor == "before":
        assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
        kept = next(row for row in saved.days[0]["activities"] if row["item_id"] == "food:cake")
        assert (kept["start"], kept["end"]) == (cake["start"], cake["end"])
    else:
        assert not (saved and saved.status == "confirmable"), job_result(planning_sessions, job)
        with planning_sessions() as session:
            assert session.scalar(select(ConflictReport).where(ConflictReport.job_id == job.job_id))


def test_replan_keeps_a_park_show_with_the_opening_it_was_seen_in(planning_sessions, planning_catalog):
    # 12-08 review: a park open in two spans copies its show into each opening. Both copies matched the confirmed
    # show and the afternoon copy already carried its ID, so the replan failed on a duplicate ID.
    planning_catalog.session.get(content.OpeningRule, f"open:park:{DAY}").closes_at = at("12:00")
    planning_catalog.opening("park", "13:00", "20:00", identity="open:park:afternoon")
    planning_catalog.program("show3", "stage1", "15:00", "15:30")
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("program:show3", "must")],
                          document(visit_durations={"place:park": {"minutes": 60}}))
    show = next(row for row in candidate.day["activities"] if row["item_id"] == "program:show3")
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    copies = {row["parent_activity_id"]: row["activity_id"] for row in frozen(planning_sessions, job.job_id)["planner_input"]["activities"]
              if row["item_id"] == "program:show3"}
    assert len(copies) == 2 and copies[show["parent_activity_id"]] == show["activity_id"]


def booked_vendor_with_renamed_opening(planning_sessions, planning_catalog):
    # A hard diet makes the booked vendor's visit carry a dish. The vendor's opening record is then re-imported under
    # a new ID with the same hours, so no candidate matches the confirmed visit and none inherits its ID.
    planning_catalog.session.get(content.Food, "cake").diet_labels = {"tags": {"peanut_nut": "absent"}}
    planning_catalog.session.flush()
    diet = {"state": "value", "value": [{"text": "no peanut", "excludes": ["peanut_nut"]}], "strength": "hard"}
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("vendor:vendor1", "must")],
                          document(visit_durations={"place:park": {"minutes": 180}}, meal_authorizations=lunch(),
                                   dietary_exclusions=diet),
                          commitments=[("vendor:vendor1", DAY)])
    booked = next(row for row in candidate.day["activities"] if row["item_id"] == "vendor:vendor1")
    assert booked["kind"] == "food"
    planning_catalog.session.delete(planning_catalog.session.get(content.OpeningRule, f"open:restaurant1:{DAY}"))
    planning_catalog.opening("restaurant1", identity="open:restaurant1:reimported")
    return candidate, booked


@pytest.mark.parametrize("anchor", ["before", "after"])
def test_booked_vendor_keeps_its_time_when_no_candidate_inherits_it(planning_sessions, planning_catalog, anchor):
    candidate, booked = booked_vendor_with_renamed_opening(planning_sessions, planning_catalog)
    minute = booked["end"] + 15 if anchor == "after" else 9 * 60
    job = replan(planning_sessions, candidate.trip_id, anchor=f"{minute // 60:02d}:{minute % 60:02d}")
    worker(planning_sessions).run_once(job_id=job.job_id)
    rows = [row for row in frozen(planning_sessions, job.job_id)["planner_input"]["activities"] if row["item_id"] == "vendor:vendor1"]
    assert rows and booked["activity_id"] not in {row["activity_id"] for row in rows}
    assert {(row["fixed_start"], row["fixed_end"]) for row in rows} == {(booked["start"], booked["end"])}
    saved = saved_candidate(planning_sessions, job)
    if anchor == "before":
        assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
        kept = next(row for row in saved.days[0]["activities"] if row["item_id"] == "vendor:vendor1")
        assert (kept["start"], kept["end"]) == (booked["start"], booked["end"])
    else:
        assert not (saved and saved.status == "confirmable"), job_result(planning_sessions, job)
        with planning_sessions() as session:
            assert session.scalar(select(ConflictReport).where(ConflictReport.job_id == job.job_id))


def test_review_rejects_a_replan_that_moves_a_booking(planning_sessions, planning_catalog):
    # Even a candidate that lost the time lock cannot be confirmed with the booking at another start.
    candidate, booked = booked_vendor_with_renamed_opening(planning_sessions, planning_catalog)
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    snapshot = deepcopy(frozen(planning_sessions, job.job_id))
    for row in snapshot["planner_input"]["activities"]:
        row.update(fixed_start=None, fixed_end=None)
    schedule = review_schedule(snapshot, [{key: row[key] for key in ("activity_id", "start", "end", "date", "meal_need_id") if key in row}
                                          for day in saved.days for row in day["activities"]])
    assert "commitment_mismatch" not in {issue["code"] for issue in review(snapshot, schedule)["issues"]}
    booked_ids = {item["activity_id"] for item in snapshot["planner_input"]["activities"] if item["item_id"] == "vendor:vendor1"}
    for shift in ({"end": -15}, {"start": 15, "end": 15}):
        moved = deepcopy(schedule)
        for row in moved:
            if row["activity_id"] in booked_ids:
                row.update({key: row[key] + minutes for key, minutes in shift.items()})
        assert "commitment_mismatch" in {issue["code"] for issue in review(snapshot, moved)["issues"]}, shift


def test_booked_dish_keeps_its_shop_across_two_replans(planning_sessions, planning_catalog):
    # 12-08 review: on a two-day replan the other shop's candidate on the second day also took the booked dish's ID.
    # That candidate left the plan, but its details replaced the booked shop's under that ID, so the next replan read
    # the booking as being at the other shop and dropped the shop it is really at.
    second = DAY + timedelta(days=1)
    planning_catalog.opening("park", day=second)
    planning_catalog.session.delete(planning_catalog.session.get(content.OpeningRule, f"open:restaurant2:{DAY}"))
    planning_catalog.opening("restaurant2", day=second)
    planning_catalog.session.flush()
    doc = document(dates={"start_date": str(DAY), "end_date": str(second)}, day_assignments={"place:park": str(DAY)})
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("food:cake", "must")], doc, nights=1,
                          commitments=[("food:cake", DAY)])
    cake = next(row for day in candidate.days for row in day["activities"] if row["item_id"] == "food:cake")
    assert cake["selected_vendor"]["vendor_id"] == "vendor1"
    for _ in range(2):
        job = replan(planning_sessions, candidate.trip_id, [str(DAY), str(second)], anchor="09:00", location={"place_id": "start"})
        worker(planning_sessions).run_once(job_id=job.job_id)
        saved = saved_candidate(planning_sessions, job)
        assert saved and saved.status == "confirmable", job_result(planning_sessions, job)["business_result"]
        kept = next(row for day in saved.days for row in day["activities"] if row["item_id"] == "food:cake")
        assert (kept["date"], kept["start"], kept["selected_vendor"]["vendor_id"]) == (str(DAY), cake["start"], "vendor1")
        with planning_sessions() as session:
            confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))


def test_a_booked_next_stop_can_still_be_extended(planning_sessions):
    # A longer stay the traveller asks for moves the booked end with it; the start stays where it was booked.
    candidate, _ = formal(planning_sessions, [("vendor:vendor1", "must")],
                          document(meal_authorizations=lunch()), commitments=[("vendor:vendor1", DAY)])
    booked = next(row for row in candidate.day["activities"] if row["item_id"] == "vendor:vendor1")
    with planning_sessions.begin() as session:
        job, _ = jobs.create_job(session, candidate.trip_id, OWNER_REF, schemas.CreateJob(
            kind="replan", idempotency_key=uuid4().hex,
            scope={"dates": [str(DAY)], "anchor": {"time": "09:00", "place_id": "start"},
                   "stay_extensions": [{"activity_id": booked["activity_id"], "minutes": 30, "quote": "多待半小时"}]}))
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    kept = next(row for row in saved.days[0]["activities"] if row["item_id"] == "vendor:vendor1")
    assert (kept["start"], kept["end"]) == (booked["start"], booked["end"] + 30)


def test_review_rejects_a_replan_that_moves_a_booked_dish_to_another_shop(planning_sessions):
    # 12-08 review: with both shops at the booked time, the solver could take the nearer shop while the booking stays
    # at the first one. The final review checks the shop as well as the start.
    candidate, cake, vendor = booked_dish(planning_sessions)
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    snapshot = deepcopy(frozen(planning_sessions, job.job_id))
    schedule = review_schedule(snapshot, [{key: row[key] for key in ("activity_id", "start", "end", "date", "meal_need_id") if key in row}
                                          for day in saved.days for row in day["activities"]])
    assert "commitment_mismatch" not in {issue["code"] for issue in review(snapshot, schedule)["issues"]}
    kept = next(row for row in schedule if snapshot["activity_details"].get(row["activity_id"], {}).get("food_id") == "cake")
    assert snapshot["activity_details"][kept["activity_id"]]["vendor_id"] == vendor["vendor_id"]
    snapshot["activity_details"][kept["activity_id"]]["vendor_id"] = ({"vendor1", "vendor2"} - {vendor["vendor_id"]}).pop()
    assert "commitment_mismatch" in {issue["code"] for issue in review(snapshot, schedule)["issues"]}


@pytest.mark.parametrize("case", ["kept", "moved", "shortened", "same_time_elsewhere"])
def test_booked_show_keeps_the_session_it_was_booked_in(planning_sessions, planning_catalog, case):
    # 12-08 review: a show booked as an activity got a 15:00 session as well. Every session took the booked 10:00 time,
    # the later one then started before its 14:50 admission deadline, and the whole replan failed as invalid input.
    # Sessions keep their own times; when none matches the booked start and end any more the booking is unavailable,
    # never quietly moved or shortened (second 12-08 review).
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("program:show1", "must")], commitments=[("program:show1", DAY)])
    show = next(row for row in candidate.day["activities"] if row["item_id"] == "program:show1")
    assert (show["start"], show["end"]) == (10 * 60, 10 * 60 + 30)
    planning_catalog.show_session("show1", "15:00", "15:30").admission_deadline = at("14:50")
    if case == "moved":
        planning_catalog.session.delete(planning_catalog.session.get(content.ShowSession, f"show:show1:{DAY}:10:00"))
    if case == "shortened":
        planning_catalog.session.get(content.ShowSession, f"show:show1:{DAY}:10:00").ends_at = at("10:20")
    if case == "same_time_elsewhere":
        # Third 12-08 review: another session at the very same times is still not the booked one.
        planning_catalog.show_session("show1", "10:00", "10:30", identity=f"show:show1:{DAY}:10:00:east")
    planning_catalog.session.flush()
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    result = job_result(planning_sessions, job)
    snapshot = frozen(planning_sessions, job.job_id)
    rows = [row for row in snapshot["activities"] if row["item_id"] == "program:show1"]
    saved = saved_candidate(planning_sessions, job)
    if case in ("kept", "same_time_elsewhere"):
        assert saved and saved.status == "confirmable", result
        assert {snapshot["activity_details"][row["activity_id"]]["session_id"] for row in rows} == {f"show:show1:{DAY}:10:00"}
        assert {(row["fixed_start"], row["fixed_end"]) for row in rows} == {(show["start"], show["end"])}
        kept = next(row for row in saved.days[0]["activities"] if row["item_id"] == "program:show1")
        assert (kept["start"], kept["end"], kept["session_id"]) == (show["start"], show["end"], f"show:show1:{DAY}:10:00")
        # The final review also rejects the same times in another session.
        snapshot = deepcopy(snapshot)
        schedule = review_schedule(snapshot, [{key: row[key] for key in ("activity_id", "start", "end", "date", "meal_need_id") if key in row}
                                              for day in saved.days for row in day["activities"]])
        assert "commitment_mismatch" not in {issue["code"] for issue in review(snapshot, schedule)["issues"]}
        snapshot["activity_details"][kept["activity_id"]]["session_id"] = f"show:show1:{DAY}:10:00:east"
        assert "commitment_mismatch" in {issue["code"] for issue in review(snapshot, schedule)["issues"]}
    else:
        assert result["status"] == "succeeded" and result["business_result"] == "need_facts", result
        assert not rows and saved is None
        assert "committed_activity_unavailable" in {gap["reason"] for gap in snapshot["gaps"]}


def test_capability_declaration_cannot_drop_fixed_activities(planning_sessions):
    candidate, _ = formal(planning_sessions)
    job = replan(planning_sessions, candidate.trip_id)

    def limited(problem):
        pytest.fail("unsupported problem must not be solved")
    limited.capabilities = lambda: capabilities() - {"fixed_activities"}
    worker(planning_sessions, engine=limited).run_once(job_id=job.job_id)
    result = job_result(planning_sessions, job)
    assert result["status"] == "failed" and result["error"]["code"] == "capability_not_supported"
    assert "fixed_activities" in result["error"]["detail"]


def test_conflict_trials_are_bounded_isolated_and_never_confirmable(client, planning_sessions):
    job, report, proposals = conflict(planning_sessions)
    assert {row.payload["adjustment"] for row in proposals} >= {"extend_window", "downgrade_must", "shorten_stay", "add_day"}
    assert len(proposals) <= 10 and sum(row.trial_job_id is not None for row in proposals) == 6
    with planning_sessions() as session:
        basket = [dict(row) for row in session.execute(select(BasketItem.__table__)).mappings()]
        revisions = session.scalar(select(func.count()).select_from(RequirementRevision))
        snapshots = session.scalar(select(func.count()).select_from(InterestSnapshot))
    for row in proposals:
        if row.trial_job_id:
            worker(planning_sessions).run_once(job_id=row.trial_job_id)
    with planning_sessions() as session:
        assert [dict(row) for row in session.execute(select(BasketItem.__table__)).mappings()] == basket
        assert session.scalar(select(func.count()).select_from(RequirementRevision)) == revisions
        assert session.scalar(select(func.count()).select_from(InterestSnapshot)) == snapshots
        assert session.get(Trip, job.trip_id).current_itinerary_version_id is None
        assert jobs.is_current_input(session.get(PlanningInputSnapshot, job.input_snapshot_id), session.get(Trip, job.trip_id))
    returned = client.get(f"/api/v2/conflict-reports/{report.report_id}", headers=OWNER).json()
    assert len(returned["proposals"]) == len(proposals)
    feasible = [row for row in returned["proposals"] if row["validation_status"] == "verified_feasible"]
    assert feasible
    for row in feasible:
        trial = client.get(f"/api/v2/candidates/{row['trial_candidate_id']}", headers=OWNER).json()
        assert trial["status"] == "draft" and not trial["confirmable"]
        rejected = client.post(f"{BASE}/{job.trip_id}/itinerary/confirm", headers=OWNER, json={
            "candidate_id": row["trial_candidate_id"], "expected_base_itinerary_version_id": None,
            "expected_progress_version": 0, "idempotency_key": uuid4().hex})
        assert rejected.status_code in (422, 409)


def test_time_trial_with_unknown_hard_budget_never_gets_feasible_label(client, planning_sessions):
    budget = {"state": "value", "strength": "hard", "value": {"amount_minor": 100000, "currency": "CNY", "per": "group",
              "period": "trip", "mode": "total", "categories": ["tickets"]}}
    _, report, proposals = conflict(planning_sessions, budget=budget)
    for row in proposals:
        if row.trial_job_id:
            worker(planning_sessions).run_once(job_id=row.trial_job_id)
    rows = client.get(f"/api/v2/conflict-reports/{report.report_id}", headers=OWNER).json()["proposals"]
    assert not any(row["validation_status"] == "verified_feasible" for row in rows)
    assert any(row["validation_status"] == "needs_facts" for row in rows)


def test_combination_applies_both_once_creates_job_and_expires_siblings(client, planning_sessions):
    job, report, proposals = conflict(planning_sessions)
    selected = next(row for row in proposals if row.payload["adjustment"] == "extend_window")
    other = next(row for row in proposals if row.payload["adjustment"] == "shorten_stay")
    body = proposal_body(selected, combine_with=[str(other.proposal_id)])
    result = accept(client, selected, body=body)
    assert result["job_id"] and result["combination_validation"] == "组合未单独验证"
    assert accept(client, selected, body=body) == result
    with planning_sessions() as session:
        trip = session.get(Trip, job.trip_id)
        doc = requirements.current_document(session, trip)
        assert doc["visit_durations"]["value"][other.payload["item_id"]]["minutes"] == other.payload["minutes"]
        assert doc["day_windows"]["value"]["overrides"][selected.payload["date"]]
        assert trip.requirement_revision == 2 and trip.current_itinerary_version_id is None
        assert session.get(PlanningJob, UUID(result["job_id"])).kind == "initial"
        states = list(session.scalars(select(ChangeProposal.status).where(ChangeProposal.conflict_report_id == report.report_id)))
        assert states.count("accepted") == 2 and states.count("expired") == len(states) - 2


def test_accept_interest_difference_does_not_smuggle_unconfirmed_basket_edit(client, planning_sessions):
    job, _, proposals = conflict(planning_sessions, unconfirmed_edit=True)
    with planning_sessions() as session:
        selected = session.get(ChangeProposal, next(row.proposal_id for row in proposals
            if row.payload["adjustment"] == "downgrade_must" and row.payload["priority"] == "backup"))
    result = accept(client, selected)
    assert result["job_id"] and result["snapshot"]["is_partial"]
    entries = result["snapshot"]["entries"]
    assert all(row["item_id"] != "vendor:vendor1" for row in entries)
    assert next(row for row in entries if row["item_id"] == selected.payload["item_id"])["priority"] == "backup"


def test_fact_change_makes_proposal_stale_and_rejecting_all_does_nothing(client, planning_sessions):
    job, report, proposals = conflict(planning_sessions)
    with planning_sessions() as session:
        count = session.scalar(select(func.count()).select_from(PlanningJob))
        trip = session.get(Trip, job.trip_id)
        before = trip.requirement_revision, trip.basket_revision, trip.current_interest_snapshot_id, trip.current_itinerary_version_id
    for _ in range(2):
        assert client.get(f"/api/v2/conflict-reports/{report.report_id}", headers=OWNER).status_code == 200
    with planning_sessions.begin() as session:
        same, created = jobs.create_job(session, job.trip_id, OWNER_REF, schemas.CreateJob(kind="initial", idempotency_key="return"))
        assert same.job_id == job.job_id and not created
        assert session.scalar(select(func.count()).select_from(PlanningJob)) == count
        trip = session.get(Trip, job.trip_id)
        assert (trip.requirement_revision, trip.basket_revision, trip.current_interest_snapshot_id, trip.current_itinerary_version_id) == before
        session.get(content.Place, "park").revision += 1
    result = accept(client, proposals[0], status=409)
    assert result["detail"] == "proposal_stale"


def test_three_day_scope_preserves_other_days_lodging_and_commitments(client, planning_sessions, planning_catalog):
    second, third = DAY + timedelta(days=1), DAY + timedelta(days=2)
    for identity, day in (("otherpark", second), ("end", third)):
        planning_catalog.opening(identity, day=day)
    doc = document(dates={"start_date": str(DAY), "end_date": str(third)},
                   day_assignments={"place:park": str(DAY), "place:otherpark": str(second), "place:end": str(third)},
                   visit_durations={"place:park": {"minutes": 120}, "place:otherpark": {"minutes": 60}, "place:end": {"minutes": 60}})
    candidate, old = formal(planning_sessions, [("place:park", "must"), ("place:otherpark", "must"), ("place:end", "must")],
                            doc, nights=2, commitments=[("place:otherpark", second)])
    with planning_sessions.begin() as session:
        trip = session.get(Trip, candidate.trip_id)
        requirements.apply_changes(session, trip, trip.requirement_revision, [change("day_windows", {
            "default": {"start": "09:00", "end": "18:00"}, "overrides": {str(third): {"start": "10:00", "end": "18:00"}}})])
        nights = [lodging.columns(row) for row in lodging.choices(session, trip.trip_id)]
        fixed = [lodging.columns(row) for row in lodging.commitments(session, trip.trip_id)]
    job = replan(planning_sessions, candidate.trip_id, [str(third)], anchor=None)
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert saved.days[:2] == old.content["days"][:2]
    assert all(row["start"] >= 600 for row in saved.days[2]["activities"])
    with planning_sessions() as session:
        assert [lodging.columns(row) for row in lodging.choices(session, candidate.trip_id)] == nights
        assert [lodging.columns(row) for row in lodging.commitments(session, candidate.trip_id)] == fixed


def test_three_day_conflict_never_offers_fourth_day(planning_sessions):
    end = DAY + timedelta(days=2)
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(dates={"start_date": str(DAY), "end_date": str(end)},
            day_windows={"default": {"start": "09:00", "end": "10:00"}, "overrides": {}}))
        trip = session.get(Trip, job.trip_id)
        for index in range(2):
            lodging.put_overnight(session, trip.trip_id, OWNER_REF, DAY + timedelta(days=index), OvernightWrite(
                expected_lodging_revision=trip.lodging_revision, kind="custom_location",
                place={"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"}, provenance={"channel": "card"}))
        job, _ = jobs.create_job(session, trip.trip_id, OWNER_REF, schemas.CreateJob(kind="initial", idempotency_key="three"))
    worker(planning_sessions).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        report = session.scalar(select(ConflictReport).where(ConflictReport.job_id == job.job_id))
        assert report
        assert all(row.payload["adjustment"] != "add_day" for row in session.scalars(select(ChangeProposal).where(
            ChangeProposal.conflict_report_id == report.report_id)))


def test_two_day_scope_moves_stable_activity_ids_and_reports_diff(client, planning_sessions, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("park", day=second)
    planning_catalog.opening("otherpark", day=second)
    doc = document(dates={"start_date": str(DAY), "end_date": str(second)},
        day_assignments={"place:park": str(DAY), "place:otherpark": str(second)})
    candidate, old = formal(planning_sessions, [("place:park", "must"), ("place:otherpark", "must")], doc, nights=1)
    with planning_sessions.begin() as session:
        trip = session.get(Trip, candidate.trip_id)
        requirements.apply_changes(session, trip, trip.requirement_revision, [change("day_assignments", {
            "place:park": str(second), "place:otherpark": str(DAY)}), change("pace", "relaxed")])
    job = replan(planning_sessions, candidate.trip_id, [str(DAY), str(second)], anchor="10:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    before = {row["activity_id"] for day in old.content["days"] for row in day["activities"]}
    assert {row["activity_id"] for day in saved.days for row in day["activities"] if row["kind"] != "rest"} == before
    added_rests = [row for day in saved.days for row in day["activities"] if row["kind"] == "rest"]
    assert len(saved.diff["moved_day"]) == 2 and not saved.diff["removed"]
    assert set(saved.diff["added"]) == {row["activity_id"] for row in added_rests}
    assert all(sum(row["end"] - row["start"] for row in added_rests if row["date"] == day["date"]) == 60 for day in saved.days)
    with planning_sessions() as session:
        result, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))
        assert result.itinerary_version.version_no == 2


@pytest.mark.parametrize("anchor", ["10:00", "13:00"])
def test_in_progress_activity_keeps_planned_end_on_early_start_and_respects_anchor(client, planning_sessions, anchor):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    park = next(row for row in candidate.day["activities"] if row["item_id"] == "place:park")
    actual = at("09:00")
    actual_start = actual.hour * 60 + actual.minute
    assert actual_start < park["start"]
    post_event(client, candidate, park["activity_id"], "started", occurred_at=actual.isoformat())
    job = replan(planning_sessions, candidate.trip_id, anchor=anchor)
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert next(row for row in saved.day["activities"] if row["activity_id"] == park["activity_id"]) == {
        **park, "start": actual_start,
    }
    anchor_at = at(anchor)
    anchor_minute = anchor_at.hour * 60 + anchor_at.minute
    later = [row for row in saved.day["activities"] if row["activity_id"] != park["activity_id"]]
    assert later and all(row["start"] >= max(anchor_minute, park["end"]) for row in later)


@pytest.mark.parametrize(("anchor", "expected_end"), [("11:20", 690), ("12:00", 720)])
def test_legacy_replan_snapshot_preserves_its_precomputed_activity_window(anchor, expected_end):
    day = str(DAY)
    original = {"activity_id": "park", "date": day, "start": 600, "end": 660, "title": "Park"}
    context = {"base": {"day": {"date": day, "activities": [original]}},
               "scope": {"dates": [day], "anchor": {"time": anchor}},
               "states": {"park": {"state": "in_progress", "at": at("10:00").isoformat()}},
               "stay_extensions": [{"activity_id": "park", "minutes": 30}]}
    assert check_preserved({"replan": context}, [{"date": day, "activities": [{**original, "end": expected_end}]}]) == []


@pytest.mark.parametrize(("identity", "change", "reason"), [
    ("completed", {"start": 600, "end": 660}, "protected_activity_changed"),
    ("completed", {"title": "Changed"}, "protected_activity_changed"),
    ("skipped", {"start": 680}, "protected_activity_changed"),
    ("outside", {"end": 608}, "protected_day_changed"),
])
def test_replan_review_only_accepts_effective_times_for_completed_rows_in_scope(identity, change, reason):
    day, outside_day = str(DAY), str(DAY + timedelta(days=1))
    completed = {"activity_id": "completed", "date": day, "start": 600, "end": 660, "title": "Completed"}
    skipped = {"activity_id": "skipped", "date": day, "start": 690, "end": 750, "title": "Skipped"}
    outside = {"activity_id": "outside", "date": outside_day, "start": 600, "end": 660, "title": "Outside"}
    days = [{"date": day, "activities": [completed, skipped]}, {"date": outside_day, "activities": [outside]}]
    states = {"completed": {"state": "completed", "started_at": at("09:45").isoformat(), "at": at("10:10").isoformat()},
              "skipped": {"state": "skipped", "at": at("10:25").isoformat()},
              "outside": {"state": "completed", "at": at("10:08", DAY + timedelta(days=1)).isoformat()}}
    snapshot = {"replan": {"base": {"days": days}, "scope": {"dates": [day]}, "states": states}}
    reviewed = deepcopy(days)
    reviewed[0]["activities"][0].update(start=585, end=610)
    assert check_preserved(snapshot, reviewed) == []
    target = next(row for planned_day in reviewed for row in planned_day["activities"] if row["activity_id"] == identity)
    target.update(change)
    assert reason in {issue["code"] for issue in check_preserved(snapshot, reviewed)}


@pytest.mark.parametrize("mutation", ["progress", "budget"])
def test_replan_inputs_changed_during_solving_discard_old_result(client, planning_sessions, mutation):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    job = replan(planning_sessions, candidate.trip_id)

    def changing(problem):
        if mutation == "progress":
            post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "completed")
        else:
            with planning_sessions.begin() as session:
                trip = session.get(Trip, candidate.trip_id)
                requirements.apply_changes(session, trip, trip.requirement_revision, [change("budget", {
                    "amount_minor": 10000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total"})])
        return solve(problem)

    worker(planning_sessions, engine=changing).run_once(job_id=job.job_id)
    assert job_result(planning_sessions, job)["status"] == "invalidated"
    assert saved_candidate(planning_sessions, job) is None


def test_progress_during_negotiation_makes_proposal_stale(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    with planning_sessions.begin() as session:
        trip = session.get(Trip, candidate.trip_id)
        requirements.apply_changes(session, trip, trip.requirement_revision, [change("day_windows", {
            "default": {"start": "09:00", "end": "10:00"}, "overrides": {}})])
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        report = session.scalar(select(ConflictReport).where(ConflictReport.job_id == job.job_id))
        assert report, job_result(planning_sessions, job)
        selected = session.scalar(select(ChangeProposal).where(ChangeProposal.conflict_report_id == report.report_id))
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "completed")
    assert accept(client, selected, status=409)["detail"] == "proposal_stale"


def test_fixed_performance_and_rest_cannot_be_shortened_or_cancelled(planning_sessions):
    from types import SimpleNamespace
    from bianliang.workflow.adjustments import changes_for
    from tests.planning_helpers import prepared

    with planning_sessions() as session:
        snapshot = prepared(session, [("place:park", "must"), ("program:show1", "must")], document(
            rest={"needed": True, "windows": [{"start": "14:00", "end": "15:00", "duration_min": 30}]},
            visit_durations={"place:park": {"minutes": 120}, "program:show1": {"minutes": 120}}))
    report = SimpleNamespace(involved={"items": ["place:park", "program:show1"]}, constraints=["must:program:show1"])
    rows = list(changes_for(snapshot, report))
    assert any(row["adjustment"] == "shorten_stay" and row["item_id"] == "place:park" for row in rows)
    assert not any(row["adjustment"] == "shorten_stay" and row["item_id"] == "program:show1" for row in rows)
    assert all(row.get("field") != "rest" for row in rows)


def test_fixed_rest_is_preserved_at_its_confirmed_time(client, planning_sessions):
    candidate, _ = formal(planning_sessions, doc=document(visit_durations={"place:park": {"minutes": 120}, "vendor:vendor1": {"minutes": 45}}, rest={"needed": True,
        "windows": [{"start": "14:00", "end": "15:00", "duration_min": 30}]}))
    original = next(row for row in candidate.day["activities"] if row["kind"] == "rest")
    job = replan(planning_sessions, candidate.trip_id, anchor="13:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    rest = next(row for row in saved.day["activities"] if row["kind"] == "rest")
    assert (rest["activity_id"], rest["start"], rest["end"]) == (original["activity_id"], original["start"], original["end"])


def test_trial_timeout_is_not_a_conflict_or_success_label(planning_sessions):
    from bianliang.planner.contract import PlannerResult

    _, _, proposals = conflict(planning_sessions)
    proposal = next(row for row in proposals if row.trial_job_id and row.payload["adjustment"] == "extend_window")
    def timeout(problem):
        return PlannerResult(input_snapshot_id=problem.input_snapshot_id, engine_version="fixture", policy_version=problem.policy_version,
            status="not_found_yet", stop_reason="time_limit_no_solution", solve_seconds=5)
    worker(planning_sessions, engine=timeout).run_once(job_id=proposal.trial_job_id)
    with planning_sessions() as session:
        assert session.get(ChangeProposal, proposal.proposal_id).validation_status == "not_found_yet"


def test_coordinate_anchor_is_used_as_today_start(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    job = replan(planning_sessions, candidate.trip_id, location={"lat": 34.8, "lon": 114.3, "coordinate_system": "gcj02"})
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert saved.day["start"]["place_id"] is None and saved.day["start"]["lat"] == 34.8
    assert saved.day["start"]["coordinate_system"] == "gcj02"


def test_open_ended_trip_replans_from_current_location_without_return(planning_sessions):
    unlimited = {"state": "unlimited", "value": None, "strength": None}
    candidate, version = formal(planning_sessions, doc=document(start_point=unlimited, end_point=unlimited))
    assert version.content["days"][0]["start"] is version.content["days"][0]["end"] is None
    job = replan(planning_sessions, candidate.trip_id, anchor="10:00", location={"place_id": "start"})
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert saved.day["start"]["place_id"] == "start" and saved.day["end"] is None
    assert saved.day["activities"][0]["start"] >= 600
    assert saved.day["transfers"][0]["from_activity_id"] is None
    assert all(leg["to_activity_id"] is not None for leg in saved.day["transfers"])


@pytest.mark.parametrize("explicit_replan", [False, True])
def test_change_conditions_before_open_departure_replans_today_without_location(
    client, planning_sessions, monkeypatch, explicit_replan,
):
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("08:15"))
    unlimited = {"state": "unlimited", "value": None, "strength": None}
    candidate, _ = formal(planning_sessions, doc=document(start_point=unlimited, end_point=unlimited))
    text = "今天改成多打车，按这个条件重新安排"
    change = {"requirement_changes": [req("transport_modes", ["taxi"], "多打车")]}
    if explicit_replan:
        change["replan_request"] = {"day_refs": ["today"], "quote": text}
    response, _ = send(client, change, text=text, trip=candidate.trip_id)
    assert response["job"] and "你现在在哪里" not in response["display_text"]
    expected = "replan" if explicit_replan else "adjustment"
    assert any(row["kind"] == expected for row in response["applied"])
    with planning_sessions() as session:
        job = session.get(PlanningJob, UUID(response["job"]["job_id"]))
        assert job.kind == "replan" and job.scope["dates"] == [str(DAY)] and "anchor" not in job.scope
        assert session.get(PlanningInputSnapshot, job.input_snapshot_id).requirement_document["transport_modes"]["value"] == ["taxi"]
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert saved.day["start"] is None and saved.day["activities"][0]["start"] == 540
    assert len(saved.day["transfers"]) == 1
    assert saved.day["transfers"][0]["from_activity_id"] == saved.day["activities"][0]["activity_id"]
    # 出发前确认照常生效；出发后（或过了出发时刻）这份没核对当前位置的方案不能再确认
    if explicit_replan:
        lifecycle(client, candidate.trip_id, "start")
    with planning_sessions() as session:
        if explicit_replan:
            with pytest.raises(ItineraryError, match="replan_departed"):
                confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved), now=at("08:20"))
        else:
            with pytest.raises(ItineraryError, match="replan_departed"):
                confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved), now=at("09:05"))
            session.rollback()
            # 隔夜再确认也不行：这一天已经过去
            with pytest.raises(ItineraryError, match="replan_departed"):
                confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved), now=at("00:01") + timedelta(days=1))
            session.rollback()
            result, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved), now=at("08:20"))
            assert result.itinerary_version.content["days"][0]["start"] is None


def test_completed_interests_need_not_be_scheduled_again(client, planning_sessions):
    candidate, _ = formal(planning_sessions, [("place:park", "must")])
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "completed")
    job = replan(planning_sessions, candidate.trip_id)
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    original = candidate.day["activities"][0]
    assert saved.day["activities"] == [{**original, "start": 540, "end": 540}]
    with planning_sessions() as session:
        frozen = session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
        assert frozen["activities"] == []
        assert saved.coverage["play"]["covered_items"] == ["place:park"]


def test_missed_session_stays_marked_until_new_route_confirmation(client, planning_sessions, monkeypatch):
    candidate, old = formal(planning_sessions, [("place:park", "must"), ("program:show1", "want")])
    monkeypatch.setattr("bianliang.itinerary.view.current_time", lambda: at("12:00"))
    job = replan(planning_sessions, candidate.trip_id, anchor="12:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    view = client.get(f"{BASE}/{candidate.trip_id}/itinerary", headers=OWNER).json()
    assert view["itinerary_version_id"] == str(old.itinerary_version_id)
    assert any(row["reason"] == "session_time_passed" for row in view["affected"])
    assert any(row["item_id"] == "program:show1" for row in saved.diff["soft_tradeoffs"])


def test_engine_cannot_inject_or_retime_completed_history(client, planning_sessions):
    from bianliang.planner.contract import ScheduledActivity

    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    original = candidate.day["activities"][0]
    post_event(client, candidate, original["activity_id"], "completed")
    job = replan(planning_sessions, candidate.trip_id)
    def injecting(problem):
        result = solve(problem)
        result.schedule.append(ScheduledActivity(activity_id=original["activity_id"], date=DAY, start=900, end=930))
        return result
    worker(planning_sessions, engine=injecting).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "draft"
    assert any(row["code"] == "unknown_activity" for row in saved.review["issues"])


@pytest.mark.parametrize("mutation", ["expense", "lodging", "anchor"])
def test_other_version_changes_make_old_negotiation_stale(client, planning_sessions, mutation):
    from tests.s3_helpers import expense

    candidate, _ = formal(planning_sessions)
    with planning_sessions.begin() as session:
        trip = session.get(Trip, candidate.trip_id)
        requirements.apply_changes(session, trip, trip.requirement_revision, [change("day_windows", {
            "default": {"start": "09:00", "end": "10:00"}, "overrides": {}})])
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00")
    worker(planning_sessions).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        report = session.scalar(select(ConflictReport).where(ConflictReport.job_id == job.job_id))
        selected = session.scalar(select(ChangeProposal).where(ChangeProposal.conflict_report_id == report.report_id))
    if mutation == "expense":
        expense(client, {"trip_id": str(candidate.trip_id)})
    elif mutation == "anchor":
        replan(planning_sessions, candidate.trip_id, anchor="09:05")
    else:
        with planning_sessions.begin() as session:
            trip = session.get(Trip, candidate.trip_id)
            lodging.put_commitment(session, trip.trip_id, OWNER_REF, uuid4(), CommitmentWrite(
                expected_lodging_revision=trip.lodging_revision, kind="booked_activity", item_id="place:park",
                date=DAY, provenance={"channel": "card"}))
    assert accept(client, selected, status=409)["detail"] == "proposal_stale"


def test_accept_add_day_requires_overnight_and_does_not_publish_route(client, planning_sessions):
    job, _, proposals = conflict(planning_sessions)
    selected = next(row for row in proposals if row.payload["adjustment"] == "add_day")
    result = accept(client, selected)
    assert result["notices"]
    worker(planning_sessions).run_once(job_id=UUID(result["job_id"]))
    with planning_sessions() as session:
        trip = session.get(Trip, job.trip_id)
        assert requirements.current_document(session, trip)["dates"]["value"]["end_date"] == str(DAY + timedelta(days=1))
        assert trip.current_itinerary_version_id is None
        new = session.get(PlanningJob, UUID(result["job_id"]))
        assert new.business_result == "need_user_info"
        assert any(row["field"] == "overnights" for row in new.result_ref["needs"])


def test_alternative_jobs_are_available_without_affecting_formal_route(planning_sessions):
    candidate, old = formal(planning_sessions)
    job = replan(planning_sessions, candidate.trip_id, kind="alternative")
    worker(planning_sessions).run_once(job_id=job.job_id)
    assert saved_candidate(planning_sessions, job).status == "confirmable"
    with planning_sessions() as session:
        assert session.get(Trip, candidate.trip_id).current_itinerary_version_id == old.itinerary_version_id


def test_fact_changes_allow_a_new_conflict_job_without_reusing_the_old_report(planning_sessions):
    job, _, _ = conflict(planning_sessions)
    with planning_sessions.begin() as session:
        session.get(content.OpeningRule, f"open:park:{DAY}").revision += 1
        fresh, created = jobs.create_job(session, job.trip_id, OWNER_REF, schemas.CreateJob(kind="initial", idempotency_key="fresh-facts"))
    assert created and fresh.job_id != job.job_id


def test_trial_does_not_replace_workflow_latest_job(planning_sessions):
    from bianliang.workflow.state import read_state

    job, _, proposals = conflict(planning_sessions)
    selected = next(row for row in proposals if row.trial_job_id)
    worker(planning_sessions).run_once(job_id=selected.trial_job_id)
    with planning_sessions() as session:
        state = read_state(session, job.trip_id, OWNER_REF)
        assert state["stage"] == "conflict" and state["job"]["job_id"] == str(job.job_id)
        assert jobs.latest_job_view(session, session.get(Trip, job.trip_id))["job_id"] == job.job_id


def test_replan_after_fact_repair_keeps_its_scope(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    with planning_sessions.begin() as session:
        opening = session.get(content.OpeningRule, f"open:park:{DAY}")
        opening.publish_status = "draft"
        opening.revision += 1
    job = replan(planning_sessions, candidate.trip_id)
    worker(planning_sessions).run_once(job_id=job.job_id)
    assert job_result(planning_sessions, job)["business_result"] == "need_facts"
    with planning_sessions.begin() as session:
        opening = session.get(content.OpeningRule, f"open:park:{DAY}")
        opening.publish_status = "published"
        opening.revision += 1
        resumed, _ = jobs.create_job(session, job.trip_id, OWNER_REF, schemas.CreateJob(
            kind="resume_after_facts", resume_of_job_id=job.job_id, idempotency_key="resume-replan"))
        snapshot = session.get(PlanningInputSnapshot, resumed.input_snapshot_id)
        assert snapshot.replan_scope == job.scope and snapshot.context["replan"]["scope"] == job.scope
    worker(planning_sessions).run_once(job_id=resumed.job_id)
    assert saved_candidate(planning_sessions, resumed).status == "confirmable"


def test_direction_only_budget_adjustment_requires_a_value_and_never_runs_trial(client, planning_sessions):
    from bianliang.planner.contract import PlannerResult

    budget = {"amount_minor": 10000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total"}
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(budget={"state": "value", "value": budget, "strength": "hard"}))
    def budget_conflict(problem):
        return PlannerResult(input_snapshot_id=problem.input_snapshot_id, engine_version="fixture", policy_version=problem.policy_version,
            status="proven_conflict", stop_reason="budget_core", solve_seconds=0,
            conflict={"involved_activity_ids": [row.activity_id for row in problem.activities], "involved_items": ["place:park"],
                      "constraints": ["budget"], "explanation_facts": {"known_min_minor": 20000, "cap_minor": 10000}})
    worker(planning_sessions, engine=budget_conflict).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        assert not any(row.payload["adjustment"] == "extend_window" for row in session.scalars(select(ChangeProposal).where(
            ChangeProposal.trip_id == job.trip_id)))
        selected = next(row for row in session.scalars(select(ChangeProposal).where(ChangeProposal.trip_id == job.trip_id))
                        if row.payload["adjustment"] == "relax_condition")
    assert selected.validation_status == "direction_only" and selected.trial_job_id is None
    assert accept(client, selected, status=422)["detail"] == "new_value_required"
    result = accept(client, selected, new_value={**budget, "amount_minor": 30000})
    assert result["job_id"] and result["requirement_revision"] == 2


def test_accept_move_to_other_day_writes_registered_assignment(client, planning_sessions, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("park", day=second)
    planning_catalog.opening("otherpark", day=second)
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "must")], document(
            dates={"start_date": str(DAY), "end_date": str(second)},
            day_windows={"default": {"start": "09:00", "end": "10:00"}, "overrides": {}}))
        trip = session.get(Trip, job.trip_id)
        lodging.put_overnight(session, trip.trip_id, OWNER_REF, DAY, OvernightWrite(
            expected_lodging_revision=trip.lodging_revision, kind="custom_location",
            place={"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"}, provenance={"channel": "card"}))
        job, _ = jobs.create_job(session, trip.trip_id, OWNER_REF, schemas.CreateJob(kind="initial", idempotency_key="two-day-conflict"))
    worker(planning_sessions).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        selected = next(row for row in session.scalars(select(ChangeProposal).where(ChangeProposal.trip_id == job.trip_id))
                        if row.payload["adjustment"] == "move_to_other_day")
    result = accept(client, selected)
    with planning_sessions() as session:
        trip = session.get(Trip, job.trip_id)
        assignment = requirements.current_document(session, trip)["day_assignments"]
        assert assignment["value"][selected.payload["item_id"]] == selected.payload["date"]
        assert assignment["provenance"] == {"channel": "card", "proposal_id": str(selected.proposal_id)}
        assert session.get(PlanningJob, UUID(result["job_id"])).status == "queued"


def test_time_adjustment_still_over_known_hard_budget_is_still_conflict(client, planning_sessions, planning_catalog):
    from tests.test_multiday_costs import price

    price(planning_catalog, "park-price", "place", "park", 10000, audience="all")
    price(planning_catalog, "other-price", "place", "otherpark", 10000, audience="all")
    budget = {"state": "value", "strength": "hard", "value": {"amount_minor": 100, "currency": "CNY", "per": "group",
              "period": "trip", "mode": "total", "categories": ["tickets"]}}
    _, _, proposals = conflict(planning_sessions, budget=budget)
    selected = next(row for row in proposals if row.payload["adjustment"] == "extend_window" and row.trial_job_id)
    worker(planning_sessions).run_once(job_id=selected.trial_job_id)
    with planning_sessions() as session:
        checked = session.get(ChangeProposal, selected.proposal_id)
        assert checked.validation_status == "still_conflict"
        report = session.get(ConflictReport, UUID(checked.trial_result["conflict_report_id"]))
        assert "budget:known_cost" in report.constraints


def test_replan_leaves_out_the_shop_whose_dish_was_already_eaten_at_another_basket_shop(planning_sessions, planning_catalog):
    # 用户 2026-12-12 同意：同一道菜的几家想去的店只去一家；途中重排别的日子时，没去的那家照旧是备选，不再补排一顿。
    second = DAY + timedelta(days=1)
    for identity in ("restaurant1", "restaurant2"):
        planning_catalog.opening(identity, day=second)
    meals = [{"date": str(day), "meal": meal, "window": window, "stay_min": 45} for day in (DAY, second)
             for meal, window in (("lunch", {"start": "12:00", "end": "14:00"}), ("dinner", {"start": "17:00", "end": "19:00"}))]
    doc = document(dates={"start_date": str(DAY), "end_date": str(second)},
                   day_assignments={"place:park": str(DAY), "food:cake": str(DAY)},
                   meal_authorizations={"meals": meals, "snack_substitutions": []})
    selections = [("place:park", "must"), ("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")]
    candidate, old = formal(planning_sessions, selections, doc, nights=1)
    stop = next(row for day in old.content["days"] for row in day["activities"] if "food:cake" in row.get("satisfies_items", []))
    used = stop["item_id"]
    other = ({"vendor:vendor1", "vendor:vendor2"} - {used}).pop()
    outcomes = {row["item_id"]: row for row in old.content["interest_outcomes"]}
    assert outcomes[other]["status"] == "alternative_not_used"
    job = replan(planning_sessions, candidate.trip_id, [str(second)], anchor=None)
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert other not in {row["item_id"] for row in frozen(planning_sessions, job.job_id)["planner_input"]["interests"]}
    assert all(row.get("item_id") != other for day in saved.days for row in day["activities"])
    # 系统补饭也不挑这家（兴趣去向写着“不再安排”）。
    vendor = other.split(":")[1]
    assert not [row for row in frozen(planning_sessions, job.job_id)["activities"]
                if row["origin"] == "system" and (row.get("dining") or {}).get("vendor_id") == vendor]
    outcome = next(row for row in saved.interest_outcomes if row["item_id"] == other)
    assert outcome["status"] == "alternative_not_used" and "作为备选不再安排" in outcome["reason_text"]
