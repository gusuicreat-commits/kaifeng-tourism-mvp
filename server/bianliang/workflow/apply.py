from copy import deepcopy
from datetime import date
from uuid import uuid4

from bianliang.arrange.conversation import arrange_card_if_eligible, arrange_eligible
from bianliang.content.models import CatalogItem
from bianliang.jobs.errors import JobError
from bianliang.planning.input_adjustments import preference
from bianliang.planning.meals import explicit_meals
from bianliang.requirements import service as requirements
from bianliang.requirements.defaults import DEFAULT_VALUES, effective_value, uses_default, window_for_day
from bianliang.requirements.errors import InvalidChange, RequirementError
from bianliang.requirements.fields import DietaryExclusion, FIELD_REGISTRY, budget_categories
from bianliang.requirements.models import Question
from bianliang.requirements.pending_periods import period_entry
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.models import InterestSnapshot
from bianliang.workspace.service import active_item, get_trip
from bianliang.workflow.models import ChangeProposal
from bianliang.workflow.budget import resolve_budget, quoted
from bianliang.workflow.gaps import (BEFORE_DEPARTURE, REPLAN_QUESTION_PURPOSES, covering_question, ensure_gap_question,
                                     requests_planning)
from bianliang.workflow.interests import merged_timing
from bianliang.workflow.stop_adjustments import (
    STOP_FIELDS, create_initial_job, has_initial_candidate, save_plan_inputs, stop_values,
)
from bianliang.workflow.interest_timing import ground_interest_timing
from bianliang.workflow.proposals import premise_status
from bianliang.workflow.state import proposal_versions
from bianliang.workflow.time_quotes import quoted_free_periods, quoted_party, retain_quoted_day_windows, retain_quoted_rest
from bianliang.workflow.walking_limit import resolve_walking_limit
from bianliang.workflow.traveler_notes import apply_traveler_notes

CHANGE_KINDS = ("requirement_changes", "interest_changes")


def raw_requirement(change, channel):
    raw = change.model_dump(exclude={"quote", "part_quotes"})
    raw["provenance"] = {"channel": channel, "quote": change.quote}
    return raw


def relaxes(previous, change):
    # 对话里把已填的具体起终点改成不固定，会少算去程或回程，要游客确认；条件页上直接选不受影响
    if change.field in ("start_point", "end_point"):
        return previous["state"] == "value" and change.state == "unlimited"
    if previous["strength"] != "hard":
        return False
    if change.state != "value" or change.strength != "hard":
        return True
    old, new = previous["value"], change.value
    if change.field == "budget":
        keys = ("currency", "per", "period", "mode")
        return (new["amount_minor"] > old["amount_minor"]
                or any(new.get(key) != old.get(key) for key in keys)
                or budget_categories(new.get("categories")) != budget_categories(old.get("categories")))
    if change.field == "walking_limit":
        return new["max_km"] > old["max_km"]
    if change.field == "dietary_exclusions":
        normalized = [DietaryExclusion.model_validate(entry) for entry in new]
        return any(DietaryExclusion.model_validate(entry) not in normalized for entry in old)
    if change.field == "spiciness":
        return ["none", "mild", "hot"].index(new["max"]) > ["none", "mild", "hot"].index(old["max"])
    if change.field == "session_preferences":
        return any(item not in new or (preference["date"] is not None and new[item].get("date") != preference["date"])
                   or new[item]["window"]["start"] < preference["window"]["start"]
                   or new[item]["window"]["end"] > preference["window"]["end"] for item, preference in old.items())
    return False


