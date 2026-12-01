from bianliang.arrange.feasibility import Feasibility, as_endpoint
from bianliang.requirements.errors import RequirementError
from bianliang.time_words import DURATION_MINUTES

EVENING = 17 * 60


class Recommendations:
    def __init__(self, starters, document, day, rows, provider, excluded, bookings):
        self.starters = starters
        self.items = {item.item_id: item for starter in starters for item in starter.items}
        self.areas = {item.item_id: starter.area for starter in reversed(starters) for item in starter.items}
        self.checker = Feasibility(rows, document, day, provider, bookings)
        self.catalog = rows["catalog"]
        self.excluded = excluded

    def resolve(self, starter, replacements):
        original = {item.item_id for item in starter.items}
        if replacements.keys() - original:
            raise RequirementError(422, "invalid_arrange_replacement")
        items = [self.items.get(replacements.get(item.item_id, item.item_id)) for item in starter.items]
        if any(new is None or new.group != old.group for old, new in zip(starter.items, items)) or len({item.item_id for item in items}) != len(items):
            raise RequirementError(422, "invalid_arrange_replacement")
        return items

    def window_class(self):
        minutes = self.checker.end - self.checker.start
        return 0 if minutes <= DURATION_MINUTES["2h"] else 1 if minutes <= DURATION_MINUTES["half_day"] else 2

    def rank(self, starter, inputs):
        preferred = self.window_class()
        size = ("2h", "half_day", "day").index(starter.duration_class)
        period = "evening" if self.checker.start >= EVENING else "daytime"
        local = len({self.areas[item.item_id] for item in starter.items}) == 1
        return (starter.time_of_day not in ("any", period), inputs.focus != "none" and inputs.focus not in starter.tags,
                preferred == 0 and not local, abs(size - preferred))

    def offer(self, starter, items):
        # 组合按自己的时长分类推荐：全天的组合不硬塞进半天，半天的不塞进两小时（硬塞会挤掉正餐或休息）。
        if ("2h", "half_day", "day").index(starter.duration_class) > self.window_class():
            return None, "set_longer_than_window"
        # 同理按自己标注的时段：白天的组合不进 17 点后开始的时段（会挤掉晚饭），晚上的组合不进 17 点前就结束的时段。
        if ((starter.time_of_day == "daytime" and self.checker.start >= EVENING)
                or (starter.time_of_day == "evening" and self.checker.end <= EVENING)):
            return None, "set_outside_time_of_day"
        if any(item.item_id in self.excluded for item in items):
            return None, "excluded_interest"
        fit, reason = self.checker.check(items)
        if not fit:
            return None, reason
        swapped = items != starter.items
        reason = "已按你换选的地点重新核对整组时间。" if swapped else starter.reason
        rows = [{**item.model_dump(), "title": self.catalog[item.item_id]["title"],
                 "source": "assistant_recommended", "reason": reason} for item in items]
        return {"set_id": starter.set_id, "title": "、".join(row["title"] for row in rows) if swapped else starter.title,
                "items": rows, "reason": reason, "first_point": as_endpoint(fit.first),
                "finish_by": f"{fit.finish_minute // 60:02d}:{fit.finish_minute % 60:02d}"}, None

    def choose(self, inputs):
        if inputs.replacements and not inputs.set_id:
            raise RequirementError(422, "arrange_set_required")
        skipped = set() if inputs.set_id else set(inputs.skip_sets)
        candidates = [starter for starter in self.starters if (not inputs.set_id or starter.set_id == inputs.set_id)
                      and starter.set_id not in skipped]
        if inputs.set_id and not candidates:
            raise RequirementError(422, "unknown_arrange_set")
        rejected = {}
        for starter in sorted(candidates, key=lambda row: self.rank(row, inputs)):
            offer, reason = self.offer(starter, self.resolve(starter, inputs.replacements))
            if offer:
                return offer, rejected
            rejected[starter.set_id] = reason
        if inputs.replacements:
            for starter in sorted(self.starters, key=lambda row: self.rank(row, inputs)):
                if starter.set_id in rejected or any(item.item_id in inputs.replacements for item in starter.items):
                    continue
                offer, reason = self.offer(starter, starter.items)
                if offer:
                    return offer, rejected
                rejected[starter.set_id] = reason
        return None, rejected

    def alternatives(self, inputs, offer, target):
        if not offer or target not in {item["item_id"] for item in offer["items"]}:
            raise RequirementError(422, "not_in_arrange_recommendation")
        starter = next(starter for starter in self.starters if starter.set_id == offer["set_id"])
        applied = inputs.replacements if inputs.set_id == starter.set_id else {}
        selected = self.resolve(starter, applied)
        index = next(index for index, item in enumerate(selected) if item.item_id == target)
        original = starter.items[index].item_id
        result = []
        for candidate in self.items.values():
            if candidate.group != selected[index].group or candidate in selected:
                continue
            items = selected.copy()
            items[index] = candidate
            changed, _ = self.offer(starter, items)
            if changed:
                replacements = {**applied, original: candidate.item_id}
                if candidate.item_id == original:
                    replacements.pop(original)
                result.append({**changed["items"][index], "set_id": starter.set_id, "replacements": replacements,
                               "finish_by": changed["finish_by"]})
                if len(result) == 5:
                    break
        return result
