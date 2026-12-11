from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from bianliang.content import models as content
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.costs import candidate_costs, planner_costs
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import review
from tests.itinerary_helpers import confirm_body, generate
from tests.maintenance_helpers import fact, import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, document, prepared
from tests.s3_helpers import BUDGET
from tests.test_multiday import solved, trip_prepared
from tests.test_multiday_costs import known_walk_provider, price, priced, ticket
from tests.test_workspace import BASE, OWNER

SHANGHAI = ZoneInfo("Asia/Shanghai")


def include(
    catalog,
    inclusion_id,
    program_id,
    status="included_in_park_ticket",
    *,
    ticket_product_id=None,
    evidence_note="景区购票须知注明随门票观看",
    effective_from=None,
    effective_to=None,
    sourced=True,
):
    row = catalog.add(
        content.ProgramTicketInclusion,
        inclusion_id=inclusion_id,
        program_id=program_id,
        inclusion_status=status,
        ticket_product_id=ticket_product_id,
        evidence_note=evidence_note,
        effective_from=effective_from,
        effective_to=effective_to,
    )
    if not sourced:
        for ev in list(
            catalog.session.query(content.FactEvidence).filter_by(
                object_type="program_ticket_inclusion", object_id=inclusion_id
            )
        ):
            catalog.session.delete(ev)
        catalog.session.flush()
    return row


def test_generic_inclusion_covers_show_under_park_ticket_direct_price_and_free_entry(db_session, planning_catalog):
    include(planning_catalog, "pti_show1", "show1", "included_in_park_ticket")
    ticket(planning_catalog, "park-day", [("place", "park")], 12000)

    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")])
    items, costs = priced(snapshot)
    assert items["place:park"]["amount_minor"] == 24000
    assert items["program:show1"]["known"] is True
    assert items["program:show1"]["amount_minor"] == 0
    assert items["program:show1"]["reason"] == "included_in_park_ticket"
    assert items["program:show1"]["covered_by"] == "park-day"
    assert items["program:show1"]["inclusion_id"] == "pti_show1"
    assert costs["by_category"]["tickets"] == {"known_total_minor": 24000, "known_count": 2, "unknown_count": 0}
    assert "pti_show1" in snapshot["facts"]["program_ticket_inclusion"]


@pytest.mark.parametrize("park_amount", [4500, 0])
def test_generic_inclusion_covers_show_under_direct_place_price_and_free_park(db_session, planning_catalog, park_amount):
    price(planning_catalog, "park-direct", "place", "park", park_amount)
    include(planning_catalog, "pti_show1", "show1", "included_in_park_ticket")

    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")])
    items, costs = priced(snapshot)
    assert items["place:park"]["amount_minor"] == park_amount * 2
    assert items["program:show1"]["known"] is True
    assert items["program:show1"]["amount_minor"] == 0
    assert items["program:show1"]["reason"] == "included_in_park_ticket"
    assert costs["by_category"]["tickets"] == {"known_total_minor": park_amount * 2, "known_count": 2, "unknown_count": 0}


def test_generic_inclusion_covers_show_with_held_ticket_and_show_only_entry(db_session, planning_catalog):
    ticket(planning_catalog, "park-day", [("place", "park")], 12000)
    include(planning_catalog, "pti_show1", "show1", "included_in_park_ticket")

    doc = document(entry_authorizations={
        "state": "value",
        "value": [{"place_id": "park", "date": str(DAY), "for_item_id": "program:show1"}],
        "strength": None,
    })
    snapshot = trip_prepared(
        db_session,
        [("program:show1", "must")],
        doc,
        commitments=[{"kind": "held_ticket", "item_id": "place:park", "date": str(DAY), "ticket_product_id": "park-day"}],
    )
    items, costs = priced(snapshot)
    park_row = next(row for row in costs["items"] if row["category"] == "tickets" and row.get("item_id") != "program:show1")
    assert park_row["reason"] == "held_ticket"
    assert items["program:show1"]["known"] is True
    assert items["program:show1"]["amount_minor"] == 0
    assert items["program:show1"]["reason"] == "included_in_park_ticket"
    assert items["program:show1"]["covered_by"] == "park-day"
    assert costs["by_category"]["tickets"]["unknown_count"] == 0


def test_separate_ticket_show_is_not_waived_by_park_ticket_while_show_pass_covers_both(db_session, planning_catalog):
    ticket(planning_catalog, "park-day", [("place", "park")], 12000)
    ticket(planning_catalog, "djmh-pass", [("place", "park"), ("program", "show2")], 24900)
    include(planning_catalog, "pti_show1", "show1", "included_in_park_ticket")
    include(planning_catalog, "pti_show2", "show2", "separate_ticket")

    # With show pass covering the park: djmh-pass pays once, show2 covered by pass, show1 included in park admission.
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must"), ("program:show2", "must")])
    items, costs = priced(snapshot)
    assert items["place:park"]["ticket_product_id"] == "djmh-pass"
    assert items["place:park"]["amount_minor"] == 49800
    assert items["program:show1"]["amount_minor"] == 0
    assert items["program:show1"]["reason"] == "included_in_park_ticket"
    assert items["program:show2"]["amount_minor"] == 0
    assert items["program:show2"]["covered_by"] == "djmh-pass"
    assert costs["by_category"]["tickets"] == {"known_total_minor": 49800, "known_count": 3, "unknown_count": 0}


