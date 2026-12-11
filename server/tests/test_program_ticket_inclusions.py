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


def test_session_coverage_vs_specific_separate_ticket_blocked_in_maintenance_and_costs(
    client, maintainer, db_session, planning_catalog,
):
    session_id = f"show:show2:{DAY}:11:00"
    ticket(planning_catalog, "night-ticket", [("place", "park"), ("session", session_id)], 9000)
    price(planning_catalog, "show2-extra", "program", "show2", 2000)
    db_session.commit()

    # Validation rejects specific separate_ticket when same ticket covers a session of that program
    bad_inc = import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_night_session_conflict",
            program_id="show2",
            inclusion_status="separate_ticket",
            ticket_product_id="night-ticket",
        ),
    ])
    checked = validate(client, bad_inc, expected="draft")
    assert any(issue["code"] == "ticket_coverage_inclusion_conflict" for issue in checked["errors"])

    # Reverse direction: adding session coverage onto a ticket already marked separate_ticket is rejected
    ticket(planning_catalog, "other-night", [("place", "park")], 9000)
    db_session.commit()
    publish(client, validate(client, import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_other_night_sep",
            program_id="show2",
            inclusion_status="separate_ticket",
            ticket_product_id="other-night",
        ),
    ])))
    bad_cov = import_records(client, "ticket_coverage", [
        {"ticket_product_id": "other-night", "covered_type": "session", "covered_id": session_id,
         "source_ids": ["planning-fixture"]},
    ])
    checked_cov = validate(client, bad_cov, expected="draft")
    assert any(issue["code"] == "ticket_coverage_inclusion_conflict" for issue in checked_cov["errors"])

    # Defense-in-depth in costs.py + planner_costs even if both records exist in DB directly (including held ticket)
    include(planning_catalog, "pti_direct_night_sep", "show2", "separate_ticket", ticket_product_id="night-ticket")
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show2", "must")])
    items, costs = priced(snapshot)
    assert items["program:show2"]["amount_minor"] == 4000
    assert items["program:show2"].get("reason") != "included_in_park_ticket"
    rules = planner_costs(snapshot)
    park_activity = next(row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "place:park")
    night_option = next(opt for opt in rules["activity_options"][park_activity] if opt["ticket"] == "night-ticket")
    show2_activities = {row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "program:show2"}
    assert not (show2_activities & set(night_option["covers"]))

    # Held ticket MUST NOT bypass an explicit separate_ticket exception for that ticket
    held_snapshot = trip_prepared(
        db_session,
        [("place:park", "must"), ("program:show2", "must")],
        document(),
        commitments=[{"kind": "held_ticket", "item_id": "place:park", "date": str(DAY), "ticket_product_id": "night-ticket"}],
    )
    held_items, _ = priced(held_snapshot)
    assert held_items["place:park"]["reason"] == "held_ticket"
    assert held_items["program:show2"]["amount_minor"] == 4000
    assert held_items["program:show2"].get("reason") not in ("held_ticket", "included_in_park_ticket")
    held_rules = planner_costs(held_snapshot)
    for show_act in show2_activities:
        assert all(opt["ticket"] != "night-ticket" for opt in held_rules["activity_options"][show_act])


def test_session_coverage_and_separate_ticket_on_non_overlapping_dates_are_allowed(
    client, maintainer, db_session, planning_catalog,
):
    session_id = f"show:show2:{DAY}:11:00"
    ticket(planning_catalog, "seasonal-ticket", [("place", "park"), ("session", session_id)], 9000)
    next_day_start = datetime(DAY.year, DAY.month, DAY.day, 0, 0, tzinfo=SHANGHAI) + timedelta(days=1)
    db_session.commit()

    draft = import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_next_day_sep",
            program_id="show2",
            inclusion_status="separate_ticket",
            ticket_product_id="seasonal-ticket",
            effective_from=next_day_start.isoformat(),
        ),
    ])
    checked = validate(client, draft)
    assert checked["errors"] == []


