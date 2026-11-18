from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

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


def _current_itinerary_costs(session: Session, trip: Trip, candidate, snapshot) -> bool:
    from bianliang.itinerary.models import ItineraryVersion

    version = session.get(ItineraryVersion, trip.current_itinerary_version_id) if trip.current_itinerary_version_id else None
    # Confirmation and progress change the planning base, not the frozen cost inputs.
    return bool(version and candidate.status == "confirmed" and version.source_candidate_id == candidate.candidate_id
                and snapshot.interest_snapshot_id == trip.current_interest_snapshot_id
                and snapshot.requirement_revision_no == trip.requirement_revision
                and snapshot.expense_revision == trip.expense_revision
                and version.content.get("lodging_revision", snapshot.lodging_revision) == trip.lodging_revision)


def budget_summary(session: Session, trip: Trip, candidate_id=None) -> schemas.BudgetSummary:
    from bianliang.expenses.calculation import calculate

    costs = None
    if candidate_id is not None:
        from bianliang.jobs.models import PlanningInputSnapshot
        from bianliang.jobs.service import is_current_input
        from bianliang.planning.models import CandidatePlan

        candidate = session.get(CandidatePlan, candidate_id)
        if candidate is None or candidate.trip_id != trip.trip_id:
            raise WorkspaceError(404, "candidate_not_found")
        snapshot = session.get(PlanningInputSnapshot, candidate.input_snapshot_id)
        if not is_current_input(snapshot, trip) and not _current_itinerary_costs(session, trip, candidate, snapshot):
            raise WorkspaceError(409, "candidate_not_current")
        costs = candidate.costs
    document = current_document(session, trip)
    calculated = calculate(document, frozen_expenses(session, trip)["records"], costs)
    calculated.pop("budget_exceeded")
    notes = ["按当前估价核算，实际消费可能变化。"] if costs is not None else ["尚未生成候选方案，待支付费用未知。"]
    if any(item.get("price_basis") == "display_reference" and not item.get("covered_by_expense_id")
           for item in calculated["estimated_pending"].get("items", [])):
        notes.append("住宿估计费用含飞猪展示参考价，以预订页为准。")
    notes.append("已支付历史仅反映已记录的费用。")
    return schemas.BudgetSummary(
        as_of=datetime.now(UTC), requirement_revision=trip.requirement_revision, expense_revision=trip.expense_revision,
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
    data = body.model_dump(exclude={"expected_expense_revision", "provenance"})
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


def record_expense(session: Session, trip_id: UUID, owner_ref: str, body: schemas.ExpenseWrite) -> schemas.ExpenseCreated:
    trip = get_trip(session, trip_id, owner_ref, lock=True)
    if body.expected_expense_revision != trip.expense_revision:
        raise WorkspaceError(409, "expense_revision_conflict", current_revision=trip.expense_revision)
    records = list_records(session, trip)
    data = _materialize(session, body, records)
    dates = dates_value(current_document(session, trip))
    if "covered_dates" in body.model_fields_set and dates is not None and outside_dates(data["covered_dates"], dates):
        raise RequirementError(422, "outside_dates")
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