def test_separate_ticket_remains_unknown_when_only_ordinary_park_ticket_exists(db_session, planning_catalog):
    ticket(planning_catalog, "park-day", [("place", "park")], 12000)
    include(planning_catalog, "pti_show2", "show2", "separate_ticket")

    snapshot = prepared(db_session, [("place:park", "must"), ("program:show2", "must")])
    items, costs = priced(snapshot)
    assert items["place:park"]["amount_minor"] == 24000
    assert items["program:show2"]["known"] is False
    assert items["program:show2"]["reason"] == "price_rules_missing"
    assert costs["by_category"]["tickets"] == {"known_total_minor": 24000, "known_count": 1, "unknown_count": 1}


def test_ticket_specific_inclusion_and_specific_exclusion_precedence(db_session, planning_catalog):
    # Case 1: day-ticket includes show1, night-ticket does not; direct place price has same price as day-ticket.
    price(planning_catalog, "park-direct", "place", "park", 6500)
    ticket(planning_catalog, "day-ticket", [("place", "park")], 6500)
    ticket(planning_catalog, "night-ticket", [("place", "park")], 9000)
    include(planning_catalog, "pti_day_show1", "show1", "included_in_park_ticket", ticket_product_id="day-ticket")

    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")])
    items, costs = priced(snapshot)
    assert items["place:park"]["ticket_product_id"] == "day-ticket"
    assert items["program:show1"]["known"] is True
    assert items["program:show1"]["amount_minor"] == 0
    assert items["program:show1"]["reason"] == "included_in_park_ticket"
    assert costs["by_category"]["tickets"]["unknown_count"] == 0

    # If visitor already holds night-ticket, show1 (day-ticket only) is NOT waived.
    held_night = trip_prepared(
        db_session,
        [("place:park", "must"), ("program:show1", "must")],
        document(),
        commitments=[{"kind": "held_ticket", "item_id": "place:park", "date": str(DAY), "ticket_product_id": "night-ticket"}],
    )
    night_items, _ = priced(held_night)
    assert night_items["place:park"]["ticket_product_id"] == "night-ticket"
    assert night_items["program:show1"]["known"] is False
    assert night_items["program:show1"]["reason"] == "price_rules_missing"


def test_specific_separate_ticket_overrides_generic_inclusion_on_combo_pass(db_session, planning_catalog):
    # Models Kaifeng Wall combo pass excluding Weimeng Daliangmen (20 CNY separate ticket).
    ticket(planning_catalog, "combo-pass", [("place", "park")], 8000)
    price(planning_catalog, "show1-separate", "program", "show1", 2000)
    include(planning_catalog, "pti_generic", "show1", "included_in_park_ticket")
    include(planning_catalog, "pti_combo_excl", "show1", "separate_ticket", ticket_product_id="combo-pass")

    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")])
    items, costs = priced(snapshot)
    assert items["place:park"]["ticket_product_id"] == "combo-pass"
    assert items["program:show1"]["known"] is True
    assert items["program:show1"]["amount_minor"] == 4000
    assert items["program:show1"].get("reason") != "included_in_park_ticket"
    assert costs["by_category"]["tickets"] == {"known_total_minor": 20000, "known_count": 2, "unknown_count": 0}


def test_expired_or_unsourced_inclusion_falls_back_to_unknown(db_session, planning_catalog):
    ticket(planning_catalog, "park-day", [("place", "park")], 12000)
    yesterday = datetime(DAY.year, DAY.month, DAY.day, 0, 0, tzinfo=SHANGHAI) - timedelta(days=1)
    include(planning_catalog, "pti_expired", "show1", "included_in_park_ticket", effective_to=yesterday)
    include(planning_catalog, "pti_unsourced", "show2", "included_in_park_ticket", sourced=False)

    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must"), ("program:show2", "must")])
    items, costs = priced(snapshot)
    assert items["program:show1"]["known"] is False
    assert items["program:show2"]["known"] is False
    assert costs["by_category"]["tickets"]["unknown_count"] == 2


def test_planner_costs_marks_included_show_as_covered_under_hard_budget(db_session, planning_catalog):
    price(planning_catalog, "park-direct", "place", "park", 12000)
    price(planning_catalog, "show1-list", "program", "show1", 5000)
    include(planning_catalog, "pti_show1", "show1", "included_in_park_ticket")

    budget = {**BUDGET, "amount_minor": 25000, "categories": ["tickets"]}
    doc = document(budget={"state": "value", "strength": "hard", "value": budget})
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")], doc, provider=known_walk_provider())
    rules = planner_costs(snapshot)
    park_activity = next(row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "place:park")
    show_activities = {row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "program:show1"}
    assert show_activities <= set(rules["activity_options"][park_activity][0]["covers"])

    snapshot["planner_input"]["cost_rules"] = rules
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible"
    assert review(snapshot, result.schedule)["confirmable"]


