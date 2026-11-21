from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from bianliang.expenses.models import ExpenseRecord
from bianliang.requirements.fields import DEFAULT_CATEGORIES
from tests.s3_helpers import BUDGET, DATES, change, expense, patch, records, requirements, summary
from tests.test_workspace import BASE, OWNER, create_trip


@pytest.mark.parametrize(("state", "reason"), [("unset", "budget_unset"), ("unlimited", "budget_unlimited")])
def test_unset_and_unlimited_budget_remain_unknown(client, s3_trip, state, reason):
    if state != "unset":
        patch(client, s3_trip, [change("budget", state=state)])
    result = summary(client, s3_trip)
    assert result["cap_minor"] is result["remaining_minor"] is None
    assert result["cap_unknown_reason"] == reason
    assert result["complete"] is result["can_claim_within_hard_budget"] is False
    assert result["estimated_pending"] == {"state": "unknown", "reason": "no_candidate", "known_count": 0}


def test_budget_defaults_and_cap_expansion_need_explicit_party_and_dates(client, s3_trip):
    result = patch(client, s3_trip, [change("budget", {**BUDGET, "per": "person", "period": "day"}, strength="hard")])
    assert result["applied"][0]["value"]["categories"] == ["tickets", "food", "local_transport", "lodging"]
    assert result["fields"]["budget"]["value"]["baseline_expense_revision"] is None
    result = summary(client, s3_trip)
    assert result["cap_minor"] is None and result["cap_unknown_reason"] == "party_size_missing"
    patch(client, s3_trip, [change("party", {"size": 2})])
    result = summary(client, s3_trip)
    assert result["cap_minor"] is None and result["cap_unknown_reason"] == "dates_missing"
    patch(client, s3_trip, [change("dates", DATES)])
    result = summary(client, s3_trip)
    assert result["cap_minor"] == 480000 and result["remaining_minor"] == 480000
    assert result["cap_unknown_reason"] is None
    assert result["requirement_revision"] == 3 and result["expense_revision"] == 0
    assert result["budget"]["strength"] == "hard" and result["can_claim_within_hard_budget"] is False


def test_total_budget_tracks_net_payments_known_and_unknown_outstanding_and_exclusions(client, s3_trip):
    patch(client, s3_trip, [change("budget", BUDGET, strength="hard")])
    expense(client, s3_trip, amount_minor=40000, category="lodging")
    expense(client, s3_trip, amount_minor=10000, category="food", payment_scope="partial", outstanding_minor=5000)
    unknown = expense(client, s3_trip, amount_minor=2000, payment_scope="partial")["expense"]
    expense(client, s3_trip, amount_minor=15000, category="shopping")
    expense(client, s3_trip, amount_minor=20000, category="intercity_transport", payment_scope="partial", outstanding_minor=3000)
    result = summary(client, s3_trip)
    assert result["paid_included_minor"] == 52000
    assert result["paid_excluded_by_category"] == {"shopping": 15000, "intercity_transport": 20000}
    assert result["known_outstanding_minor"] == 5000 and result["unknown_outstanding"] == [unknown["expense_id"]]
    assert result["remaining_minor"] == 23000
    assert result["complete"] is result["can_claim_within_hard_budget"] is False
    assert client.get(f"{BASE}/{s3_trip['trip_id']}", headers=OWNER).json()["expense_revision"] == 5


def test_legacy_intercity_category_is_removed_on_save_but_shopping_and_other_count(client, s3_trip):
    patch(client, s3_trip, [change("budget", {**BUDGET, "categories": ["shopping", "other", "intercity_transport", "shopping"]})])
    assert requirements(client, s3_trip)["fields"]["budget"]["value"]["categories"] == ["shopping", "other"]
    expense(client, s3_trip, amount_minor=1000, category="shopping")
    expense(client, s3_trip, amount_minor=2000, category="other")
    expense(client, s3_trip, amount_minor=3000, category="intercity_transport")
    expense(client, s3_trip, amount_minor=4000, category="tickets")
    result = summary(client, s3_trip)
    assert result["included_categories"] == ["shopping", "other"]
    assert result["paid_included_minor"] == 3000 and result["remaining_minor"] == 77000
    assert result["paid_excluded_by_category"] == {"tickets": 4000, "intercity_transport": 3000}