def test_gap_recheck_ignores_expired_park_ticket_product(db_session, planning_catalog):
    from types import SimpleNamespace
    from bianliang.planning.facts import load_facts
    from bianliang.planning.gap_recheck import check_gap

    yesterday = datetime(DAY.year, DAY.month, DAY.day, 0, 0, tzinfo=SHANGHAI) - timedelta(days=1)
    planning_catalog.add(
        content.TicketProduct, ticket_product_id="expired-pass", name="过期票", place_id="park", effective_to=yesterday,
    )
    db_session.add(content.TicketCoverage(ticket_product_id="expired-pass", covered_type="place", covered_id="park"))
    price(planning_catalog, "price:expired-pass", "ticket_product", "expired-pass", 12000)
    include(planning_catalog, "pti_generic_exp_park", "show1", "included_in_park_ticket")
    db_session.commit()

    gap = SimpleNamespace(
        object_type="program", object_id="show1", field="price", target_date=DAY, job_ref=None, trip_id=None,
    )
    ok, reasons = check_gap(db_session, gap, load_facts(db_session), {})
    assert ok is False and reasons == ["dated_price_with_source_required"]


def test_newly_published_inclusion_invalidates_existing_candidate_confirmation(
    client, planning_sessions, maintainer, db_session, planning_catalog,
):
    ticket(planning_catalog, "night-ticket", [("place", "park")], 9000)
    include(planning_catalog, "pti_generic_base", "show1", "included_in_park_ticket")
    db_session.commit()

    candidate = generate(planning_sessions, selections=[("place:park", "must"), ("program:show1", "must")])
    db_session.commit()

    # Publish a BRAND-NEW higher-priority exception without modifying pti_generic_base
    publish(client, validate(client, import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_night_new_exception",
            program_id="show1",
            inclusion_status="separate_ticket",
            ticket_product_id="night-ticket",
        ),
    ])))
    response = client.post(
        f"/api/v2/trips/{candidate.trip_id}/itinerary/confirm",
        json=confirm_body(candidate),
        headers=OWNER,
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "facts_changed"


def test_same_day_split_timestamp_conflict_rejected_in_validation_and_unknown_in_costs(
    client, maintainer, db_session, planning_catalog,
):
    ticket(planning_catalog, "park-day", [("place", "park")], 12000)
    price(planning_catalog, "show1-direct", "program", "show1", 2000)
    morning_end = datetime(DAY.year, DAY.month, DAY.day, 9, 0, tzinfo=SHANGHAI)
    evening_start = datetime(DAY.year, DAY.month, DAY.day, 18, 0, tzinfo=SHANGHAI)
    db_session.commit()

    publish(client, validate(client, import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_morning_inc",
            program_id="show1",
            inclusion_status="included_in_park_ticket",
            ticket_product_id="park-day",
            effective_to=morning_end.isoformat(),
        ),
    ])))
    bad = import_records(client, "program_ticket_inclusion", [
        fact(
            inclusion_id="pti_evening_sep",
            program_id="show1",
            inclusion_status="separate_ticket",
            ticket_product_id="park-day",
            effective_from=evening_start.isoformat(),
        ),
    ])
    checked = validate(client, bad, expected="draft")
    assert any(issue["code"] == "conflicting_ticket_inclusion" for issue in checked["errors"])

    # Defense-in-depth in costs.py: conflicting active rules on the same day yield unknown, NOT 20 CNY
    include(
        planning_catalog, "pti_direct_evening_sep", "show1", "separate_ticket",
        ticket_product_id="park-day", effective_from=evening_start,
    )
    snapshot = trip_prepared(
        db_session,
        [("place:park", "must"), ("program:show1", "must")],
        document(),
        commitments=[{"kind": "held_ticket", "item_id": "place:park", "date": str(DAY), "ticket_product_id": "park-day"}],
    )
    items, _ = priced(snapshot)
    assert items["program:show1"]["known"] is False
    assert items["program:show1"]["reason"] == "ticket_inclusion_conflict"


