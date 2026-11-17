from datetime import UTC, datetime
from uuid import UUID

from bianliang.jobs.errors import JobError
from bianliang.workflow.budget import quoted
from bianliang.workflow.models import ChangeProposal
from bianliang.workflow.state import proposal_versions
from bianliang.workspace.coverage import AcceptCoverageException, accept_exception, source_offer


def propose_exception(session, trip, turn_id, text, request, applied, rejected):
    try:
        if not quoted(request.quote, text):
            raise JobError(422, "quote_not_in_message")
        source_id = UUID(request.source_job_id)
        offer = source_offer(session, trip, request.group, source_id)
        if not offer["allowed"]:
            raise JobError(422, "must_items_remain", blocking_must_items=offer["blocking_must_items"])
        proposal = ChangeProposal(trip_id=trip.trip_id, kind="coverage_exception", premise_status="not_needed",
            source_turn_id=turn_id, expected_versions=proposal_versions(trip),
            payload={"group": request.group, "source_job_id": str(source_id),
                     "interest_snapshot_id": str(trip.current_interest_snapshot_id), "quote": request.quote})
        session.add(proposal)
        session.flush()
        applied.append({"kind": "proposal", "proposal_id": str(proposal.proposal_id), "proposal_kind": proposal.kind})
    except (JobError, ValueError) as error:
        rejected.append({"kind": "coverage_exception", **(error.body if isinstance(error, JobError) else {"detail": "job_not_found"})})


def confirm_exception(session, trip, selected, owner, body, expected):
    receipt = accept_exception(session, trip.trip_id, owner, AcceptCoverageException(
        **{key: selected.payload[key] for key in ("group", "source_job_id", "interest_snapshot_id")},
        idempotency_key=body.idempotency_key,
        provenance={"channel": "card", "proposal_id": str(selected.proposal_id), "quote": selected.payload["quote"]}))
    response = {"accepted_proposal_ids": [str(selected.proposal_id)], "coverage_exception": receipt,
                "versions": proposal_versions(trip), "requirement_revision": trip.requirement_revision,
                "invalidations": {"reason": "coverage_exception_accepted", "previous_versions": expected}}
    selected.status, selected.accepted_at = "accepted", datetime.now(UTC)
    selected.idempotency_key = body.idempotency_key
    selected.receipt = {"proposal_id": str(selected.proposal_id), "request": body.model_dump(mode="json"), "response": response}
    session.flush()
    return response
