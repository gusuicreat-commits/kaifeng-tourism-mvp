from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from bianliang.content import models as content
from bianliang.expenses import schemas as expense_schemas, service as expenses
from bianliang.expenses.calculation import calculate
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.costs import candidate_costs, planner_costs, summarize, transfer_cost
from bianliang.planning.models import CandidatePlan
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import review
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from bianliang.requirements import schemas as requirement_schemas, service as requirements
from bianliang.requirements.fields import DEFAULT_CATEGORIES
from bianliang.workflow.outcomes import budget_text
from bianliang.workspace.lodging import delete_overnight, put_overnight
from bianliang.workspace.lodging_schemas import OvernightWrite
from bianliang.workspace.models import Trip
from tests.planning_helpers import DAY, document, enqueue, prepared, worker
from tests.s3_helpers import BUDGET, change
from tests.test_lodging import lodging_body
from tests.test_multiday import overnight, solved, trip_document, trip_prepared
from tests.test_workspace import BASE, OWNER


def price(catalog, identity, kind, object_id, amount, *, audience=None, unit="person"):
    return catalog.add(content.PriceRule, price_rule_id=identity, object_type=kind, object_id=object_id,
                       amount_minor=amount, audience=audience, unit=unit)


def ticket(catalog, identity, targets, amount=None, *, audience=None):
    catalog.add(content.TicketProduct, ticket_product_id=identity, name=identity, place_id="park")
    for kind, object_id in targets:
        catalog.session.add(content.TicketCoverage(ticket_product_id=identity, covered_type=kind, covered_id=object_id))
    catalog.session.flush()
    if amount is not None:
        price(catalog, f"price:{identity}", "ticket_product", identity, amount, audience=audience)


def priced(snapshot):
    result = solved(snapshot)
    costs = candidate_costs(snapshot, candidate_days(snapshot, result.schedule))
    return {row["item_id"]: row for row in costs["items"] if row.get("item_id")}, costs


@pytest.mark.parametrize("amounts,total,known,unknown", [
    ([None, None], 0, 0, 2),
    ([2300, None], 2300, 1, 1),
    ([0], 0, 1, 0),
])
def test_cost_counts_distinguish_unknown_prices_from_known_zero(amounts, total, known, unknown):
    costs = summarize([
        {"category": "tickets", "known": amount is not None, "amount_minor": amount} for amount in amounts
    ] + [{"category": "shopping", "known": True, "amount_minor": 5000}])
    assert costs["by_category"]["tickets"] == {
        "known_total_minor": total, "known_count": known, "unknown_count": unknown,
    }
    assert costs["known_count"] == known + 1 and costs["unknown_count"] == unknown
    pending = calculate(document(), [], costs)["estimated_pending"]
    assert pending["known_total_minor"] == total
    assert pending["known_count"] == known and pending["unknown_count"] == unknown


@pytest.mark.parametrize("categories,expected", [
    (["tickets", "intercity_transport"], ["tickets"]),
    (["intercity_transport"], DEFAULT_CATEGORIES),
])
def test_legacy_budget_document_excludes_intercity_payments_and_costs(db_session, planning_catalog, categories, expected):
    price(planning_catalog, "park", "place", "park", 10000)
    value = {**BUDGET, "categories": categories}
    doc = document(budget={"state": "value", "strength": "hard", "value": value})
    snapshot = prepared(db_session, [("place:park", "must")], doc, provider=known_walk_provider())
    payment = {"expense_id": str(uuid4()), "expense_revision": 1, "kind": "payment", "amount_minor": 81000,
               "covered_dates": [], "covered_item_id": "place:park", "category": "intercity_transport",
               "payment_scope": "partial", "outstanding_minor": 2000}
    snapshot["expense_context"] = {"records": [payment]}
    snapshot["planner_input"]["cost_rules"] = planner_costs(snapshot)
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    assert problem.cost_rules.remaining_minor == BUDGET["amount_minor"]
    result = solve(problem)
    assert result.status == "feasible"
    costs = candidate_costs(snapshot, candidate_days(snapshot, result.schedule))
    costs["items"].append({"category": "intercity_transport", "amount_minor": 90000, "known": True})
    calculated = calculate(doc, [payment], costs)
    assert calculated["budget"]["value"]["categories"] == calculated["included_categories"] == expected
    assert calculated["paid_excluded_by_category"] == {"intercity_transport": 81000}
    assert calculated["paid_included_minor"] == calculated["known_outstanding_minor"] == 0
    assert calculated["estimated_pending"]["known_total_minor"] == 20000
    assert review(snapshot, result.schedule)["confirmable"]
    assert "往返" not in budget_text(value, None)
    assert snapshot["document"]["budget"]["value"]["categories"] == categories