def test_catalog_detail_filters_withdrawn_ticket_and_expired_source(client, maintainer, db_session, planning_catalog):
    ticket(planning_catalog, "night-ticket", [("place", "park")], 9000)
    include(planning_catalog, "pti_night_only", "show1", "included_in_park_ticket", ticket_product_id="night-ticket")

    yesterday = datetime(DAY.year, DAY.month, DAY.day, 0, 0, tzinfo=SHANGHAI) - timedelta(days=1)
    expired_source = content.Source(
        source_id="src_expired", name="已过期来源", source_type="official",
        effective_to=yesterday, planning_status="reference", validation_status="verified",
        rights_status="public", is_demo=False, business_status="active", publish_status="published",
    )
    db_session.add(expired_source)
    db_session.flush()
    include(planning_catalog, "pti_expired_src", "show2", "included_in_park_ticket", sourced=False)
    db_session.add(content.FactEvidence(
        object_type="program_ticket_inclusion", object_id="pti_expired_src",
        source_id="src_expired", publish_status="published",
    ))
    db_session.commit()

    # Before withdrawing night-ticket, show1 shows night-ticket inclusion
    before = client.get(f"/api/v2/catalog/program:show1?date={DAY}").json()
    assert len(before["ticket_inclusions"]) == 1
    assert before["ticket_inclusions"][0]["ticket_product_id"] == "night-ticket"

    # Withdraw night-ticket -> detail must NOT leak a generic inclusion
    publish(client, validate(client, import_records(client, "ticket_product", [
        {"operation": "withdraw", "object_id": "night-ticket", "base_revision": 1, "payload": {}},
    ])))
    after = client.get(f"/api/v2/catalog/program:show1?date={DAY}").json()
    assert after["ticket_inclusions"] == []

    # show2 whose only source expired yesterday must NOT assert inclusion today
    show2 = client.get(f"/api/v2/catalog/program:show2?date={DAY}").json()
    assert show2["ticket_inclusions"] == []


def test_gap_recheck_requires_matching_inclusion_and_known_park_price(db_session, planning_catalog):
    from types import SimpleNamespace
    from bianliang.planning.facts import load_facts
    from bianliang.planning.gap_recheck import check_gap

    ticket(planning_catalog, "night-ticket", [("place", "park")], 9000)
    include(planning_catalog, "pti_night_only", "show1", "included_in_park_ticket", ticket_product_id="night-ticket")
    db_session.commit()

    gap = SimpleNamespace(
        object_type="program", object_id="show1", field="price", target_date=DAY, job_ref=None, trip_id=None,
    )
    # Ticket-specific night-only inclusion must NOT blindly resolve a standalone program price gap
    ok, reasons = check_gap(db_session, gap, load_facts(db_session), {})
    assert ok is False and reasons == ["dated_price_with_source_required"]

    # Generic inclusion + priced park DOES resolve cleanly
    include(planning_catalog, "pti_generic_show2", "show2", "included_in_park_ticket")
    db_session.commit()
    gap2 = SimpleNamespace(
        object_type="program", object_id="show2", field="price", target_date=DAY, job_ref=None, trip_id=None,
    )
    ok2, reasons2 = check_gap(db_session, gap2, load_facts(db_session), {})
    assert ok2 is True and reasons2 == []


def test_unscheduled_wanted_program_with_inclusion_does_not_block_confirmation(
    client, planning_sessions, db_session, planning_catalog,
):
    ticket(planning_catalog, "park-day", [("place", "park")], 12000)
    # Create a program that has an active inclusion in DB, but NO show sessions on DAY
    planning_catalog.add(
        content.Program, program_id="show_no_session", place_id="stage1", name="当日无场次节目",
    )
    db_session.add(content.CatalogItem(
        item_id="program:show_no_session", item_type="program",
        title="当日无场次节目", program_id="show_no_session", publish_status="published",
    ))
    db_session.flush()
    include(planning_catalog, "pti_no_session", "show_no_session", "included_in_park_ticket")
    db_session.commit()

    candidate = generate(planning_sessions, selections=[("place:park", "must"), ("program:show_no_session", "want")])
    db_session.commit()

    response = client.post(
        f"/api/v2/trips/{candidate.trip_id}/itinerary/confirm",
        json=confirm_body(candidate),
        headers=OWNER,
    )
    assert response.status_code == 201