def test_legacy_intercity_only_budget_saves_default_categories(client, s3_trip):
    result = patch(client, s3_trip, [change("budget", {**BUDGET, "categories": ["intercity_transport"]})])
    assert result["rejected"] == []
    assert requirements(client, s3_trip)["fields"]["budget"]["value"]["categories"] == DEFAULT_CATEGORIES


def test_remaining_budget_baseline_is_persistent_ignores_client_value_and_updates_only_with_new_budget(client, s3_trip):
    expense(client, s3_trip, amount_minor=40000, category="lodging")
    first = patch(client, s3_trip, [change("budget", {**BUDGET, "mode": "remaining", "baseline_expense_revision": "untrusted"})])
    assert first["applied"][0]["value"]["baseline_expense_revision"] == 1
    result = summary(client, s3_trip)
    assert result["paid_included_minor"] == 40000 and result["remaining_minor"] == 80000
    expense(client, s3_trip, amount_minor=10000)
    patch(client, s3_trip, [change("party", {"size": 2}), change("dates", DATES)])
    result = patch(client, s3_trip, [change("budget", {**BUDGET, "mode": "remaining", "baseline_expense_revision": 999}, strength="hard")])
    assert result["fields"]["budget"]["value"]["baseline_expense_revision"] == 1
    assert summary(client, s3_trip)["remaining_minor"] == 70000
    same = patch(client, s3_trip, [change("budget", {**BUDGET, "mode": "remaining"}, strength="hard")])
    assert same["revision"] == result["revision"] and same["fields"]["budget"]["updated_revision"] == result["revision"]
    newer = patch(client, s3_trip, [change("budget", {**BUDGET, "amount_minor": 90000, "mode": "remaining"})])
    assert newer["fields"]["budget"]["value"]["baseline_expense_revision"] == 2
    assert summary(client, s3_trip)["remaining_minor"] == 90000
    expense(client, s3_trip, amount_minor=2000, payment_scope="partial", outstanding_minor=3000)
    assert summary(client, s3_trip)["remaining_minor"] == 85000
    result = patch(client, s3_trip, [change("budget", {**BUDGET, "baseline_expense_revision": 999})])
    assert result["fields"]["budget"]["value"]["baseline_expense_revision"] is None
    assert summary(client, s3_trip)["remaining_minor"] == 25000


@pytest.mark.parametrize("new_terms", [{"categories": ["tickets"]}, {"per": "person"}, {"period": "day"}])
def test_changed_remaining_budget_scope_resets_baseline(client, s3_trip, new_terms):
    patch(client, s3_trip, [change("budget", {**BUDGET, "mode": "remaining"})])
    expense(client, s3_trip)
    result = patch(client, s3_trip, [change("budget", {**BUDGET, "mode": "remaining", **new_terms})])
    assert result["fields"]["budget"]["value"]["baseline_expense_revision"] == 1


def test_remaining_uses_reported_amount_and_only_post_baseline_deltas(client, s3_trip):
    old = expense(client, s3_trip, amount_minor=40000, category="lodging", payment_scope="partial", outstanding_minor=5000)["expense"]
    patch(client, s3_trip, [change("budget", {**BUDGET, "mode": "remaining", "per": "person", "period": "day"}),
                            change("party", {"size": 2}), change("dates", DATES)])
    assert summary(client, s3_trip)["cap_minor"] == 480000
    assert summary(client, s3_trip)["remaining_minor"] == 80000
    expense(client, s3_trip, kind="correction", amount_minor=42000, category="lodging", corrects_expense_id=old["expense_id"])
    assert summary(client, s3_trip)["remaining_minor"] == 78000
    expense(client, s3_trip, kind="refund", amount_minor=3000, category="lodging", refund_of_expense_id=old["expense_id"])
    assert summary(client, s3_trip)["remaining_minor"] == 81000
    assert summary(client, s3_trip)["paid_included_minor"] == 39000


