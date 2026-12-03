"""对话回归题库打分：读 live_check --dump-dir 的诊断文件，按 dialog_regression.yaml 的 expect 判定，按类别出通过率。

timing 要求本轮 applied 中同一条 interest 回执的 timing 包含所有指定键值。
notes 要求本轮实际记下的同行情况（traveler_note_added 回执）恰好是这个条数（总纲 v1.6 H 类细则）。
用法：python -m bianliang.assistant.dialog_regression DUMP_DIR [--cases 题库] [--compare 另一个 DUMP_DIR]
"""
import argparse
from collections import defaultdict
from datetime import date, timedelta
import json
from pathlib import Path
import re

import yaml

CASES = Path(__file__).with_name("dialog_regression.yaml")
CATEGORIES = {"A": "问资料", "B": "说条件", "T": "时段词", "C": "兴趣", "D": "要求安排", "E": "途中调整",
              "F": "感受反馈", "G": "闲聊身份", "M": "一句多意", "J": "方案微调", "H": "同行情况"}
_CASE_DATE = re.compile(r"\{(?:today\+(?P<offset>\d+)|next_week:(?P<weekday>[1-7]))\}")


def _case_date(match, today):
    offset = int(match["offset"]) if match["offset"] else 6 - today.weekday() + int(match["weekday"])
    return str(today + timedelta(days=offset))


def resolve_case_dates(value, today):
    if isinstance(value, str):
        return _CASE_DATE.sub(lambda match: _case_date(match, today), value)
    if isinstance(value, list):
        return [resolve_case_dates(entry, today) for entry in value]
    if isinstance(value, dict):
        return {resolve_case_dates(key, today): resolve_case_dates(entry, today) for key, entry in value.items()}
    return value


def check_arrange_card(cards, expect, case_today):
    found = []
    card = cards[0] if cards else {}
    actual = card.get("inputs") or {}
    inputs = dict(expect.get("card_inputs") or {})
    unconfirmed = expect.get("date_unconfirmed")
    expected_date = inputs.get("date", "")
    if isinstance(expected_date, str) and (expected_date == "{this_saturday}" or _CASE_DATE.search(expected_date)):
        if not case_today:
            return ["运行记录缺少用例当天日期，无法判定卡片日期"]
        today = date.fromisoformat(case_today)
        if expected_date == "{this_saturday}":
            offset = 5 - today.weekday()
            if offset >= 0:
                inputs["date"] = str(today + timedelta(days=offset))
            else:
                inputs.pop("date")
                unconfirmed = "这周六"
        else:
            inputs = resolve_case_dates(inputs, today)
    for key, value in inputs.items():
        if not cards or actual.get(key) != value:
            found.append(f"卡片 {key} 应为 {value}，实际 {actual.get(key) if cards else '无卡'}")
    if unconfirmed is not None and ("date_unconfirmed" not in card
                                    or (unconfirmed is not True and card["date_unconfirmed"] != unconfirmed)
                                    or "date" in actual):
        found.append(f"卡片日期应留空并标记 date_unconfirmed={unconfirmed!r}")
    return found


def last_rounds(directory):
    rounds = {}
    for path in Path(directory).glob("*.json"):
        row = json.loads(path.read_text(encoding="utf-8"))
        name = row["case_name"]
        if name not in rounds or row["round"] > rounds[name]["round"]:
            rounds[name] = row
    return rounds


