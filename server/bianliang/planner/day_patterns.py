"""Day-route labels for flat, fixed-duration tours with separate meal windows."""

from dataclasses import dataclass
from time import monotonic

import numpy as np

from .meals import covers_meal_window, overlapping_meals
from .traffic import PEAK_END, PEAK_START, peak_extra

# 按分钟查出发时刻允许的上限，批量取各路段的 min(E, 上限)。
PEAK_ROOM = np.array([peak_extra(PEAK_END - PEAK_START, minute) for minute in range(1441)])


class PatternLimit(Exception):
    pass


@dataclass(frozen=True)
class Stop:
    activity: str
    item: int
    slot: int
    system: bool
    vendor: int
    location: int
    first: int
    last: int
    duration: int
    price: int


@dataclass
class DayRoutes:
    rows: list[Stop]
    minutes: np.ndarray
    prices: np.ndarray
    opening: int
    closing: int
    origin: int
    destination: int
    windows: list[tuple[int, int]]
    modes: list[tuple[np.ndarray, np.ndarray, np.ndarray]]


def prepare_day(problem, day, bits, mode_choices=None):
    rows = [row for row in problem.activities if (row.date or problem.day.date) == day.date]
    transfers = [row for row in problem.transfers if (row.date or problem.day.date) == day.date]
    locations = sorted({day.start.loc_id, day.end.loc_id, *(row.loc_id for row in rows)})
    indices = {name: index for index, name in enumerate(locations)}
    minutes = np.full((len(locations), len(locations)), 100_000, dtype=np.int64)
    prices = np.zeros_like(minutes)
    extras = np.zeros_like(minutes)
    for row in transfers:
        if row.from_loc in indices and row.to_loc in indices:
            if row.known_cost_minor > 10**7:
                return None
            edge = indices[row.from_loc], indices[row.to_loc]
            minutes[edge], prices[edge] = min(row.minutes, 1441), row.known_cost_minor
            extras[edge] = min(row.peak_extra_min, PEAK_END - PEAK_START)
    np.fill_diagonal(minutes, 0)
    np.fill_diagonal(prices, 0)
    np.fill_diagonal(extras, 0)
    needs = {need.need_id: need for need in problem.meal_needs if need.date == day.date}
    if any(need.required for need in needs.values()) or any(overlapping_meals(list(needs.values()))):
        return None
    vendors = {name: index + 1 for index, name in enumerate(sorted({row.dining.vendor_id for row in rows if row.dining}))}
    slots = {}
    stops = []
    for row in rows:
        system = row.kind == 'meal'
        if (row.parent_activity_id or row.entry_only or not row.optional or row.policy_penalties or row.kind == 'session'
                or len(row.satisfies_meals) > 1 or (row.origin == 'system') != system
                or len(row.satisfies_items) != (0 if system else 1) or (row.meal_pick and not system)):
            return None
        item = 0 if system else bits.get(row.satisfies_items[0])
        if item is None:
            return None
        duration = max(row.park_empty_min or 0, row.duration_min) if row.kind == 'park_visit' else row.duration_min
        first = max(day.window_start, row.earliest_start)
        last = min(day.window_end, row.latest_end) - duration
        if row.fixed_start is not None:
            first, last = max(first, row.fixed_start), min(last, row.fixed_end - duration, row.fixed_start)
        if row.last_entry is not None:
            last = min(last, row.last_entry)
        need = needs.get(row.satisfies_meals[0]) if row.satisfies_meals else None
        if system:
            if not need or duration < need.stay_min:
                continue
            first, last = max(first, need.window_start), min(last, need.window_end - duration)
        if first > last:
            continue
        if need and not all(covers_meal_window(need, first, last + duration, duration=duration)):
            return None
        slot = slots.setdefault(need.need_id, 1 << len(slots)) if need else 0
        price = row.cost.amount_minor or 0
        if rules := problem.cost_rules:
            options = rules.activity_options[row.activity_id]
            if not options or any(option.ticket or option.covers or option.reuse_only for option in options):
                return None
            price = min(option.known_minor for option in options)
        stops.append(Stop(row.activity_id, item, slot, system, vendors[row.dining.vendor_id] if row.dining else 0,
                          indices[row.loc_id], first, last, duration, price))
    ordered = sorted(slots, key=lambda identity: needs[identity].window_start)
    windows = [(slots[key], needs[key].window_end - needs[key].stay_min) for key in ordered]
    if not 1 <= len(windows) <= 2:
        return None
    if len(ordered) == 2:
        early = needs[ordered[0]]
        if early.window_end - early.window_start >= 2 * early.stay_min:
            return None
    modes = [(minutes, prices, extras)]
    for pair, options in (mode_choices or {}).items():
        if pair[0] not in indices or pair[1] not in indices:
            continue
        edge = indices[pair[0]], indices[pair[1]]
        for index, option in enumerate(options):
            if option["known_cost_minor"] > 10**7:
                return None
            if len(modes) == index:
                modes.append((np.full_like(minutes, 100_000), np.zeros_like(prices), np.zeros_like(extras)))
            modes[index][0][edge] = min(option["minutes"], 1441)
            modes[index][1][edge] = option["known_cost_minor"]
            modes[index][2][edge] = min(option.get("peak_extra_min", 0), PEAK_END - PEAK_START)
    return DayRoutes(stops, minutes, prices, day.window_start, day.window_end, indices[day.start.loc_id],
                     indices[day.end.loc_id], windows, modes)


