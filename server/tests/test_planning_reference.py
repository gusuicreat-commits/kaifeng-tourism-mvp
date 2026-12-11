from datetime import timedelta

import pytest

from bianliang.content import models as m
from bianliang.content.opening import effective_opening_rules
from bianliang.content.program_duration_facts import load_show_duration_facts
from bianliang.planning.costs import price, ticket_coverage
from bianliang.planning.facts import Facts, load_facts, usable
from bianliang.planning.meal_candidates import KAIFENG_CENTER_GCJ02, day_anchors
from bianliang.planning.prepare import Preparation, value
from bianliang.planning.show_durations import ShowDurations
from bianliang.planning.transfers import FixtureTransferProvider
from bianliang.planning.visit_durations import model_context
from bianliang.workflow.proposals import premise_status
from tests.maintenance_helpers import fact, import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, document, enqueue, entries, prepared, worker
from tests.test_workspace import OWNER


def test_find_matches_scan_order_and_used_with_mixed_json_values():
    rows = {"evidence": {"z": {"target": None, "field": "name"}, "b": {"field": "name"},
                         "d": {"target": "park", "field": []}, "a": {"target": "park", "field": {"n": 1}}}}
    indexed, scanned = Facts(rows), Facts(rows)
    for kind, filters in [
        ("missing", {}), ("evidence", {"target": None}), ("evidence", {"target": None, "field": "name"}),
        ("evidence", {"field": "name", "target": None}), ("evidence", {"field": []}),
        ("evidence", {"field": {"n": 1}}), ("evidence", {"target": "absent"}), ("evidence", {}),
    ]:
        expected = [scanned.get(kind, identity) for identity, row in rows.get(kind, {}).items()
                    if all(row.get(field) == value for field, value in filters.items())]
        assert indexed.find(kind, **filters) == expected
        assert indexed.used == scanned.used
        assert list(indexed.used.get(kind, {})) == list(scanned.used.get(kind, {}))


def test_find_scans_evidence_once_per_field_tuple():
    class Evidence(dict):
        scans = 0

        def items(self):
            self.scans += 1
            return super().items()

    evidence = Evidence((str(i), {"object_id": str(i), "field": "name"}) for i in range(40))
    facts = Facts({"evidence": evidence})
    assert not evidence.scans
    for i in range(40):
        assert facts.find("evidence", object_id=str(i)) == [evidence[str(i)]]
        assert facts.find("evidence", object_id=str(i), field="name") == [evidence[str(i)]]
    assert evidence.scans == 2


@pytest.mark.parametrize("model, identity, item_id", [
    (m.Place, "park", "place:park"),
    (m.Vendor, "vendor1", "vendor:vendor1"),
    (m.Program, "show1", "program:show1"),
    (m.ShowSession, f"show:show1:{DAY}:10:00", "program:show1"),
    (m.OpeningRule, f"open:park:{DAY}", "place:park"),
    (m.Place, "restaurant1", "vendor:vendor1"),
    (m.Place, "stage1", "program:show1"),
])
def test_only_reference_rows_produce_basket_activities(db_session, planning_catalog, model, identity, item_id):
    if item_id.startswith("program:"):
        db_session.get(m.Place, "stage1").parent_place_id = None
    selections = [(item_id, "must")]
    assert any(item_id in row["satisfies_items"] for row in prepared(db_session, selections)["activities"])

    db_session.get(model, identity).planning_status = "candidate"
    snapshot = prepared(db_session, selections)
    assert not any(item_id in row["satisfies_items"] for row in snapshot["activities"])
    if model is m.ShowSession:
        gap = next(row for row in snapshot["gaps"] if row["reason"] == "no_sessions_on_date")
        assert gap["nearest_known_dates"] == []


@pytest.mark.parametrize("fields, expected", [
    ({}, True), ({"planning_status": "reference"}, True), ({"planning_status": "candidate"}, False),
    ({"planning_status": None}, False), ({"planning_status": "unknown"}, False),
    ({"publish_status": "withdrawn"}, False), ({"is_demo": True}, False), ({"business_status": "closed"}, False),
])
def test_usable_tolerates_missing_status_but_not_nonreference(fields, expected):
    assert usable(fields) is expected