def test_pass_covers_program_without_duplicate_charge_and_separate_ticket_remains(db_session, planning_catalog):
    ticket(planning_catalog, "pass", [("place", "park"), ("program", "show1")], 10000)
    ticket(planning_catalog, "show2-ticket", [("session", f"show:show2:{DAY}:11:00")], 3000)
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must"), ("program:show2", "must")])
    items, costs = priced(snapshot)
    assert items["place:park"]["amount_minor"] == 20000 and items["place:park"]["quantity"] == 2
    assert items["program:show1"]["amount_minor"] == 0 and items["program:show1"]["covered_by"] == "pass"
    assert items["program:show2"]["amount_minor"] == 6000 and items["program:show2"]["ticket_product_id"] == "show2-ticket"
    assert costs["by_category"]["tickets"] == {"known_total_minor": 26000, "known_count": 3, "unknown_count": 0}
    assert snapshot["facts"]["ticket_coverage"]


def test_ticket_selection_uses_selected_sessions_then_price_and_unknown_last(db_session, planning_catalog):
    ticket(planning_catalog, "basic", [("place", "park")], 100)
    ticket(planning_catalog, "unknown-pass", [("place", "park"), ("program", "show1")])
    ticket(planning_catalog, "expensive-pass", [("place", "park"), ("program", "show1")], 20000)
    ticket(planning_catalog, "best-pass", [("place", "park"), ("program", "show1")], 10000)
    selected = [("place:park", "must"), ("program:show1", "must")]
    items, _ = priced(prepared(db_session, selected))
    assert items["place:park"]["ticket_product_id"] == "best-pass"
    # A pass covering an unselected session receives no coverage preference.
    items, _ = priced(prepared(db_session, [("place:park", "must")]))
    assert items["place:park"]["ticket_product_id"] == "basic"


@pytest.mark.parametrize("direct_kind,expected", [(None, None), ("session", 5000), ("program", 5000)])
def test_stage_less_session_uses_its_own_price(db_session, planning_catalog, direct_kind, expected):
    session_id = f"show:show1:{DAY}:10:00"
    show = db_session.get(content.ShowSession, session_id)
    show.stage_place_id = None
    ticket(planning_catalog, "park-ticket", [("place", "park")], 12000)
    price(planning_catalog, "park-direct", "place", "park", 12000)
    if direct_kind:
        price(planning_catalog, "show-direct", direct_kind, session_id if direct_kind == "session" else "show1", 2500)
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")])
    items, _ = priced(snapshot)
    item = items["program:show1"]
    assert item["amount_minor"] == expected and item["known"] == (expected is not None)
    options = snapshot["planner_input"]["cost_rules"]["activity_options"]
    assert options[item["activity_id"]][0]["ticket"] is None
    assert all(not option["covers"] for option in options[items["place:park"]["activity_id"]])


@pytest.mark.parametrize("budget", [30000, 8000])
def test_hard_budget_can_use_direct_price_below_pass_price(db_session, planning_catalog, budget):
    ticket(planning_catalog, "multiday-pass", [("place", "park"), ("place", "otherpark")], 10000)
    db_session.get(content.TicketProduct, "multiday-pass").validity_days = 3
    price(planning_catalog, "wall-direct", "place", "otherpark", 4000)
    doc = document(budget={"state": "value", "strength": "hard", "value": {**BUDGET, "amount_minor": budget,
                                                                            "categories": ["tickets"]}})
    snapshot = prepared(db_session, [("place:otherpark", "must")], doc)
    items, costs = priced(snapshot)
    assert costs["by_category"]["tickets"]["known_total_minor"] == 8000
    options = snapshot["planner_input"]["cost_rules"]["activity_options"][items["place:otherpark"]["activity_id"]]
    assert {(row["ticket"], row["known_minor"], row["validity_days"]) for row in options} == {
        (None, 8000, 1), ("multiday-pass", 20000, 3),
    }


