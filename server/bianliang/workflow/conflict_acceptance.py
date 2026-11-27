from copy import deepcopy
from datetime import UTC, datetime

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select, text

from bianliang.content.maintenance.records import PUBLICATION_LOCK
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.schemas import CreateJob
from bianliang.jobs.service import create_job, is_current_input
from bianliang.planning.facts import load_facts
from bianliang.planning.models import ConflictReport
from bianliang.requirements.service import apply_changes, current_document
from bianliang.workflow.adjustments import apply_hypotheses
from bianliang.workflow.models import ChangeProposal
from bianliang.workflow.state import proposal_versions
from bianliang.workspace.models import InterestSnapshot
from bianliang.workspace.service import adopt_interest_differences


def confirm_adjustments(session, trip, selected, owner, body):
    ids = set([selected.proposal_id, *body.combine_with])
    rows = list(session.scalars(select(ChangeProposal).where(ChangeProposal.trip_id == trip.trip_id,
        ChangeProposal.proposal_id.in_(ids)).order_by(ChangeProposal.created_at, ChangeProposal.proposal_id)
        .with_for_update().execution_options(populate_existing=True)))
    if len(rows) != len(ids) or any(row.kind != "conflict_adjustment" or row.conflict_report_id != selected.conflict_report_id for row in rows):
        raise HTTPException(422, "invalid_proposal_combination")
    if any(row.status != "open" for row in rows):
        raise HTTPException(409, "proposal_stale")
    expected = {"basket_revision": body.expected_basket_revision,
                "interest_snapshot_id": str(body.expected_interest_snapshot_id) if body.expected_interest_snapshot_id else None,
                "requirement_revision": body.expected_requirement_revision}
    report = session.get(ConflictReport, selected.conflict_report_id)
    source = session.get(PlanningInputSnapshot, report.input_snapshot_id)
    session.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": PUBLICATION_LOCK})
    if (any(row.expected_versions != expected for row in rows) or expected != proposal_versions(trip)
            or not is_current_input(source, trip) or source.fact_snapshot["available_facts"] != load_facts(session)):
        raise HTTPException(409, "proposal_stale")
    payloads = [row.payload for row in rows]
    priorities = {}
    for payload in payloads:
        if payload["adjustment"] == "downgrade_must":
            if payload["item_id"] in priorities:
                raise HTTPException(422, "contradictory_adjustments")
            priorities[payload["item_id"]] = payload["priority"]
        if payload["adjustment"] == "relax_condition" and body.new_value is None:
            raise HTTPException(422, "new_value_required")
    document = current_document(session, trip)
    previous = session.get(InterestSnapshot, source.interest_snapshot_id)
    changed, _, fields = apply_hypotheses(document, previous.entries, payloads, new_value=body.new_value)
    changes = []
    for field in fields:
        proposal = next(row for row in rows if field in {
            "extend_window": ("day_windows",), "move_to_other_day": ("day_assignments",),
            "shorten_stay": ("visit_durations",), "add_day": ("dates",),
            "relax_required_meal": ("meal_authorizations",),
            "cancel_free_day": ("free_days",), "close_default_rest": ("rest",), "shorten_rest": ("rest",),
            "relax_condition": (row.payload.get("field"),), "downgrade_must": (),
        }[row.payload["adjustment"]])
        changes.append({"field": field, **{key: changed[field][key] for key in ("state", "value", "strength")},
                        "provenance": {"channel": "card", "proposal_id": str(proposal.proposal_id)}})
    if changes:
        revision = apply_changes(session, trip, trip.requirement_revision, changes,
                                 proposal_ids=frozenset(row.proposal_id for row in rows), defer_adjustment=True)
        if revision.rejected:
            raise HTTPException(422, "proposal_change_invalid")
    differences = [{"item_id": item, "action": "remove" if priority == "remove" else "set",
                    "priority": priority, "expression": {"channel": "card", "quote": "接受此调整并重新计算"}}
                   for item, priority in priorities.items()]
    interest = adopt_interest_differences(session, trip, owner, differences, defer_adjustment=True) if differences else None
    original = session.get(PlanningJob, report.job_id)
    scope = deepcopy(original.scope)
    for payload in payloads:
        if payload["adjustment"] == "add_day" and scope:
            scope["dates"].append(payload["date"])
    job, _ = create_job(session, trip.trip_id, owner, CreateJob(
        kind="replan" if source.replan_scope else "initial", scope=scope,
        idempotency_key=f"adjustment:{selected.proposal_id}:{body.idempotency_key}", objective=original.objective),
        accepted_adjustment=True)
    response = jsonable_encoder({"accepted_proposal_ids": [row.proposal_id for row in rows],
        "job_id": job.job_id, "requirement_revision": trip.requirement_revision, "versions": proposal_versions(trip),
        "snapshot": {"snapshot_id": interest.snapshot_id, "entries": interest.entries, "is_partial": interest.is_partial} if interest else None,
        "combination_validation": "组合未单独验证" if len(rows) > 1 else None,
        "notices": ["新增日期后需要补该晚住宿。"] if any(row["adjustment"] == "add_day" for row in payloads) else []})
    for row in session.scalars(select(ChangeProposal).where(ChangeProposal.conflict_report_id == report.report_id).with_for_update()):
        if row.proposal_id in ids:
            row.status, row.accepted_at = "accepted", datetime.now(UTC)
        elif row.status == "open":
            row.status = "expired"
    selected.idempotency_key = body.idempotency_key
    selected.receipt = {"proposal_id": str(selected.proposal_id), "request": body.model_dump(mode="json"), "response": response}
    session.flush()
    return response