def nondominated(keys, ends, costs):
    """Earlier arrival and no higher additive cost dominates every common suffix."""
    order = np.lexsort((costs, ends, keys))
    ordered = costs[order]
    starts = np.r_[True, np.diff(keys[order]) != 0]
    # Offset each new group below the previous group's entire score range.
    ranks = ordered - np.cumsum(starts) * (int(ordered.max() - ordered.min()) + 1)
    best = np.minimum.accumulate(ranks)
    return order[np.r_[True, best[1:] < best[:-1]]]


def extend_labels(day, labels, stop, index, *, first_stop, final, route_weight, price_weight, vendor_base, mode_index):
    # Additive form of scoring.py Stages.cost, with the return leg added in record_completions.
    mask, covered, used_system, previous, end, reduced, vendor = labels.T[:7]
    minutes, prices, extras = day.modes[mode_index]
    travel = minutes[previous, stop.location]
    arrival = end + travel + np.minimum(extras[previous, stop.location], PEAK_ROOM[end])
    start = np.maximum(arrival, stop.first)
    valid = ((mask & stop.item) == 0) & (start <= stop.last)
    if stop.slot:
        valid &= ((covered if stop.system else used_system) & stop.slot) == 0
    # Only pursue the zero-repeat bound of scoring.py Stages.meal_objectives on the final pass.
    if final and stop.slot and stop.slot != day.windows[0][0] and stop.vendor:
        valid &= vendor != stop.vendor
    next_covered = covered | stop.slot
    finish = start + stop.duration
    for slot, latest in day.windows:
        valid &= ((next_covered & slot) != 0) | (finish <= latest)
    parents = np.flatnonzero(valid)
    if not len(parents):
        return None
    masks = mask[parents] | stop.item
    slots = next_covered[parents]
    systems = used_system[parents] | (stop.slot if stop.system else 0)
    vendors = vendor[parents]
    if final and stop.slot == day.windows[0][0]:
        vendors = np.full(len(parents), stop.vendor)
    ends = finish[parents]
    waiting = start[parents] - arrival[parents] if first_stop else 0
    costs = reduced[parents] + (travel[parents] - stop.duration + waiting) * route_weight
    if final:
        costs += (prices[previous[parents], stop.location] + stop.price) * price_weight
    keys = ((masks * 4 + slots) * 4 + systems) * vendor_base + vendors
    keep = nondominated(keys, ends, costs)
    return np.column_stack((masks[keep], slots[keep], systems[keep], np.full(len(keep), stop.location),
                            ends[keep], costs[keep], vendors[keep], parents[keep], np.full(len(keep), index),
                            np.full(len(keep), mode_index)))


