from uuid import uuid4

import pytest

from tests.maintenance_helpers import BASE, MAINTAINER, maintainer
from tests.test_workspace import OWNER


@pytest.mark.parametrize("method,path,body", [
    ("get", "/change-sets", None), ("get", f"/change-sets/{uuid4()}", None),
    ("get", "/possible-duplicates", None), ("post", "/imports?object_type=place", []),
    ("post", f"/change-sets/{uuid4()}/validate", None), ("post", f"/revisions/{uuid4()}/publish", None),
    ("post", "/merge", {"keep": "a", "retire": ["b"], "note": "merge"}),
])
@pytest.mark.parametrize("headers", [{}, {"X-BL-Maintainer": "wrong"}, OWNER])
def test_all_maintenance_routes_require_separate_header(client, maintainer, method, path, body, headers):
    response = client.request(method, BASE + path, headers=headers, json=body)
    assert response.status_code == 401 and response.json()["detail"] == "maintainer_required"


def test_unconfigured_maintenance_is_disabled_even_with_header(client, monkeypatch):
    monkeypatch.delenv("BL_MAINTAINER_TOKEN", raising=False)
    response = client.get(BASE + "/change-sets", headers=MAINTAINER)
    assert response.status_code == 503 and response.json()["detail"] == "maintenance_disabled"


def test_maintainer_header_does_not_authorize_private_trip_access(client, maintainer):
    created = client.post("/api/v2/trips", headers=OWNER, json={"city": "kaifeng"}).json()
    for method, path, body in (("get", f"/api/v2/trips/{created['trip_id']}", None),
                              ("post", "/api/v2/trips", {"city": "kaifeng"})):
        assert client.request(method, path, headers=MAINTAINER, json=body).status_code == 401


def test_constant_time_comparison_and_secret_redaction(client, maintainer, monkeypatch, caplog):
    from bianliang.content.maintenance import api
    from bianliang.config import Settings

    original = api.secrets.compare_digest
    calls = []

    def compare(left, right):
        calls.append((type(left), type(right)))
        return original(left, right)

    monkeypatch.setattr(api.secrets, "compare_digest", compare)
    response = client.get(BASE + "/change-sets", headers=MAINTAINER)
    assert response.status_code == 200 and calls == [(bytes, bytes)]
    assert MAINTAINER["X-BL-Maintainer"] not in repr(Settings()) + response.text + caplog.text
