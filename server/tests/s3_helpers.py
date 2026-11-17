from tests.test_workspace import BASE, OWNER

DATES = {"start_date": "2026-11-17", "end_date": "2026-11-19"}
WINDOW = {"start": "09:00", "end": "18:00"}
BUDGET = {"amount_minor": 80000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total"}


def change(field, value=None, *, state="value", **kwargs):
    return {"field": field, "state": state, "value": value, "provenance": {"channel": "text"}, **kwargs}


def requirements(client, trip):
    response = client.get(f"{BASE}/{trip['trip_id']}/requirements", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def patch(client, trip, changes, *, revision=None, status=200):
    if revision is None:
        revision = requirements(client, trip)["revision"]
    response = client.patch(f"{BASE}/{trip['trip_id']}/requirements", headers=OWNER,
                            json={"expected_revision": revision, "changes": changes})
    assert response.status_code == status, response.text
    return response.json()


def summary(client, trip):
    response = client.get(f"{BASE}/{trip['trip_id']}/budget-summary", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def expense(client, trip, *, revision=None, status=201, **kwargs):
    if revision is None:
        revision = summary(client, trip)["expense_revision"]
    body = {"expected_expense_revision": revision, "kind": "payment", "amount_minor": 10000,
            "currency": "CNY", "category": "tickets", "payment_scope": "full", "provenance": {"channel": "text"}, **kwargs}
    if body["kind"] != "payment" and "payment_scope" not in kwargs:
        body.pop("payment_scope")
    response = client.post(f"{BASE}/{trip['trip_id']}/expenses", headers=OWNER, json=body)
    assert response.status_code == status, response.text
    return response.json()


def records(client, trip):
    response = client.get(f"{BASE}/{trip['trip_id']}/expenses", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()
