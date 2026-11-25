"""Two reproducible two-day requests using only the saved S22 facts and route cache."""

from copy import deepcopy

from scripts.s22_meals import replay


variants = {
    'two-balanced': ('place:liushaoqi', 'balanced'),
    'two-more': ('vendor:ven_wb_000026', 'more'),
}


def replay_variant(version, cache, name):
    version = deepcopy(version)
    frozen = version['fact_snapshot']
    omitted, pace = variants[name]
    document = version['requirement_document']
    last = frozen['days'][1]['date']
    document['dates']['value']['end_date'] = last
    document['pace'].update(state='value', value=pace)
    frozen['entries'] = [row for row in frozen['entries'] if row['item_id'] != omitted]
    frozen['overnights'] = [row for row in frozen['overnights'] if row['night_date'] < last]
    return replay(version, cache)[0]