def test_latest_correction_replaces_amount_category_dates_and_object_without_double_counting(client, s3_trip, imported_data):
    patch(client, s3_trip, [change("budget", BUDGET), change("dates", DATES)])
    payment = expense(client, s3_trip, amount_minor=10000, covered_dates=["2026-11-17"], covered_item_id="place:p1", covered_label="原项目")["expense"]
    first = expense(client, s3_trip, kind="correction", amount_minor=12000, category="food", covered_dates=["2026-11-18"],
                    covered_item_id="food:f1", covered_label="新项目", corrects_expense_id=payment["expense_id"])["expense"]
    latest = expense(client, s3_trip, kind="correction", amount_minor=15000, category="food", corrects_expense_id=payment["expense_id"])["expense"]
    assert latest["covered_dates"] == ["2026-11-18"] and latest["covered_item_id"] == "food:f1" and latest["covered_label"] == "新项目"
    result = records(client, s3_trip)
    assert [record["expense_revision"] for record in result["expenses"]] == [1, 2, 3]
    assert result["expenses"][0]["amount_minor"] == 10000
    assert result["expenses"][0]["effective_amount_minor"] == result["expenses"][0]["net_paid_minor"] == 15000
    assert result["expenses"][1]["expense_id"] == first["expense_id"]
    assert summary(client, s3_trip)["paid_included_minor"] == 15000
    expense(client, s3_trip, kind="correction", amount_minor=15000, category="shopping", covered_dates=[], covered_item_id=None,
            covered_label=None, corrects_expense_id=payment["expense_id"])
    result = summary(client, s3_trip)
    assert result["paid_included_minor"] == 0 and result["paid_excluded_by_category"] == {"shopping": 15000}
    assert records(client, s3_trip)["expenses"][-1]["covered_item_id"] is None


def test_correction_preserves_unknown_outstanding_and_can_correct_payment_scope(client, s3_trip):
    payment = expense(client, s3_trip, payment_scope="partial")["expense"]
    result = expense(client, s3_trip, kind="correction", amount_minor=12000, corrects_expense_id=payment["expense_id"])
    assert result["budget_summary"]["unknown_outstanding"] == [payment["expense_id"]]
    result = expense(client, s3_trip, kind="correction", amount_minor=12000, outstanding_minor=4000, corrects_expense_id=payment["expense_id"])
    assert result["budget_summary"]["known_outstanding_minor"] == 4000
    result = expense(client, s3_trip, kind="correction", amount_minor=12000, payment_scope="full", corrects_expense_id=payment["expense_id"])
    assert result["budget_summary"]["known_outstanding_minor"] == 0 and result["budget_summary"]["unknown_outstanding"] == []


def test_refunds_are_cumulative_bounded_by_effective_payment_and_never_inferred(client, s3_trip):
    patch(client, s3_trip, [change("budget", BUDGET)])
    payment = expense(client, s3_trip, amount_minor=10000)["expense"]
    patch(client, s3_trip, [change("pace", "relaxed"), change("meal_authorizations", state="unlimited")])
    assert summary(client, s3_trip)["paid_included_minor"] == 10000
    expense(client, s3_trip, kind="correction", amount_minor=12000, corrects_expense_id=payment["expense_id"])
    expense(client, s3_trip, kind="refund", amount_minor=7000, refund_of_expense_id=payment["expense_id"])
    assert expense(client, s3_trip, kind="refund", amount_minor=5001, refund_of_expense_id=payment["expense_id"], status=422) == {"detail": "refund_exceeds_paid"}
    assert expense(client, s3_trip, kind="correction", amount_minor=6000, corrects_expense_id=payment["expense_id"], status=422) == {"detail": "refund_exceeds_paid"}
    expense(client, s3_trip, kind="refund", amount_minor=5000, category="shopping", refund_of_expense_id=payment["expense_id"])
    result = records(client, s3_trip)["expenses"][0]
    assert result["effective_amount_minor"] == result["refunded_minor"] == 12000 and result["net_paid_minor"] == 0
    assert summary(client, s3_trip)["remaining_minor"] == 80000


@pytest.mark.parametrize("kind", ["correction", "refund"])
@pytest.mark.parametrize("target", ["missing", "foreign", "correction", "refund"])
def test_expense_references_must_target_a_payment_in_this_trip(client, s3_trip, kind, target):
    payment = expense(client, s3_trip)["expense"]
    if target == "missing":
        target_id = str(uuid4())
    elif target == "foreign":
        target_id = expense(client, create_trip(client))["expense"]["expense_id"]
    else:
        target_id = expense(client, s3_trip, kind=target, amount_minor=5000,
                            **{("corrects_expense_id" if target == "correction" else "refund_of_expense_id"): payment["expense_id"]})["expense"]["expense_id"]
    key = "corrects_expense_id" if kind == "correction" else "refund_of_expense_id"
    expected = "invalid_corrects_expense" if kind == "correction" else "invalid_refund_of_expense"
    assert expense(client, s3_trip, kind=kind, amount_minor=1000, **{key: target_id}, status=422) == {"detail": expected}


