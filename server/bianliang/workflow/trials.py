from copy import deepcopy
from datetime import date
from uuid import UUID, uuid4

from bianliang.jobs.handlers import HandlerOutcome
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.state import transition
from bianliang.planning.capabilities import require_capabilities
from bianliang.planning.opening_checks import opening_conflict
from bianliang.planner.contract import PlannerInput
from bianliang.planning.prepare import prepare, value
from bianliang.planning.review import review
from bianliang.planning.service import call_engine, save_candidate, save_conflict
from bianliang.planning.transfers import Estimate, Gap
from bianliang.workflow.adjustments import apply_hypotheses
from bianliang.workflow.models import ChangeProposal


class FrozenTransfers:
    def __init__(self, transfers):
        self.transfers = transfers

    def estimate(self, origin, destination, modes, day):
        row = next((row for row in self.transfers if row["date"] == str(day)
                    and row["from_loc"] == origin.loc_id and row["to_loc"] == destination.loc_id and row["mode"] in modes), None)
        return Estimate(row["minutes"], row["mode"], row["source_ref"]) if row else Gap("trial_transfer_missing")


def create_trial(session, proposal, source, frozen, original):
    document, entries, _ = apply_hypotheses(source.requirement_document, frozen["entries"], [proposal.payload])
    context = deepcopy(source.context)
    if proposal.payload["adjustment"] == "add_day" and context.get("replan"):
        context["replan"]["scope"]["dates"].append(proposal.payload["date"])
    context["trial"] = {"proposal_id": str(proposal.proposal_id), "frozen": deepcopy(frozen), "entries": entries}
    snapshot = PlanningInputSnapshot(trip_id=source.trip_id, interest_snapshot_id=source.interest_snapshot_id,
        coverage_revision=source.coverage_revision,
        requirement_revision_no=source.requirement_revision_no, requirement_document=document,
        expense_revision=source.expense_revision, lodging_revision=source.lodging_revision,
        lodging_snapshot=deepcopy(source.lodging_snapshot), base_itinerary_version_id=source.base_itinerary_version_id,
        progress_version=source.progress_version, replan_scope=deepcopy(source.replan_scope), context=context)
    session.add(snapshot)
    session.flush()
    job = PlanningJob(trip_id=source.trip_id, input_snapshot_id=snapshot.input_snapshot_id, kind="trial",
                      scope=deepcopy(original.scope), retry_of_job_id=original.job_id)
    session.add(job)
    transition(job, "queued", reason="conflict_trial", proposal_id=str(proposal.proposal_id))
    session.flush()
    proposal.trial_job_id = job.job_id


def save_trial_result(session, ctx, status, refs, *, checked=None, snapshot=None, result=None):
    proposal = session.get(ChangeProposal, UUID(ctx.input_snapshot.context["trial"]["proposal_id"]))
    if result and result.status == "feasible":
        save_candidate(session, ctx, snapshot, result, UUID(refs["candidate_id"]), checked)
        proposal.trial_candidate_id = UUID(refs["candidate_id"])
    elif result and result.status == "proven_conflict":
        save_conflict(session, ctx, snapshot, result, UUID(refs["conflict_report_id"]))
    proposal.validation_status = status
    proposal.trial_result = {**refs, "validation_status": status, **({"review": checked} if checked else {})}
    session.flush()


def run_trial(ctx, engine):
    ctx.advance("preparing")
    trial = ctx.input_snapshot.context["trial"]
    frozen = trial["frozen"]
    entries = trial["entries"]
    groups = sorted({entry["interest_group"] for entry in entries if entry["priority"] != "backup"})
    document = ctx.input_snapshot.requirement_document
    prepared = prepare(str(ctx.input_snapshot.input_snapshot_id), entries, document, groups,
        date.fromisoformat(value(document, "dates")["start_date"]), frozen["available_facts"], FrozenTransfers(frozen["transfers"]),
        lodging=ctx.input_snapshot.lodging_snapshot, expense_context=frozen.get("expense_context"),
        replan=ctx.input_snapshot.context.get("replan"),
        coverage_exceptions=ctx.input_snapshot.context.get("coverage_exceptions", []),
        interest_snapshot_id=str(ctx.input_snapshot.interest_snapshot_id), report_routes=ctx.timing.route_progress)
    def freeze(session):
        row = session.get(PlanningInputSnapshot, ctx.input_snapshot.input_snapshot_id)
        if not row.fact_snapshot:
            row.fact_snapshot = prepared
        return deepcopy(row.fact_snapshot)
    prepared = ctx.checkpoint(freeze)
    ctx.timing.prepared()
    if not prepared.get("opening_issues"):
        require_capabilities(engine, prepared, trial=True)
    ctx.advance("solving")
    refs = {"gaps": prepared["gaps"], "needs": prepared["needs"]}
    business_result = prepared["business_result"]
    result = checked = None
    if business_result == "proven_conflict":
        result = opening_conflict(prepared)
        refs.update(conflict_report_id=str(uuid4()), opening_issues=result.conflict.explanation_facts["opening_issues"])
        status = "still_conflict"
    elif business_result is None:
        result = call_engine(ctx, engine, PlannerInput.model_validate(prepared["planner_input"]))
        if result.input_snapshot_id != prepared["input_snapshot_id"] or result.policy_version != prepared["planner_input"]["policy_version"]:
            raise ValueError("trial_result_input_mismatch")
        if result.status == "unsupported":
            from bianliang.jobs.errors import UnsupportedCapability
            raise UnsupportedCapability(result.stop_reason)
        if result.status == "invalid_input":
            from bianliang.jobs.errors import InvalidPlannerInput
            raise InvalidPlannerInput(result.stop_reason)
        business_result = result.status
        if result.status == "feasible":
            checked = review(prepared, result.schedule)
            refs["candidate_id"] = str(uuid4())
            codes = {row["code"] for row in checked["issues"]}
            status = ("verified_feasible" if checked["confirmable"] else "needs_facts" if codes & {"budget_incomplete", "walking_unverified", "diet_unverified"}
                      else "still_conflict" if "budget_exceeded" in codes else "unverified")
        elif result.status == "proven_conflict":
            refs["conflict_report_id"] = str(uuid4())
            status = "still_conflict"
        else:
            status = "not_found_yet"
    else:
        status = {"need_facts": "needs_facts", "need_user_info": "needs_user_info"}[business_result]
        if prepared.get("opening_issues"):
            refs["opening_issues"] = prepared["opening_issues"]
    ctx.advance("reviewing")
    ctx.save_on_success(lambda session: save_trial_result(session, ctx, status, refs, checked=checked,
                                                         snapshot=prepared, result=result))
    return HandlerOutcome(business_result=business_result, result_ref=refs)