def interest_diff(session, trip, change):
    item = session.get(CatalogItem, change.item_id)
    if item is None or (item.publish_status != "published" and change.action != "remove"):
        raise InvalidChange("catalog_item_unavailable")
    snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    entry = next((row for row in snapshot.entries if row["item_id"] == change.item_id), None) if snapshot else None
    active = active_item(session, trip.trip_id, change.item_id)
    active_entry = {"priority": active.priority, "rank": active.rank, "expression": active.expression} if active else None
    preserve_priority = change.action == "add" and change.priority is None
    before = active_entry if preserve_priority else entry or active_entry
    if change.action == "adopt_backup" and change.priority not in ("must", "want"):
        raise InvalidChange("priority_required")
    if change.action == "adopt_backup" and (not before or before["priority"] != "backup"):
        raise InvalidChange("not_backup")
    if change.action in ("change_priority", "remove") and before is None:
        raise InvalidChange("interest_not_found")
    if change.action == "change_priority" and change.priority is None:
        raise InvalidChange("priority_required")
    diff = change.model_dump(exclude={"timing"})
    if preserve_priority:
        diff["priority"] = before["priority"] if before else "want"
    if before and (preserve_priority or ("rank" not in change.model_fields_set and before["priority"] == diff["priority"])):
        diff["rank"] = before.get("rank")
    payload = {"change": diff, "object": change.item_id, "from": before,
               "to": None if change.action == "remove" else {"priority": diff["priority"], "rank": diff["rank"]}}
    already_present = change.action == "add" and active is not None and active.priority == diff["priority"]
    return payload, already_present, active_entry


def unchanged_timing(before, timing):
    if not timing:
        return True
    after = merged_timing(before["expression"].get("timing", {}), timing)
    return preference(before) == preference({"expression": {"timing": after}})


def original_indexes(outcome, kind):
    malformed = {row["index"] for row in outcome.rejected if row.get("kind") == kind}
    if kind == "groups":
        malformed.update(row["group_index"] for row in outcome.normalized if row["action"] == "removed_empty")
    return [i for i in range(len(outcome.raw_result.get(kind, []))) if i not in malformed]


def group_layout(outcome, rejected):
    grouped, groups, counts = set(), [], {}
    # A malformed group must never release its cancel action for independent application.
    for raw in outcome.raw_result.get("groups", []):
        actions = raw.get("actions", []) if isinstance(raw, dict) else []
        for ref in actions if isinstance(actions, list) else []:
            if isinstance(ref, dict) and ref.get("kind") in CHANGE_KINDS and type(ref.get("index")) is int:
                if 0 <= ref["index"] < len(outcome.raw_result.get(ref["kind"], [])):
                    grouped.add((ref["kind"], ref["index"]))
    originals = {kind: original_indexes(outcome, kind) for kind in CHANGE_KINDS}
    group_indexes = original_indexes(outcome, "groups")
    for group in outcome.result.groups:
        for ref in group.actions:
            key = (ref.kind, ref.index)
            counts[key] = counts.get(key, 0) + 1
    for index, group in zip(group_indexes, outcome.result.groups):
        refs = [(ref.kind, ref.index) for ref in group.actions]
        if any(index < 0 or index >= len(getattr(outcome.result, kind)) for kind, index in refs):
            reason = "invalid_group_reference"
        elif any(counts[ref] > 1 for ref in refs):
            reason = "duplicate_group_reference"
        else:
            groups.append((group, refs, uuid4()))
            continue
        rejected.append({"kind": "group", "index": index, "group_key": group.group_key, "reason": reason})
    return grouped, groups, originals


def checked_requirement(session, trip, change, channel, document):
    previous = document.get(change.field)
    if change.state == "value" and change.strength is None and (
            change.field == "dietary_exclusions" or previous and previous["strength"] == "hard"):
        change = change.model_copy(update={"strength": "hard"})
    raw = raw_requirement(change, channel)
    parsed, adopted = requirements.preview_change(session, trip, raw, document)
    if adopted["state"] == "value":
        checked_requirement_items(session, change.field, adopted["value"])
    payload = {"change": change.model_dump(), "object": change.field, "from": previous,
               "to": {key: adopted[key] for key in ("state", "value", "strength")}}
    return raw, adopted, payload, relaxes(previous, parsed)


