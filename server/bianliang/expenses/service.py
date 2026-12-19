from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from bianliang.content.models import CatalogItem
from bianliang.expenses import schemas
from bianliang.expenses.models import ExpenseRecord
from bianliang.requirements.errors import RequirementError
from bianliang.requirements.service import current_document, dates_value, outside_dates
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.models import Trip
from bianliang.workspace.service import get_trip


@dataclass
class EffectivePayment:
    original: ExpenseRecord
    effective: ExpenseRecord
    refunded_minor: int = 0

    @property
    def net_minor(self) -> int:
        return self.effective.amount_minor - self.refunded_minor


def list_records(session: Session, trip: Trip) -> list[ExpenseRecord]:
    return list(session.scalars(select(ExpenseRecord).where(
        ExpenseRecord.trip_id == trip.trip_id, ExpenseRecord.expense_revision <= trip.expense_revision,
    ).order_by(ExpenseRecord.expense_revision)))


def effective_payments(records: list[ExpenseRecord], through: int | None = None) -> dict[UUID, EffectivePayment]:
    payments = {}
    for record in records:
        if through is not None and record.expense_revision > through:
            break
        if record.kind == "payment":
            payments[record.expense_id] = EffectivePayment(record, record)
        elif record.kind == "correction":
            payments[record.corrects_expense_id].effective = record
        else:
            payments[record.refund_of_expense_id].refunded_minor += record.amount_minor
    return payments


def expense_view(record: ExpenseRecord, payments: dict[UUID, EffectivePayment]) -> schemas.ExpenseView:
    view = schemas.ExpenseView.model_validate(record)
    if record.kind == "payment":
        payment = payments[record.expense_id]
        view.effective_amount_minor = payment.effective.amount_minor
        view.refunded_minor = payment.refunded_minor
        view.net_paid_minor = payment.net_minor
    return view


def expenses_view(session: Session, trip: Trip) -> schemas.ExpenseList:
    records = list_records(session, trip)
    payments = effective_payments(records)
    return schemas.ExpenseList(expense_revision=trip.expense_revision, expenses=[expense_view(record, payments) for record in records])


def _totals(payments: dict[UUID, EffectivePayment], categories: list[str]) -> tuple[int, dict[str, int], int, list[UUID]]:
    paid, excluded, outstanding, unknown = 0, {}, 0, []
    for payment in payments.values():
        record = payment.effective
        if record.category not in categories:
            excluded[record.category] = excluded.get(record.category, 0) + payment.net_minor
            continue
        paid += payment.net_minor
        if record.payment_scope == "partial":
            if record.outstanding_minor is None:
                unknown.append(payment.original.expense_id)
            else:
                outstanding += record.outstanding_minor
    return paid, excluded, outstanding, unknown


def _cap(document: dict) -> tuple[int | None, str | None]:
    budget = document["budget"]
    if budget["state"] != "value":
        return None, "budget_unset" if budget["state"] == "unset" else "budget_unlimited"
    value = budget["value"]
    cap = value["amount_minor"]
    if value["per"] == "person":
        if document["party"]["state"] != "value":
            return None, "party_size_missing"
        cap *= document["party"]["value"]["size"]
    if value["period"] == "day":
        dates = dates_value(document)
        if dates is None:
            return None, "dates_missing"
        cap *= (date.fromisoformat(dates["end_date"]) - date.fromisoformat(dates["start_date"])).days + 1
    return cap, None


def frozen_expenses(session, trip, revision=None):
    from bianliang.planning.facts import json_value

    return {"records": [{column.key: [json_value(val) for val in getattr(row, column.key)]
                          if column.key == "covered_dates" else json_value(getattr(row, column.key))
                          for column in ExpenseRecord.__table__.columns}
                         for row in list_records(session, trip) if revision is None or row.expense_revision <= revision]}


def _current_itinerary(session: Session, trip: Trip, candidate, snapshot):
    from bianliang.itinerary.models import ItineraryVersion

    version = session.get(ItineraryVersion, trip.current_itinerary_version_id) if trip.current_itinerary_version_id else None
    if (version and candidate.status == "confirmed" and version.source_candidate_id == candidate.candidate_id
            and snapshot.interest_snapshot_id == trip.current_interest_snapshot_id
            and snapshot.requirement_revision_no == trip.requirement_revision
            and version.content.get("lodging_revision", snapshot.lodging_revision) == trip.lodging_revision):
        return version
    return None


