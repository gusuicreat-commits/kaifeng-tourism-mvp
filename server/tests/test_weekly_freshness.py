from datetime import date, datetime

from bianliang.content import models as m
from bianliang.planning.facts import Facts, load_facts
from scripts import catalog_coverage
from scripts.catalog_files import load_rows
from scripts.source_routes import Registry, default_route
from scripts.weekly_freshness import LaunchScope, markdown, weekly_report
from tests.planning_helpers import PlanningCatalog


def test_weekly_uses_production_coverage_and_expiry_windows(db_session):
    start = date(2026, 11, 27)
    inside = datetime.fromisoformat("2026-12-10T16:00:00+00:00")
    later = datetime.fromisoformat("2026-12-27T23:59:00+08:00")
    catalog = PlanningCatalog(db_session)
    park = catalog.place("fresh-park")
    park.longitude, park.latitude, park.coordinate_system = 114.3, 34.8, "gcj02"
    branch = catalog.place("fresh-branch", "restaurant", catalog=False)
    branch.longitude, branch.latitude, branch.coordinate_system = 114.31, 34.81, "gcj02"
    catalog.vendor("fresh-vendor", branch.place_id)
    catalog.food("fresh-food", ["fresh-vendor"])
    catalog.opening(park.place_id, day=start)
    hour = catalog.add(m.RegularOpeningRule, regular_rule_id="fresh-hours", place_id=branch.place_id,
                       opens_time="11:00", closes_time="13:30", valid_from=start, valid_to=date(2026, 12, 11))
    hour.effective_to = later
    catalog.program("fresh-paid", park.place_id, day=start)
    catalog.program("fresh-other", park.place_id, day=start)
    catalog.add(m.PriceRule, price_rule_id="fresh-price", object_type="program", object_id="fresh-paid",
                audience="adult", amount_minor=5000, currency="CNY", unit="person", effective_to=later)
    catalog.add(m.PriceRule, price_rule_id="fresh-vendor-price", object_type="vendor", object_id="fresh-vendor",
                audience="general", amount_minor=4000, currency="CNY", unit="person", effective_to=inside)
    catalog.add(m.PriceRule, price_rule_id="fresh-withdrawn", object_type="vendor", object_id="fresh-vendor",
                audience="general", amount_minor=4000, currency="CNY", unit="person", effective_to=inside).publish_status = "withdrawn"
    db_session.flush()
    facts = Facts(load_facts(db_session))
    routes = [default_route(tag, "https://example.test/one", {}, None, None) for tag in (
        ("vendor", "fresh-vendor", "opening"), ("place", "fresh-park", "coordinates"), ("program", "fresh-paid", "session"))]
    routes[1].coordinate_scopes = ["point"]
    result = weekly_report(facts, load_rows(db_session, ("place_entrance",))["place_entrance"],
                           LaunchScope(status="test"), Registry(routes=routes), start)
    assert result["through"] == "2026-12-27" and len(result["dates"]) == 31
    assert result["scope"]["ticketed_program_ids"] == ["fresh-paid"]
    assert "fresh-other" not in result["scope"]["catalog"]["program"]
    first = result["dates"][str(start)]
    legacy = catalog_coverage.covered_on(facts, result["scope"]["catalog"], start)
    assert first["coverage"] == {key: len(value) for key, value in legacy.items()}
    assert "program_with_session" not in {gap["metric"] for gap in first["gaps"]}
    assert next(gap for gap in first["gaps"] if gap["metric"] == "place_entrance")["route_ids"] == []
    assert "food_with_open_supplier" not in {gap["metric"] for gap in first["gaps"]}
    after = result["dates"]["2026-12-12"]
    assert {"food_with_open_supplier", "program_with_session"} <= {gap["metric"] for gap in after["gaps"]}
    assert next(gap for gap in after["gaps"] if gap["metric"] == "food_with_open_supplier")["route_ids"] == [routes[0].route_id]
    assert result["summary"]["expiry_window"] == {"total": 3, "existing_route": 1, "new_source_needed": 2}
    assert result["summary"]["due_within_14_days"]["total"] == 2
    assert [item["valid_until"] for item in result["expiries"]] == ["2026-12-11", "2026-12-11", "2026-12-27"]
    assert "需要新找来源" in markdown(result)