def test_candidate_opening_rules_do_not_hide_or_narrow_reference_hours():
    dated = {"place_id": "park", "rule_id": "candidate-closure", "business_date": str(DAY),
             "business_status": "closed", "planning_status": "candidate"}
    regular = {"place_id": "park", "regular_rule_id": "reference-hours", "valid_from": str(DAY),
               "weekdays": [DAY.isoweekday()], "opens_time": "08:00", "closes_time": "18:00"}
    candidate_regular = {**regular, "regular_rule_id": "later-opening", "opens_time": "11:00",
                         "planning_status": "candidate"}
    view, = effective_opening_rules("park", DAY, [dated], [regular, candidate_regular])
    assert view["rule_ids"] == ["reference-hours"] and view["opens_at"].hour == 8
    view, = effective_opening_rules("park", DAY, [{**dated, "planning_status": "reference"}], [regular])
    assert view["closed"] and view["rule_ids"] == ["candidate-closure"]


def test_candidate_price_does_not_replace_reference_price_or_become_free(db_session, planning_catalog):
    fields = {"object_type": "place", "object_id": "park", "currency": "CNY", "unit": "person"}
    reference = planning_catalog.add(m.PriceRule, price_rule_id="reference-price", amount_minor=9000, **fields)
    candidate = planning_catalog.add(m.PriceRule, price_rule_id="candidate-price", amount_minor=0, **fields)
    candidate.planning_status = "candidate"

    def amount():
        return price(Facts(load_facts(db_session)), "place", "park", DAY, {"size": 2})

    assert amount()["amount_minor"] == 18000
    reference.planning_status = "candidate"
    assert amount()["amount_minor"] is None


def test_ticket_coverage_ignores_candidate_products_but_keeps_reference_reuse():
    target = {"covered_type": "place", "covered_id": "park"}
    facts = Facts({"ticket_product": {"candidate": {"planning_status": "candidate"},
                                      "reference": {"planning_status": "reference", "effective_to": "2026-11-16"}},
                   "ticket_coverage": {key: {**target, "ticket_product_id": key} for key in ("reference", "candidate")}})
    assert ticket_coverage(facts)["place", "park"] == {"reference"}


def test_candidate_sources_are_not_reported_as_evidence(db_session, planning_catalog):
    rows = load_facts(db_session)
    assert any(ref.get("source_id") == "planning-fixture" for ref in Facts(rows).reference("place", "park"))
    db_session.get(m.Source, "planning-fixture").planning_status = "candidate"
    assert not prepared(db_session, [("place:park", "must")])["activities"]
    rows["source"]["planning-fixture"]["planning_status"] = "candidate"
    assert all("source_id" not in ref for ref in Facts(rows).reference("place", "park"))
    rows["place"]["park"]["planning_status"] = "candidate"
    assert Facts(rows).reference("place", "park") == []


def test_candidate_stage_is_not_used_for_an_in_park_session(db_session, planning_catalog):
    db_session.get(m.Place, "park").place_type = "park"
    db_session.get(m.Program, "show1").place_id = "park"
    selections = [("place:park", "must"), ("program:show1", "must")]
    assert any(row["kind"] == "session" for row in prepared(db_session, selections)["activities"])
    db_session.get(m.Place, "stage1").planning_status = "candidate"
    snapshot = prepared(db_session, selections)
    assert not any(row["kind"] == "session" for row in snapshot["activities"])
    assert any(gap["reason"] == "session_location_missing" and gap["requirement"] == "blocking"
               for gap in snapshot["gaps"])

    reference = planning_catalog.show_session("show1", "11:00", "11:30", stage="stage2")
    snapshot = prepared(db_session, selections)
    assert [detail["session_id"] for detail in snapshot["activity_details"].values() if "session_id" in detail] == [reference.session_id]
    assert not any(gap.get("item_id") == "program:show1" for gap in snapshot["gaps"])


@pytest.mark.parametrize("load", [lambda session: Facts(load_facts(session)), load_show_duration_facts])
def test_candidate_session_cannot_supply_category_or_duration_context(db_session, planning_catalog, load):
    historical = planning_catalog.show_session("show1", "10:00", "11:00", day=DAY - timedelta(days=1), stage="stage2")
    historical.planning_status = "candidate"
    facts = load(db_session)
    durations = ShowDurations(facts)
    assert durations.context(facts.get("program", "show1"))["stage"] == "stage1"
    assert durations.program_duration("show1") == 30
    program = facts.get("program", "show1")
    activity = facts.get("session", f"show:show1:{DAY}:10:00")
    assert durations.for_session({**program, "planning_status": "candidate"}, activity, DAY) is None


