from datetime import date
from uuid import UUID

from sqlalchemy import select

from bianliang.content.maintenance.records import canonical
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planning.availability import available_prices, available_program_inclusions
from bianliang.planning.costs import match_program_inclusion, ticket_available, ticket_coverage
from bianliang.content.show_schedule import SHOW_KIND
from bianliang.content.opening import REGULAR_KIND, regular_matches
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.opening_checks import day_issue
from bianliang.planning.prepare import prepare, value
from bianliang.planning.transfers import Estimate, Gap
from bianliang.workspace.models import FactGap, InterestSnapshot

SESSION_FIELDS = {"sessions", "session_end", "session_time"}
PRICE_FIELDS = {"price", "prices", "price_rules", "amount_minor", "ticket_price", "food_price"}


def family(field):
    return "sessions" if field in SESSION_FIELDS else "price" if field in PRICE_FIELDS else field


class FrozenTransfers:
    def __init__(self, frozen):
        self.estimates = {(row.get("date") or frozen.get("date"), row["from_loc"], row["to_loc"]): row
                          for row in frozen.get("transfers", [])}

    def estimate(self, origin, destination, modes, day):
        row = self.estimates.get((str(day), origin.loc_id, destination.loc_id))
        if row and row["mode"] in modes:
            return Estimate(row["minutes"], row["mode"], row["source_ref"])
        return Gap("transfer_not_rechecked")


def prepare_current(session, trip, *, snapshot_id="resume-preflight", replan_scope=None):
    from bianliang.requirements.service import current_document
    from bianliang.workspace.lodging import choices, commitments, columns
    from bianliang.planning.facts import json_value
    from bianliang.workspace.coverage import active_exceptions

    interests = session.get(InterestSnapshot, trip.current_interest_snapshot_id)
    document = current_document(session, trip)
    dates = value(document, "dates")
    replan = None
    if replan_scope:
        from bianliang.planning.replan import freeze_context, validate_scope

        replan = freeze_context(session, trip, validate_scope(replan_scope, document, lifecycle=trip.lifecycle))
    return prepare(snapshot_id, interests.entries, document, interests.participating_groups,
                   date.fromisoformat(dates["start_date"]), load_facts(session), FrozenTransfers({}),
                   lodging={"overnights": [{key: json_value(val) for key, val in columns(row).items()}
                                            for row in choices(session, trip.trip_id)],
                            "commitments": [{key: json_value(val) for key, val in columns(row).items()}
                                            for row in commitments(session, trip.trip_id)]}, replan=replan,
                   # The resumed worker looks up missing hotels before asking the visitor to choose.
                   provisional=True, coverage_exceptions=active_exceptions(session, trip),
                   interest_snapshot_id=str(trip.current_interest_snapshot_id),
                   # 判断旧缺口还在不在要看全部门店：筛掉的店的缺口不能当成已不适用。
                   prune_vendors=False)


def target_key(gap, rows):
    kind, object_id = canonical(gap.object_type), gap.object_id
    if object_id in rows["catalog"]:
        return "catalog_item", object_id
    return kind, object_id


def linked_targets(kind, object_id, row, rows):
    targets = {(kind, str(object_id))}
    if kind == "catalog_item":
        target = row.get("item_type")
        targets.add((target, row.get(str(target) + "_id")))
    if kind in ("show_session", SHOW_KIND):
        targets.add(("program", row.get("program_id")))
    elif kind in ("opening_rule", REGULAR_KIND, "place_entrance", "vendor"):
        targets.add(("place", row.get("place_id")))
    elif kind == "food_supply":
        targets.update({("food", row.get("food_id")), ("vendor", row.get("vendor_id"))})
    elif kind in ("price_rule", "fact_evidence"):
        targets.add((canonical(row.get("object_type")), row.get("object_id")))
    elif kind == "ticket_coverage":
        targets.add((canonical(row.get("covered_type")), row.get("covered_id")))
    elif kind == "program_ticket_inclusion":
        targets.add(("program", row.get("program_id")))
    elif kind == "source":
        targets.update(("program", rule["program_id"]) for rule in rows.get(SHOW_KIND, {}).values()
                       if rule["source_id"] == object_id)
        for evidence in rows["evidence"].values():
            if evidence["source_id"] == object_id:
                target = canonical(evidence["object_type"])
                if target in ("source", "fact_evidence"):
                    targets.add((target, evidence["object_id"]))
                    continue
                key = {"show_session": "session", "food_supply": "supply", "catalog_item": "catalog"}.get(target, target)
                fact = rows.get(key, {}).get(evidence["object_id"], {})
                targets.update(linked_targets(target, evidence["object_id"], fact, rows))
    if kind == "fact_evidence":
        target, target_id = canonical(row.get("object_type")), row.get("object_id")
        key = {"show_session": "session", "food_supply": "supply", "catalog_item": "catalog"}.get(target, target)
        if target not in ("source", "fact_evidence"):
            targets.update(linked_targets(target, target_id, rows.get(key, {}).get(target_id, {}), rows))
    places = {object_id for target, object_id in targets if target == "place"}
    if places:
        for program in rows["program"].values():
            next_id, seen = program["place_id"], set()
            while next_id and next_id not in seen:
                seen.add(next_id)
                if next_id in places:
                    targets.add(("program", program["program_id"]))
                    break
                next_id = rows["place"].get(next_id, {}).get("parent_place_id")
        targets.update(("vendor", vendor["vendor_id"]) for vendor in rows["vendor"].values() if vendor["place_id"] in places)
    vendors = {object_id for target, object_id in targets if target == "vendor"}
    targets.update(("food", supply["food_id"]) for supply in rows["supply"].values() if supply["vendor_id"] in vendors)
    targets.update(("catalog_item", item["item_id"]) for item in rows["catalog"].values()
                   if (item["item_type"], item.get(item["item_type"] + "_id")) in targets)
    return targets