def test_maintenance_validation_catalog_detail_and_freshness_for_ticket_inclusions(
    client, planning_sessions, maintainer, db_session, planning_catalog,
):
    ticket(planning_catalog, "park-day", [("place", "park")], 12000)
    orphan = planning_catalog.add(content.Program, program_id="orphan_show", place_id=None, name="无归属演出")
    db_session.commit()

    # 1. Reject included_in_park_ticket on program without place_id
    bad_orphan = import_records(client, "program_ticket_inclusion", [
        fact(inclusion_id="pti_orphan", program_id=orphan.program_id, inclusion_status="included_in_park_ticket"),
    ])
    checked_orphan = validate(client, bad_orphan, expected="draft")
    assert any(issue["code"] == "program_place_required" for issue in checked_orphan["errors"])

    # 2. Publish valid inclusion for show1 and check catalog detail API
    draft = import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_show1_pub",
            program_id="show1",
            inclusion_status="included_in_park_ticket",
            ticket_product_id="park-day",
            evidence_note="官方购票须知注明园内常规演出免费看",
        ),
    ])
    published = publish(client, validate(client, draft))
    assert published["status"] == "published"

    detail_res = client.get(f"/api/v2/catalog/program:show1?date={DAY}")
    assert detail_res.status_code == 200, detail_res.text
    detail = detail_res.json()
    assert len(detail["ticket_inclusions"]) == 1
    assert detail["ticket_inclusions"][0]["inclusion_id"] == "pti_show1_pub"
    assert detail["ticket_inclusions"][0]["inclusion_status"] == "included_in_park_ticket"
    assert detail["ticket_inclusions"][0]["ticket_product_id"] == "park-day"
    assert detail["ticket_inclusions"][0]["ticket_product_name"] == "park-day"
    assert detail["ticket_inclusions"][0]["evidence_note"] == "官方购票须知注明园内常规演出免费看"
    assert detail["ticket_inclusions"][0]["sources"]

    # 3. Reject conflicting inclusion on same (program_id, ticket_product_id) with overlapping dates
    conflict = import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_show1_conflict",
            program_id="show1",
            inclusion_status="separate_ticket",
            ticket_product_id="park-day",
        ),
    ])
    checked_conflict = validate(client, conflict, expected="draft")
    assert any(issue["code"] == "conflicting_ticket_inclusion" for issue in checked_conflict["errors"])

    # 4. Updating the published inclusion invalidates confirmation freshness (409 facts_changed)
    candidate = generate(planning_sessions, selections=[("place:park", "must"), ("program:show1", "must")])
    db_session.commit()
    update_draft = import_records(client, "program_ticket_inclusion", [
        {
            "operation": "update",
            "base_revision": 1,
            "object_id": "pti_show1_pub",
            "payload": {"evidence_note": "更新了购票须知说明"},
        },
    ])
    publish(client, validate(client, update_draft))
    response = client.post(
        f"/api/v2/trips/{candidate.trip_id}/itinerary/confirm",
        json=confirm_body(candidate),
        headers=OWNER,
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "facts_changed"


def test_maintenance_rejects_coverage_vs_separate_conflict_and_warns_multi_ticket_generic(
    client, maintainer, db_session, planning_catalog,
):
    ticket(planning_catalog, "day-ticket", [("place", "park"), ("program", "show2")], 6500)
    ticket(planning_catalog, "night-ticket", [("place", "park")], 9000)
    db_session.commit()

    # Same ticket_product cannot both cover show2 in ticket_coverage and mark show2 separate_ticket
    contradict = import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_contradict",
            program_id="show2",
            inclusion_status="separate_ticket",
            ticket_product_id="day-ticket",
        ),
    ])
    checked_contradict = validate(client, contradict, expected="draft")
    assert any(issue["code"] == "ticket_coverage_inclusion_conflict" for issue in checked_contradict["errors"])

    # Reverse direction: adding ticket_coverage onto a ticket already marked separate_ticket is also rejected
    sep_night = import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_night_sep",
            program_id="show2",
            inclusion_status="separate_ticket",
            ticket_product_id="night-ticket",
        ),
    ])
    publish(client, validate(client, sep_night))
    bad_cov = import_records(client, "ticket_coverage", [
        {"ticket_product_id": "night-ticket", "covered_type": "program", "covered_id": "show2",
         "source_ids": ["planning-fixture"]},
    ])
    checked_cov = validate(client, bad_cov, expected="draft")
    assert any(issue["code"] == "ticket_coverage_inclusion_conflict" for issue in checked_cov["errors"])

    # Generic included_in_park_ticket on a park with multiple tickets warns (non-blocking)
    generic = import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_generic_warn",
            program_id="show1",
            inclusion_status="included_in_park_ticket",
            ticket_product_id=None,
        ),
    ])
    checked_generic = validate(client, generic)
    assert checked_generic["errors"] == []
    assert any(issue["code"] == "generic_inclusion_with_multiple_park_tickets" for issue in checked_generic["warnings"])