def test_ticket_coverage_revision_is_checked_before_confirmation(db_session, planning_catalog):
    from bianliang.itinerary.confirmation import check_freshness, fact_references
    from bianliang.itinerary.errors import ItineraryError

    ticket(planning_catalog, "pass", [("place", "park"), ("program", "show1")], 10000)
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")])
    refs = fact_references(snapshot)
    check_freshness(db_session, refs)
    coverage = db_session.get(content.TicketCoverage, ("pass", "program", "show1"))
    coverage.revision += 1
    db_session.flush()
    with pytest.raises(ItineraryError) as error:
        check_freshness(db_session, refs)
    assert error.value.body["detail"] == "facts_changed"


def test_held_ticket_is_zero_with_label_and_coverage(db_session, planning_catalog):
    ticket(planning_catalog, "held", [("place", "park"), ("program", "show1")], 10000)
    commitment = {"kind": "held_ticket", "item_id": "place:park", "ticket_product_id": "held", "date": str(DAY)}
    snapshot = trip_prepared(db_session, [("place:park", "must"), ("program:show1", "must")],
                             document(), commitments=[commitment])
    items, _ = priced(snapshot)
    assert items["place:park"]["amount_minor"] == 0 and items["place:park"]["label"] == "已持票"
    assert items["program:show1"]["amount_minor"] == 0


def test_audience_ticket_estimate_counts_as_known_for_budget_and_keeps_advisory(db_session, planning_catalog):
    ticket(planning_catalog, "pass", [("place", "park")])
    price(planning_catalog, "adult", "ticket_product", "pass", 12000, audience="adult", unit="ticket")
    price(planning_catalog, "adult-higher", "ticket_product", "pass", 13000, audience="adult")
    for audience in ("child", "student", "senior"):
        price(planning_catalog, audience, "ticket_product", "pass", 6000, audience=audience)

    selections = [("place:park", "must")]
    doc = document(budget={"state": "value", "strength": "hard", "value": {**BUDGET, "amount_minor": 24000}})
    snapshot = prepared(db_session, selections, doc, known_walk_provider())
    items, costs = priced(snapshot)
    item = items["place:park"]
    assert item["known"] and item["amount_minor"] == 24000 and item["quantity"] == 2
    assert item["unit"] == "ticket" and item["price_rule_ids"] == ["adult"]
    assert item["estimate_basis"] == item["reason"] == "full_price_no_breakdown"
    assert any(row["field"] == "party" and row["reason"] == "party_breakdown_needed"
               and row["requirement"] == "advisory" for row in snapshot["needs"])
    assert costs["known_total_minor"] == 24000 and costs["full_price_estimate_count"] == 1
    assert costs["by_category"]["tickets"] == {"known_total_minor": 24000, "known_count": 1, "unknown_count": 0}
    assert costs["known_count"] == len(costs["items"])
    assert calculate(doc, [], costs)["can_claim_within_hard_budget"]

    request = PlannerInput.model_validate(snapshot["planner_input"])
    request.cost_rules.remaining_minor = 23999
    result = solve(request)
    assert result.status == "proven_conflict" and "budget:known_cost" in result.conflict.constraints

    snapshot = prepared(db_session, selections, document(party={"size": 2, "breakdown": {"adult": 2, "student": 1}}))
    items, costs = priced(snapshot)
    item = items["place:park"]
    assert item["known"] and item["amount_minor"] == 18000
    assert set(item["price_rule_ids"]) == {"adult", "student"}
    assert "estimate_basis" not in item and "reason" not in item
    assert costs["full_price_estimate_count"] == 0
    assert not any(row["reason"] == "party_breakdown_needed" for row in snapshot["needs"])


