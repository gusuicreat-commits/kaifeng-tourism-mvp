import json
from uuid import UUID

import pytest
from sqlalchemy import select, text

from bianliang.content.diet import ALLERGY_NOTE, BROTH_NOTE, DIET_KEYS, VEGETARIAN, DishDiet
from bianliang.content.models import Food, OpeningRule
from bianliang.planner.contract import MealNeed
from bianliang.planning.costs import candidate_costs
from bianliang.planning.facts import load_facts
from bianliang.planning.prepare import prepare
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import meal_coverage, review
from bianliang.planning.service import interest_outcomes
from bianliang.planning.transfers import FixtureTransferProvider
from bianliang.requirements.service import current_document
from bianliang.workspace.models import Trip
from scripts.import_diet_labels import DATA, import_diet_labels
from tests.assistant_helpers import req, send
from tests.planning_helpers import DAY, at, document, entries, lunch, prepared
from tests.test_planning_prepare import run

DUMPLINGS = 'food_wb_000001'
FISH = 'food_wb_000002'
YAM = 'food_wb_000014'
DUCK = 'food_wb_000020'


def condition(tag='vegetarian', keys=(), strength='hard', phrase='吃素'):
    return {'state': 'value', 'strength': strength, 'value': [{'tag': tag, 'text': phrase, 'excludes': list(keys)}]}


def test_label_import_changes_only_labels_and_is_idempotent(db_session, planning_catalog):
    dataset = json.loads(DATA.read_text())
    updated, missing = import_diet_labels(db_session)
    assert updated == 2 and set(missing) == set(dataset) - {DUMPLINGS, FISH}
    for food_id in missing:
        planning_catalog.food(food_id, [])
    before = db_session.execute(text("SELECT food_id, to_jsonb(foods) - 'diet_labels' FROM foods ORDER BY food_id")).all()
    assert import_diet_labels(db_session) == (27, [])
    assert import_diet_labels(db_session) == (0, [])
    assert before == db_session.execute(text("SELECT food_id, to_jsonb(foods) - 'diet_labels' FROM foods ORDER BY food_id")).all()
    rows = dict(db_session.execute(select(Food.food_id, Food.diet_labels).where(Food.food_id.in_(dataset))).all())
    assert len(rows) == 29
    assert rows == {key: {field: row[field] for field in ('tags', 'basis', 'note')} for key, row in dataset.items()}
    assert all(set(row['basis']) == set(row['tags']) == set(DIET_KEYS) for row in rows.values())


@pytest.mark.parametrize('key,expected', [
    ('seafood', {'灌汤包', '锅贴', '三狠汤'}),
    ('pork', {'烟熏慢烤猪肋排', '灌汤包', '炒凉粉', '羊肉炕馍', '锅贴', '三狠汤', '胡辣汤', '四味菜', '开封传统米线'}),
])
def test_dish_exclusions_against_all_labels(key, expected):
    diet = DishDiet({'dietary_exclusions': condition('dislike', [key])})
    assert {row['name'] for row in json.loads(DATA.read_text()).values() if diet.excludes(row)} == expected


def test_peanut_allergy_allows_only_the_seven_labeled_dishes():
    diet = DishDiet({'dietary_exclusions': condition('allergy', ['peanut_nut'], phrase='花生过敏')})
    assert {row['name'] for row in json.loads(DATA.read_text()).values() if not diet.excludes(row)} == {
        '灌汤包', '桶子鸡', '三狠汤', '黄焖鱼', '驴肉汤', '汴京果木烤鸭', '四味菜'}


