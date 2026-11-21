from copy import deepcopy

from tools.baseline import MISSING, compare, print_differences


def test_compare_reports_nested_field_additions_removals_and_type_changes(capsys):
    before = {"S1": {"costs": [{"amount": 0, "unit": "person", "reason": None}]}}
    after = {"S1": {"costs": [{"amount": False, "unit": "vehicle", "covered_by": None}]}}

    differences = compare(before, after)

    assert [(row.path, row.before, row.after) for row in differences] == [
        (("costs", 0, "amount"), 0, False), (("costs", 0, "covered_by"), MISSING, None),
        (("costs", 0, "reason"), None, MISSING), (("costs", 0, "unit"), "person", "vehicle"),
    ]
    assert type(differences[0].after) is bool
    print_differences(differences)
    assert "S1 / $.costs[0].covered_by / <缺少> / null" in capsys.readouterr().out


def test_compare_reports_missing_scenarios_and_preserves_list_order():
    before = {"S2": {"ids": ["a", "b"]}, "S8": {"status": "need_facts"}}
    after = {"S2": {"ids": ["b", "a", "c"]}}

    assert compare(before, deepcopy(before)) == []
    assert [(row.scene, row.path, row.after) for row in compare(before, after)] == [
        ("S2", ("ids", 0), "b"), ("S2", ("ids", 1), "a"), ("S2", ("ids", 2), "c"), ("S8", (), MISSING),
    ]
    extra, = compare(after, {**after, "S9": {"status": "feasible"}})
    assert extra.scene == "S9" and extra.before is MISSING


def test_compare_flags_equal_layers_only_when_the_schedule_differs(capsys):
    before = {"S4": {"score_layers": {"meal_hits": 2, "travel_penalty": 0},
                     "days": [{"date": "2026-11-28", "activities": [{"activity_id": "a", "start": 570, "end": 610}]}],
                     "costs": {"known_total_minor": 100}}}
    after = deepcopy(before)
    after["S4"]["costs"]["known_total_minor"] = 101
    assert not any(row.equal_score_schedule for row in compare(before, after))

    after["S4"]["days"][0]["activities"][0]["start"] = 575
    differences = compare(before, after)
    assert [row.equal_score_schedule for row in differences] == [False, True]
    print_differences(differences)
    output = capsys.readouterr().out
    assert "同分不同排法\nS4 / $.days[0].activities[0].start / 570 / 575" in output

    after["S4"]["score_layers"]["travel_penalty"] = 1
    assert not any(row.equal_score_schedule for row in compare(before, after))
    for unavailable in (None, {}, {"meal_hits": None}):
        before["S4"]["score_layers"] = after["S4"]["score_layers"] = unavailable
        assert not any(row.equal_score_schedule for row in compare(before, after))