@pytest.mark.parametrize("rules,breakdown,amount,rule_id,reason", [
    ([("child", "person", 3000), ("senior", "ticket", 5000)], None, 10000, "senior", "full_price_no_breakdown"),
    ([("general", "person", 24900)], None, 49800, "general", None),
    ([("adult", "group", 9000)], None, None, None, "party_breakdown_needed"),
    ([("child", "person", 3000)], {"child": 1, "adult": 1}, None, None, "audience_price_missing"),
    # 学生算在成人里：按学生票和成人票里便宜的；没有学生票时按成人票。
    ([("adult", "person", 12000), ("student", "person", 6000)], {"adult": 2, "student": 1}, 18000, None, None),
    ([("adult", "person", 12000)], {"adult": 2, "student": 2}, 24000, "adult", None),
    # 成人不够时剩下的学生算在儿童里，儿童票更便宜就按儿童票。
    ([("adult", "person", 12000), ("child", "person", 3000), ("student", "person", 6000)],
     {"adult": 1, "child": 1, "student": 2}, 9000, None, None),
    # 不知道学生是谁时，算在学生票省得少的那组，估价宁高勿低。
    ([("adult", "person", 12000), ("child", "person", 3000), ("student", "person", 6000)],
     {"adult": 1, "child": 1, "student": 1}, 15000, None, None),
    ([("adult", "person", 12000), ("child", "person", 8000), ("student", "person", 6000)],
     {"adult": 1, "child": 1, "student": 1}, 18000, None, None),
    # 学生可能是成人时，缺儿童票价就不能算成已知；两人都是学生时只需学生票。
    ([("adult", "person", 6500), ("student", "person", 3200)],
     {"adult": 1, "child": 1, "student": 1}, None, None, "audience_price_missing"),
    ([("adult", "person", 6500), ("student", "person", 3200)],
     {"adult": 1, "child": 1, "student": 2}, 6400, None, None),
])
def test_place_price_rules_for_parties(db_session, planning_catalog, rules, breakdown, amount, rule_id, reason):
    for audience, unit, minor in rules:
        price(planning_catalog, audience, "place", "park", minor, audience=audience, unit=unit)
    snapshot = prepared(db_session, [("place:park", "must")], document(party={"size": 2, "breakdown": breakdown}))
    items, costs = priced(snapshot)
    item = items["place:park"]
    assert item["known"] == (amount is not None)
    assert item["amount_minor"] == amount and item["quantity"] == 2
    assert item.get("reason") == reason
    if rule_id is not None:
        assert item["price_rule_ids"] == [rule_id]
    if reason == "full_price_no_breakdown":
        assert item["estimate_basis"] == reason
        assert costs["full_price_estimate_count"] == 1
    else:
        assert "estimate_basis" not in item
        assert costs["full_price_estimate_count"] == 0


@pytest.mark.parametrize("mode,unit,amount,expected", [("taxi", "vehicle", 2000, 2000), ("transit", "person", 200, 600)])
def test_transport_unit_is_applied_once_per_leg(mode, unit, amount, expected):
    estimate = {"mode": mode, "source_ref": {"modes": {mode: {"cost": {"amount_minor": amount, "unit": unit, "known": True}}}}}
    cost = transfer_cost(estimate, {"size": 3})
    assert cost["amount_minor"] == expected and cost["quantity"] == (3 if unit == "person" else 1)


def test_lodging_uses_room_night_and_unknown_quote_stays_unknown(db_session, planning_catalog):
    snapshot = trip_prepared(db_session, [("place:park", "must")], trip_document(3),
                             nights=[overnight(amount=40000), overnight(DAY + timedelta(days=1), amount=None)])
    result = solved(snapshot)
    costs = candidate_costs(snapshot, candidate_days(snapshot, result.schedule))
    items = [row for row in costs["items"] if "night" in row]
    assert len(items) == 2 and all(row["unit"] == "room_night" and row["quantity"] == 1 for row in items)
    assert items[0]["amount_minor"] == 40000 and not items[1]["known"] and items[1]["amount_minor"] is None


def record_payment(session, trip, amount, **kwargs):
    return expenses.record_expense(session, trip.trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
        expected_expense_revision=trip.expense_revision, expected_lodging_revision=trip.lodging_revision, kind="payment",
        amount_minor=amount, category="lodging", currency="CNY", payment_scope="full", provenance={"channel": "text"},
        **kwargs)).expense.expense_id


def known_walk_provider():
    return FixtureTransferProvider(default_minutes=5, estimates={
        pair: Estimate(5, "walk", {"cost": {"amount_minor": 0, "known": True, "unit": "person"}})
        for pair in [("place:start", "place:park"), ("place:park", "place:end"), ("place:start", "place:end"),
                     ("place:park", "place:start")]})


