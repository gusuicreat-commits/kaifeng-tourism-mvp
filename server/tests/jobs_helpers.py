from uuid import UUID

import pytest

from bianliang.jobs import schemas as job_schemas, service as jobs
from bianliang.requirements import schemas as requirement_schemas, service as requirements
from bianliang.workspace import schemas as workspace_schemas, service as workspace
from tests.s3_helpers import DATES, WINDOW, change, patch
from tests.test_workspace import BASE, OWNER, confirm, create_trip, put_item
from tests.test_workspace_concurrency import concurrent_workspace  # noqa: F401

JOBS = "/api/v2/planning-jobs"


def key_changes():
    return [
        change("dates", DATES), change("day_windows", {"default": WINDOW}),
        change("start_point", {"label": "Start", "lat": 34.79, "lon": 114.35, "coordinate_system": "gcj02"}),
        change("end_point", {"label": "End", "lat": 34.80, "lon": 114.36, "coordinate_system": "gcj02"}),
        change("party", {"size": 2}), change("transport_modes", ["walk"]),
        change("meal_authorizations", state="unlimited"), change("budget", state="unlimited"),
    ]


@pytest.fixture
def ready_trip(client, imported_data):
    trip = put_item(client, create_trip(client), "place:p1")
    trip = confirm(client, trip)["trip"]
    patch(client, trip, key_changes())
    return trip


def create_job(client, trip, key="first", status=201, **kwargs):
    response = client.post(f"{BASE}/{trip['trip_id']}/planning-jobs", headers=OWNER,
                           json={"kind": "initial", "idempotency_key": key, **kwargs})
    assert response.status_code == status, response.text
    return response.json()["job"]


@pytest.fixture
def ready_job(client, ready_trip):
    return create_job(client, ready_trip)


@pytest.fixture
def jobs_workspace(concurrent_workspace):
    sessions, trip_id = concurrent_workspace
    with sessions.begin() as session:
        workspace.put_item(session, trip_id, OWNER["X-BL-Owner"], "first", workspace_schemas.BasketItemWrite(expected_revision=0))
        workspace.confirm_interests(session, trip_id, OWNER["X-BL-Owner"], 1)
        requirements.patch_requirements(session, trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
            expected_revision=0, changes=key_changes(),
        ))
        job, _ = jobs.create_job(session, trip_id, OWNER["X-BL-Owner"], job_schemas.CreateJob(kind="initial", idempotency_key="first"))
    return sessions, trip_id, job.job_id


def job_row(session, view):
    from bianliang.jobs.models import PlanningJob

    return session.get(PlanningJob, UUID(view["job_id"]))
