import pytest

from bianliang.content import models as m
from tests.maintenance_helpers import BASE, MAINTAINER, fact, import_batch, import_records, maintainer, publish, validate


def session_record(**overrides):
    return fact(session_id="new-show", program_id="show1", stage_place_id="stage1", business_date="2026-11-20",
                starts_at="2026-11-20T10:00:00+08:00", ends_at="2026-11-20T10:30:00+08:00", **overrides)


@pytest.mark.parametrize("kind,record,error", [
    ("place", fact(place_id="new", place_type="scenic"), "invalid_structure"),
    ("place", fact(place_id="new", name="A", place_type="scenic", suggested_stay_min="thirty"), "invalid_structure"),
    ("place", fact(place_id="new", name="A", place_type="scenic", latitude="NaN"), "invalid_structure"),
    ("place", fact(place_id="new", name="A", place_type="scenic", parent_place_id="missing"), "reference_not_found"),
    ("place", fact(place_id="new", name="A", place_type="scenic", coordinate_system="bd09"), "invalid_structure"),
    ("place", fact(place_id="new", name="A", place_type="scenic", source_ids=[]), "source_required"),
    ("place", fact(place_id="new", name="A", place_type="scenic", source_ids=["missing"]), "source_not_found"),
    ("show_session", {key: value for key, value in session_record().items() if key != "business_date"}, "invalid_structure"),
    ("show_session", {**session_record(), "business_date": "2026-11-19"}, "local_date_mismatch"),
    ("show_session", {**session_record(), "ends_at": "2026-11-20T09:00:00+08:00"}, "end_must_follow_start"),
    ("show_session", {**session_record(), "starts_at": "2026-11-20T10:00:00"}, "invalid_structure"),
    ("show_session", {**session_record(), "collected_at": "2026-11-20T00:00:00+08:00", "business_date": None}, "invalid_structure"),
    ("opening_rule", fact(rule_id="new", place_id="park", opens_at="2026-11-20T08:00:00+08:00"), "business_date_required"),
    ("opening_rule", fact(rule_id="new", place_id="park", ticket_required="unknown"), "invalid_structure"),
    ("opening_rule", fact(rule_id="new", place_id="park", ticket_required=False, raw_text="门票是否收费未知"), "unknown_is_not_false"),
    ("price_rule", fact(price_rule_id="new", object_type="place", object_id="park", amount_minor=0, raw_text="价格未知"), "unknown_is_not_zero"),
    ("price_rule", fact(price_rule_id="new", object_type="place", object_id="park", amount_minor=-1), "negative_price"),
    ("vendor", fact(vendor_id="new", place_id="restaurant1", meal_periods=["lunch", "unknown"]), "invalid_structure"),
    ("ticket_coverage", {"ticket_product_id": "missing", "covered_type": "program", "covered_id": "show1", "source_ids": ["planning-fixture"]}, "reference_not_found"),
    ("ticket_product", fact(ticket_product_id="new", name="New ticket", validity_days=0), "invalid_structure"),
])
def test_csv_validation_preserves_drafts_and_per_record_errors(client, planning_catalog, maintainer, kind, record, error):
    imported = import_records(client, kind, [record], csv_format=True)
    assert imported["status"] == "draft"
    result = validate(client, imported, expected="draft")
    assert error in {entry["code"] for entry in result["errors"]}
    assert result["changes"][0]["validation"]["errors"]
    assert publish(client, result, status=409)["detail"] == "change_set_not_validated"


def test_csv_validates_null_price_unknown_fields_and_unverified_status(client, planning_catalog, maintainer, db_session):
    imported = import_records(client, "price_rule", [fact(price_rule_id="unknown-price", object_type="place", object_id="park",
                                                       amount_minor=None, raw_text="价格未知")], csv_format=True)
    result = publish(client, validate(client, imported))
    row = db_session.get(m.PriceRule, "unknown-price")
    assert row.amount_minor is None and row.validation_status == "unverified" and row.publish_status == "published"
    assert result["changes"][0]["diff"]["raw_text"]["after"] == "价格未知"


