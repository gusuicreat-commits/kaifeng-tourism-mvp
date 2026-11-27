from copy import deepcopy

import pytest

from bianliang.planner.contract import PlannerInput, ScheduledActivity
from bianliang.planner.solver import solve
from bianliang.planning import service
from bianliang.planning.meals import authorized_meals, frozen_meal_content
from bianliang.planning.presentation import candidate_days
from bianliang.planning.replan import daily_document, preserved_meals
from bianliang.planning.review import meal_coverage, review
from tests.itinerary_helpers import confirm
from tests.planning_helpers import DAY, document, enqueue, prepared, worker
from tests.test_planner import activity, problem
from tests.test_replan_s10 import saved_candidate
from tests.test_workspace import OWNER


def overlap_document():
    meals = [dict(date=str(DAY), meal=name, window=dict(start=start, end=end), stay_min=60)
             for name, start, end in [('dinner', '13:00', '15:00'), ('lunch', '12:00', '14:00')]]
    return document(meal_authorizations={'meals': meals}, visit_durations={'vendor:vendor1': {'minutes': 60}},
                    day_windows={'default': {'start': '12:55', 'end': '14:05'}})


@pytest.fixture
def overlap_snapshot(db_session, planning_catalog):
    return prepared(db_session, [('vendor:vendor1', 'must')], overlap_document())


def test_solver_credits_one_basket_stop_and_reports_why_second_meal_is_missing(overlap_snapshot):
    snapshot = overlap_snapshot
    result = solve(PlannerInput.model_validate(snapshot['planner_input']))
    visit, = result.schedule
    assert (visit.start, visit.end) == (780, 840)
    assert next(stage.value for stage in result.stage_report if stage.name == 'meal_count') == 1
    coverage = meal_coverage(snapshot, result.schedule, result.meal_reasons)
    assert [meal['need_id'] for meal in coverage if meal['satisfied']] == [visit.meal_need_id]
    missing, = [meal for meal in coverage if not meal['satisfied']]
    assert missing['reason'] == 'meal_overlap' and '单独安排' in missing['reason_text']
    assert review(snapshot, result.schedule)['confirmable']


@pytest.mark.parametrize(('assigned', 'expected'), [('dinner', 'dinner'), ('legacy', 'lunch'), (None, None)])
def test_review_presentation_and_replan_use_the_same_assignment(overlap_snapshot, assigned, expected):
    snapshot = overlap_snapshot
    basket = next(row for row in snapshot['activities'] if row['origin'] == 'basket')
    row = dict(activity_id=basket['activity_id'], date=str(DAY), start=780, end=840)
    if assigned != 'legacy':
        row['meal_need_id'] = f'meal:{DAY}:{assigned}' if assigned else None
    schedule = [ScheduledActivity.model_validate(row).model_dump(mode='json')]
    assert ('meal_need_id' in schedule[0]) == (assigned != 'legacy')
    slots = [f'meal:{DAY}:{expected}'] if expected else []
    meals = meal_coverage(snapshot, schedule)
    assert [meal['need_id'] for meal in meals if meal['satisfied']] == slots
    day, = candidate_days(snapshot, schedule)
    activity, = day['activities']
    assert activity['satisfies_meals'] == slots
    if assigned == 'legacy':
        activity['satisfies_meals'] = [meal['need_id'] for meal in meals]
        meals = [{**meal, 'satisfied': True, 'activity_ids': [activity['activity_id']]} for meal in meals]
    base = {'days': [day], 'day': day, 'meals': meals}
    original = deepcopy(base)
    context = dict(base=base, base_preparation=snapshot, states={activity['activity_id']: {'state': 'completed'}},
                   scope={'dates': [str(DAY)]})
    assert [meal['need_id'] for meal in preserved_meals(context, [])] == slots
    remaining = authorized_meals(daily_document(snapshot['document'], context, DAY), DAY)
    assert {meal['meal'] for meal in remaining} == {'lunch', 'dinner'} - {expected}
    viewed = frozen_meal_content(base, snapshot)
    assert viewed['day']['activities'][0]['satisfies_meals'] == slots
    assert [meal['need_id'] for meal in viewed['meals'] if meal['satisfied']] == slots
    assert base == original


def test_review_rejects_an_ineligible_explicit_assignment(overlap_snapshot):
    result = solve(PlannerInput.model_validate(overlap_snapshot['planner_input']))
    visit, = result.schedule
    invalid = visit.model_copy(update={'meal_need_id': 'other-day'})
    assert 'meal_not_authorized' in {issue['code'] for issue in review(overlap_snapshot, [invalid])['issues']}


def test_two_basket_stops_for_one_slot_do_not_trigger_cross_meal_repeat():
    slots = ['lunch', 'dinner']
    needs = [dict(need_id=slot, date=str(DAY), meal=slot, window_start=720, window_end=900, stay_min=60) for slot in slots]
    basket = [activity(f'basket-{start}', kind='food', earliest_start=start, latest_end=start + 60,
                       satisfies_meals=slots, dining={'vendor_id': 'A'}) for start in (720, 780)]
    system = activity('system', kind='meal', origin='system', item_id=None, satisfies_items=[], satisfies_meals=slots,
                      earliest_start=840, latest_end=900, optional=False, dining={'vendor_id': 'B'})
    result = solve(problem([*basket, system], meal_needs=needs))
    first, second, supplement = result.schedule
    assert first.meal_need_id == second.meal_need_id
    assert {first.meal_need_id, supplement.meal_need_id} == set(slots)
    assert next(stage.value for stage in result.stage_report if stage.name == 'heavy_meal_repeats') == 0


def test_old_candidate_displays_and_publishes_one_credit(client, planning_sessions, monkeypatch):
    build = service.build_candidate

    def legacy_candidate(*args):
        record = build(*args)
        visit, = record.day['activities']
        del visit['meal_need_id']
        visit['satisfies_meals'] = [meal['need_id'] for meal in record.meals]
        record.meals = [{**meal, 'satisfied': True, 'activity_ids': [visit['activity_id']]} for meal in record.meals]
        return record

    monkeypatch.setattr(service, 'build_candidate', legacy_candidate)
    with planning_sessions.begin() as session:
        job = enqueue(session, [('vendor:vendor1', 'must')], overlap_document())
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    candidate_view = client.get(f'/api/v2/candidates/{candidate.candidate_id}', headers=OWNER).json()
    confirm(client, candidate)
    itinerary = client.get(f'/api/v2/trips/{candidate.trip_id}/itinerary', headers=OWNER).json()
    for content in (candidate_view, itinerary):
        visit, = content['days'][0]['activities']
        assert visit['satisfies_meals'] == [visit['meal_need_id']] == [f'meal:{DAY}:lunch']
        assert [meal['meal'] for meal in content['meals'] if meal['satisfied']] == ['lunch']