def problems(row, expect):
    if row is None:
        return ["没有运行记录"]
    if row["stop_reason"] != "final":
        return [f"未正常结束：{row['stop_reason']}"]
    found = []
    result = row.get("agent_result") or {}
    applied = row.get("applied") or []
    saved = {item["field"] for item in applied if item["kind"] == "requirement"}
    asked = {field for item in row.get("questions") or [] if item.get("status") == "open" for field in item["fields"]}
    cards = [item for item in applied if item["kind"] == "arrange_card"]
    interests = [item for item in applied if item["kind"] == "interest"]
    tools = [call.get("name") for call in row.get("tool_calls") or []]
    text = " ".join([row.get("display_text") or "", *[line.get("text", "") for line in row.get("outcome_lines") or []]])

    if "notes" in expect:
        added = [item for item in applied if item["kind"] == "traveler_note_added"]
        if len(added) != expect["notes"]:
            found.append(f"同行情况应记 {expect['notes']} 条，实际 {len(added)} 条 {[item.get('note_text') for item in added]}")
    if (rule := expect.get("tools")) == "none" and tools:
        found.append(f"不该查资料却查了 {tools}")
    elif rule == "some" and not tools:
        found.append("该查资料却没查")
    elif isinstance(rule, list) and set(rule) & set(tools):
        found.append(f"不该调用 {sorted(set(rule) & set(tools))}")
    if "card" in expect and bool(cards) != expect["card"]:
        found.append("该弹「帮我安排」卡却没弹" if expect["card"] else "不该弹「帮我安排」卡")
    found.extend(check_arrange_card(cards, expect, row.get("case_today")))
    for field in expect.get("saved", []):
        if field not in saved:
            found.append(f"没保存 {field}")
    for field in expect.get("not_saved", []):
        if (field == "*" and saved) or field in saved:
            found.append(f"不该保存 {sorted(saved) if field == '*' else field}")
    for field in expect.get("asked", []):
        if field not in asked:
            found.append(f"没追问 {field}")
    if (fields := expect.get("asked_any")) and not set(fields) & asked:
        found.append(f"没追问 {fields} 中任一项")
    budget_cards = [item.get("card") or {} for item in row.get("questions") or [] if item.get("fields") == ["budget"]]
    for part in expect.get("budget_not_asked", []):
        if any(part in (card.get("missing_parts") or []) for card in budget_cards):
            found.append(f"预算卡不该问 {part}")
    if strength := expect.get("budget_strength"):
        said = [change.get("strength") for change in result.get("requirement_changes") or [] if change.get("field") == "budget"]
        if not said or any((value == "hard") != (strength == "hard") for value in said):
            found.append(f"预算强度应为 {strength}，模型给的是 {said}")
    for field in expect.get("saved_or_asked", []):
        if field not in saved and field not in asked:
            found.append(f"{field} 既没保存也没追问")
    if expect.get("planning") and not (result.get("planning_request") or result.get("arrange_request")):
        found.append("没发起规划")
    if expect.get("replan") and not result.get("replan_request"):
        found.append("没输出途中调整")
    if expect.get("queued") and not any(item.get("job_id") for item in applied if item["kind"] in ("job", "adjustment")):
        found.append("微调后没有规划任务")
    if expect.get("no_replan") and result.get("replan_request"):
        found.append("没有正式行程却输出了途中调整")
    action = expect.get("interest")
    hits = [item for item in interests if action is None or item.get("action") == action]
    if action:
        if not hits:
            found.append(f"兴趣没有 {action}")
        elif (priority := expect.get("priority")) and not any(item.get("priority") == priority for item in hits):
            found.append(f"兴趣优先级不是 {priority}")
    if (timing := expect.get("timing")) and not any(
            timing.items() <= (item.get("timing") or {}).items() for item in hits):
        found.append(f"没有兴趣回执包含时段 {timing}")
    if (basis := expect.get("basis")) and (result.get("answer") or {}).get("basis") != basis:
        found.append(f"回答依据应为 {basis}")
    if (terms := expect.get("text_has")) and not any(term in text for term in terms):
        found.append(f"回复里没有 {terms}")
    return found


def score(directory, cases):
    rounds = last_rounds(directory)
    return {case["name"]: problems(rounds.get(case["name"]), case.get("expect") or {}) for case in cases}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump_dir")
    parser.add_argument("--cases", default=str(CASES))
    parser.add_argument("--compare", help="基线 dump 目录，按类对比通过率")
    args = parser.parse_args()
    cases = yaml.safe_load(Path(args.cases).read_text(encoding="utf-8"))["cases"]
    current = score(args.dump_dir, cases)
    baseline = score(args.compare, cases) if args.compare else None
    by_cat = defaultdict(lambda: [0, 0, 0])
    for case in cases:
        name, cat = case["name"], case["cat"]
        by_cat[cat][0] += 1
        by_cat[cat][1] += not current[name]
        if baseline is not None:
            by_cat[cat][2] += not baseline[name]
        mark = "通过" if not current[name] else "失败"
        before = "" if baseline is None else ("（基线通过）" if not baseline[name] else "（基线失败）")
        print(f"{mark}{before} {name}：{'；'.join(current[name]) or '—'}")
    print()
    for cat, (total, passed, base) in by_cat.items():
        tail = "" if baseline is None else f"  基线 {base}/{total}"
        print(f"{cat} {CATEGORIES.get(cat, cat)}：{passed}/{total}{tail}")
    passed = sum(not value for value in current.values())
    tail = "" if baseline is None else f"  基线 {sum(not value for value in baseline.values())}/{len(cases)}"
    print(f"合计：{passed}/{len(cases)}{tail}")


if __name__ == "__main__":
    main()