def test_unknown_source_does_not_become_free(client, planning_catalog, maintainer):
    batches = [("source", [fact(source_id="new-source", name="Price unknown", source_type="document", source_ids=[])]),
               ("price_rule", [fact(price_rule_id="new", object_type="place", object_id="park", amount_minor=0, source_ids=["new-source"])])]
    result = validate(client, import_batch(client, batches), expected="draft")
    assert "unknown_is_not_zero" in {entry["code"] for entry in result["errors"]}


def test_multifile_forward_references_sources_and_explicit_evidence(client, maintainer, db_session):
    batches = [
        ("show_session", [fact(session_id="s", program_id="pr", business_date="2026-11-20", starts_at="2026-11-20T02:00:00Z", source_ids=["src"])]),
        ("program", [fact(program_id="pr", name="New program", place_id="p", source_ids=[])]),
        ("place", [fact(place_id="p", name="New place", place_type="scenic", source_ids=["src"])]),
        ("fact_evidence", [{"evidence_id": 10000, "object_type": "program", "object_id": "pr", "source_id": "src", "field": None}]),
        ("source", [fact(source_id="src", name="Source", source_type="document", source_ids=[])]),
    ]
    result = publish(client, validate(client, import_batch(client, batches)))
    assert result["status"] == "published"
    assert db_session.get(m.ShowSession, "s").ends_at is None
    assert db_session.get(m.CatalogItem, "program:pr").title == "New program"


def test_duplicate_session_warns_and_allows_publication(client, planning_catalog, maintainer):
    record = {**session_record(), "business_date": "2026-11-17", "starts_at": "2026-11-17T02:00:00Z", "ends_at": "2026-11-17T02:30:00Z"}
    validated = validate(client, import_records(client, "show_session", [record]))
    assert validated["warnings"][0]["code"] == "possible_duplicate_session"
    assert publish(client, validated)["status"] == "published"


def test_invalid_identity_and_repeated_changes(client, planning_catalog, maintainer):
    record = fact(place_id="new", name="New", place_type="scenic")
    imported = import_records(client, "place", [{"object_id": "different", "payload": record}, record, record])
    result = validate(client, imported, expected="draft")
    assert {entry["code"] for entry in result["errors"]} >= {"object_id_mismatch", "multiple_changes_for_object"}


def test_import_malformed_data_rejected_without_draft(client, maintainer):
    for content in ("not-json", "{}", "[]", '[{"latitude": NaN}]'):
        response = client.post(f"{BASE}/imports?object_type=place", headers={**MAINTAINER, "Content-Type": "application/json"}, content=content)
        assert response.status_code == 422


@pytest.mark.parametrize("record,error", [
    ({"operation": "withdraw", "object_id": "park", "payload": {}}, "base_revision_required"),
    ({"operation": "withdraw", "object_id": "park", "base_revision": 1, "payload": {"superseded_by": 42}}, "invalid_structure"),
    ({"operation": "withdraw", "object_id": "park", "base_revision": 1, "payload": {"name": "Unexpected"}}, "withdraw_fields_not_allowed"),
    ({"operation": "update", "object_id": "park", "payload": {"name": "Partial"}}, "base_revision_required"),
    ({"operation": "update", "object_id": "missing", "base_revision": 1, "payload": {"name": "Partial"}}, "object_not_found"),
    ({"operation": "update", "object_id": "park", "base_revision": 1, "payload": {"place_id": "otherpark"}}, "object_id_mismatch"),
])
def test_update_and_withdraw_reject_invalid_inputs(client, planning_catalog, maintainer, record, error):
    result = validate(client, import_records(client, "place", [record]), expected="draft")
    assert error in {entry["code"] for entry in result["errors"]}


def test_circular_place_references_in_one_batch_are_rejected(client, planning_catalog, maintainer):
    result = validate(client, import_records(client, "place", [
        fact(place_id="new-a", name="A", place_type="scenic", parent_place_id="new-b"),
        fact(place_id="new-b", name="B", place_type="scenic", parent_place_id="new-a"),
    ]), expected="draft")
    assert all(change["validation"]["errors"][0]["code"] == "cyclic_reference" for change in result["changes"])