def test_regular_show_expiry_is_reported_with_its_review_route(db_session):
    start = date(2026, 11, 27)
    deadline = date(2026, 12, 10)
    catalog = PlanningCatalog(db_session)
    park = catalog.place("fresh-show-park")
    program = catalog.program("fresh-regular-show", park.place_id, day=start)
    catalog.add(m.RegularShowSession, regular_rule_id="fresh-show-rule", program_id=program.program_id,
                source_id="planning-fixture", valid_from=start, valid_to=deadline, starts_time="10:00", duration_min=30)
    db_session.flush()
    route = default_route(("program", program.program_id, "regular_session"), "https://example.test/shows", {}, None, None)
    result = weekly_report(Facts(load_facts(db_session)), {},
                           LaunchScope(status="test", program_ids=[program.program_id]), Registry(routes=[route]), start)
    expiry, = result["expiries"]
    assert (expiry["record_type"], expiry["record_id"], expiry["valid_until"]) == (
        "regular_show_session", "fresh-show-rule", deadline.isoformat())
    assert expiry["due_within_14_days"] and expiry["route_ids"] == [route.route_id]
    assert "`fresh-show-rule`" in markdown(result)
    assert result["dates"]["2026-12-10"]["coverage"]["program_with_regular_session"] == 1
    assert result["dates"]["2026-12-11"]["coverage"].get("program_with_regular_session", 0) == 0


def test_admission_gaps_remain_without_admission_expiry_tasks(db_session):
    start, later = date(2026, 11, 27), date(2026, 11, 28)
    deadline = datetime.fromisoformat("2026-11-27T23:59:00+08:00")
    catalog = PlanningCatalog(db_session)
    park = catalog.place("admission-park")
    rule = catalog.add(m.RegularOpeningRule, regular_rule_id="admission-hours", place_id=park.place_id,
                       opens_time="08:00", closes_time="18:00", valid_from=start)
    show = catalog.program("admission-show", park.place_id, day=start)
    for ticket, includes_show in (("park-pass", False), ("show-with-park", True)):
        catalog.add(m.TicketProduct, ticket_product_id=ticket, name=ticket, place_id=park.place_id)
        db_session.add(m.TicketCoverage(ticket_product_id=ticket, covered_type="place", covered_id=park.place_id))
        if includes_show:
            db_session.add(m.TicketCoverage(ticket_product_id=ticket, covered_type="program", covered_id=show.program_id))
    for kind, identity in (("place", park.place_id), ("regular_opening_rule", rule.regular_rule_id),
                           ("ticket_product", "park-pass"), ("ticket_product", "show-with-park")):
        catalog.add(m.PriceRule, price_rule_id=f"price-{identity}", object_type=kind, object_id=identity,
                    audience="adult", amount_minor=4500, currency="CNY", unit="person", effective_to=deadline)
    facts = Facts(load_facts(db_session))
    report = weekly_report(facts, {}, LaunchScope(status="test"), Registry(), start)
    expiry, = report["expiries"]
    assert expiry["record_id"] == "price-show-with-park"
    assert [(item["type"], item["id"]) for item in expiry["objects"]] == [("program", show.program_id)]
    assert any(item["metric"] == "place_admission" and item["object"]["id"] == park.place_id
               for item in report["dates"][str(later)]["gaps"])

    coverage = catalog_coverage.summarize_coverage(facts, [start, later])["dates"]
    assert coverage[str(start)]["place_admission"] == 1
    assert coverage[str(later)]["place_admission"] == 0
    assert coverage[str(later)]["open_places_without_full_estimate"] == [park.name]
    assert "place_admission" not in coverage[str(later)]["lost_since_previous_date"]
    assert coverage[str(later)]["lost_since_previous_date"]["program_with_session"] == [show.name]
