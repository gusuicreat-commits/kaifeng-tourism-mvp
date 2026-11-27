"""Small frozen catalog for the four meal-alternative core lock scenarios."""
from datetime import date

from bianliang.planning.prepare import prepare
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from bianliang.requirements.service import empty_document


def meal_alt_snapshot(index):
    day = date(2026, 11, 28)
    endpoint = dict(place_id='shop', label='饭店', coordinate_system='unknown')
    timing = {'start': '14:00'} if index == 1 else {'start': '11:00', 'end': '12:00', 'time_label': '上午'}
    meal = dict(date=str(day), meal='lunch', window=dict(start='11:30', end='12:30'), stay_min=60, required=index == 3)
    document = empty_document()
    settings = dict(dates=dict(start_date=str(day), end_date=str(day)), start_point=endpoint, end_point=endpoint,
                    day_windows=dict(default=dict(start='10:00', end='18:00'), overrides={}), party=dict(size=1),
                    transport_modes=['walk', 'taxi'], meal_authorizations=dict(meals=[meal]),
                    visit_durations={'place:sight': {'minutes': 120}, 'vendor:cafe': {'minutes': 60}})
    for field, value in settings.items():
        document[field].update(state='value', value=value)
    entries = [dict(item_id='place:sight', item_type='place', title='景点', interest_group='play', priority='must',
                    rank=None, expression=dict(timing=timing)),
               dict(item_id='vendor:cafe', item_type='vendor', title='饭店', interest_group='eat', priority='must',
                    rank=None, expression={})]
    facts = {'source': {'fixture': {'revision': 1}}, 'evidence': {}, 'opening_rule': {}, 'place': {},
             'vendor': {'cafe': dict(vendor_id='cafe', place_id='shop', meal_periods=['lunch'])},
             'catalog': {'place:sight': dict(item_type='place', place_id='sight', publish_status='published', title='景点'),
                         'vendor:cafe': dict(item_type='vendor', vendor_id='cafe', publish_status='published', title='饭店')}}
    for place, name, kind in [('shop', '饭店', 'restaurant'), ('sight', '景点', 'scenic')]:
        facts['place'][place] = dict(place_id=place, place_type=kind, name=name, latitude=None, longitude=None,
                                     coordinate_system='unknown', parent_place_id=None)
        close = '13:00' if index == 3 and place == 'sight' else '18:00'
        opens = '11:00' if place == 'sight' else '09:00'
        rule = f'open-{place}'
        facts['opening_rule'][rule] = dict(rule_id=rule, place_id=place, business_date=str(day),
            opens_at=f'{day}T{opens}:00+08:00', closes_at=f'{day}T{close}:00+08:00')
        facts['evidence'][rule] = dict(object_type='opening_rule', object_id=rule, source_id='fixture', field=None, note=None)
    quotes = {'walk': dict(minutes=20, distance_m=1200, source_ref='walk', cost=dict(amount_minor=0, known=True, unit='person')),
              'taxi': dict(minutes=5, distance_m=1200, source_ref='taxi', cost=dict(amount_minor=3000, known=True, unit='vehicle'))}
    taxi = Estimate(10, 'taxi', dict(provider='amap', snapshot_id='taxi', taxi_wait_min=5, modes=quotes))
    routes = {pair: taxi for pair in [('place:shop', 'place:sight'), ('place:sight', 'place:shop')]} if index == 2 else {}
    return prepare(f'meal_alt:{index}', entries, document, ['play', 'eat'], day, facts,
                   FixtureTransferProvider(routes, default_minutes=10))
