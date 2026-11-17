from uuid import uuid4

import pytest

from tests.s3_helpers import change
from tests.test_workspace import BASE, OWNER


def endpoints(trip_id):
    return [
        ("GET", f"{BASE}/{trip_id}/requirements", None),
        ("GET", f"{BASE}/{trip_id}/requirements/revisions/1", None),
        ("PATCH", f"{BASE}/{trip_id}/requirements", {"expected_revision": 0, "changes": [change("party", {"size": 2})]}),
        ("GET", f"{BASE}/{trip_id}/questions", None),
        ("GET", f"{BASE}/{trip_id}/expenses", None),
        ("GET", f"{BASE}/{trip_id}/budget-summary", None),
        ("POST", f"{BASE}/{trip_id}/expenses", {"expected_expense_revision": 0, "kind": "payment", "amount_minor": 100,
            "currency": "CNY", "category": "food", "payment_scope": "full", "provenance": {"channel": "text"}}),
    ]


@pytest.mark.parametrize("owner", [None, "", "   "])
def test_every_s3_endpoint_requires_owner_header(client, owner):
    headers = {} if owner is None else {"X-BL-Owner": owner}
    requests = endpoints(uuid4()) + [("POST", f"/api/v2/questions/{uuid4()}/answers", {"expected_revision": 0, "answers": []})]
    for method, path, body in requests:
        response = client.request(method, path, headers=headers, **({"json": body} if body is not None else {}))
        assert response.status_code == 401 and response.json() == {"detail": "owner_required"}


@pytest.mark.parametrize("missing", [False, True])
def test_every_trip_entry_hides_foreign_trips_as_not_found(client, s3_trip, missing):
    trip_id = uuid4() if missing else s3_trip["trip_id"]
    for method, path, body in endpoints(trip_id):
        response = client.request(method, path, headers={"X-BL-Owner": "other"}, **({"json": body} if body is not None else {}))
        assert response.status_code == 404 and response.json() == {"detail": "trip_not_found"}


@pytest.mark.parametrize("body", [{}, {"expected_revision": True, "changes": []},
    {"expected_revision": -1, "changes": []}, {"expected_revision": "0", "changes": []},
    {"expected_revision": 0, "changes": [], "owner_ref": "other"}])
def test_requirement_request_envelope_is_strict(client, s3_trip, body):
    response = client.patch(f"{BASE}/{s3_trip['trip_id']}/requirements", headers=OWNER, json=body)
    assert response.status_code == 422
