from copy import deepcopy
from datetime import date
from uuid import UUID, uuid4

from bianliang.jobs.handlers import HandlerOutcome
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.state import transition
from bianliang.planning.opening_checks import opening_conflict
from bianliang.planning.prepare import prepare, value
from bianliang.planning.replan import lodging_mismatch
from bianliang.planning.review import review
from bianliang.planning.service import prepare_and_solve, save_candidate, save_conflict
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
    trial = ctx.input_snapshot.context["trial"]
    frozen = trial["frozen"]
    entries = trial["entries"]
    groups = sorted({entry["interest_group"] for entry in entries if entry["priority"] != "backup"})
    document = ctx.input_snapshot.requirement_document
    def build(prune_vendors=True, previous=None):
        # 试算用冻结的资料和路程，不筛店重排时也一样。
        return prepare(str(ctx.input_snapshot.input_snapshot_id), entries, document, groups,
            date.fromisoformat(value(document, "dates")["start_date"]), frozen["available_facts"], FrozenTransfers(frozen["transfers"]),
            lodging=ctx.input_snapshot.lodging_snapshot, expense_context=frozen.get("expense_context"),
            replan=ctx.input_snapshot.context.get("replan"), prune_vendors=prune_vendors,
            coverage_exceptions=ctx.input_snapshot.context.get("coverage_exceptions", []),
            interest_snapshot_id=str(ctx.input_snapshot.interest_snapshot_id), report_routes=ctx.timing.route_progress)
    prepared, result, _, _ = prepare_and_solve(ctx, engine, build)
    refs = {"gaps": prepared["gaps"], "needs": prepared["needs"]}
    business_result = prepared["business_result"]
    checked = None
    if business_result == "proven_conflict":
        result = opening_conflict(prepared)
        refs.update(conflict_report_id=str(uuid4()), opening_issues=result.conflict.explanation_facts["opening_issues"])
        status = "still_conflict"
    elif business_result is None:
        business_result = result.status
        if result.status == "feasible":
            checked = review(prepared, result.schedule)
            # 与候选复核同一依据：没重排的那天接不上换过的住处时不算验证可行。
            if mismatch := lodging_mismatch(prepared):
                checked = {**checked, "confirmable": False, "issues": [*checked["issues"], *mismatch]}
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