def checked_requirement_items(session, field, value):
    identities = []
    if field in ("visit_durations", "session_preferences"):
        identities = list(value)
    elif field == "entry_authorizations":
        identities = [entry["for_item_id"] for entry in value]
    elif field == "meal_authorizations":
        identities = [entry["item_id"] for entry in explicit_meals({"state": "value", "value": value})["snack_substitutions"]]
    for identity in identities:
        item = session.get(CatalogItem, identity)
        if item is None or item.publish_status != "published":
            raise InvalidChange("catalog_item_unavailable")


def check_changes(session, trip, text, channel, outcome, grouped, groups, originals, rejected, identities, *,
                  now=None, today=None, previous_timing=None, replan_answer_index=None, recent_messages=()):
    from bianliang.workflow.replanning import local_time

    document, group_documents = requirements.current_document(session, trip), {}
    membership = {ref: group_id for _, refs, group_id in groups for ref in refs}
    direct, interests, candidates, question_cards = [], [], {}, []
    day_window_receipt, direct_day_windows, pending = {}, [], {}
    for kind in CHANGE_KINDS:
        ordered = list(enumerate(getattr(outcome.result, kind)))
        if kind == "requirement_changes":
            ordered.sort(key=lambda pair: pair[1].field != "dates")
        for index, change in ordered:
            if kind == "requirement_changes" and index == replan_answer_index:
                continue
            key = (kind, index)
            is_grouped = (kind, originals[kind][index]) in grouped
            target = {"field": change.field} if kind == "requirement_changes" else {}
            history_source = None
            quote_rejection = {"kind": kind, "index": index, "reason": "quote_not_in_message", **target}
            if not quoted(change.quote, text):
                if kind == "requirement_changes":
                    history_source = next((row for row in reversed(recent_messages)
                                           if row.role == "user" and quoted(change.quote, row.content)), None)
                if history_source is None:
                    rejected.append(quote_rejection)
                    continue
            if (kind == "requirement_changes" and change.field == "walking_limit"
                    and outcome.result.replan_request and outcome.result.replan_request.walking == "reduce"):
                rejected.append({"kind": kind, "index": index, "field": change.field, "reason": "scoped_walking_only"})
                continue
            defaulted_windows = []
            free_periods = {}
            try:
                if kind == "interest_changes":
                    proposal_kind = {"add": "add_interest", "remove": "remove_interest"}.get(change.action, change.action)
                    payload, already_present, active_entry = interest_diff(session, trip, change)
                    if change.item_id not in identities:
                        raise InvalidChange("item_not_grounded")
                    if change.action == "remove" and active_entry is None and (trip.current_itinerary_version_id or has_initial_candidate(session, trip)):
                        raise InvalidChange("interest_not_found")
                    if change.action != "remove":
                        dates = requirements.dates_value(document)
                        timing = {}
                        if change.timing:
                            timing, from_previous, reasons = ground_interest_timing(
                                change.timing, text, previous_timing, dates, local_time(now).date())
                            rejected.extend({"kind": "interest_timing", "item_id": change.item_id, "reason": reason}
                                            for reason in reasons)
                            if timing:
                                payload["change"].update(timing=timing, timing_quote=text)
                                if from_previous:
                                    payload["change"].update(timing_quote=previous_timing[0], quote_turn="previous")
                        if timing and active_entry and dates and (trip.current_itinerary_version_id or has_initial_candidate(session, trip)):
                            day = preference({"expression": {"timing": timing}}, dates["start_date"]).get("date")
                            if day and requirements.outside_dates([day], dates):
                                raise InvalidChange("outside_dates")
                        if already_present and change.priority is None and unchanged_timing(payload["from"], timing):
                            continue
                    if is_grouped:
                        candidates[key] = (proposal_kind, payload)
                    else:
                        interests.append((payload, already_present, active_entry))
                    continue
                group_id = membership.get(key)
                draft = group_documents.setdefault(group_id, deepcopy(document)) if group_id else document
                if (change.field in STOP_FIELDS.values() and change.state == "value" and isinstance(change.value, dict)
                        and (trip.current_itinerary_version_id or has_initial_candidate(session, trip))):
                    if not change.value or not set(change.value).issubset(identities):
                        raise InvalidChange("item_not_grounded")
                    if any(active_item(session, trip.trip_id, item_id) is None for item_id in change.value):
                        raise InvalidChange("interest_not_found")
                    change = change.model_copy(update={"value": stop_values(draft, change.field, change.value)})
                source_text = history_source.content if history_source is not None else text
                if change.field == "party" and change.state == "value":
                    change = change.model_copy(update={"value": quoted_party(change.value, source_text)})
                change, card = resolve_walking_limit(change, source_text)
                if card:
                    question_cards.append(("walking_limit", card))
                    continue
                change, card = resolve_budget(change, text, draft["budget"], requirements.dates_value(draft))
                if card:
                    if history_source is not None:
                        rejected.append(quote_rejection)
                        continue
                    if card["strength"] is None and document["budget"]["strength"] == "hard":
                        card["strength"] = "hard"
                    question_cards.append(("budget", card))
                    continue
                if change.field == "day_windows" and change.state == "value":
                    proposed_day_window = change
                    if change.strength is not None:
                        raise InvalidChange("invalid_strength")
                    previous = effective_value(draft, "day_windows")
                    reference_day = local_time(history_source.created_at).date() if history_source is not None else today
                    dates = requirements.dates_value(draft)
                    boundaries = quoted_free_periods(change.quote, source_text, span=dates,
                                                     today=reference_day or local_time(now).date())
                    windows, inherited = retain_quoted_day_windows(previous, change.value, change.quote, source_text,
                                                                   free_periods=boundaries)
                    overrides = change.value.get("overrides", {})
                    for day, edges in boundaries.items():
                        if adopted := [edge for edge, clock in overrides.get(day, {}).items() if (edge, clock) in edges]:
                            free_periods[day] = adopted
                    if (dates is None and not is_grouped and history_source is None and len(boundaries) == 1
                            and previous["overrides"].keys() & free_periods.keys()):
                        previous = {**previous, "overrides": {day: window for day, window in previous["overrides"].items()
                                                               if day not in free_periods}}
                        windows, inherited = retain_quoted_day_windows(previous, change.value, change.quote, source_text,
                                                                       free_periods=boundaries)
                    if uses_default(draft, "day_windows"):
                        defaulted_windows = inherited
                    change = change.model_copy(update={"value": windows})
                if change.field == "rest" and change.state == "value":
                    rest, dropped = retain_quoted_rest(change.value, change.quote, source_text)
                    if dropped:
                        rejected.append({"kind": "rest_window", "reason": "rest_time_not_in_quote", "index": index})
                    change = change.model_copy(update={"value": rest})
                raw, adopted, payload, relaxation = checked_requirement(session, trip, change, channel, draft)
                if (change.field == "session_preferences" and adopted["state"] == "value"
                        and not set(adopted["value"]).issubset(identities)):
                    raise InvalidChange("item_not_grounded")
                if history_source is not None:
                    payload.update(quote_turn="history", message_id=str(history_source.message_id))
                if not is_grouped and not relaxation and history_source is None:
                    direct.append(raw)
                    document[change.field] = adopted
                    if change.field == "day_windows":
                        if change.state == "value":
                            direct_day_windows.append(proposed_day_window)
                        day_window_receipt = {
                            "defaulted_windows": [row for row in defaulted_windows if row["date"] not in free_periods],
                            "free_periods": free_periods,
                        }
                else:
                    candidates[key] = ("relax_requirement", payload)
                    if group_id:
                        draft[change.field] = adopted
            except InvalidChange as error:
                if error.reason == "overrides_need_dates" and free_periods and not is_grouped:
                    title = "先填写出行日期，再设置当天的自由活动时间"
                    if history_source is None and len(boundaries) == 1:
                        for day, edges in free_periods.items():
                            pending[day] = period_entry(day, windows["overrides"][day], edges,
                                                        raw_requirement(change, channel)["provenance"])
                        title = "请填写出行日期，让已记下的自由活动时间生效"
                    question_cards.append(("dates", {"title": title, "purpose": "requirement_gap"}))
                    continue
                rejection = {"kind": kind, "index": index, "reason": error.reason, **target,
                             **({"s3_reason": error.reason} if kind == "requirement_changes" else {})}
                if error.reason == "window_crosses_midnight" and defaulted_windows:
                    conflicts = [
                        {**entry, "equal": window["start"] == window["end"]}
                        for entry in defaulted_windows
                        if (window := window_for_day(windows, entry["date"]))["start"] >= window["end"]
                    ]
                    if conflicts:
                        rejection["defaulted_windows"] = conflicts
                rejected.append(rejection)
            except (KeyError, TypeError, ValueError):
                rejected.append({"kind": kind, "index": index, "reason": "invalid_value", **target})
    return direct, interests, candidates, question_cards, day_window_receipt, direct_day_windows, pending


