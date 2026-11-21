import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from bianliang.assistant.client import ScriptedModelClient
from bianliang.content import models as m
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.presentation import candidate_days, duration_suggestions, park_duration
from bianliang.planning.review import review
from bianliang.planning.show_durations import ShowDurations, category_for, resolve_show_estimates
from tests.planning_helpers import DAY, at, document, entries, prepared
from tests.test_planning_prepare import run


@pytest.mark.parametrize(("name", "stage", "category"), [
    ("花车巡游", None, "parade"), ("水上实景", None, "water_spectacle"), ("竞技", "马术场", "horse_battle"),
    ("顶缸", None, "acrobatics"), ("角色体验", "NPC 区", "npc"), ("沉浸体验", "球幕影院", "cinema"),
    ("街头表演", "互动广场", "interactive"), ("大型实景剧", None, "large_spectacle"),
])
def test_show_classification(name, stage, category):
    assert category_for({"name": name}, stage) == category


def test_show_duration_uses_median_per_referenced_program(db_session, planning_catalog):
    planning_catalog.program("parade-a", end="10:12").name = "甲巡游"
    planning_catalog.show_session("parade-a", "15:00", "15:16")
    planning_catalog.program("parade-b", end="10:26").name = "乙巡游"
    planning_catalog.program("target", end=None).name = "丙巡游"
    rows = load_facts(db_session)
    program = rows["program"]["target"]
    row = next(row for row in rows["session"].values() if row["program_id"] == "target")
    duration = ShowDurations(Facts(rows), {"target": {"minutes": 9}}).for_session(program, row, DAY)
    assert (duration["basis"], duration["minutes"]) == ("similar_programs", 20)
    assert "甲巡游" in duration["explanation"] and "乙巡游" in duration["explanation"]


def test_model_batches_caches_and_falls_back_for_invalid_show_duration(planning_sessions, db_session):
    for identity in ("show1", "show2"):
        db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == identity)).ends_at = None
    selected = entries(db_session, [("program:show1", "want"), ("program:show2", "want")])
    rows = load_facts(db_session)
    client = ScriptedModelClient([{"show1": {"minutes": 35, "explanation": "舞台短剧。"},
                                   "show2": {"minutes": 121, "explanation": "越界"}}, {}])
    estimates = resolve_show_estimates(planning_sessions, selected, [DAY], rows, client)
    assert list(estimates) == ["show1"] and estimates["show1"]["minutes"] == 35
    contexts = json.loads(client.calls[0]["messages"][1]["content"])
    assert [row["program_id"] for row in contexts] == ["show1", "show2"]
    assert all({"name", "description", "category", "stage"} <= row.keys() for row in contexts)
    assert resolve_show_estimates(planning_sessions, selected, [DAY], rows, client) == estimates
    assert [row["program_id"] for row in json.loads(client.calls[1]["messages"][1]["content"])] == ["show2"]
    durations = ShowDurations(Facts(rows), estimates)
    assert {row["program_id"]: durations.for_session(rows["program"][row["program_id"]], row, DAY)["basis"]
            for row in rows["session"].values()} == {"show1": "model_estimate", "show2": "type_default"}


@pytest.mark.parametrize(("count", "explicit", "minutes"), [(0, None, 240), (0, 300, 300), (1, None, 75),
                                                           (1, 30, 30), (1, 150, 150), (3, None, 155)])
