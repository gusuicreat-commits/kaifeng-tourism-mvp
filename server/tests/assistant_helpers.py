from uuid import UUID, uuid4

from bianliang.assistant.client import ModelReply, ScriptedModelClient, ToolCall
from bianliang.main import app
from bianliang.workflow.api import get_model_client
from tests.test_workspace import OWNER


def search_catalog(q):
    return ModelReply(tool_calls=[ToolCall("catalog_search", {"q": q})])


def send(client, result=None, *, script=None, text="你好", trip=None, conversation=None, event=None, channel="text", page_context=None, status=200):
    # Repeating the result exercises rejection after the one permitted correction.
    model = ScriptedModelClient(script if script is not None else [result or {}, result or {}])
    app.dependency_overrides[get_model_client] = lambda: model
    response = client.post("/api/v2/assistant/messages", headers=OWNER,
        json={"conversation_id": str(conversation) if conversation else None,
              "trip_id": str(trip) if trip else None, "event_id": event or uuid4().hex,
              "text": text, "channel": channel, "page_context": page_context})
    assert response.status_code == status, response.text
    return response.json(), model


def accept(client, proposal, *, key=None, status=200, **override):
    versions = proposal["expected_versions"]
    body = {"idempotency_key": key or uuid4().hex, "expected_basket_revision": versions["basket_revision"],
            "expected_interest_snapshot_id": versions["interest_snapshot_id"],
            "expected_requirement_revision": versions["requirement_revision"], **override}
    response = client.post(f"/api/v2/trips/{proposal['trip_id']}/proposals/{proposal['proposal_id']}/confirm", headers=OWNER, json=body)
    assert response.status_code == status, response.text
    return response.json()


def req(field, value, quote, **kwargs):
    return {"field": field, "state": "value", "value": value, "quote": quote, **kwargs}


def interest(action="add", item="place:park", quote="加进去", **kwargs):
    return {"action": action, "item_id": item, "quote": quote, **kwargs}