@pytest.mark.parametrize('food_id,ranked', [(DUMPLINGS, True), ('food_wb_000003', False), (DUCK, False)])
def test_peanut_allergy_meal_shows_frozen_basis_and_unknown_oil(db_session, planning_catalog, food_id, ranked):
    selected = [('place:park', 'must')]
    if not ranked:
        planning_catalog.food(food_id, ['vendor1'])
        selected.append((f'food:{food_id}', 'must'))
    import_diet_labels(db_session)
    doc = document(meal_authorizations=lunch(), dietary_exclusions=condition('allergy', ['peanut_nut'], phrase='花生过敏'))
    snapshot = prepared(db_session, selected, doc)
    labels = snapshot['facts']['food'][food_id]['diet_labels']
    assert labels['tags']['peanut_nut'] == 'absent' and labels['basis']['peanut_nut'] == 'common_sense'
    result, checked = run(snapshot)
    assert checked['confirmable']
    meal, = [row for row in candidate_days(snapshot, result.schedule)[0]['activities']
             if row['satisfies_meals'] == [f'meal:{DAY}:lunch']]
    assert meal['dining']['dish_id'] == food_id
    note = meal['meal_note']
    assert note.count('花生坚果按常识判断不含，未核实') == 1
    assert note.count('是否用花生油、芝麻油未查到') == 1
    assert note.count(ALLERGY_NOTE) == 1 and '\n' not in note


@pytest.mark.parametrize('strength,expected', [('hard', ['蛋、花生坚果按常识判断不含，未核实', '是否用花生油、芝麻油未查到']),
                                             ('soft', ['可能含海鲜，你说过尽量避免'])])
def test_allergy_dish_notes_group_only_common_sense_absences(strength, expected):
    exclusions = condition('allergy', ['peanut_nut', 'egg', 'dairy', 'seafood'], strength=strength, phrase='过敏')
    exclusions['value'] += condition('allergy', ['egg', 'fish'], phrase='也对蛋和鱼过敏')['value']
    exclusions['value'] += condition('dislike', ['wheat'], phrase='不吃面粉')['value']
    labels = {'tags': {key: 'absent' for key in ('peanut_nut', 'egg', 'dairy', 'wheat', 'fish')},
              'basis': {'peanut_nut': 'common_sense', 'egg': 'common_sense', 'dairy': 'evidence', 'wheat': 'common_sense',
                        'seafood': 'common_sense'}}
    labels['tags']['seafood'] = 'may_contain'
    diet = DishDiet({'dietary_exclusions': exclusions})
    assert diet.dish_notes(labels) == expected
    assert diet.general_notes == [ALLERGY_NOTE]


def test_named_dish_and_empty_required_or_default_meals(db_session, planning_catalog):
    import_diet_labels(db_session)
    for auth in [{'state': 'unset'}, {'meals': [{'date': str(DAY), 'meal': meal, 'required': True} for meal in ('lunch', 'dinner')]}]:
        doc = document(dietary_exclusions=condition(), meal_authorizations=auth,
                       day_windows={'default': {'start': '09:00', 'end': '21:30'}})
        snapshot = prepared(db_session, [('place:park', 'must'), (f'food:{DUMPLINGS}', 'must')], doc)
        result, checked = run(snapshot)
        assert checked['confirmable']
        outcomes = {row['item_id']: row['reason'] for row in interest_outcomes(snapshot, result)}
        assert outcomes['place:park'] == 'selected'
        assert outcomes[f'food:{DUMPLINGS}'] == 'excluded_by_diet'
        meals = [row for row in meal_coverage(snapshot, result.schedule) if row['meal'] in ('lunch', 'dinner')]
        assert [(row['date'], row['meal'], row['reason']) for row in meals] == [
            (str(DAY), meal, 'diet_no_verified_dish') for meal in ('lunch', 'dinner')]
        assert all(not row['satisfied'] and row['reason_text'] == '因忌口没有确认合适的店，请自选' for row in meals)