def save_proposals(session, trip, turn_id, candidates, grouped, groups, originals, applied, rejected, identities):
    versions = proposal_versions(trip)

    def propose(kind, payload, group_id=None, premise=None, status="not_needed"):
        row = ChangeProposal(trip_id=trip.trip_id, kind=kind, payload=payload, group_id=group_id,
                             premise=premise, premise_status=status, expected_versions=versions, source_turn_id=turn_id)
        session.add(row)
        session.flush()
        applied.append({"kind": "proposal", "proposal_id": str(row.proposal_id), "proposal_kind": kind})

    consumed = set()
    for group, refs, group_id in groups:
        consumed.update(refs)
        if any(ref not in candidates for ref in refs):
            rejected.append({"kind": "group", "group_key": group.group_key, "reason": "group_item_rejected"})
            continue
        premise = group.premise.model_dump()
        status, evidence = premise_status(session, premise)
        if evidence.get("reason") in ("invalid_window", "invalid_date", "program_unavailable"):
            rejected.append({"kind": "group", "group_key": group.group_key, "reason": "invalid_premise"})
            continue
        if premise["item_id"] not in identities:
            rejected.append({"kind": "group", "group_key": group.group_key, "reason": "item_not_grounded"})
            continue
        for order, ref in enumerate(refs):
            kind, payload = candidates[ref]
            propose(kind, {**payload, "action_order": order, "premise_evidence": evidence}, group_id, premise, status)
        if status != "satisfied":
            rejected.append({"kind": "group", "group_key": group.group_key,
                "reason": "premise_failed" if status == "failed" else "premise_pending", "gaps": evidence})
    for key, (kind, payload) in candidates.items():
        if key not in consumed and (key[0], originals[key[0]][key[1]]) not in grouped:
            propose(kind, payload)


