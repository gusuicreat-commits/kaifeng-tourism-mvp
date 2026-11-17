from sqlalchemy import func, select

from bianliang.expenses.models import ExpenseRecord
from bianliang.requirements.models import RequirementRevision
from bianliang.workspace.models import Trip
from tests.s3_helpers import change
from tests.test_workspace import BASE
from tests.test_workspace_concurrency import concurrent_requests, concurrent_workspace  # noqa: F401


def test_two_connections_with_same_requirement_revision_allow_exactly_one_write(concurrent_workspace):
    sessions, trip_id = concurrent_workspace
    responses = concurrent_requests(sessions, [("PATCH", f"{BASE}/{trip_id}/requirements",
        {"expected_revision": 0, "changes": [change("party", {"size": size})]}) for size in (2, 3)])
    assert sorted(response.status_code for response in responses) == [200, 409]
    loser = next(response for response in responses if response.status_code == 409)
    assert loser.json() == {"detail": "revision_conflict", "current_revision": 1}
    with sessions() as session:
        assert session.get(Trip, trip_id).requirement_revision == 1
        assert session.scalar(select(func.count()).select_from(RequirementRevision)) == 1


def test_two_connections_with_same_expense_revision_allow_exactly_one_write(concurrent_workspace):
    sessions, trip_id = concurrent_workspace
    body = {"expected_expense_revision": 0, "kind": "payment", "amount_minor": 10000, "currency": "CNY",
            "category": "food", "payment_scope": "partial", "provenance": {"channel": "text"}}
    responses = concurrent_requests(sessions, [("POST", f"{BASE}/{trip_id}/expenses", body) for _ in range(2)])
    assert sorted(response.status_code for response in responses) == [201, 409]
    loser = next(response for response in responses if response.status_code == 409)
    assert loser.json() == {"detail": "expense_revision_conflict", "current_revision": 1}
    with sessions() as session:
        assert session.get(Trip, trip_id).expense_revision == 1
        assert session.scalar(select(func.count()).select_from(ExpenseRecord)) == 1