@pytest.mark.parametrize('source, closes, fits_without_diet', [
    ('ranked', '12:30', False),
    ('ranked', '13:00', True),
    ('basket', '13:00', False),
    ('basket', '13:30', True),
])
def test_required_lunch_is_waived_only_when_diet_removes_a_usable_candidate(
        db_session, planning_catalog, source, closes, fits_without_diet):
    for opening in db_session.scalars(select(OpeningRule).where(OpeningRule.place_id.in_(['restaurant1', 'restaurant2']))):
        opening.closes_at = at(closes)
    selections = [('place:park', 'must')]
    authorization = lunch(substitute='food:cake' if source == 'basket' else None)
    authorization['meals'][0]['required'] = True
    if source == 'basket':
        selections.extend([('food:cake', 'want'), (f'food:{DUMPLINGS}', 'backup'), (f'food:{FISH}', 'backup')])
    for food_id in ('cake', DUMPLINGS, FISH):
        db_session.get(Food, food_id).diet_labels = {'tags': {'pork': 'contains'}}
    doc = document(meal_authorizations=authorization, visit_durations={'food:cake': {'minutes': 90}})
    base = prepared(db_session, selections, doc)
    assert any(activity['satisfies_meals'] for activity in base['activities']) is fits_without_diet

    doc['dietary_exclusions'] = condition('dislike', ['pork'], phrase='不吃猪肉')
    snapshot = prepared(db_session, selections, doc)
    gap, = [gap for gap in snapshot['gaps'] if gap['field'] == 'meal_vendor']
    need, = snapshot['planner_input']['meal_needs']
    assert gap['reason'] == ('diet_no_verified_dish' if fits_without_diet else 'no_usable_meal_vendor')
    assert MealNeed.model_validate(need).required is not fits_without_diet
    assert not any(activity['satisfies_meals'] for activity in snapshot['activities'])


def test_vegetarian_and_soft_notes_and_independent_frozen_review(db_session, planning_catalog):
    planning_catalog.food(YAM, ['vendor1'])
    planning_catalog.food(DUCK, ['vendor1'])
    import_diet_labels(db_session)
    selected = [('place:park', 'must'), (f'food:{DUCK}', 'want')]
    snapshot = prepared(db_session, selected, document(meal_authorizations=lunch(), dietary_exclusions=condition()))
    result, checked = run(snapshot)
    assert checked['confirmable'] and snapshot['outcomes'][f'food:{DUCK}']['reason'] == 'excluded_by_diet'
    meal, = [row for row in candidate_days(snapshot, result.schedule)[0]['activities'] if row['kind'] == 'meal']
    assert meal['dining']['dish_id'] == YAM and BROTH_NOTE in meal['meal_note']
    assert '按常识判断不含' not in meal['meal_note']
    snapshot['facts']['food'][YAM]['diet_labels']['tags']['fish'] = 'contains'
    assert 'excluded_by_diet' in {row['code'] for row in review(snapshot, result.schedule)['issues']}
    soft = condition('dislike', ['poultry'], 'soft', '尽量不吃禽肉')
    snapshot = prepared(db_session, [(f'food:{DUCK}', 'must')], document(dietary_exclusions=soft))
    result, checked = run(snapshot)
    row, = candidate_days(snapshot, result.schedule)[0]['activities']
    assert checked['confirmable'] and '含禽肉，你说过尽量避免' in row['meal_note']


def test_pork_replan_replaces_pending_meal_and_explains_named_food(db_session, planning_catalog):
    import_diet_labels(db_session)
    selected = [('place:park', 'must'), (f'food:{DUMPLINGS}', 'must')]
    base_doc = document(meal_authorizations=lunch())
    base = prepared(db_session, selected, base_doc)
    result, _ = run(base)
    days = candidate_days(base, result.schedule)
    old = next(row for row in days[0]['activities'] if (row.get('dining') or {}).get('dish_id') == DUMPLINGS)
    context = {'base': {'days': days, 'meals': meal_coverage(base, result.schedule), 'costs': candidate_costs(base, days)}, 'base_preparation': base,
               'base_document': base_doc, 'scope': {'dates': [str(DAY)]}, 'states': {}}
    doc = {**base_doc, 'dietary_exclusions': condition('religious', ['pork'], phrase='不吃猪肉')}
    current = prepare('replan-diet', entries(db_session, selected), doc, ['play', 'eat'], DAY, load_facts(db_session),
                      FixtureTransferProvider(default_minutes=5), replan=context)
    result, checked = run(current)
    assert checked['confirmable'] and current['outcomes'][f'food:{DUMPLINGS}']['reason'] == 'excluded_by_diet'
    assert old['activity_id'] not in {row.activity_id for row in result.schedule}
    replacement, = [row for row in candidate_days(current, result.schedule)[0]['activities'] if row['kind'] == 'meal']
    assert replacement['dining']['dish_id'] == FISH