def live_plan_expenses(session: Session, trip: Trip, costs: dict, snapshot, created_at: datetime, days=()) -> dict:
    from bianliang.planning.costs import apply_payments, before_payment, summarize, with_stays

    records = frozen_expenses(session, trip)["records"]
    items = with_stays(costs["items"], (snapshot.fact_snapshot or {}).get("overnights"), days)
    costs = summarize(apply_payments([before_payment(item) for item in items], records))
    covered = {item["covered_by_expense_id"] for item in costs["items"] if item.get("covered_by_expense_id")}
    payments = effective_payments([SimpleNamespace(**record) for record in records])
    days = sorted({datetime.fromisoformat(payments[identity].effective.created_at).astimezone(ZoneInfo("Asia/Shanghai")).date()
                   for identity in covered})
    if days:
        recorded = "、".join(f"{day.month} 月 {day.day} 日" for day in days)
        costs["expense_offset_note"] = f"预计待付费用已扣除你在 {recorded}记录的付款"
    as_of = max(created_at, datetime.fromisoformat(records[-1]["created_at"])) if records else created_at
    summary = _summarize_budget(trip, snapshot.requirement_document, records, costs, snapshot.requirement_revision_no,
                                as_of=as_of)
    return {"costs": costs, "budget_summary": summary}


def budget_summary(session: Session, trip: Trip, candidate_id=None) -> schemas.BudgetSummary:
    costs = None
    if candidate_id is not None:
        from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
        from bianliang.jobs.service import can_preview_adjustment, is_current_input
        from bianliang.planning.models import CandidatePlan

        candidate = session.get(CandidatePlan, candidate_id)
        if candidate is None or candidate.trip_id != trip.trip_id:
            raise WorkspaceError(404, "candidate_not_found")
        snapshot = session.get(PlanningInputSnapshot, candidate.input_snapshot_id)
        version = _current_itinerary(session, trip, candidate, snapshot)
        if version is not None:
            return live_plan_expenses(session, trip, version.content["costs"], snapshot, version.created_at,
                                      version.content.get("days") or [version.content["day"]])["budget_summary"]
        job = session.get(PlanningJob, candidate.job_id)
        if can_preview_adjustment(job, snapshot, trip) and candidate.status in {"draft", "confirmable"}:
            return live_plan_expenses(session, trip, candidate.costs, snapshot, candidate.created_at, candidate.days)["budget_summary"]
        if not is_current_input(snapshot, trip):
            raise WorkspaceError(409, "candidate_not_current")
        costs = candidate.costs
    return _summarize_budget(trip, current_document(session, trip), frozen_expenses(session, trip)["records"],
                             costs, trip.requirement_revision)


def _summarize_budget(trip, document, records, costs, requirement_revision, *, as_of=None):
    from bianliang.expenses.calculation import calculate

    calculated = calculate(document, records, costs)
    calculated.pop("budget_exceeded")
    notes = ["费用按目前的价格估算，以实际消费为准。"] if costs is not None else ["行程还没排好，暂时不知道还有多少要付。"]
    if any(item.get("price_basis") == "display_reference" and not item.get("covered_by_expense_id")
           for item in calculated["estimated_pending"].get("items", [])):
        notes.append("住宿估计费用含飞猪展示参考价，以预订页为准。")
    if costs and costs.get("expense_offset_note"):
        notes.append(costs["expense_offset_note"])
    notes.append("已付费用只统计你记录过的付款。")
    return schemas.BudgetSummary(
        as_of=as_of or datetime.now(UTC), requirement_revision=requirement_revision, expense_revision=trip.expense_revision,
        **calculated,
        notes=notes,
    )


def _referenced_payment(records: list[ExpenseRecord], expense_id: UUID | None, reason: str) -> ExpenseRecord:
    record = next((entry for entry in records if entry.expense_id == expense_id), None)
    if record is None or record.kind != "payment":
        raise RequirementError(422, reason)
    return record


