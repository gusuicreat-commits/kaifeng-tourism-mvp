from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from bianliang.planner.policy import POLICY

from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning import tradeoffs
from bianliang.planning.meals import authorized_meals
from bianliang.planning.review import review
from bianliang.planning.tradeoff_summary import compare_meal_plans, scheduled_preferences
from bianliang.planning.transfers import FixtureTransferProvider
from scripts.s32_cases import meal_alt_snapshot
from tests.itinerary_helpers import confirm_body
from tests.jobs_helpers import JOBS, create_job
from tests.planning_helpers import DAY, document, lunch, worker
from tests.s3_helpers import change, patch, requirements
from tests.test_money_workflow import _amap_estimate, _read
from tests.test_workspace import BASE, OWNER, confirm, create_trip, put_item


def primary(index=0):
    snapshot = meal_alt_snapshot(index)
    problem = PlannerInput.model_validate(snapshot['planner_input'])
    return snapshot, problem, solve(problem)


@pytest.mark.parametrize('reason', ['covered', 'no_preference', 'other_day'])
def test_meal_search_needs_both_conditions_on_same_day(monkeypatch, reason):
    snapshot, problem, result = primary(int(reason == 'covered'))
    if reason == 'no_preference':
        problem.interests[0].timing = None
        result = solve(problem)
    if reason == 'other_day':
        second = problem.day.date + timedelta(days=1)
        problem.days.append(problem.day.model_copy(update={'date': second}))
        problem.meal_needs[0].date = second
        snapshot['planner_input'] = problem.model_dump(mode='json')
        result = solve(problem)
    search = Mock()
    monkeypatch.setattr(tradeoffs, 'meal_solution', search)
    assert tradeoffs.find_meal(snapshot, problem, result, tradeoffs.monotonic() + 5) is None
    search.assert_not_called()


@pytest.mark.parametrize('rejected', ['same_count', 'review'])
def test_only_reviewed_net_gain_is_offered(monkeypatch, rejected):
    snapshot, problem, result = primary()
    checked = Mock(return_value={'confirmable': False, 'issues': [{'code': 'opening_window'}]})
    monkeypatch.setattr(tradeoffs, 'review', checked)
    if rejected == 'same_count':
        monkeypatch.setattr(tradeoffs, 'meal_solution', Mock(return_value=result))
    assert tradeoffs.find_meal(snapshot, problem, result, tradeoffs.monotonic() + 5) is None
    assert checked.call_count == int(rejected == 'review')


def test_meal_search_cannot_drop_a_wanted_stop():
    snapshot, problem, result = primary(3)
    problem.meal_needs[0].required = False
    problem.interests[0].priority = 'want'
    problem.participating_groups = ['eat']
    snapshot['planner_input'] = problem.model_dump(mode='json')
    result = solve(problem)
    assert result.stage_report[0].value == 1
    assert not tradeoffs.optional_tradeoffs(snapshot, problem, result)


@pytest.mark.parametrize('meal_uses_all', [False, True])
def test_comparisons_share_one_deadline_and_meal_goes_first(monkeypatch, meal_uses_all):
    # 两项比较共用求解的总时限（POLICY.max_seconds，请求的 30 秒更长也不超过它），先比吃饭，剩下的才给省钱。
    snapshot, problem, result = primary(2)
    now = [100.0]
    budgets = []
    total = POLICY.max_seconds - 4
    meal_seconds = total if meal_uses_all else 5

    def probe(kind, seconds):
        def compare(snapshot, problem, result, deadline):
            budgets.append((kind, deadline - now[0]))
            now[0] += seconds
            return (kind,)
        return compare

    monkeypatch.setattr(tradeoffs, 'monotonic', lambda: now[0])
    monkeypatch.setattr(tradeoffs, 'find_meal', probe('meal', meal_seconds))
    monkeypatch.setattr(tradeoffs, 'find_savings', probe('money', 0))
    problem.budget.max_seconds = 30
    result.solve_seconds = 4
    choices = tradeoffs.optional_tradeoffs(snapshot, problem, result)
    expected = [('meal', total)] + ([] if meal_uses_all else [('money', total - 5)])
    assert budgets == expected and list(choices) == [name for name, _ in expected]


def test_required_is_optional_in_older_frozen_and_requirement_documents():
    snapshot, problem, result = primary()
    del snapshot['document']['meal_authorizations']['value']['meals'][0]['required']
    assert 'required' not in snapshot['planner_input']['meal_needs'][0]
    assert not authorized_meals(snapshot['document'], problem.day.date)[0]['required']
    assert review(snapshot, result.schedule)['confirmable']
    snapshot['planner_input']['meal_needs'][0]['required'] = True
    assert 'meal_not_satisfied' in {row['code'] for row in review(snapshot, result.schedule)['issues']}


def test_summary_groups_dates_meals_and_independent_date_preference():
    snapshot, problem, default = primary()
    original = problem.day.date
    second = original + timedelta(days=1)
    problem.interests[0].timing.date = original
    first = problem.meal_needs[0]
    problem.meal_needs += [first.model_copy(update={'need_id': 'supper', 'meal': 'dinner', 'window_start': 1000}),
                           first.model_copy(update={'need_id': 'next-lunch', 'date': second})]
    hits, _ = scheduled_preferences(problem, default.schedule)
    changed = default.model_copy(update={'schedule': [row.model_copy(update={'date': second, 'start': 810}) for row in default.schedule]})
    summary, _ = compare_meal_plans(snapshot, problem, hits, changed, set(), {first.need_id, 'supper', 'next-lunch'})
    assert '11月28日上午改到11月29日13:30' in summary
    assert '补回11月28日的午饭和晚饭、11月29日的午饭' in summary