def test_park_duration_uses_selected_projects_and_preserves_user_value(db_session, planning_catalog, count, explicit, minutes):
    db_session.get(m.Place, "park").suggested_stay_min = 360
    spot = planning_catalog.place("spot", "attraction", "park")
    spot.suggested_stay_min = 20
    planning_catalog.opening("spot")
    selections = [("place:park", "must")]
    if count:
        selections.append(("program:show1", "must"))
    if count == 3:
        session = db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == "show2"))
        session.starts_at, session.ends_at = at("11:20"), at("11:50")
        selections += [("place:spot", "must"), ("program:show2", "must")]
    snapshot = prepared(db_session, selections, document(visit_durations={"place:park": {"minutes": explicit}} if explicit else {}))
    result, checked = run(snapshot)
    assert checked["confirmable"]
    planned = candidate_days(snapshot, result.schedule)[0]["activities"]
    park = next(row for row in planned if row["kind"] == "park_visit")
    projects = [row for row in planned if row.get("parent_activity_id") == park["activity_id"]]
    scheduled_minutes = park["end"] - park["start"]
    assert len(projects) == count
    if count == 3:
        assert minutes <= scheduled_minutes <= 240
        assert scheduled_minutes == projects[-1]["end"] - projects[0]["start"] + 45
    else:
        assert scheduled_minutes == minutes
    assert all(park["start"] <= row["start"] < row["end"] <= park["end"] for row in projects)
    assert all(right["start"] - left["end"] >= 15 for left, right in zip(projects, projects[1:]))
    assert park.get("suggest_park_projects", False) == (count == 0 and explicit is None)
    if count == 0 and explicit is None:
        assert park["visit_duration"]["capped"] is True
        assert park["visit_duration"]["explanation"] == "未选园内项目，参考游览时长按最多 4 小时安排。"
    if count and not explicit:
        assert park["visit_duration"]["minutes"] == scheduled_minutes
        if scheduled_minutes > minutes:
            assert f"自由游览 {scheduled_minutes - minutes + 45} 分钟（含入园）" in park["visit_duration"]["explanation"]
        else:
            assert f"按你选的 {count} 个项目估算" in park["visit_duration"]["explanation"]
        assert duration_suggestions(snapshot, result.schedule)[0]["basis"] == "park_projects"
    if count == 3:
        assert "（估计值，无路网依据）" in park["visit_duration"]["explanation"]


def test_park_duration_explains_reference_tour_before_remaining_wait():
    park = {"start": 570, "end": 1250, "park_base_min": 45, "park_empty_min": 240}
    projects = [{"kind": "meal", "start": 720, "end": 780},
                {"kind": "meal", "start": 1080, "end": 1140},
                {"kind": "session", "start": 1180, "end": 1250}]
    assert park_duration(park, projects)["explanation"] == (
        "园区停留共 680 分钟：自由游览 240 分钟（含入园） + 用餐 60 分钟 + 用餐 60 分钟 + "
        "节目 70 分钟 + 移动 30 分钟（估计值，无路网依据） + 等候 220 分钟。"
    )


def test_park_duration_preserves_entry_wording_when_project_span_fills_stay():
    park = {"start": 525, "end": 645, "park_base_min": 45, "park_empty_min": 240}
    projects = [{"kind": "session", "start": 570, "end": 600},
                {"kind": "session", "start": 615, "end": 645}]
    assert park_duration(park, projects)["explanation"] == (
        "按你选的 2 个项目估算：入园 45 分钟 + 节目 30 分钟 + 节目 30 分钟 + "
        "移动 15 分钟 × 1（估计值，无路网依据） ≈ 2 小时。"
    )


def test_estimated_session_enforces_admission_and_independently_reviews_frozen_end(db_session, planning_catalog):
    session = db_session.scalar(select(m.ShowSession).where(m.ShowSession.program_id == "show1"))
    session.ends_at, session.admission_deadline = None, session.starts_at - timedelta(minutes=50)
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must")], document(visit_durations={}))
    result, checked = run(snapshot)
    assert checked["confirmable"]
    park, show = candidate_days(snapshot, result.schedule)[0]["activities"]
    assert park["start"] == 550 and park["end"] == 620
    assert "自由游览 50 分钟（含入园）" in park["visit_duration"]["explanation"]
    altered = [row.model_copy(update={"end": row.end + 1}) if row.activity_id == show["activity_id"] else row
               for row in result.schedule]
    assert not review(snapshot, altered)["confirmable"]