def apply_condition_questions(session, trip, conversation_id, cards, applied):
    budget_question = None
    for field, card in cards:
        if field == "walking_limit":
            if any(row["kind"] == "requirement" and row["field"] == field for row in applied):
                continue
            question = covering_question(requirements.list_questions(session, trip.trip_id), [field])
            if question is not None:
                if "walking_limit_quote" not in question.card:
                    question.card = (card if question.fields == [field] else
                                     {**question.card, "walking_limit_quote": card["walking_limit_quote"]})
                if question.conversation_ref is None:
                    question.conversation_ref = conversation_id
                continue
        question = requirements.ask_question(session, trip.trip_id, [field], card, reask=True)
        question.card = card
        question.conversation_ref = conversation_id
        applied.append({"kind": "question", "question_id": str(question.question_id)})
        if field == "budget":
            budget_question = question
    return budget_question


def apply_questions_and_planning(session, trip, owner, conversation_id, turn_id, result, applied, rejected,
                                 *, text, context, now, requirements_before=None, interests_before=None,
                                 refresh_candidate=False, card_day_windows=(), budget_question=None):
    planning_requested = requests_planning(result)
    key_fields = {field for field, spec in FIELD_REGISTRY.items() if spec.key}
    collect_gaps = trip.lifecycle in BEFORE_DEPARTURE
    ask_for_gaps = planning_requested or refresh_candidate or any(
        row["kind"] == "requirement" and row["field"] in key_fields for row in applied)
    for request in result.questions:
        fields = [field for field in request.fields if field not in DEFAULT_VALUES]
        if "walking_limit" in fields:
            pending_walking = (question for question in requirements.list_questions(session, trip.trip_id)
                               if "walking_limit_quote" in question.card)
            if covering_question(pending_walking, ["walking_limit"]):
                fields.remove("walking_limit")
        if not fields:
            continue
        if collect_gaps and not key_fields.isdisjoint(fields):
            ask_for_gaps = True
            continue
        try:
            question = requirements.ask_question(session, trip.trip_id, fields, request.card.model_dump(exclude_none=True))
            if isinstance(question, Question):
                question.conversation_ref = conversation_id
                applied.append({"kind": "question", "question_id": str(question.question_id)})
        except RequirementError as error:
            rejected.append({"kind": "question", "reason": error.body["detail"], "s3_reason": error.body["detail"]})
    if result.arrange_request or planning_requested:
        dates_saved = any(row["kind"] == "requirement" and row["field"] == "dates" for row in applied)
        dates_quote = next((change.quote for change in result.requirement_changes if change.field == "dates"),
                           None) if dates_saved else None
        card = arrange_card_if_eligible(session, trip, result.arrange_request, text, now=now,
                                        day_windows=card_day_windows, dates_quote=dates_quote)
        if card is not None:
            applied.append(card)
            return
    if collect_gaps and ask_for_gaps:
        missing = requirements.missing_fields(requirements.current_document(session, trip))
        question, created = ensure_gap_question(session, trip, conversation_id, missing)
        if created:
            applied.append({"kind": "question", "question_id": str(question.question_id)})
    if any(row.get("defaulted_windows") for row in rejected):
        return
    if budget_question is not None and (planning_requested or refresh_candidate):
        # 对话理解总纲 v1.4 第 3 节第 3 条：要问预算口径时先不排，答完卡片再排（见 gaps.continue_after_answer）。
        for question in [budget_question, *requirements.list_questions(session, trip.trip_id)]:
            if question.status == "open" and question.card.get("purpose") not in REPLAN_QUESTION_PURPOSES:
                question.card = {**question.card, "then_plan": True}
        others = set(requirements.missing_fields(requirements.current_document(session, trip))) - {"budget"}
        applied.append({"kind": "planning_held",
                        "text": "把上面这些填完就开始安排。" if collect_gaps and others else "答完预算就开始安排。"})
        return
    if planning_requested and trip.current_itinerary_version_id:
        from bianliang.assistant.contract import ReplanRequest
        from bianliang.workflow.replanning import apply_replan, full_replan

        if full_replan(text) or not any(row["kind"] == "adjustment" for row in applied):
            apply_replan(session, trip, owner, conversation_id, turn_id, text, ReplanRequest(quote=text),
                         context or {}, [], applied, rejected, now=now, requirements_before=requirements_before,
                         interests_before=interests_before)
    elif refresh_candidate or result.planning_request or (collect_gaps and planning_requested):
        failure_kind = "planning_request" if planning_requested else "auto_replan"
        try:
            job, created = create_initial_job(session, trip, owner, turn_id, refresh_candidate=refresh_candidate)
            applied.append({"kind": "job", "job_id": str(job.job_id), "created": created})
        except JobError as error:
            rejected.append({"kind": failure_kind, **error.body})
        except WorkspaceError as error:
            rejected.append({"kind": failure_kind, "detail": error.detail})


