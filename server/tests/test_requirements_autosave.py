import pytest

from bianliang.requirements.errors import RequirementError
from bianliang.requirements.service import _refuse_side_effects
from tests.s3_helpers import BUDGET, DATES, change, patch, requirements
from tests.test_workspace import BASE, OWNER


def send(client, trip, changes, *, autosave=False, status=200):
    body = {"expected_revision": requirements(client, trip)["revision"], "changes": changes, "autosave": autosave}
    response = client.patch(f"{BASE}/{trip['trip_id']}/requirements", headers=OWNER, json=body)
    assert response.status_code == status, response.text
    return response.json()


def test_a_field_changed_elsewhere_is_not_overwritten_by_an_edit_based_on_its_old_value(client, s3_trip):
    # 页面拿着最新的整份版本号、但预算还是旧内容：只改口径也不能把别处改的金额写回去。
    base = patch(client, s3_trip, [change("budget", BUDGET)])["fields"]["budget"]["updated_revision"]
    patch(client, s3_trip, [change("party", {"size": 2})])
    patch(client, s3_trip, [change("budget", {**BUDGET, "amount_minor": 200000})])
    stale = change("budget", {**BUDGET, "per": "person"}, base_revision=base)
    assert send(client, s3_trip, [stale, change("pace", "more")], status=409) == {
        "detail": "field_changed_elsewhere", "fields": ["budget"], "current_revision": 3}
    saved = requirements(client, s3_trip)["fields"]
    assert saved["budget"]["value"]["amount_minor"] == 200000 and saved["pace"]["state"] == "unset"
    # 依据最新内容改的照常保存；和别处改成一样的值也不算冲突。
    latest = saved["budget"]["updated_revision"]
    assert send(client, s3_trip, [change("budget", {**BUDGET, "amount_minor": 200000, "per": "person"}, base_revision=latest)])
    assert send(client, s3_trip, [change("party", {"size": 2}, base_revision=0)])


def test_autosave_refuses_dates_that_would_drop_chosen_free_days(client, s3_trip):
    patch(client, s3_trip, [change("dates", DATES), change("free_days", ["2026-11-17", "2026-11-18"])])
    shorter = change("dates", {"start_date": "2026-11-18", "end_date": "2026-11-19"})
    assert send(client, s3_trip, [shorter], autosave=True, status=409) == {"detail": "needs_manual_save", "fields": ["dates"]}
    assert requirements(client, s3_trip)["fields"]["dates"]["value"] == DATES
    # 不会删掉已选自由活动日的改动照常自动保存；游客点保存时可以一起改。
    assert send(client, s3_trip, [change("dates", {"start_date": "2026-11-17", "end_date": "2026-11-18"})], autosave=True)
    send(client, s3_trip, [shorter, change("free_days", ["2026-11-18"])])


def test_autosave_refuses_any_change_to_a_remaining_budget(client, s3_trip):
    remaining = {**BUDGET, "mode": "remaining"}
    assert send(client, s3_trip, [change("budget", remaining)], autosave=True, status=409)["fields"] == ["budget"]
    patch(client, s3_trip, [change("budget", remaining)])
    assert send(client, s3_trip, [change("budget", BUDGET)], autosave=True, status=409)["fields"] == ["budget"]
    assert send(client, s3_trip, [change("budget", {**BUDGET, "amount_minor": 1})], autosave=False)


def field(value, revision=1):
    return {"state": "unset" if value is None else "value", "value": value, "strength": None, "provenance": {}, "updated_revision": revision}


@pytest.mark.parametrize(("assignments", "pending", "refused"), [
    ({"place:p1": "2026-11-17"}, {}, True),
    ({"place:p1": "2026-11-18"}, {}, False),
    (None, {"2026-11-18": [{"label": "下午"}]}, True),
])
def test_autosave_refuses_dates_that_drop_day_assignments_or_settle_pending_periods(assignments, pending, refused):
    before = {"dates": field(DATES), "day_assignments": field(assignments), "free_days": field(None), "budget": field(None)}
    after = {**before, "dates": field({"start_date": "2026-11-18", "end_date": "2026-11-19"}, 2)}
    if refused:
        with pytest.raises(RequirementError) as error:
            _refuse_side_effects(after, before, pending)
        assert error.value.body == {"detail": "needs_manual_save", "fields": ["dates"]}
    else:
        _refuse_side_effects(after, before, pending)