def test_hotel_paid_400_cap_1600_pending_1000_total_1400_and_candidate_budget_api(planning_sessions, client, db_session):
    from tests.planning_helpers import PlanningCatalog

    with planning_sessions.begin() as session:
        price(PlanningCatalog(session), "park-price", "place", "park", 50000)
        doc = trip_document(budget={"state": "value", "strength": "hard", "value": {**BUDGET, "amount_minor": 160000}})
        job = enqueue(session, [("place:park", "must")], doc)
        trip = session.get(Trip, job.trip_id)
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body()))
        paid = record_payment(session, trip, 40000, covered_dates=[DAY])
        job = enqueue(session, [], trip_id=trip.trip_id)
    assert worker(planning_sessions, provider=known_walk_provider()).run_once()
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
        assert candidate is not None and candidate.status == "confirmable"
        hotel = next(row for row in candidate.costs["items"] if "night" in row)
        assert hotel["amount_minor"] == 0 and hotel["covered_by_expense_id"] == str(paid)
        summary = expenses.budget_summary(session, session.get(Trip, trip.trip_id), candidate.candidate_id)
        assert summary.paid_included_minor == 40000 and summary.cap_minor == 160000
        assert summary.estimated_pending.known_total_minor == 100000 and summary.estimated_total_minor == 140000
        assert summary.complete and summary.can_claim_within_hard_budget
    db_session.commit()
    response = client.get(f"{BASE}/{trip.trip_id}/budget-summary", headers=OWNER, params={"candidate_id": str(candidate.candidate_id)})
    assert response.status_code == 200 and response.json()["estimated_total_minor"] == 140000
    assert client.get(f"{BASE}/{trip.trip_id}/budget-summary", headers={"X-BL-Owner": "other"},
                      params={"candidate_id": str(candidate.candidate_id)}).status_code == 404
    # A removed planned hotel cannot refund recorded spending.
    with planning_sessions() as session:
        frozen = session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
        days = deepcopy(candidate.days)
        removed = deepcopy(frozen)
        removed["overnights"] = []
        result = calculate(removed["document"], removed["expense_context"]["records"], candidate_costs(removed, days))
        assert result["paid_included_minor"] == 40000 and result["remaining_minor"] == 120000


def test_lodging_payment_covers_only_the_stay_booked_when_paid(planning_sessions):
    from bianliang.expenses.models import ExpenseRecord
    from tests.planning_helpers import PlanningCatalog

    other = {"label": "Other Hotel", "lat": 34.8, "lon": 114.35, "coordinate_system": "gcj02"}

    def hotel_item(job):
        assert worker(planning_sessions, provider=known_walk_provider()).run_once()
        with planning_sessions() as session:
            candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
            summary = expenses.budget_summary(session, session.get(Trip, candidate.trip_id), candidate.candidate_id)
            return next(row for row in candidate.costs["items"] if "night" in row), summary

    with planning_sessions.begin() as session:
        price(PlanningCatalog(session), "park-price", "place", "park", 50000)
        job = enqueue(session, [("place:park", "must")], trip_document())
        trip = session.get(Trip, job.trip_id)
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body()))
        paid = record_payment(session, trip, 40000, covered_dates=[DAY])
        assert session.get(ExpenseRecord, paid).covered_stays == {str(DAY): {"place_id": "start", "label": "Hotel", "point": None}}
        # 付完款换了一家：旧付款照算已花，新住宿 500 元另算待付。
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body(
            trip.lodging_revision, place=other, quote={"amount_minor": 50000, "unit": "room_night", "known": True})))
        job = enqueue(session, [], trip_id=trip.trip_id)
    hotel, summary = hotel_item(job)
    assert hotel["amount_minor"] == 50000 and "covered_by_expense_id" not in hotel
    assert summary.paid_included_minor == 40000 and summary.estimated_pending.known_total_minor == 150000
    with planning_sessions.begin() as session:
        trip = session.get(Trip, job.trip_id)
        # 更正这笔付款的金额：仍记在原来那家名下；这时才付的新一笔记在现在这家名下，抵掉它。
        expenses.record_expense(session, trip.trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
            expected_expense_revision=trip.expense_revision, kind="correction", corrects_expense_id=paid, amount_minor=45000,
            category="lodging", currency="CNY", provenance={"channel": "text"}))
        assert session.scalars(select(ExpenseRecord.covered_stays).where(ExpenseRecord.kind == "correction")).all() == [
            {str(DAY): {"place_id": "start", "label": "Hotel", "point": None}}]
        again = record_payment(session, trip, 50000, covered_dates=[DAY])
        assert session.get(ExpenseRecord, again).covered_stays == {str(DAY): {"place_id": None, "label": "Other Hotel", "point": "34.8000,114.3500"}}
        job = enqueue(session, [], trip_id=trip.trip_id)
    hotel, summary = hotel_item(job)
    assert hotel["amount_minor"] == 0 and hotel["covered_by_expense_id"] == str(again)
    assert summary.paid_included_minor == 95000 and summary.estimated_pending.known_total_minor == 100000