@pytest.mark.parametrize(("kwargs", "detail"), [
    ({"currency": "USD"}, "unsupported_currency"),
    ({"payment_scope": None}, "payment_scope_required"),
    ({"corrects_expense_id": str(uuid4())}, "invalid_expense_reference"),
    ({"refund_of_expense_id": str(uuid4())}, "invalid_expense_reference"),
    ({"outstanding_minor": 0}, "outstanding_requires_partial"),
    ({"covered_item_id": "missing"}, "unknown_catalog_item"),
    ({"kind": "correction"}, "invalid_corrects_expense"),
    ({"kind": "refund"}, "invalid_refund_of_expense"),
])
def test_invalid_expenses_do_not_write_or_advance_version(client, s3_trip, db_session, kwargs, detail):
    assert expense(client, s3_trip, status=422, **kwargs) == {"detail": detail}
    assert records(client, s3_trip) == {"expenses": [], "expense_revision": 0}
    assert db_session.scalar(select(func.count()).select_from(ExpenseRecord)) == 0


@pytest.mark.parametrize("kwargs", [
    {"amount_minor": 0}, {"amount_minor": -1}, {"amount_minor": True}, {"amount_minor": "100"},
    {"amount_minor": 9223372036854775808}, {"outstanding_minor": -1}, {"category": "unknown"},
    {"provenance": None}, {"provenance": {}}, {"covered_dates": ["unknown"]},
    {"expected_expense_revision": -1}, {"expected_expense_revision": True},
])
def test_expense_schema_validation(client, s3_trip, kwargs):
    expense(client, s3_trip, status=422, **kwargs)
    assert records(client, s3_trip)["expense_revision"] == 0


def test_covered_dates_are_saved_before_dates_exist_and_checked_when_dates_are_known(client, s3_trip):
    payment = expense(client, s3_trip, covered_dates=["2026-12-01"])["expense"]
    assert payment["covered_dates"] == ["2026-12-01"]
    patch(client, s3_trip, [change("dates", DATES)])
    assert expense(client, s3_trip, covered_dates=["2026-11-20"], status=422) == {"detail": "outside_dates"}
    expense(client, s3_trip, covered_dates=["2026-11-17", "2026-11-19"])
    assert records(client, s3_trip)["expense_revision"] == 2
    result = expense(client, s3_trip, kind="correction", amount_minor=12000, corrects_expense_id=payment["expense_id"])
    assert result["expense"]["covered_dates"] == ["2026-12-01"]
    assert expense(client, s3_trip, kind="correction", amount_minor=12000, covered_dates=["2026-12-01"],
                   corrects_expense_id=payment["expense_id"], status=422) == {"detail": "outside_dates"}


def test_payment_rules_correction_and_refund_reference_exclusivity(client, s3_trip):
    payment = expense(client, s3_trip)["expense"]
    for kind in ("correction", "refund"):
        assert expense(client, s3_trip, kind=kind, corrects_expense_id=payment["expense_id"],
                       refund_of_expense_id=payment["expense_id"], status=422) == {"detail": "invalid_expense_reference"}
    assert expense(client, s3_trip, kind="refund", amount_minor=1000, payment_scope="full",
                   refund_of_expense_id=payment["expense_id"], status=422) == {"detail": "refund_payment_scope_not_allowed"}


def test_negative_remaining_is_preserved_and_unknown_pending_prevents_budget_claim(client, s3_trip):
    patch(client, s3_trip, [change("budget", {**BUDGET, "amount_minor": 5000}, strength="hard")])
    result = expense(client, s3_trip)["budget_summary"]
    assert result["remaining_minor"] == -5000
    assert result["complete"] is result["can_claim_within_hard_budget"] is False


def test_expense_version_conflict_does_not_change_requirements(client, s3_trip):
    expense(client, s3_trip)
    assert expense(client, s3_trip, revision=0, status=409) == {"detail": "expense_revision_conflict", "current_revision": 1}
    assert summary(client, s3_trip)["requirement_revision"] == 0 and records(client, s3_trip)["expense_revision"] == 1


@pytest.mark.parametrize("operation", ["UPDATE expense_records SET amount_minor=1", "DELETE FROM expense_records"])
def test_expense_records_are_immutable_in_database(client, s3_trip, db_session, operation):
    payment = expense(client, s3_trip)["expense"]
    with pytest.raises(IntegrityError, match="immutable"), db_session.begin_nested():
        db_session.execute(text(operation))
    assert records(client, s3_trip)["expenses"][0] == payment