def test_adding_valid_evidence_for_existing_exception_invalidates_confirmation(
    client, planning_sessions, maintainer, db_session, planning_catalog,
):
    ticket(planning_catalog, "combo-pass", [("place", "park")], 12000)
    price(planning_catalog, "show1-sep-price", "program", "show1", 5000)
    include(planning_catalog, "pti_generic_inc", "show1", "included_in_park_ticket")
    # Existing separate_ticket exception whose only source expired yesterday -> NOT active during generation
    yesterday = datetime(DAY.year, DAY.month, DAY.day, 0, 0, tzinfo=SHANGHAI) - timedelta(days=1)
    db_session.add(content.Source(
        source_id="src_expired_exc", name="过期公告", source_type="official",
        effective_to=yesterday, planning_status="reference", validation_status="verified",
        rights_status="public", is_demo=False, business_status="active", publish_status="published",
    ))
    db_session.flush()
    include(
        planning_catalog, "pti_combo_exc", "show1", "separate_ticket",
        ticket_product_id="combo-pass", sourced=False,
    )
    db_session.add(content.FactEvidence(
        object_type="program_ticket_inclusion", object_id="pti_combo_exc",
        source_id="src_expired_exc", publish_status="published",
    ))
    db_session.commit()

    candidate = generate(planning_sessions, selections=[("place:park", "must"), ("program:show1", "must")])
    db_session.commit()
    show_cost = next(row for row in candidate.costs["items"] if row.get("item_id") == "program:show1")
    assert show_cost["amount_minor"] == 0 and show_cost["reason"] == "included_in_park_ticket"

    # Maintainer publishes a new valid FactEvidence pointing pti_combo_exc to an active source (pti_combo_exc revision stays 1)
    publish(client, validate(client, import_records(client, "fact_evidence", [
        {"evidence_id": 99001, "object_type": "program_ticket_inclusion", "object_id": "pti_combo_exc", "source_id": "planning-fixture", "field": "inclusion_status"},
    ])))
    response = client.post(
        f"/api/v2/trips/{candidate.trip_id}/itinerary/confirm",
        json=confirm_body(candidate),
        headers=OWNER,
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "facts_changed"


def test_full_park_ticket_payment_waives_generic_included_show_in_costs_and_solver(db_session, planning_catalog):
    # Park has NO catalog price; show1 has generic inclusion + 50 CNY direct price;
    # show2 has ONLY ticket-specific inclusion + 50 CNY direct price.
    planning_catalog.add(content.TicketProduct, ticket_product_id="vip-pass", name="VIP票", place_id="park")
    db_session.add(content.TicketCoverage(ticket_product_id="vip-pass", covered_type="place", covered_id="park"))
    price(planning_catalog, "show1-direct", "program", "show1", 5000)
    price(planning_catalog, "show2-direct", "program", "show2", 5000)
    include(planning_catalog, "pti_generic_s1", "show1", "included_in_park_ticket")
    include(planning_catalog, "pti_vip_s2", "show2", "included_in_park_ticket", ticket_product_id="vip-pass")
    db_session.commit()

    full_payment = {
        "expense_id": "exp-park-full",
        "expense_revision": 1,
        "kind": "payment",
        "amount_minor": 12000,
        "currency": "CNY",
        "category": "tickets",
        "covered_dates": [str(DAY)],
        "covered_item_id": "place:park",
        "covered_label": "Park",
        "payment_scope": "full",
        "outstanding_minor": None,
        "corrects_expense_id": None,
        "refund_of_expense_id": None,
    }
    snapshot = trip_prepared(
        db_session,
        [("place:park", "must"), ("program:show1", "must"), ("program:show2", "must")],
        document(),
        expense_context={"records": [full_payment]},
    )
    items, costs = priced(snapshot)
    assert items["place:park"]["reason"] == "covered_by_expense"
    assert items["place:park"]["amount_minor"] == 0
    # Generic inclusion IS waived under full park ticket payment
    assert items["program:show1"]["known"] is True
    assert items["program:show1"]["amount_minor"] == 0
    assert items["program:show1"]["reason"] == "included_in_park_ticket"
    # Ticket-specific inclusion is NOT waived when ticket product is unknown
    assert items["program:show2"]["amount_minor"] == 10000
    assert items["program:show2"].get("reason") != "included_in_park_ticket"
    assert costs["by_category"]["tickets"]["known_total_minor"] == 10000

    # Solver cost rules match: park option covers show1, NOT show2
    rules = planner_costs(snapshot)
    park_act = next(row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "place:park")
    show1_acts = {row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "program:show1"}
    show2_acts = {row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "program:show2"}
    park_covers = set().union(*(set(opt["covers"]) for opt in rules["activity_options"][park_act]))
    assert show1_acts <= park_covers
    assert not (show2_acts & park_covers)

    # Partial payment must NOT waive generic inclusion
    partial_payment = {**full_payment, "expense_id": "exp-park-partial", "payment_scope": "partial", "outstanding_minor": 6000}
    partial_snapshot = trip_prepared(
        db_session,
        [("place:park", "must"), ("program:show1", "must")],
        document(),
        expense_context={"records": [partial_payment]},
    )
    partial_items, _ = priced(partial_snapshot)
    assert partial_items["program:show1"]["amount_minor"] == 10000
    assert partial_items["program:show1"].get("reason") != "included_in_park_ticket"


def test_catalog_detail_excludes_ticket_expiring_at_day_midnight(client, db_session, planning_catalog):
    midnight = datetime(DAY.year, DAY.month, DAY.day, 0, 0, tzinfo=SHANGHAI)
    planning_catalog.add(
        content.TicketProduct, ticket_product_id="midnight-exp-ticket", name="零点到期票",
        place_id="park", effective_to=midnight,
    )
    include(
        planning_catalog, "pti_midnight_ticket", "show1", "included_in_park_ticket",
        ticket_product_id="midnight-exp-ticket",
    )
    db_session.commit()

    detail = client.get(f"/api/v2/catalog/program:show1?date={DAY}").json()
    assert detail["ticket_inclusions"] == []


def test_full_payment_without_ticket_product_does_not_trigger_vip_only_waiver(db_session, planning_catalog):
    # Park has two same-price tickets: ordinary (no show waiver) and vip (includes show1).
    # Tourist only recorded a generic full payment for the park (no held_ticket credential).
    ticket(planning_catalog, "ordinary-ticket", [("place", "park")], 12000)
    ticket(planning_catalog, "vip-ticket", [("place", "park")], 12000)
    price(planning_catalog, "show1-direct", "program", "show1", 5000)
    include(planning_catalog, "pti_vip_only", "show1", "included_in_park_ticket", ticket_product_id="vip-ticket")
    db_session.commit()

    full_payment = {
        "expense_id": "exp-park-generic-full",
        "expense_revision": 1,
        "kind": "payment",
        "amount_minor": 12000,
        "currency": "CNY",
        "category": "tickets",
        "covered_dates": [str(DAY)],
        "covered_item_id": "place:park",
        "covered_label": "Park",
        "payment_scope": "full",
        "outstanding_minor": None,
        "corrects_expense_id": None,
        "refund_of_expense_id": None,
    }
    snapshot = trip_prepared(
        db_session,
        [("place:park", "must"), ("program:show1", "must")],
        document(),
        expense_context={"records": [full_payment]},
    )
    items, costs = priced(snapshot)
    assert items["place:park"]["reason"] == "covered_by_expense"
    assert items["place:park"]["amount_minor"] == 0
    assert items["place:park"]["estimated_before_payment_minor"] == 24000
    # Show1 MUST remain payable (2 people * 50 CNY = 10000), NOT waived via estimated vip-ticket
    assert items["program:show1"]["amount_minor"] == 10000
    assert items["program:show1"].get("reason") != "included_in_park_ticket"
    assert costs["by_category"]["tickets"]["known_total_minor"] == 10000

    # Solver options MUST NOT let estimated vip-ticket cover vip-only show1
    rules = planner_costs(snapshot)
    park_act = next(row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "place:park")
    show1_acts = {row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "program:show1"}
    park_opts = rules["activity_options"][park_act]
    assert not (show1_acts & set().union(*(set(opt["covers"]) for opt in park_opts)))


def test_show_only_entry_recognizes_full_park_payment_for_generic_inclusion(db_session, planning_catalog):
    # Park has NO catalog price; tourist only selects show1, authorizes park entry, and records full park payment.
    price(planning_catalog, "show1-direct", "program", "show1", 5000)
    include(planning_catalog, "pti_generic_entry_only", "show1", "included_in_park_ticket")
    db_session.commit()

    full_payment = {
        "expense_id": "exp-entry-park-full",
        "expense_revision": 1,
        "kind": "payment",
        "amount_minor": 12000,
        "currency": "CNY",
        "category": "tickets",
        "covered_dates": [str(DAY)],
        "covered_item_id": "place:park",
        "covered_label": "Park",
        "payment_scope": "full",
        "outstanding_minor": None,
        "corrects_expense_id": None,
        "refund_of_expense_id": None,
    }
    doc = document(entry_authorizations={
        "state": "value",
        "value": [{"place_id": "park", "date": str(DAY), "for_item_id": "program:show1"}],
        "strength": None,
    })
    snapshot = trip_prepared(
        db_session,
        [("program:show1", "must")],
        doc,
        expense_context={"records": [full_payment]},
    )
    items, costs = priced(snapshot)
    park_row = next(row for row in costs["items"] if row["category"] == "tickets" and row.get("item_id") is None)
    assert park_row["reason"] == "covered_by_expense"
    assert park_row["amount_minor"] == 0
    assert items["program:show1"]["known"] is True
    assert items["program:show1"]["amount_minor"] == 0
    assert items["program:show1"]["reason"] == "included_in_park_ticket"
    assert costs["by_category"]["tickets"]["known_total_minor"] == 0

    rules = planner_costs(snapshot)
    entry_acts = [row["activity_id"] for row in snapshot["activities"] if row["item_id"] is None]
    show1_acts = {row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "program:show1"}
    assert entry_acts
    covered_by_entry = set().union(*(set(opt["covers"]) for act in entry_acts for opt in rules["activity_options"][act]))
    assert show1_acts <= covered_by_entry


def test_multiple_held_tickets_same_day_picks_ticket_covering_scheduled_show(db_session, planning_catalog):
    # "a-ordinary" sorts lexicographically before "z-combo", but only "z-combo" includes show1.
    ticket(planning_catalog, "a-ordinary", [("place", "park")], 12000)
    ticket(planning_catalog, "z-combo", [("place", "park")], 18000)
    price(planning_catalog, "show1-direct", "program", "show1", 5000)
    include(planning_catalog, "pti_combo_inc", "show1", "included_in_park_ticket", ticket_product_id="z-combo")
    db_session.commit()

    snapshot = trip_prepared(
        db_session,
        [("place:park", "must"), ("program:show1", "must")],
        document(),
        commitments=[
            {"kind": "held_ticket", "item_id": "place:park", "date": str(DAY), "ticket_product_id": "a-ordinary"},
            {"kind": "held_ticket", "item_id": "place:park", "date": str(DAY), "ticket_product_id": "z-combo"},
        ],
    )
    items, costs = priced(snapshot)
    assert items["place:park"]["reason"] == "held_ticket"
    assert items["place:park"]["ticket_product_id"] == "z-combo"
    assert items["program:show1"]["known"] is True
    assert items["program:show1"]["amount_minor"] == 0
    assert items["program:show1"]["reason"] == "included_in_park_ticket"
    assert items["program:show1"]["covered_by"] == "z-combo"
    assert costs["by_category"]["tickets"]["known_total_minor"] == 0

    # Solver keeps BOTH held tickets so it can pick z-combo covering show1
    rules = planner_costs(snapshot)
    park_act = next(row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "place:park")
    park_opts = {opt["ticket"]: opt for opt in rules["activity_options"][park_act]}
    assert {"a-ordinary", "z-combo"} <= set(park_opts)
    assert park_opts["z-combo"]["held"] is True
    show1_acts = {row["activity_id"] for row in snapshot["activities"] if row["item_id"] == "program:show1"}
    assert show1_acts <= set(park_opts["z-combo"]["covers"])


def test_updating_existing_inclusion_of_unscheduled_program_still_allows_confirmation(
    client, planning_sessions, maintainer, db_session, planning_catalog,
):
    from sqlalchemy import select
    from bianliang.planning.models import CandidatePlan
    from tests.planning_helpers import enqueue, worker

    ticket(planning_catalog, "park-day", [("place", "park")], 12000)
    include(planning_catalog, "pti_unscheduled_show2", "show2", "included_in_park_ticket")
    db_session.commit()

    # Use a tight day window [09:00, 10:45] where show1 (10:00-10:30) fits inside park, while show2 (11:00-11:30) does not.
    tight_doc = document(
        day_windows={"default": {"start": "09:00", "end": "10:45"}, "overrides": {}},
        visit_durations={"place:park": {"minutes": 60}},
    )
    with planning_sessions.begin() as session:
        job = enqueue(
            session,
            [("place:park", "must"), ("program:show1", "must"), ("program:show2", "want")],
            tight_doc,
        )
    assert worker(planning_sessions).run_once()
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
        assert candidate is not None and candidate.status == "confirmable"
    scheduled_items = {
        row.get("item_id")
        for day in (candidate.days or [candidate.day])
        for row in day["activities"]
    }
    assert "program:show1" in scheduled_items
    assert "program:show2" not in scheduled_items

    # Maintainer updates the unscheduled show2's existing inclusion -> revision increments 1 -> 2
    publish(client, validate(client, import_records(client, "program_ticket_inclusion", [
        {
            "operation": "update",
            "object_id": "pti_unscheduled_show2",
            "base_revision": 1,
            "payload": {"evidence_note": "更新说明，不影响未排入的节目"},
        },
    ])))
    response = client.post(
        f"/api/v2/trips/{candidate.trip_id}/itinerary/confirm",
        json=confirm_body(candidate),
        headers=OWNER,
    )
    assert response.status_code == 201