def test_named_vendor_keeps_each_eligible_dish_distinct_on_replan(db_session, planning_catalog):
    dishes = {YAM, 'food_hongshuni'}
    for food_id in sorted(dishes):
        planning_catalog.food(food_id, ['vendor1'])
    import_diet_labels(db_session)
    selected = [('vendor:vendor1', 'must')]
    doc = document(dietary_exclusions=condition(), meal_authorizations=lunch())
    base = prepared(db_session, selected, doc)
    result, checked = run(base)
    assert checked['confirmable']
    days = candidate_days(base, result.schedule)
    old, = [row for row in days[0]['activities'] if row.get('item_id') == 'vendor:vendor1']
    context = {'base': {'days': days, 'meals': meal_coverage(base, result.schedule), 'costs': candidate_costs(base, days)},
               'base_preparation': base, 'base_document': doc, 'scope': {'dates': [str(DAY)]}, 'states': {}}
    current = prepare('named-vendor', entries(db_session, selected), doc, ['eat'], DAY, load_facts(db_session),
                      FixtureTransferProvider(default_minutes=5), replan=context)
    options = [row for row in current['activities'] if row['item_id'] == 'vendor:vendor1']
    assert {row['dining']['dish_id'] for row in options} == dishes
    assert len({row['activity_id'] for row in options}) == len(options)
    for row in options:
        assert f'meal:{DAY}:lunch' in row['satisfies_meals']
        assert row['dining']['dish_id'] in current['activity_details'][row['activity_id']]['title']
        if row['activity_id'] == old['activity_id']:
            assert row['dining'] == old['dining']
    assert run(current)[1]['confirmable']


@pytest.mark.parametrize('phrase,breakdown,expected', [('孩子不能吃海鲜', {'adult': 1, 'child': 1}, None),
    ('两个大人一个孩子', {'adult': 2, 'child': 1}, {'adult': 2, 'child': 1}),
    ('俩孩子和一位大人', {'adult': 1, 'child': 2}, {'adult': 1, 'child': 2}),
    ('大人两位，孩子一位', {'adult': 2, 'child': 1}, {'adult': 2, 'child': 1}),
    ('两个大人带孩子去一个公园', {'adult': 2, 'child': 1}, None)])
def test_spoken_breakdown_is_grounded_by_category(client, db_session, phrase, breakdown, expected):
    size = sum(breakdown.values())
    response, _ = send(client, {'requirement_changes': [req('party', {'size': size, 'breakdown': breakdown}, phrase)]}, text=phrase)
    saved = current_document(db_session, db_session.get(Trip, UUID(response['trip_id'])))['party']['value']
    assert not response['rejected'] and saved['size'] == size
    assert ({key: val for key, val in saved['breakdown'].items() if val is not None} if saved['breakdown'] else None) == expected


@pytest.mark.parametrize('tag,keys,expected', [('vegetarian', None, set(VEGETARIAN)), ('vegan', None, {*VEGETARIAN, 'egg', 'dairy'}),
    ('seafood', None, {'seafood'}), ('allergy', None, set()), ('allergy', ['fish', 'invalid', None], {'fish'})])
def test_chat_diet_normalization_and_receipt(client, db_session, tag, keys, expected):
    entry = {'text': '饮食要求', 'tag': tag}
    if keys is not None:
        entry['excludes'] = keys
    response, _ = send(client, {'requirement_changes': [req('dietary_exclusions', [entry], '饮食要求')]}, text='饮食要求')
    saved = current_document(db_session, db_session.get(Trip, UUID(response['trip_id'])))['dietary_exclusions']
    assert not response['rejected'] and saved['strength'] == 'hard' and set(saved['value'][0]['excludes']) == expected
    assert '（必须满足）' in response['display_text'] and (ALLERGY_NOTE in response['display_text']) == (tag == 'allergy')
    if not expected:
        snapshot = prepared(db_session, [], document(dietary_exclusions=saved))
        assert not DishDiet(snapshot['document']).excludes(None)
        assert candidate_days(snapshot, [])[0]['diet_notes'] == ['忌口『饮食要求』没能对应到成分，没有按它筛选', ALLERGY_NOTE]
