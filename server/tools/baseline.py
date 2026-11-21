import argparse
import json
from dataclasses import dataclass
from pathlib import Path


MISSING = object()
TIMING_FIELDS = ("activity_id", "start", "end", "parent_activity_id")


@dataclass(frozen=True)
class Difference:
    scene: str
    path: tuple[str | int, ...]
    before: object
    after: object
    equal_score_schedule: bool


def field_changes(before, after, path=()):
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            yield from field_changes(before.get(key, MISSING), after.get(key, MISSING), (*path, key))
    elif isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            yield from field_changes(before[index] if index < len(before) else MISSING,
                                     after[index] if index < len(after) else MISSING, (*path, index))
    elif type(before) is not type(after) or before != after:
        yield path, before, after


def schedule(record):
    return [(day.get("date"), [tuple(row.get(field) for field in TIMING_FIELDS) for row in day.get("activities", [])],
             day.get("transfers")) for day in record.get("days", [])]


def equal_score_schedule(before, after):
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    scores = before.get("score_layers")
    return (isinstance(scores, dict) and bool(scores) and all(type(value) in (int, float) for value in scores.values())
            and not any(field_changes(scores, after.get("score_layers")))
            and any(field_changes(schedule(before), schedule(after))))


def is_schedule_path(path):
    if len(path) < 3 or path[0] != "days":
        return False
    if path[2] == "activities":
        return len(path) < 5 or path[4] in TIMING_FIELDS
    return path[2] in ("date", "transfers")


def compare(before, after):
    differences = []
    for scene in sorted(before.keys() | after.keys(), key=lambda name: (len(name), name)):
        left, right = before.get(scene, MISSING), after.get(scene, MISSING)
        same_score = equal_score_schedule(left, right)
        for path, old, new in field_changes(left, right):
            differences.append(Difference(scene, path, old, new, same_score and is_schedule_path(path)))
    return differences


def format_path(path):
    parts = ["$"]
    for part in path:
        if isinstance(part, str) and part.isidentifier():
            parts.append(f".{part}")
        else:
            parts.append(f"[{json.dumps(part, ensure_ascii=False)}]")
    return "".join(parts)


def format_value(value):
    return "<缺少>" if value is MISSING else json.dumps(value, ensure_ascii=False, sort_keys=True)


def print_differences(differences):
    for same_score, heading in ((False, "字段差异"), (True, "同分不同排法")):
        rows = [row for row in differences if row.equal_score_schedule == same_score]
        if rows:
            print(heading)
        for row in rows:
            print(f"{row.scene} / {format_path(row.path)} / {format_value(row.before)} / {format_value(row.after)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="记录和比对离线规划基准")
    parser.add_argument("action", choices=("record", "compare"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--only", help="逗号分隔的场景编号，例如 S4,S8")
    args = parser.parse_args(argv)

    from tools.baseline_scenarios import SCENARIOS, run_scenarios

    requested = {name.strip() for name in args.only.split(",")} if args.only is not None else set(SCENARIOS)
    if invalid := requested - SCENARIOS.keys():
        parser.error(f"未知场景编号 {'、'.join(sorted(invalid))}")
    if args.action == "compare":
        before = json.loads(args.path.read_text(encoding="utf-8"))
        if args.only is not None:
            before = {scene: record for scene, record in before.items() if scene in requested}
    else:
        args.path.parent.mkdir(parents=True, exist_ok=True)

    results = run_scenarios([scene for scene in SCENARIOS if scene in requested])
    if args.action == "record":
        args.path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已记录 {len(results)} 个场景至 {args.path}")
        return 0

    differences = compare(before, results)
    if differences:
        print_differences(differences)
        return 1
    print(f"{len(results)} 个场景逐项一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