def record_adjustment(adjustment, applied, rejected):
    if adjustment:
        if adjustment.get("detail"):
            rejected.append({"kind": "replan_request", **adjustment})
        else:
            applied.append({"kind": "adjustment", **adjustment})


def record_interests(interests, snapshot, applied):
    saved = {entry["item_id"]: entry for entry in snapshot.entries}
    timed_items = set()
    changed = False
    for payload, already_present, active_entry in interests:
        change = payload["change"]
        receipt = {"kind": "interest", **{key: change[key] for key in ("action", "item_id", "priority", "rank")},
                   "already_present": already_present}
        previous = payload["from"] or {}
        entry = saved.get(change["item_id"])
        if entry is None or active_entry is None:
            changed |= entry is not active_entry
        else:
            changed |= (entry["priority"], entry["rank"], preference(entry)) != (
                active_entry["priority"], active_entry["rank"], preference(active_entry))
        if ("timing" in change and entry and change["item_id"] not in timed_items
                and preference(previous) != preference(entry)):
            receipt.update(timing=entry["expression"]["timing"], previous_priority=previous.get("priority"))
            timed_items.add(change["item_id"])
        applied.append(receipt)
    return changed


def conversation_replan_answer(session, trip, question, index, outcome, grouped, originals, text, channel, rejected):
    from bianliang.requirements.schemas import AnswerQuestion
    from bianliang.workflow.replan_questions import validate_replan_answer

    change = outcome.result.requirement_changes[index]
    try:
        if not quoted(change.quote, text):
            raise RequirementError(422, "quote_not_in_message")
        if ("requirement_changes", originals["requirement_changes"][index]) in grouped:
            raise RequirementError(422, "invalid_replan_answer")
        return validate_replan_answer(session, trip, question, AnswerQuestion(
            expected_revision=trip.requirement_revision, answers=[raw_requirement(change, channel)]))
    except RequirementError as error:
        rejected.append({"kind": "replan_request", **error.body})
        return None


