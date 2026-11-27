from time import monotonic
from uuid import uuid4

import pytest

from bianliang.content.models import OpeningRule
from bianliang.planner.contract import PlannerInput
from bianliang.planner.pace_trial import insertion_schedule
from bianliang.planner.solver import solve
from bianliang.planning import tradeoffs
from bianliang.planning.api import columns
from bianliang.planning.models import CandidatePlan
from bianliang.planning.service import omission_text
from bianliang.planning.tradeoff_summary import PaceComponents, pace_components, pace_note
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from scripts.s32_cases import meal_alt_snapshot
from tests.planning_helpers import DAY, at, document, enqueue, worker
from tests.test_money_workflow import _read
from tests.test_replan_s10 import saved_candidate
from tests.test_s19_scoring import fixed, leg
from tests.test_planner import problem


@pytest.mark.parametrize(('outbound', 'return_leg', 'opens', 'closes', 'expected'), [
    (Estimate(20, 'taxi', {'taxi_wait_min': 5}), Estimate(15, 'walk', {'distance_m': 600}),
     '13:30', '14:00', '多坐车约 15 分钟、多等约 165 分钟、多走约 600 米'),
    (Estimate(75, 'drive', {}), Estimate(1, 'walk', {'distance_m': 299}),
     '11:45', '12:15', '多坐车约 75 分钟'),
])
def test_candidate_persists_measured_pace_text_and_reads_legacy_outcomes(
    client, db_session, planning_catalog, planning_sessions, outbound, return_leg, opens, closes, expected,
):
    for place, start, end in [('park', '10:00', '10:30'), ('otherpark', opens, closes)]:
        rule = db_session.get(OpeningRule, f'open:{place}:{DAY}')
        rule.opens_at, rule.closes_at = at(start), at(end)
    db_session.commit()
    endpoint = {'place_id': 'park', 'label': 'park', 'coordinate_system': 'unknown'}
    ids = ('place:park', 'place:otherpark')
    doc = document(start_point=endpoint, end_point=endpoint, transport_modes=[outbound.mode, 'walk'],
                   visit_durations={item: {'minutes': 30} for item in ids})
    provider = FixtureTransferProvider({ids: outbound, ids[::-1]: return_leg})
    with planning_sessions.begin() as session:
        job = enqueue(session, [(ids[0], 'must'), (ids[1], 'want', 1)], doc)
    assert worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    view = _read(client, candidate.candidate_id)
    omitted = next(row for row in view['interest_outcomes'] if row['item_id'] == ids[1])
    assert omitted['reason'] == 'pace_cost_exceeded' and omitted['delta_minutes'] > 60
    assert omitted['reason_text'] == f'这次按你的节奏没排。按当前行程估算，排进去要{expected}。'
    assert [row['item_id'] for row in view['day']['activities']] == [ids[0]]
    legacy_id = uuid4()
    legacy_rows = [{key: val for key, val in row.items() if key != 'reason_text'} for row in candidate.interest_outcomes]
    with planning_sessions.begin() as session:
        session.add(CandidatePlan(**{**columns(candidate), 'candidate_id': legacy_id, 'variant': 'money',
                                     'interest_outcomes': legacy_rows}))
    assert _read(client, legacy_id)['interest_outcomes'] == legacy_rows


def test_cannot_drop_later_selected_destination_to_explain_earlier_omission():
    request = problem([fixed('base', 540, 570), fixed('detour', 600, 630, loc_id='away'), fixed('later', 600, 630)],
                      priorities={'detour': 'want', 'later': 'want'}, pace='relaxed', default_rest=False,
                      transfers=[leg('here', 'away', 25), leg('away', 'here', 25)])
    request.interests[1].rank, request.interests[2].rank = 1, 2
    primary = solve(request)
    original = primary.model_dump()
    reason = primary.interest_reasons['detour']
    assert reason['reason'] == 'pace_cost_exceeded'
    assert {row.activity_id for row in primary.schedule} == {'base', 'later'}
    assert insertion_schedule(request, primary.schedule, 'detour', monotonic() + 1) is None
    assert primary.model_dump() == original
    entry = {'item_id': 'detour'}
    assert omission_text({'entries': [entry]}, entry, reason) == '这次按你的节奏没排。'


@pytest.mark.parametrize('money_uses_rest', [False, True])
def test_meal_then_money_then_ranked_trials_share_deadline(monkeypatch, money_uses_rest):
    snapshot = meal_alt_snapshot(0)
    request = PlannerInput.model_validate(snapshot['planner_input'])
    primary = solve(request)
    for rank, row in enumerate(reversed(request.interests), 1):
        row.rank, row.priority = rank, 'want'
        primary.interest_reasons[row.item_id] = {'reason': 'pace_cost_exceeded', 'delta_minutes': 55}
    original = primary.model_dump()
    calls = []
    now = [100.0]

    def consume(kind, seconds):
        def compare(*args):
            calls.append(kind)
            now[0] += seconds
        return compare

    def expire(problem, schedule, item, deadline):
        calls.append(item)
        assert deadline == 103
        now[0] = deadline

    monkeypatch.setattr(tradeoffs, 'monotonic', lambda: now[0])
    monkeypatch.setattr(tradeoffs, 'find_meal', consume('meal', 1))
    monkeypatch.setattr(tradeoffs, 'find_savings', consume('money', 2 if money_uses_rest else 1))
    monkeypatch.setattr(tradeoffs, 'insertion_schedule', expire)
    options, notes = tradeoffs.candidate_comparisons(snapshot, request, primary, 103)
    assert not options and not notes.get('default')
    assert calls == ['meal', 'money'] + ([] if money_uses_rest else [request.interests[-1].item_id])
    assert primary.model_dump() == original


def test_omit_small_negative_or_unknown_differences():
    assert pace_note(PaceComponents(10, 100, 500), PaceComponents(14, 6, 799)) is None
    assert pace_note(PaceComponents(10, 10, None), PaceComponents(10, 15, 1200)) == '按当前行程估算，排进去要多等约 5 分钟。'
    assert pace_note(PaceComponents(10, 10, 500), PaceComponents(0, 10, 800)) == '按当前行程估算，排进去要多走约 300 米。'


def test_transit_total_without_a_breakdown_is_not_used_as_in_vehicle_time():
    from tests.test_tradeoff_summary import DATE, _day, _snapshot

    base, trial = _day(), _day(back=25)
    windows = {DATE: _snapshot(DATE)['planner_input']['day']}
    for day in [base, trial]:
        day['transfers'][0]['estimate']['mode'] = 'transit'
    before = pace_components(windows, [base])
    assert pace_note(before, pace_components(windows, [trial])) == '按当前行程估算，排进去要多坐车约 10 分钟。'
    trial['transfers'][-1]['estimate']['mode'] = 'transit'
    assert pace_note(before, pace_components(windows, [trial])) is None
