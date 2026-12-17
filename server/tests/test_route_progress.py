from datetime import timedelta

from bianliang.jobs.models import PlanningJob
from bianliang.jobs.service import job_view
from bianliang.planning.route_progress import RouteProgressReporter
from bianliang.planning.transfers import FixtureTransferProvider
from tests.planning_helpers import DAY, document, enqueue, worker


def test_route_progress_writes_after_ten_pairs_or_five_seconds_and_resets_next_day(monkeypatch):
    current = [0.0]
    monkeypatch.setattr("bianliang.planning.route_progress.monotonic", lambda: current[0])
    updates = []
    report = RouteProgressReporter(lambda *, progress: updates.append(progress))
    report(1, 3, 0, 30)
    for done in range(1, 11):
        report(1, 3, done, 30)
    current[0] = 5.1
    report(1, 3, 11, 30)
    report(2, 3, 0, 25)
    report(2, 3, 1, 25)

    assert [(row["day_index"], row["done"], row["total"]) for row in updates] == [
        (1, 0, 30), (1, 10, 30), (1, 11, 30), (2, 0, 25),
    ]
    assert all(row["stage"] == "routes" and row["day_count"] == 3 for row in updates)
    assert len({row["started_at"] for row in updates[:3]}) == 1


def test_worker_exposes_each_days_route_progress_and_clears_it(planning_sessions):
    conditions = document(dates={"start_date": str(DAY), "end_date": str(DAY + timedelta(days=2))})
    with planning_sessions.begin() as session:
        job_id = enqueue(session, [("place:park", "must")], conditions).job_id

    def view():
        with planning_sessions() as session:
            return job_view(session, session.get(PlanningJob, job_id))

    observed = {}

    class ObserveRoutes(FixtureTransferProvider):
        def estimate(self, origin, destination, modes, day):
            if day not in observed:
                current = view()
                assert current.status == "preparing"
                observed[day] = current.progress
            return super().estimate(origin, destination, modes, day)

    provider = ObserveRoutes(default_minutes=5)
    assert view().progress is None
    assert worker(planning_sessions, provider=provider).run_once(job_id=job_id)
    assert len(observed) == 3
    for index, (day, progress) in enumerate(observed.items(), 1):
        assert (progress.day_index, progress.day_count, progress.done) == (index, 3, 0)
        assert progress.total == sum(call[3] == day for call in provider.calls)
    assert view().status == "succeeded"
    assert view().progress is None


def test_worker_exposes_when_the_main_solve_started_and_its_time_limit(planning_sessions):
    from bianliang.planner.policy import POLICY
    from bianliang.planner.solver import solve

    with planning_sessions.begin() as session:
        job_id = enqueue(session, [("place:park", "must")], document()).job_id
    seen = []

    def engine(problem):
        with planning_sessions() as session:
            current = job_view(session, session.get(PlanningJob, job_id))
        seen.append((current.status, current.progress, problem.budget.max_seconds))
        return solve(problem)

    assert worker(planning_sessions, engine=engine).run_once(job_id=job_id)
    (status, progress, budget), = seen
    assert status == "solving" and progress.stage == "solve"
    assert progress.max_seconds == min(POLICY.max_seconds, budget) and progress.started_at.tzinfo is not None
    with planning_sessions() as session:
        assert job_view(session, session.get(PlanningJob, job_id)).progress is None


def test_stored_progress_only_uses_stages_the_previous_release_can_read():
    from typing import get_args

    from bianliang.jobs.schemas import JobView

    models = [model for model in get_args(JobView.model_fields["progress"].annotation) if model is not type(None)]
    stages = {model.model_fields["stage"].default for model in models}
    assert stages == {"routes", "solve"}, (
        "进度存在库里，回退版本后旧版只认得 routes 和 solve；新信息请加成这两种进度的可选字段，不要加新阶段。")
    for model in models:
        assert all(not field.is_required() for name, field in model.model_fields.items()
                   if name not in RELEASED_FIELDS[model.model_fields["stage"].default]), (
            f"{model.__name__} 新加的字段必须可选，旧版写进库里的进度没有它。")


# 已发布版本里这两种进度原有的字段；其余字段都是后加的，必须可选。
RELEASED_FIELDS = {"routes": {"stage", "day_index", "day_count", "done", "total", "started_at"}, "solve": {"stage"}}