def test_lodging_paid_before_choosing_stays_by_date_after_a_correction(planning_sessions):
    from bianliang.expenses.models import ExpenseRecord

    other = {"label": "Other Hotel", "lat": 34.8, "lon": 114.35, "coordinate_system": "gcj02"}
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], trip_document())
        trip = session.get(Trip, job.trip_id)
        # 还没定住宿就付了房费：明确记成付款时没定，按日期抵；之后定了 A 再只改金额，更正也不能改记到 A 名下。
        paid = record_payment(session, trip, 40000, covered_dates=[DAY])
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body()))
        expenses.record_expense(session, trip.trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
            expected_expense_revision=trip.expense_revision, kind="correction", corrects_expense_id=paid, amount_minor=45000,
            category="lodging", currency="CNY", provenance={"channel": "text"}))
        assert session.scalars(select(ExpenseRecord.covered_stays)).all() == [{str(DAY): {"unchosen": True}}] * 2
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body(
            trip.lodging_revision, place=other, quote={"amount_minor": 50000, "unit": "room_night", "known": True})))
        job = enqueue(session, [], trip_id=trip.trip_id)
    assert worker(planning_sessions, provider=known_walk_provider()).run_once()
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
        hotel = next(row for row in candidate.costs["items"] if "night" in row)
        assert hotel["amount_minor"] == 0 and hotel["covered_by_expense_id"] == str(paid)


def test_same_stay_in_another_coordinate_system_is_the_same_stay():
    from bianliang.planning.costs import stay_key
    from bianliang.providers.coordinates import gcj02_point

    lon, lat = gcj02_point(114.35, 34.8, "wgs84")
    assert stay_key({"label": "A", "lat": 34.8, "lon": 114.35, "coordinate_system": "wgs84"}) == \
        stay_key({"label": "A", "lat": lat, "lon": lon, "coordinate_system": "gcj02"})


def test_lodging_payment_needs_a_known_stay_and_names_match_once_located():
    from types import SimpleNamespace
    from bianliang.planning.costs import UNCHOSEN_STAY, UNKNOWN_STAY, same_stay, stay_key, with_stays

    def paid(stay):
        return SimpleNamespace(effective=SimpleNamespace(covered_stays={"2026-11-29": stay}))

    named = stay_key({"label": "Hotel A"})
    located = stay_key({"label": "Hotel A", "lat": 34.8, "lon": 114.35, "coordinate_system": "gcj02"})
    catalog = stay_key({"place_id": "hotel-a", "label": "Hotel A"})
    item = {"date": "2026-11-29", "night": "2026-11-29", "stay": located}
    # 看不出付款时是哪家的旧付款不抵任何住宿；早先版本的费用项没记哪家时，按那版行程的住宿补上再比。
    assert not same_stay(paid(UNKNOWN_STAY), item)
    old_item = {"date": "2026-11-29", "night": "2026-11-29", "category": "lodging"}
    assert not same_stay(paid(located), old_item)
    filled, = with_stays([old_item], [{"night_date": "2026-11-29", "place": {
        "label": "Hotel A", "lat": 34.8, "lon": 114.35, "coordinate_system": "gcj02"}}])
    assert same_stay(paid(located), filled)
    assert not same_stay(paid(stay_key({"label": "Hotel B", "lat": 34.8, "lon": 114.35, "coordinate_system": "gcj02"})), filled)
    # 早先只重排几天时，那版正式行程这晚实际写的是 Hotel B（费用也是 B 的），当时记下的住宿却是 Hotel A：按正式行程认。
    kept, = with_stays([old_item], [{"night_date": "2026-11-29", "place": {"label": "Hotel A"}}],
                       [{"date": "2026-11-29", "overnight": {"place": {"label": "Hotel B"}}}, {"date": "2026-11-30"}])
    assert kept["stay"]["label"] == "Hotel B"
    # 付款时只记了名字，之后补上位置或选了资料库里的同名这家：仍是同一家；名字带竖线也不影响。
    assert same_stay(paid(named), item) and same_stay(paid(located), {**item, "stay": named})
    assert same_stay(paid(named), {**item, "stay": catalog}) and same_stay(paid(catalog), {**item, "stay": named})
    piped = stay_key({"label": "A|B 客栈"})
    assert same_stay(paid(piped), {**item, "stay": stay_key({"place_id": "x", "label": "A|B 客栈"})})
    # 一边是资料库地点、另一边是没有编号的地图位置：同名也认不准是不是同一家，不抵。
    assert not same_stay(paid(catalog), {**item, "stay": located}) and not same_stay(paid(located), {**item, "stay": catalog})
    # 没有名字、位置一样的也是同一家。
    unnamed = stay_key({"label": " ", "lat": 34.8, "lon": 114.35, "coordinate_system": "gcj02"})
    assert same_stay(paid(unnamed), {**item, "stay": unnamed})
    # 付款时那晚没定住宿的抵之后定的任何一家；旧版程序记的住宿付款（没记归属）看不出是哪家，不抵。
    assert same_stay(paid(UNCHOSEN_STAY), item)
    assert not same_stay(SimpleNamespace(effective=SimpleNamespace(covered_stays=None)), item)
    # 换了名字、两边位置不同、资料库编号不同，都是别家。
    assert not same_stay(paid(stay_key({"label": "Hotel B"})), item)
    assert not same_stay(paid(located), {**item, "stay": stay_key({"label": "Hotel A", "lat": 34.9, "lon": 114.35,
                                                                  "coordinate_system": "gcj02"})})
    assert not same_stay(paid(catalog), {**item, "stay": stay_key({"place_id": "hotel-b", "label": "Hotel A"})})


