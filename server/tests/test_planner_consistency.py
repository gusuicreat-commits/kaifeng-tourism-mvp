import pytest

from scripts.s29_compare import CONTROLS, OVERLAPS, compare_case


@pytest.mark.parametrize('index', [1, 3, 4, 5, 6, 10, 13, 23, 24, 43, 52, 133, 209])
def test_exact_plan_matches_proven_cp_layers_and_reasons(index):
    assert compare_case(index)['exact']


@pytest.mark.parametrize(('index', 'control'), list(enumerate(CONTROLS, 1000)), ids=CONTROLS)
def test_special_conditions_and_dispatch(index, control):
    result = compare_case(index, control)
    assert result['exact'] == (control in ('split', 'overnight', 'threshold', 'unreachable', 'closed'))


@pytest.mark.parametrize('index', range(len(OVERLAPS)), ids=[f'{days}d-{origin}-{capacity}' for days, origin, capacity in OVERLAPS])
def test_overlapping_meals_match_proven_cp_layers(index):
    compare_case(index, 'overlap')


@pytest.mark.parametrize('index', range(4))
def test_required_meals_match_proven_cp_layers(index):
    compare_case(index, 'required')