def _materialize(session: Session, body: schemas.ExpenseWrite, records: list[ExpenseRecord]) -> dict:
    if body.currency != "CNY":
        raise RequirementError(422, "unsupported_currency")
    data = body.model_dump(exclude={"expected_expense_revision", "expected_lodging_revision", "provenance"})
    data["provenance"] = body.provenance.model_dump(mode="json", exclude_none=True)
    if body.kind == "payment":
        if body.corrects_expense_id is not None or body.refund_of_expense_id is not None:
            raise RequirementError(422, "invalid_expense_reference")
        if body.payment_scope is None:
            raise RequirementError(422, "payment_scope_required")
    elif body.kind == "correction":
        if body.refund_of_expense_id is not None:
            raise RequirementError(422, "invalid_expense_reference")
        payment = _referenced_payment(records, body.corrects_expense_id, "invalid_corrects_expense")
        effective = effective_payments(records)[payment.expense_id]
        for name in ("covered_dates", "covered_item_id", "covered_label", "payment_scope", "outstanding_minor"):
            if name not in body.model_fields_set:
                data[name] = getattr(effective.effective, name)
        if data["payment_scope"] == "full" and "outstanding_minor" not in body.model_fields_set:
            data["outstanding_minor"] = None
        if data["payment_scope"] is None:
            raise RequirementError(422, "payment_scope_required")
        if body.amount_minor < effective.refunded_minor:
            raise RequirementError(422, "refund_exceeds_paid")
    else:
        if body.corrects_expense_id is not None:
            raise RequirementError(422, "invalid_expense_reference")
        payment = _referenced_payment(records, body.refund_of_expense_id, "invalid_refund_of_expense")
        effective = effective_payments(records)[payment.expense_id]
        if body.amount_minor > effective.net_minor:
            raise RequirementError(422, "refund_exceeds_paid")
        if body.payment_scope is not None or body.outstanding_minor is not None:
            raise RequirementError(422, "refund_payment_scope_not_allowed")
    if data["payment_scope"] != "partial" and data["outstanding_minor"] is not None:
        raise RequirementError(422, "outstanding_requires_partial")
    if data["covered_item_id"] is not None and session.get(CatalogItem, data["covered_item_id"]) is None:
        raise RequirementError(422, "unknown_catalog_item")
    return data


def bound_stays(session: Session, trip: Trip, body: schemas.ExpenseWrite, data: dict, records: list[ExpenseRecord]):
    """住宿付款记在付款时每晚定的那家名下（总纲第 7 节 LP1）。"""
    from bianliang.planning.costs import stay_key
    from bianliang.workspace.lodging_models import OvernightChoice

    if body.kind == "refund" or data["category"] != "lodging" or not data["covered_dates"]:
        return None
    previous = effective_payments(records)[body.corrects_expense_id].effective if body.kind == "correction" else None
    from bianliang.planning.costs import UNCHOSEN_STAY

    current = {str(row.night_date): stay_key(row.place) for row in session.scalars(select(OvernightChoice).where(
        OvernightChoice.trip_id == trip.trip_id, OvernightChoice.night_date.in_(data["covered_dates"])))}
    stays, fresh = carried_stays(data["covered_dates"], previous, current, UNCHOSEN_STAY)
    if fresh and body.expected_lodging_revision != trip.lodging_revision:
        # 记在游客记账时看到的那家名下（那晚没定住宿也算看到的）：这期间住宿改过、删过，请游客刷新后重新确认是哪家。
        raise WorkspaceError(409, "lodging_revision_conflict", current_revision=trip.lodging_revision)
    return stays


def carried_stays(covered_dates, previous, current, unchosen):
    # 更正时原来就付过的晚上沿用原来的归属（原来没记哪家的照样不记，仍然不抵），只有这次新加的晚上按现在定的那家记，
    # 那晚现在还没定住宿的明确记成 unchosen。返回归属和这次新加了哪几晚。
    old_nights = ({str(day) for day in previous.covered_dates or []}
                  if previous is not None and previous.category == "lodging" else set())
    old = (previous.covered_stays or {}) if old_nights else {}
    nights = sorted({str(day) for day in covered_dates})
    fresh = [night for night in nights if night not in old_nights]
    stays = {night: old.get(night) if night in old_nights else current.get(night, unchosen) for night in nights}
    return {night: stay for night, stay in stays.items() if stay is not None} or None, fresh


def record_expense(session: Session, trip_id: UUID, owner_ref: str, body: schemas.ExpenseWrite) -> schemas.ExpenseCreated:
    trip = get_trip(session, trip_id, owner_ref, lock=True)
    if body.expected_expense_revision != trip.expense_revision:
        raise WorkspaceError(409, "expense_revision_conflict", current_revision=trip.expense_revision)
    records = list_records(session, trip)
    data = _materialize(session, body, records)
    dates = dates_value(current_document(session, trip))
    if "covered_dates" in body.model_fields_set and dates is not None and outside_dates(data["covered_dates"], dates):
        raise RequirementError(422, "outside_dates")
    data["covered_stays"] = bound_stays(session, trip, body, data, records)
    trip.expense_revision += 1
    record = ExpenseRecord(trip_id=trip_id, expense_revision=trip.expense_revision, **data)
    session.add(record)
    session.flush()
    from bianliang.jobs.service import invalidate_stale_jobs

    invalidate_stale_jobs(session, trip_id, "inputs_changed")
    return schemas.ExpenseCreated(
        expense=expense_view(record, effective_payments([*records, record])), expense_revision=trip.expense_revision,
        budget_summary=budget_summary(session, trip),
    )