def test_lodging_payment_is_refused_when_the_stay_changed_after_the_visitor_looked(planning_sessions):
    from bianliang.expenses.models import ExpenseRecord
    from bianliang.workspace.errors import WorkspaceError

    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], trip_document())
        trip = session.get(Trip, job.trip_id)
        seen = trip.lodging_revision
        food = expenses.record_expense(session, trip.trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
            expected_expense_revision=trip.expense_revision, kind="payment", amount_minor=3000, category="food",
            currency="CNY", payment_scope="full", covered_dates=[DAY], provenance={"channel": "text"})).expense.expense_id
        # 不是住宿付款时不记归属，存成空值（不是 JSON null），不挡数据库退回。
        assert session.scalar(select(ExpenseRecord.expense_id).where(ExpenseRecord.covered_stays.is_(None))) == food
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body()))
        with pytest.raises(WorkspaceError) as conflict:
            expenses.record_expense(session, trip.trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
                expected_expense_revision=trip.expense_revision, expected_lodging_revision=seen, kind="payment",
                amount_minor=40000, category="lodging", currency="CNY", payment_scope="full", covered_dates=[DAY],
                provenance={"channel": "text"}))
        assert conflict.value.status_code == 409 and conflict.value.detail == "lodging_revision_conflict"
        # 页面打开后那晚的住宿被删了：这时也不能按旧页面记，否则这笔会被当成抵哪家都行。
        seen = trip.lodging_revision
        delete_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, trip.lodging_revision)
        with pytest.raises(WorkspaceError) as conflict:
            expenses.record_expense(session, trip.trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
                expected_expense_revision=trip.expense_revision, expected_lodging_revision=seen, kind="payment",
                amount_minor=40000, category="lodging", currency="CNY", payment_scope="full", covered_dates=[DAY],
                provenance={"channel": "text"}))
        assert conflict.value.status_code == 409 and conflict.value.detail == "lodging_revision_conflict"
        assert record_payment(session, trip, 40000, covered_dates=[DAY])


def test_shared_paid_ticket_uses_the_same_first_activity_as_review(planning_sessions, planning_catalog):
    ticket(planning_catalog, "shared-pass", [("place", "park"), ("place", "otherpark")], 10000)
    doc = document(budget={"state": "value", "strength": "hard", "value": {**BUDGET, "amount_minor": 20000, "categories": ["tickets"]}})
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "must")], doc)
        trip = session.get(Trip, job.trip_id)
        expenses.record_expense(session, trip.trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
            expected_expense_revision=trip.expense_revision, kind="payment", amount_minor=20000, category="tickets",
            currency="CNY", payment_scope="full", covered_item_id="place:park", provenance={"channel": "text"}))
        job = enqueue(session, [], trip_id=trip.trip_id)
    provider = FixtureTransferProvider({("place:start", "place:park"): Estimate(20, "walk", {"kind": "fixture"})}, default_minutes=5)
    assert worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        saved = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
        assert saved and saved.status == "confirmable"
        assert [row["item_id"] for row in saved.day["activities"]] == ["place:park", "place:otherpark"]
        costs = saved.costs["by_category"]["tickets"]
        assert costs == {"known_total_minor": 0, "known_count": 2, "unknown_count": 0}


