from bianliang.planning.costs import INCLUDED_IN_VENDOR_MEAL, VENDOR_AVERAGE, apply_payments, keep_shared_payments, share_vendor_meals

# 店家价格是人均参考（一顿饭），同一天在同一家店连着吃的几样只收一次（用户 2026-11-29 同意）。
PER_PERSON = 6500


def activity(identity, start, end, kind="food"):
    return {"activity_id": identity, "kind": kind, "start": start, "end": end, "date": "2026-11-30"}


def food_cost(identity, known=True):
    cost = {"activity_id": identity, "item_id": "food:" + identity, "date": "2026-11-30", "category": "food",
            "unit": "person", "quantity": 3, "known": known, "amount_minor": PER_PERSON * 3 if known else None}
    if known:
        cost["price_rule_ids"] = ["price_" + identity]
    return cost


def run(rows, vendors, *, unknown=()):
    snapshot = {"activity_details": {row["activity_id"]: {"vendor_id": vendors.get(row["activity_id"])} for row in rows}}
    items = [food_cost(row["activity_id"], row["activity_id"] not in unknown) for row in rows if row["kind"] == "food"]
    share_vendor_meals(snapshot, [{"date": "2026-11-30", "activities": rows}], items)
    return {item["activity_id"]: item for item in items}


def test_consecutive_dishes_at_one_vendor_are_one_meal():
    costs = run([activity("soup", 689, 749), activity("tea", 749, 794)], {"soup": "ven_1", "tea": "ven_1"})
    assert costs["soup"]["amount_minor"] == PER_PERSON * 3 and costs["soup"]["price_basis"] == VENDOR_AVERAGE
    assert costs["tea"] == {**costs["tea"], "amount_minor": 0, "known": True, "reason": INCLUDED_IN_VENDOR_MEAL,
                            "shared_with": "soup"}
    assert "price_rule_ids" not in costs["tea"] and "price_basis" not in costs["tea"]
    assert sum(item["amount_minor"] for item in costs.values()) == PER_PERSON * 3


def test_three_dishes_in_a_row_share_one_charge_and_rest_does_not_split_them():
    rows = [activity("a", 600, 640), activity("pause", 640, 650, kind="rest"), activity("b", 650, 690), activity("c", 700, 720)]
    costs = run(rows, {"a": "ven_1", "b": "ven_1", "c": "ven_1"})
    assert [costs[key]["amount_minor"] for key in "abc"] == [PER_PERSON * 3, 0, 0]
    assert costs["c"]["shared_with"] == "a"


def test_separate_visits_and_different_vendors_are_charged_separately():
    rows = [activity("lunch", 690, 750), activity("museum", 760, 880, kind="park_visit"), activity("snack", 890, 920)]
    assert [item["amount_minor"] for item in run(rows, {"lunch": "ven_1", "snack": "ven_1"}).values()] == [PER_PERSON * 3] * 2
    late = [activity("lunch", 690, 750), activity("dinner", 1020, 1080)]
    assert [item["amount_minor"] for item in run(late, {"lunch": "ven_1", "dinner": "ven_1"}).values()] == [PER_PERSON * 3] * 2
    other = [activity("soup", 689, 749), activity("tea", 749, 794)]
    assert [item["amount_minor"] for item in run(other, {"soup": "ven_1", "tea": "ven_2"}).values()] == [PER_PERSON * 3] * 2


def test_unknown_first_price_is_not_shared():
    costs = run([activity("soup", 689, 749), activity("tea", 749, 794)], {"soup": "ven_1", "tea": "ven_1"}, unknown={"soup"})
    assert costs["soup"]["known"] is False and "price_basis" not in costs["soup"]
    assert costs["tea"]["amount_minor"] == PER_PERSON * 3 and costs["tea"]["price_basis"] == VENDOR_AVERAGE


def test_payment_on_a_later_item_covers_the_shared_meal_once():
    # 先在这家店系统补饭（没有素材编号）、紧接着吃篮子里的菜：按篮子里那一项记的付款要抵这一顿，不能只抵到记 0 的那一项。
    snapshot = {"activity_details": {"lunch": {"vendor_id": "ven_1"}, "tea": {"vendor_id": "ven_1"}}}
    rows = [activity("lunch", 689, 749), activity("tea", 749, 794)]
    fresh = [food_cost("lunch"), food_cost("tea")]
    fresh[0]["item_id"] = None
    share_vendor_meals(snapshot, [{"date": "2026-11-30", "activities": rows}], fresh)
    record = {"expense_id": "e1", "kind": "payment", "expense_revision": 1, "amount_minor": PER_PERSON * 3,
              "category": "food", "covered_dates": ["2026-11-30"], "covered_item_id": "food:tea"}
    paid = apply_payments(fresh, [record])
    assert sum(item["amount_minor"] for item in paid) == 0


def test_payment_stops_covering_the_first_item_once_the_meal_is_split():
    # 途中重排把后面那项挪到晚上单独成一顿：按它记的付款只抵它自己，不再同时抵第一项（一笔付款不抵两顿）。
    snapshot = {"activity_details": {"tea": {"vendor_id": "ven_1"}, "soup": {"vendor_id": "ven_1"}}}
    shared = [food_cost("tea"), food_cost("soup")]
    share_vendor_meals(snapshot, [{"date": "2026-11-30", "activities": [activity("tea", 689, 749), activity("soup", 749, 794)]}], shared)
    evening = food_cost("soup")
    items = keep_shared_payments([shared[0], evening])
    record = {"expense_id": "e1", "kind": "payment", "expense_revision": 1, "amount_minor": PER_PERSON * 3,
              "category": "food", "covered_dates": ["2026-11-30"], "covered_item_id": "food:soup"}
    paid = apply_payments(items, [record])
    assert sum(item["amount_minor"] for item in paid) == PER_PERSON * 3
