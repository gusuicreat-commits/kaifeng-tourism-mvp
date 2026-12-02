from datetime import date

from bianliang.workflow.apply import check_changes, group_layout, original_indexes
from bianliang.workflow.grounding import grounded_items
from bianliang.workflow.proposals import premise_status
from bianliang.workflow.replan_questions import pending_replan_answer
from bianliang.workspace.models import Trip
from bianliang.workspace.traveler_notes import NOTE_FIELDS


def prevalidate_result(session, trip, text, channel, outcome, context, conversation_id=None, *,
                       recent_messages=(), previous_timing=None):
    issues = [row for row in outcome.rejected if row["kind"] not in NOTE_FIELDS and row["kind"] != "interest_timing"]
    preview_trip = trip if trip is not None else Trip(requirement_revision=0, expense_revision=0)
    identities = grounded_items(context, outcome.tool_calls)
    with session.no_autoflush:
        grouped, groups, originals = group_layout(outcome, issues)
        checked = []
        answer = pending_replan_answer(session, trip, conversation_id, outcome.result) if trip is not None else None
        check_changes(session, preview_trip, text, channel, outcome, grouped, groups, originals, checked, identities,
                      today=date.fromisoformat(context["today"]) if context.get("today") else None,
                      replan_answer_index=answer[1] if answer else None, recent_messages=recent_messages,
                      previous_timing=previous_timing)
        for row in checked:
            if (row["reason"] == "quote_not_in_message" or row.get("defaulted_windows")
                    or row["kind"] in ("rest_window", "interest_timing")):
                continue
            row["index"] = originals[row["kind"]][row["index"]]
            issues.append(row)
        for index, group in zip(original_indexes(outcome, "groups"), outcome.result.groups):
            _, evidence = premise_status(session, group.premise.model_dump())
            if evidence.get("reason") in ("invalid_window", "invalid_date", "program_unavailable"):
                issues.append({"kind": "groups", "index": index, "reason": "invalid_premise"})
            elif group.premise.item_id not in identities:
                issues.append({"kind": "groups", "index": index, "reason": "item_not_grounded"})
    allowed = ("kind", "index", "reason", "errors", "s3_reason")
    return [{key: row[key] for key in allowed if key in row} for row in issues
            if row["reason"] not in ("time_not_in_quote", "rest_time_not_in_quote")]
