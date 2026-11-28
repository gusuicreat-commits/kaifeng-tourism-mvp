from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select

from bianliang.content.models import CatalogItem
from bianliang.itinerary.models import ItineraryVersion
from bianliang.itinerary.progress import events_for_trip, progress_by_activity
from bianliang.jobs.models import PlanningJob
from bianliang.jobs.service import job_view
from bianliang.jobs.state import ACTIVE
from bianliang.planning.api import get_candidate
from bianliang.requirements.service import requirements_view
from bianliang.workspace.models import BasketItem, InterestSnapshot
from bianliang.workspace.service import get_trip, needs_interest_confirmation
from bianliang.workspace.traveler_notes import notes_for

BASE_TOOLS = ("catalog_search", "catalog_detail", "sessions_on_date", "food_suppliers", "weather", "route_estimate", "hotel_search")
ACTIVITY_FIELDS = ("activity_id", "date", "item_id", "satisfies_items", "title", "kind", "start", "end", "place")
RECENT_MESSAGE_LIMIT = 16
BASKET_NOTE_LIMIT = 200


def activity_summary(day):
    return [{key: row.get(key) for key in ACTIVITY_FIELDS} for row in day["activities"]]


def basket_summary(session, trip_id, *, include_notes=False):
    rows = session.execute(select(BasketItem, CatalogItem.title).join(CatalogItem).where(
        BasketItem.trip_id == trip_id, BasketItem.removed_at.is_(None)
    ).order_by(BasketItem.added_revision, BasketItem.item_id))
    items = []
    for row, title in rows:
        item = {"item_id": row.item_id, "title": title, "priority": row.priority, "rank": row.rank}
        if include_notes and row.note and row.note.strip():
            item["note"] = row.note[:BASKET_NOTE_LIMIT] + "…" if len(row.note) > BASKET_NOTE_LIMIT else row.note
        items.append(item)
    return items


def version_refs(trip):
    if trip is None:
        return {}
    return jsonable_encoder({"basket_revision": trip.basket_revision, "interest_snapshot_id": trip.current_interest_snapshot_id,
                             "requirement_revision": trip.requirement_revision, "expense_revision": trip.expense_revision,
                             "lodging_revision": trip.lodging_revision,
                             "coverage_revision": trip.coverage_revision,
                             "itinerary_version_id": trip.current_itinerary_version_id, "progress_version": trip.progress_version,
                             "lifecycle": trip.lifecycle})


def proposal_versions(trip):
    refs = version_refs(trip)
    return {key: refs[key] for key in ("basket_revision", "interest_snapshot_id", "requirement_revision")}


def read_state(session, trip_id, owner, *, include_basket_notes=False, include_traveler_notes=False):
    if trip_id is None:
        return {"stage": "browse", "versions": {}, "trip": None, "questions": [], "job": None, "candidate": None,
                **({"traveler_notes": []} if include_traveler_notes else {})}
    trip = get_trip(session, trip_id, owner)
    snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    requirements = requirements_view(session, trip).model_dump(mode="json")
    latest = session.scalar(select(PlanningJob).where(PlanningJob.trip_id == trip_id, PlanningJob.kind != "trial")
                            .order_by(PlanningJob.created_at.desc(), PlanningJob.job_id.desc()).limit(1)
                            .execution_options(populate_existing=True))
    job = job_view(session, latest).model_dump(mode="json") if latest else None
    candidate = None
    if job and job["is_current_input"] and (job["result_ref"] or {}).get("candidate_id"):
        from uuid import UUID
        candidate = jsonable_encoder(get_candidate(UUID(job["result_ref"]["candidate_id"]), owner, session))
    if job and job["is_current_input"] and job["business_result"] == "proven_conflict":
        stage = "conflict"
    elif trip.lifecycle == "in_progress":
        stage = "in_trip"
    elif job and job["status"] == "succeeded" and job["business_result"] == "feasible" and candidate and candidate["is_current_input"]:
        stage = "candidate"
    elif job and job["status"] in ACTIVE and job["is_current_input"]:
        stage = "preparing"
    elif snapshot and (requirements["missing_key_requirements"] or (job and job["is_current_input"]
                                  and job["business_result"] in ("need_user_info", "need_facts"))):
        stage = "collect"
    else:
        stage = "interest"
    version = session.get(ItineraryVersion, trip.current_itinerary_version_id) if trip.current_itinerary_version_id else None
    progress = jsonable_encoder(progress_by_activity(events_for_trip(session, trip_id)))
    private_context = {}
    if include_traveler_notes:
        private_context["traveler_notes"] = [{"note_id": str(note.note_id), "text": note.text}
                                             for note in notes_for(session, trip_id)]
    return {"stage": stage, "versions": version_refs(trip), "trip": {"trip_id": str(trip_id), "lifecycle": trip.lifecycle},
            **private_context,
            "basket": basket_summary(session, trip_id, include_notes=include_basket_notes),
            "interest_snapshot": {"snapshot_id": str(snapshot.snapshot_id), "entries": snapshot.entries,
                                  "needs_confirmation": needs_interest_confirmation(trip, snapshot)} if snapshot else None,
            "requirements": requirements, "questions": requirements["open_questions"], "job": job,
            "candidate": candidate,
            "formal": {"itinerary_version_id": str(version.itinerary_version_id), "version_no": version.version_no,
                       "date": version.content["day"]["date"],
                       "activities": [activity for day in version.content.get("days") or [version.content["day"]]
                                      for activity in activity_summary(day)]} if version else None,
            "progress": progress}


def allowed_tools(stage):
    names = list(BASE_TOOLS)
    if stage != "browse":
        names.append("trip_state")
    names.extend({"candidate": ["candidate_detail"], "conflict": ["conflict_report"],
                  "preparing": ["job_status"], "in_trip": ["candidate_detail", "conflict_report", "job_status"]}.get(stage, []))
    return names


def local_today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()