def record_completions(results, day, labels, depth, all_slots, route_weight, price_weight, final, mode_index):
    masks, slots, _, locations, ends, costs = labels.T[:6]
    minutes, prices, extras = day.modes[mode_index]
    back = minutes[locations, day.destination]
    arrival = ends + back + np.minimum(extras[locations, day.destination], PEAK_ROOM[ends])
    complete = np.flatnonzero((slots == all_slots) & (arrival <= day.closing))
    if not len(complete):
        return
    totals = costs[complete] + (ends[complete] - day.opening + 2 * back[complete]) * route_weight
    if final:
        totals += prices[locations[complete], day.destination] * price_weight
    order = np.lexsort((totals, masks[complete]))
    for offset in order[np.r_[True, np.diff(masks[complete][order]) != 0]]:
        position = int(complete[offset])
        key, total = int(masks[position]), int(totals[offset])
        if key not in results or total < results[key][0]:
            results[key] = total, depth, position, mode_index


def day_table(day, deadline, *, required=None, meal_items=0, spare=None, money_first=False):
    final = required is not None
    stops = [row for row in day.rows if not final or (not row.system and row.item & required)]
    all_slots = sum(slot for slot, _ in day.windows)
    item_bits = max((row.item.bit_length() for row in stops), default=0)
    vendor_base = 1 + max((row.vendor for row in stops), default=0)
    # Mirrors scoring.py Stages.finish: route cost first, then the additive subset of known_cost.
    money_base = 1 + (2 + item_bits + len(day.windows)) * (
        int(day.prices.max()) + max((row.price for row in stops), default=0)) if final else 1
    if money_base > 10**9:
        raise PatternLimit
    # 2 × (travel + idle) bounds the daily route score in its unscaled units.
    route_weight = 1 if money_first else money_base
    price_weight = 2 * (day.closing - day.opening) + 1 if money_first else 1
    layers = []
    labels = np.array([[0, 0, 0, day.origin, day.opening, 0, 0, -1, -1, 0]], dtype=np.int64)
    results = {}
    for depth in range(1, item_bits + len(day.windows) + 1):
        next_groups = []
        next_size = 0
        for index, stop in enumerate(stops):
            if monotonic() >= deadline or next_size > 120_000:
                raise PatternLimit
            if final and spare == 0 and not stop.slot and stop.item & meal_items:
                continue
            groups = [group for mode_index in range(len(day.modes)) if (group := extend_labels(
                day, labels, stop, index, first_stop=depth == 1, final=final, route_weight=route_weight,
                price_weight=price_weight, vendor_base=vendor_base, mode_index=mode_index)) is not None]
            if groups:
                group = groups[0]
                if len(groups) > 1:
                    group = np.concatenate(groups)
                    masks, slots, systems, _, ends, costs, vendors = group.T[:7]
                    keys = ((masks * 4 + slots) * 4 + systems) * vendor_base + vendors
                    group = group[nondominated(keys, ends, costs)]
                next_groups.append(group)
                next_size += len(group)
        if not next_groups:
            break
        labels = np.concatenate(next_groups)
        if final:
            layers.append(labels)
        for mode_index in range(len(day.modes)):
            record_completions(results, day, labels, depth, all_slots, route_weight, price_weight, final, mode_index)
    table = {}
    for key, (total, depth, position, back_mode) in results.items():
        path = []
        if final:
            for layer in reversed(layers[:depth]):
                label = layer[position]
                stop = stops[label[8]]
                step = (stop.activity, int(label[4]) - stop.duration)
                if money_first:
                    step += (int(label[9]), back_mode if not path else 0)
                path.append(step)
                position = label[7]
        if money_first:
            price, route = divmod(total, price_weight)
            table[key] = (price, route * 50, tuple(reversed(path)))
        else:
            route, price = divmod(total, route_weight)
            table[key] = (route * 50, price, tuple(reversed(path)))
    return table


def join_days(tables):
    previous = {0: (0, 0, ())}
    for table in tables:
        joined = {}
        for first, (route, price, path) in previous.items():
            for second, (extra, charge, suffix) in table.items():
                if first & second:
                    continue
                mask = first | second
                candidate = route + extra, price + charge, path + suffix
                if mask not in joined or candidate < joined[mask]:
                    joined[mask] = candidate
        previous = joined
    return previous