def relevant(gap, published_objects, rows):
    key = target_key(gap, rows)
    for event in published_objects:
        kind = event["object_type"]
        for row in (event.get("before"), event.get("after")):
            if not row:
                continue
            schedule_row, schedule_kind = row, kind
            if kind == "fact_evidence":
                target = canonical(row["object_type"])
                lookup = {"show_session": "session", "food_supply": "supply", "catalog_item": "catalog"}.get(target, target)
                schedule_row = rows.get(lookup, {}).get(row["object_id"], row)
                schedule_kind = target
            if schedule_row.get("business_date") and gap.target_date and schedule_row["business_date"] != gap.target_date.isoformat():
                continue
            if schedule_kind in (REGULAR_KIND, SHOW_KIND) and gap.target_date and "valid_from" in schedule_row and not regular_matches(schedule_row, gap.target_date):
                continue
            if schedule_kind in ("show_session", SHOW_KIND) and family(gap.field) != "sessions":
                continue
            if schedule_kind in ("opening_rule", REGULAR_KIND):
                if gap.field == "meal_vendor":
                    if any(vendor["place_id"] == schedule_row.get("place_id") for vendor in rows["vendor"].values()):
                        return True
                elif gap.field != "opening_rules":
                    continue
            if kind == "food_supply" and gap.field not in ("supply", "opening_rules", "diet_unverified"):
                continue
            if kind in ("price_rule", "program_ticket_inclusion") and family(gap.field) != "price":
                continue
            if key in linked_targets(kind, event["object_id"], row, rows):
                return True
    return False


def original_gap(snapshot, gap):
    return next((row for row in snapshot.fact_snapshot.get("gaps", []) if row.get("gap_id") == str(gap.gap_id)),
                {"field": gap.field, "object_type": gap.object_type, "object_id": gap.object_id})


def matching_gaps(prepared, old):
    return [row for row in prepared["gaps"] if family(row["field"]) == family(old["field"])
            and (old["field"] != "transfer" or all(not old.get(key) or row.get(key) == old[key]
                                                  for key in ("date", "requirement")))
            and (not old.get("meal") or row.get("meal") == old["meal"])
            and (row.get("item_id") == old["item_id"] if old.get("item_id") else
                 (canonical(row["object_type"]), row["object_id"]) == (canonical(old["object_type"]), old["object_id"]))]