def run_job(client, sessions, trip, doc):
    changes = [change(field, condition['value'], state=condition['state']) for field, condition in doc.items()
               if condition['state'] != 'unset']
    assert not patch(client, trip, changes)['rejected']
    job = create_job(client, trip)
    estimate = _amap_estimate(20, 3500)
    provider = FixtureTransferProvider({('place:start', 'place:otherpark'): estimate,
                                        ('place:otherpark', 'place:end'): estimate}, default_minutes=5)
    assert worker(sessions, provider=provider).run_once(job_id=UUID(job['job_id']))
    return client.get(f"{JOBS}/{job['job_id']}", headers=OWNER).json()


def timed_trip(client):
    trip = put_item(client, create_trip(client), 'place:otherpark', priority='must', expression={
        'timing': {'start': '10:30', 'end': '12:00', 'time_label': '上午'}, 'timing_quote': '上午去'})
    return confirm(client, trip)['trip']


def trip_document(end, required=False):
    meals = lunch(window={'start': '11:30', 'end': '12:30'}, stay=60)
    if required:
        meals['meals'][0]['required'] = True
    return document(transport_modes=['taxi', 'walk'], day_windows={'default': {'start': '10:30', 'end': end}, 'overrides': {}},
                    meal_authorizations=meals, visit_durations={'place:otherpark': {'minutes': 120}})


def test_switch_to_reviewed_meal_candidate_and_confirm(client, planning_catalog, planning_sessions):
    trip = timed_trip(client)
    job = run_job(client, planning_sessions, trip, trip_document('18:00'))
    default = _read(client, job['result_ref']['candidate_id'])
    assert [option['kind'] for option in default['tradeoff_options']] == ['meal', 'money']
    meal = _read(client, default['tradeoff_options'][0]['candidate_id'])
    assert meal['variant'] == 'meal' and meal['tradeoff_options'][0]['candidate_id'] == default['candidate_id']
    assert meal['review']['confirmable'] and not default['meals'][0]['satisfied'] and meal['meals'][0]['satisfied']
    assert '上午改到' in default['tradeoff_options'][0]['summary'] and '午饭' in default['tradeoff_options'][0]['summary']
    assert [row['name'] for row in meal['stage_report'][:2]] == ['meal_count', 'stated_preferences']
    assert meal['coverage']['play'] == default['coverage']['play']
    response = client.post(f"{BASE}/{trip['trip_id']}/itinerary/confirm", headers=OWNER,
                           json=confirm_body(SimpleNamespace(candidate_id=meal['candidate_id'])))
    assert response.status_code == 201, response.text
    assert response.json()['itinerary_version']['content']['days'] == meal['days']
    assert _read(client, default['candidate_id'])['status'] == 'superseded'


def test_required_conflict_proposal_can_be_trialed_and_accepted(client, planning_catalog, planning_sessions):
    trip = timed_trip(client)
    job = run_job(client, planning_sessions, trip, trip_document('13:05', required=True))
    assert job['business_result'] == 'proven_conflict'
    report = client.get('/api/v2/conflict-reports/' + job['result_ref']['conflict_report_id'], headers=OWNER).json()
    assert report['explanation_facts']['required_meals'][0]['meal'] == 'lunch'
    proposal = next(row for row in report['proposals'] if row['payload']['adjustment'] == 'relax_required_meal')
    assert proposal['payload']['date'] == str(DAY) and proposal['payload']['meal'] == 'lunch'
    assert worker(planning_sessions).run_once(job_id=UUID(proposal['trial_job_id']))
    versions = {f'expected_{key}': value for key, value in proposal['expected_versions'].items()}
    response = client.post(f"{BASE}/{trip['trip_id']}/proposals/{proposal['proposal_id']}/confirm", headers=OWNER,
                           json={**versions, 'idempotency_key': 's32-accept'})
    assert response.status_code == 200, response.text
    assert not requirements(client, trip)['fields']['meal_authorizations']['value']['meals'][0]['required']
    assert worker(planning_sessions).run_once(job_id=UUID(response.json()['job_id']))
    adjusted = client.get(f"{JOBS}/{response.json()['job_id']}", headers=OWNER).json()
    assert adjusted['business_result'] == 'feasible'


def test_required_meal_wins_and_no_meal_offer(client, planning_catalog, planning_sessions):
    trip = timed_trip(client)
    job = run_job(client, planning_sessions, trip, trip_document('18:00', required=True))
    default = _read(client, job['result_ref']['candidate_id'])
    assert default['meals'][0]['satisfied'] and default['stage_report'][0]['value'] == 0
    assert all(option['kind'] != 'meal' for option in default['tradeoff_options'])
    invalid = lunch()
    invalid['meals'][0]['required'] = 'true'
    rejected = patch(client, trip, [change('meal_authorizations', invalid)], status=422)['rejected']
    assert rejected[0]['reason'] == 'invalid_value'