def test_candidate_session_cannot_satisfy_a_planning_change_premise(db_session, planning_catalog):
    premise = {"item_id": "program:show1", "date": str(DAY), "window_start": "09:00", "window_end": "11:00"}
    assert premise_status(db_session, premise)[0] == "satisfied"
    activity = db_session.get(m.ShowSession, f"show:show1:{DAY}:10:00")
    activity.planning_status = "candidate"
    assert premise_status(db_session, premise) == ("pending", {"reason": "sessions_for_date_or_time_missing", "date": str(DAY)})
    activity.planning_status = "reference"
    db_session.get(m.Program, "show1").planning_status = "candidate"
    assert premise_status(db_session, premise) == ("failed", {"reason": "program_unavailable"})


def test_candidate_parent_revision_does_not_affect_visit_estimate_context(db_session, planning_catalog):
    place = planning_catalog.place("child", parent="park")
    db_session.get(m.Place, "park").planning_status = "candidate"
    facts = Facts(load_facts(db_session))
    context, versions = model_context(facts, facts.get("place", place.place_id), [DAY])
    assert context["parent"] is None and versions["parent"] is None


def test_candidate_endpoints_and_day_anchors_do_not_use_catalog_coordinates(db_session, planning_catalog):
    for identity in ("park", "restaurant1", "start"):
        row = db_session.get(m.Place, identity)
        row.longitude, row.latitude, row.coordinate_system = 114.3, 34.8, "gcj02"
    db_session.get(m.Place, "park").planning_status = "candidate"
    db_session.get(m.Vendor, "vendor1").planning_status = "candidate"
    db_session.get(m.Place, "start").planning_status = "candidate"
    selected = entries(db_session, [("place:park", "must"), ("vendor:vendor1", "want")])
    preparation = Preparation("reference-test", selected, document(), ["play", "eat"], DAY, load_facts(db_session),
                              FixtureTransferProvider(default_minutes=5))
    # 候选资料不当锚点；当天没有别的锚点时只剩鼓楼一带的参考点
    assert day_anchors(preparation, value) == [KAIFENG_CENTER_GCJ02]
    assert preparation.endpoint("start_point") is None
    assert preparation.gaps[0]["reason"] == "location_unresolved"


def test_candidate_import_warns_but_can_publish(client, maintainer, db_session, planning_catalog):
    records = [fact(place_id="candidate-place", name="候选地点", place_type="scenic", planning_status="candidate"),
               fact(place_id="reference-place", name="参考地点", place_type="scenic")]
    checked = validate(client, import_records(client, "place", records))
    assert checked["errors"] == []
    candidate_change = next(change for change in checked["changes"] if change["object_id"] == "candidate-place")
    assert checked["warnings"] == [{"change_id": candidate_change["change_id"], "code": "candidate_not_plannable",
                                    "field": "planning_status", "message": "该资料为候选，不会进入规划"}]
    publish(client, checked)
    assert db_session.get(m.Place, "candidate-place").planning_status == "candidate"


@pytest.mark.parametrize("priority", ["must", "want"])
def test_candidate_place_reports_existing_fact_gap(client, planning_sessions, priority):
    with planning_sessions.begin() as session:
        session.get(m.Place, "otherpark").planning_status = "candidate"
        session.get(m.CatalogItem, "place:otherpark").title = "候选地点"
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", priority)])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    response = client.get(f"/api/v2/planning-jobs/{job.job_id}", headers=OWNER)
    assert response.status_code == 200
    result = response.json()
    if priority == "must":
        assert result["business_result"] == "need_facts"
        assert any(gap["reason"] == "place_unavailable" for gap in result["result_ref"]["gaps"])
    else:
        response = client.get(f"/api/v2/candidates/{result['result_ref']['candidate_id']}", headers=OWNER)
        assert response.status_code == 200
        outcome = next(row for row in response.json()["interest_outcomes"] if row["item_id"] == "place:otherpark")
        assert outcome == {"item_id": "place:otherpark", "priority": "want", "group": "play",
                           "status": "facts_missing", "reason": "location"}