def apply_result(session, trip, owner, conversation_id, turn_id, text, channel, outcome, identities, *,
                 message_id, context=None, now=None, previous_timing=None, recent_messages=()):
    from bianliang.workflow.replan_questions import pending_replan_answer, resume_replan_question
    from bianliang.workflow.replanning import full_replan

    applied, rejected = [], list(outcome.rejected)
    if trip is not None:
        trip = get_trip(session, trip.trip_id, owner, lock=True)
    additions = list(zip(original_indexes(outcome, "traveler_notes"), outcome.result.traveler_notes)) if outcome.result.traveler_notes else []
    removals = list(zip(original_indexes(outcome, "traveler_note_removals"), outcome.result.traveler_note_removals)) if outcome.result.traveler_note_removals else []
    apply_traveler_notes(session, trip, text, message_id, additions, removals, context or {}, applied, rejected)
    if trip is None:
        return applied, rejected
    result = outcome.result
    grouped, groups, originals = group_layout(outcome, rejected)
    replan_question, answer_index = pending_replan_answer(session, trip, conversation_id, result) or (None, None)
    answer = conversation_replan_answer(session, trip, replan_question, answer_index, outcome, grouped, originals,
                                       text, channel, rejected) if replan_question is not None else None
    direct, interests, candidates, question_cards, day_window_receipt, direct_day_windows, pending = check_changes(
        session, trip, text, channel, outcome, grouped, groups, originals, rejected, identities,
        now=now, today=date.fromisoformat(context["today"]) if context and context.get("today") else None,
        previous_timing=previous_timing, replan_answer_index=answer_index, recent_messages=recent_messages)
    if result.replan_request:
        from bianliang.workflow.replanning import filter_time_changes

        direct = filter_time_changes(session, trip, result.replan_request, direct, context or {}, now, rejected)
    route_planning = not result.replan_request and replan_question is None
    card_day_windows = ()
    if (route_planning and any(row["field"] == "day_windows" for row in direct)
            and (result.arrange_request or requests_planning(result))):
        priority_changes = {payload["object"]: (payload["to"] or {}).get("priority") for payload, _, _ in interests}
        if arrange_eligible(session, trip, priority_changes=priority_changes):
            card_day_windows = direct_day_windows
            direct = [row for row in direct if row["field"] != "day_windows"]
    scoped_replan = bool(result.replan_request or answer is not None)
    full_interest_replan = bool(interests and trip.current_itinerary_version_id and replan_question is None
                                and requests_planning(result) and full_replan(text))
    defer_interest_adjustment = scoped_replan or full_interest_replan
    written = save_plan_inputs(session, trip, owner, direct, [payload for payload, _, _ in interests],
                               channel=channel, defer=defer_interest_adjustment, now=now, pending=pending)
    before, interests_before = written.requirements_before, written.interests_before
    if written.patch:
        requested_fields = {change["field"] for change in direct}
        for row in written.patch.applied:
            if row["field"] not in requested_fields:
                continue
            saved = {"kind": "requirement", "field": row["field"], "revision": written.patch.revision}
            if row["field"] == "day_windows":
                saved.update({key: value for key, value in day_window_receipt.items() if value})
            applied.append(saved)
        applied.extend({"kind": "free_period_notice", "text": notice} for notice in written.patch.free_period_notices)
        applied.extend({"kind": "free_period_notice", "text": f"已记下 {entry.label}自己安排，填好出行日期后生效。"}
                       for entry in written.patch.pending_free_periods if str(entry.date) in pending)
    rejected.extend({**row, "s3_reason": row["reason"]} for row in written.rejected)
    interests_changed = False
    if interests:
        interests_changed = record_interests(interests, written.snapshot, applied)
    record_adjustment(written.adjustment, applied, rejected)
    save_proposals(session, trip, turn_id, candidates, grouped, groups, originals, applied, rejected, identities)
    budget_question = apply_condition_questions(session, trip, conversation_id, question_cards, applied)
    if answer is not None:
        try:
            with session.begin_nested():
                resumed = resume_replan_question(session, trip, replan_question, owner, answer, turn_id=turn_id,
                                                 now=now, requirements_before=before, interests_before=interests_before)
            applied.extend(resumed)
        except RequirementError as error:
            rejected.append({"kind": "replan_request", **error.body})
    elif result.replan_request:
        from bianliang.workflow.replanning import apply_replan

        time_requested = any(row.field == "day_windows" for row in result.requirement_changes)
        time_saved = any(row["kind"] == "requirement" and row["field"] == "day_windows" for row in applied)
        if trip.current_itinerary_version_id is None:
            rejected.append({"kind": "replan_request", "detail": "no_itinerary"})
        elif time_requested and not time_saved:
            rejected.append({"kind": "replan_request", "detail": "replan_changes_not_saved"})
        else:
            apply_replan(session, trip, owner, conversation_id, turn_id, text, result.replan_request,
                         context or {}, outcome.tool_calls, applied, rejected, now=now, requirements_before=before,
                         interests_before=interests_before)
    if result.coverage_exception:
        from bianliang.workflow.coverage import propose_exception

        propose_exception(session, trip, turn_id, text, result.coverage_exception, applied, rejected)
    if route_planning:
        apply_questions_and_planning(session, trip, owner, conversation_id, turn_id, result, applied, rejected,
                                     text=text, context=context, now=now, card_day_windows=card_day_windows,
                                     budget_question=budget_question,
                                     requirements_before=before if full_interest_replan else None,
                                     interests_before=interests_before if full_interest_replan else None,
                                     refresh_candidate=(before is not None or interests_changed)
                                     and has_initial_candidate(session, trip))
    if defer_interest_adjustment and (before is not None or interests_before is not None) and not any(
            row["kind"] == "replan" for row in applied):
        from bianliang.planning.input_adjustments import queue_adjustment

        record_adjustment(queue_adjustment(session, trip, requirements_before=before, interests_before=interests_before,
                                           now=now), applied, rejected)
    session.flush()
    return applied, rejected