def check_gap(session, gap, rows, prepared_cache):
    if gap.target_date and family(gap.field) in {"price", "opening_rules"}:
        kind, object_id = canonical(gap.object_type), gap.object_id
        if object_id in rows["catalog"]:
            item = rows["catalog"][object_id]
            kind, object_id = item["item_type"], item[item["item_type"] + "_id"]
        if family(gap.field) == "price":
            facts = Facts(rows)
            prices = available_prices(facts, kind, object_id, gap.target_date)
            if prices:
                return True, []
            if kind == "program":
                inclusions = available_program_inclusions(facts, object_id, gap.target_date)
                if not inclusions:
                    return False, ["dated_price_with_source_required"]
                if gap.job_ref:
                    # 关联了原规划任务时，走下方完整 prepare 核对原行程的实际入园票种与费用。
                    pass
                else:
                    status, _ = match_program_inclusion(inclusions, None)
                    has_separate = any(row["inclusion_status"] == "separate_ticket" for row in inclusions)
                    program = facts.get("program", object_id) or {}
                    place_id = program.get("place_id")
                    park_priced = False
                    if place_id:
                        park_ids, current_place = set(), place_id
                        while current_place and current_place not in park_ids:
                            park_ids.add(current_place)
                            current_place = (facts.get("place", current_place) or {}).get("parent_place_id")
                        coverage = ticket_coverage(facts)
                        products = facts.rows.get("ticket_product", {})
                        park_priced = any(
                            available_prices(facts, "place", pid, gap.target_date)
                            or any(
                                ticket_available(products.get(tid) or {}, gap.target_date)
                                and available_prices(facts, "ticket_product", tid, gap.target_date)
                                for tid in coverage.get(("place", pid), ())
                            )
                            for pid in park_ids
                        )
                    if status == "included_in_park_ticket" and not has_separate and park_priced:
                        return True, []
                    return False, ["dated_price_with_source_required"]
            else:
                return False, ["dated_price_with_source_required"]
        if kind in {"place", "vendor", "food"}:
            # Another supplier may satisfy a dish while this specific shop still has no hours.
            item = {"item_type": kind, kind + "_id": object_id}
            issue = day_issue(Facts(rows), item, gap.target_date, {"start": "00:00", "end": "24:00"}, None)
            if issue and issue["reason"] == "unknown":
                return False, ["vendor_dated_rule_missing" if kind == "vendor" else "dated_rule_missing"]
            if issue and issue["reason"] == "closed":
                return False, ["place_closed"]
            return True, []
    try:
        job_id = UUID(gap.job_ref)
    except (TypeError, ValueError):
        return False, ["planning_input_required"]
    job = session.get(PlanningJob, job_id)
    if job is None or job.trip_id != gap.trip_id:
        return False, ["planning_input_required"]
    snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
    cache_key = (job_id, gap.target_date)
    if cache_key not in prepared_cache:
        frozen = snapshot.fact_snapshot
        if not frozen:
            return False, ["fact_snapshot_required"]
        prepared_cache[cache_key] = prepare(str(snapshot.input_snapshot_id), frozen["entries"], snapshot.requirement_document,
                                       frozen["participating_groups"], gap.target_date or date.fromisoformat(frozen["date"]), rows, FrozenTransfers(frozen),
                                       lodging=snapshot.lodging_snapshot, expense_context=frozen.get("expense_context"),
                                       coverage_exceptions=snapshot.context.get("coverage_exceptions", []),
                                       interest_snapshot_id=str(snapshot.interest_snapshot_id),
                                       replan=snapshot.context.get("replan"), prune_vendors=False)
    prepared = prepared_cache[cache_key]
    old = original_gap(snapshot, gap)
    pending = matching_gaps(prepared, old)
    if old.get("item_id"):
        available = any(old["item_id"] in activity["satisfies_items"] for activity in prepared["activities"])
        if available and gap.field in SESSION_FIELDS | {"opening_rules", "supply", "diet_unverified", "location", "catalog"}:
            return True, []
        if not available:
            pending = [row for row in prepared["gaps"] if row.get("item_id") == old["item_id"]] or pending
    if family(gap.field) == "price":
        kind, object_id = canonical(gap.object_type), gap.object_id
        if object_id in rows["catalog"]:
            item = rows["catalog"][object_id]
            kind, object_id = item["item_type"], item[item["item_type"] + "_id"]
        if kind == "program":
            target_day = str(gap.target_date) if gap.target_date else None
            matched = [
                activity for activity in prepared["activities"]
                if prepared["activity_details"].get(activity["activity_id"], {}).get("program_id") == object_id
                and (target_day is None or activity.get("date") == target_day)
            ]
            if matched and any(activity.get("cost", {}).get("known") for activity in matched):
                return True, []
        return False, ["dated_price_with_source_required"]
    if gap.field not in SESSION_FIELDS | {"opening_rules", "supply", "diet_unverified", "location", "catalog", "meal_vendor"}:
        return False, ["field_not_rechecked"]
    return not pending, sorted({row["reason"] for row in pending})


def recheck_gaps(session, published_objects, *, change_set_id):
    rows, prepared = load_facts(session), {}
    checked = resolved = 0
    same_publication = (FactGap.status == "resolved") & (FactGap.resolution["change_set_id"].astext == str(change_set_id))
    for gap in session.scalars(select(FactGap).where((FactGap.status == "open") | same_publication)
                               .order_by(FactGap.trip_id, FactGap.gap_id).with_for_update()):
        if not relevant(gap, published_objects, rows):
            continue
        available, reasons = check_gap(session, gap, rows, prepared)
        checked += 1
        gap.resolution = {"checked": True, "change_set_id": str(change_set_id), "available": available,
                          "reasons": reasons, "objects": [{key: event[key] for key in ("object_type", "object_id", "revision")}
                                                          for event in published_objects]}
        fact_known = available or reasons == ["place_closed"]
        gap.status = "resolved" if fact_known else "open"
        resolved += int(fact_known)
    session.flush()
    return {"checked": checked, "resolved": resolved}


def retire_inapplicable_gaps(session, original, prepared, new_job_id):
    snapshot = session.get(PlanningInputSnapshot, original.input_snapshot_id)
    for gap in session.scalars(select(FactGap).where(FactGap.trip_id == original.trip_id, FactGap.job_ref == str(original.job_id))):
        old = original_gap(snapshot, gap)
        dates = {row["date"] for row in prepared.get("days", []) if row} or {prepared["date"]}
        if ((gap.target_date and gap.target_date.isoformat() not in dates)
                or not matching_gaps(prepared, old)):
            gap.status = "not_applicable"
            gap.resolution = {**(gap.resolution or {}), "superseded_by_job_id": str(new_job_id), "reason": "not_in_current_task"}