def test_remaining_800_pay_100_then_replan_stays_700(planning_sessions):
    with planning_sessions.begin() as session:
        first = enqueue(session, [("place:park", "must")])
        trip = session.get(Trip, first.trip_id)
        record_payment(session, trip, 40000)
        requirements.patch_requirements(session, trip.trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
            expected_revision=trip.requirement_revision, changes=[change("budget", {**BUDGET, "mode": "remaining"})]))
        assert expenses.budget_summary(session, trip).remaining_minor == 80000
        record_payment(session, trip, 10000)
        assert expenses.budget_summary(session, trip).remaining_minor == 70000
        job = enqueue(session, [], trip_id=trip.trip_id)
    worker(planning_sessions).run_once()
    with planning_sessions() as session:
        trip = session.get(Trip, job.trip_id)
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
        summary = expenses.budget_summary(session, trip, candidate.candidate_id)
        assert summary.remaining_minor == 70000
        assert summary.budget.value["baseline_expense_revision"] == 1


def test_reported_expense_during_engine_solve_invalidates_result(planning_database):
    with planning_database.begin() as session:
        job = enqueue(session, [("place:park", "must")])

    def pay_during_solve(problem):
        with planning_database.begin() as session:
            record_payment(session, session.get(Trip, job.trip_id), 10000)
        return solve(problem)

    worker(planning_database, engine=pay_during_solve).run_once()
    with planning_database() as session:
        assert session.get(PlanningJob, job.job_id).status == "invalidated"
        assert session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id)) is None


@pytest.mark.parametrize("amount,expected", [(None, "budget_incomplete"), (100000, "budget_exceeded")])
def test_hard_budget_review_uses_all_days_paid_costs_and_unknowns(db_session, planning_catalog, amount, expected):
    if amount is not None:
        price(planning_catalog, "expensive", "place", "park", amount)
    doc = trip_document(budget={"state": "value", "strength": "hard", "value": {**BUDGET, "amount_minor": 160000}})
    snapshot = trip_prepared(db_session, [("place:park", "must")], doc, nights=[overnight()], provider=known_walk_provider())
    request = PlannerInput.model_validate(snapshot["planner_input"])
    result = solve(request)
    if expected == "budget_exceeded":
        assert result.status == "proven_conflict" and "budget:known_cost" in result.conflict.constraints
        request.cost_rules.remaining_minor = None
        result = solve(request)
    assert result.status == "feasible"
    issues = {row["code"] for row in review(snapshot, result.schedule)["issues"]}
    assert expected in issues


def test_partial_payment_unknown_outstanding_cannot_claim_complete(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must")])
    result = solved(snapshot)
    payment_id = str(uuid4())
    records = [{"expense_id": payment_id, "expense_revision": 1, "kind": "payment", "amount_minor": 1000,
                "covered_dates": [], "covered_item_id": "place:park", "category": "tickets",
                "payment_scope": "partial", "outstanding_minor": None}]
    snapshot["expense_context"] = {"records": records}
    costs = candidate_costs(snapshot, candidate_days(snapshot, result.schedule))
    calculated = calculate(snapshot["document"], records, costs)
    assert calculated["unknown_outstanding"] == [payment_id] and not calculated["complete"]


def test_partial_payment_counts_explicit_outstanding_once_and_excludes_other_unknowns(db_session, planning_catalog):
    price(planning_catalog, "park", "place", "park", 50000)
    doc = document(budget={"state": "value", "strength": "hard",
                           "value": {**BUDGET, "amount_minor": 160000, "categories": ["tickets"]}})
    snapshot = prepared(db_session, [("place:park", "must")], doc)
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    records = [{"expense_id": str(uuid4()), "expense_revision": 1, "kind": "payment", "amount_minor": 40000,
                "covered_dates": [], "covered_item_id": "place:park", "category": "tickets",
                "payment_scope": "partial", "outstanding_minor": 60000}]
    snapshot["expense_context"] = {"records": records}
    costs = candidate_costs(snapshot, candidate_days(snapshot, result.schedule))
    calculated = calculate(snapshot["document"], records, costs)
    assert calculated["estimated_total_minor"] == 100000 and calculated["estimated_pending"]["known_total_minor"] == 0
    assert calculated["known_outstanding_minor"] == 60000 and calculated["remaining_minor"] == 60000
    assert calculated["complete"] and calculated["can_claim_within_hard_budget"]
    assert review(snapshot, result.schedule)["confirmable"]
