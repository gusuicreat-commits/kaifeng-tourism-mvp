import csv
from io import StringIO
import json

import pytest

from tests.planning_helpers import COMMON

BASE = "/api/v2/admin/catalog"
MAINTAINER = {"X-BL-Maintainer": "synthetic-maintainer"}


@pytest.fixture
def maintainer(monkeypatch):
    monkeypatch.setenv("BL_MAINTAINER_TOKEN", MAINTAINER["X-BL-Maintainer"])
    return MAINTAINER


def fact(**values):
    return {**COMMON, "source_ids": ["planning-fixture"], **values}


def import_records(client, kind, records, *, csv_format=False, status=201, **params):
    if csv_format:
        output = StringIO()
        columns = list(dict.fromkeys(key for row in records for key in row))
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        writer.writerows({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict, bool)) else value
                         for key, value in row.items()} for row in records)
        data, content_type = output.getvalue(), "text/csv"
    else:
        data, content_type = json.dumps(records), "application/json"
    response = client.post(f"{BASE}/imports", headers={**MAINTAINER, "Content-Type": content_type},
                           params={"object_type": kind, **params}, content=data)
    assert response.status_code == status, response.text
    return response.json()


def import_batch(client, batches, *, source_note=""):
    response = client.post(f"{BASE}/imports", headers=MAINTAINER, data={"source_note": source_note},
                           files=[("files", (kind + ".json", json.dumps(rows), "application/json")) for kind, rows in batches])
    assert response.status_code == 201, response.text
    return response.json()


def validate(client, change_set, *, expected="validated"):
    change_set_id = change_set["change_set_id"] if isinstance(change_set, dict) else change_set
    response = client.post(f"{BASE}/change-sets/{change_set_id}/validate", headers=MAINTAINER)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == expected, result
    return result


def publish(client, change_set, *, status=200):
    change_set_id = change_set["change_set_id"] if isinstance(change_set, dict) else change_set
    response = client.post(f"{BASE}/revisions/{change_set_id}/publish", headers=MAINTAINER)
    assert response.status_code == status, response.text
    return response.json()
