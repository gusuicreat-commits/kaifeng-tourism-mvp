"""Price/time alternatives derived exclusively from the same frozen trip facts."""
import logging
from time import monotonic

from bianliang.planner.contract import CostRules, PlannerInput
from bianliang.planner.money import money_solution
from bianliang.planner.solver import meal_solution
from bianliang.planner.pace_trial import insertion_schedule
from bianliang.planner.policy import POLICY, POLICY_VERSION, ranked_key
from bianliang.planning.costs import candidate_costs, planner_costs, transfer_cost
from bianliang.planning.prepare import walking_distance
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import meal_coverage, review
from bianliang.planning.tradeoff_summary import compare_meal_plans, compare_plans, pace_components, pace_note, scheduled_preferences
from bianliang.planning.transfers import TAXI_WAIT_MIN, leg_key, peak_extra_minutes, with_transfer_overrides
from bianliang.planning.weather_rules import RAIN_TAXI_MIN_M, classify_weather
from bianliang.requirements.defaults import effective_value
from bianliang.requirements.fields import budget_categories


def quoted_modes(snapshot, problem, hard_budget):
    party = snapshot["document"]["party"]["value"]
    allowed = effective_value(snapshot["document"], "transport_modes")
    rainy = {row["date"] for row in snapshot.get("weather", []) if classify_weather(row).rainy}
    included = not hard_budget or "local_transport" in budget_categories(
        (snapshot["document"]["budget"].get("value") or {}).get("categories"))
    choices = {}
    for leg in problem.transfers:
        day = leg.date or problem.day.date
        original = leg.model_dump(mode="json")
        base_cost = transfer_cost(original, party)["amount_minor"]
        options = [{**original, "peak_extra_min": leg.peak_extra_min, "full_price_minor": base_cost or 0}]
        source = leg.source_ref
        for mode, quote in (source.get("modes") or {}).items():
            if mode == leg.mode or mode not in allowed or not quote.get("source_ref") or type(quote.get("minutes")) != int or quote["minutes"] < 0:
                continue
            ref = {k: v for k, v in source.items() if k not in ("cost", "distance_m", "walking_m", "taxi_wait_min")}
            ref["snapshot_id"] = quote["source_ref"]
            if mode == "taxi":
                ref["taxi_wait_min"] = TAXI_WAIT_MIN
            meters = walking_distance(mode, ref)
            if (problem.walking_hard or day in problem.reduce_walking_dates) and meters is None:
                continue
            if str(day) in rainy and mode == "walk" and "taxi" in allowed and "taxi" in source["modes"] and (
                    meters is None or meters >= RAIN_TAXI_MIN_M):
                continue
            candidate = {**original, "mode": mode, "minutes": quote["minutes"] + ref.get("taxi_wait_min", 0),
                         "source_ref": ref, "walking_m": meters}
            candidate["peak_extra_min"] = peak_extra_minutes(mode, candidate["minutes"], ref)
            amount = transfer_cost(candidate, party)["amount_minor"]
            if amount is None or base_cost is None or amount >= base_cost:
                continue
            options.append({**candidate, "full_price_minor": amount, "known_cost_minor": amount if included else 0})
        if hard_budget or len(options) > 1:
            choices.setdefault(day, {})[leg.from_loc, leg.to_loc] = options
    return choices


def optional_tradeoffs(snapshot, problem, primary, deadline=None):
    if deadline is None:
        deadline = monotonic() + min(problem.budget.max_seconds, POLICY.max_seconds) - primary.solve_seconds
    options = {}
    for kind, compare in (("meal", find_meal), ("money", find_savings)):
        if problem.policy_version != POLICY_VERSION or deadline - monotonic() <= 0.1:
            break
        try:
            if found := compare(snapshot, problem, primary, deadline):
                options[kind] = found
        except Exception:
            logging.getLogger(__name__).exception("Candidate comparison failed for %s", kind)
    return options


def pace_notes(snapshot, problem, primary, deadline):
    omitted = sorted((row for row in problem.interests if row.priority == 'want' and
                      primary.interest_reasons.get(row.item_id, {}).get('reason') == 'pace_cost_exceeded'),
                     key=lambda row: ranked_key(row, problem.play_eat_focus))
    if not omitted or deadline - monotonic() <= 0.1:
        return {}
    before = candidate_days(snapshot, primary.schedule)
    windows = {str(day.date): day.model_dump(mode='json') for day in problem.trip_days}
    baseline = pace_components(windows, before)
    notes = {}
    for item in omitted:
        if baseline is None or deadline - monotonic() <= 0.1:
            break
        try:
            trial = insertion_schedule(problem, primary.schedule, item.item_id, min(deadline, monotonic() + 1.0))
            if trial is None or monotonic() >= deadline or not review(snapshot, trial)['confirmable']:
                continue
            after = pace_components(windows, candidate_days(snapshot, trial))
            text = pace_note(baseline, after)
            if text and monotonic() < deadline:
                notes[item.item_id] = text
        except Exception:
            logging.getLogger(__name__).exception('Pace comparison failed for %s', item.item_id)
    return notes


def candidate_comparisons(snapshot, problem, primary, deadline):
    options = optional_tradeoffs(snapshot, problem, primary, deadline)
    notes = {}
    variants = {'default': (primary, []), **{kind: option[:2] for kind, option in options.items()}}
    for kind, (result, overrides) in variants.items():
        if problem.policy_version != POLICY_VERSION or deadline - monotonic() <= 0.1:
            break
        if any(reason.get('reason') == 'pace_cost_exceeded' for reason in result.interest_reasons.values()):
            try:
                frozen = with_transfer_overrides(snapshot, overrides)
                variant = PlannerInput.model_validate(frozen['planner_input']) if overrides else problem
                notes[kind] = pace_notes(frozen, variant, result, deadline)
            except Exception:
                logging.getLogger(__name__).exception('Pace comparison unavailable for %s', kind)
    return options, notes


def find_meal(snapshot, problem, primary, deadline):
    if not problem.meal_needs or not any(row.name == 'stated_preferences' and row.value for row in primary.stage_report):
        return None
    hits, _ = scheduled_preferences(problem, primary.schedule)
    hit_days = {row.date for row in hits.values()}
    if not hit_days:
        return None
    before = {row['need_id'] for row in meal_coverage(snapshot, primary.schedule) if row['satisfied']}
    if not any(need.date in hit_days and need.need_id not in before for need in problem.meal_needs):
        return None
    remaining = deadline - monotonic()
    if remaining <= 0.1:
        return None
    alternative = meal_solution(problem, primary, budget_seconds=remaining)
    if alternative.status != 'feasible':
        return None
    after = {row['need_id'] for row in meal_coverage(snapshot, alternative.schedule) if row['satisfied']}
    if len(after) <= len(before):
        return None
    checked = review(snapshot, alternative.schedule)
    if not checked['confirmable']:
        return None
    return alternative, [], checked, compare_meal_plans(snapshot, problem, hits, alternative, before, after)


def find_savings(snapshot, problem, primary, deadline):
    days = candidate_days(snapshot, primary.schedule)
    costs = candidate_costs(snapshot, days)
    if costs["known_total_minor"] < 2000:
        return None
    hard = problem.cost_rules is not None and problem.cost_rules.remaining_minor is not None
    full_rules = None
    if hard:
        document = snapshot["document"]
        full_snapshot = {**snapshot, "document": {**document, "budget": {**document["budget"], "strength": "soft"}},
                         "transfers": [dict(row) for row in snapshot["transfers"]]}
        full_rules = CostRules.model_validate(planner_costs(full_snapshot))
    choices = quoted_modes(snapshot, problem, hard)
    remaining = deadline - monotonic()
    if remaining <= 0.1:
        return None
    found = money_solution(problem, primary, choices, full_rules, budget_seconds=remaining)
    if not found:
        return None
    alternative, selected = found
    overrides = [{k: v for k, v in choices[day][pair][index].items()
                  if k != "full_price_minor" and not (k == "peak_extra_min" and v == 0)}
                 for (day, pair), index in selected.items()]
    alternate_snapshot = with_transfer_overrides(snapshot, overrides)
    money_days = candidate_days(alternate_snapshot, alternative.schedule)
    used = {leg_key(leg["estimate"]) for day in money_days for leg in day["transfers"] if leg["estimate"]}
    overrides = [leg for leg in overrides if leg_key(leg) in used]
    alternate_snapshot = with_transfer_overrides(snapshot, overrides)
    checked = review(alternate_snapshot, alternative.schedule)
    if not checked["confirmable"]:
        return None
    summary = compare_plans(snapshot, days, costs, money_days, candidate_costs(alternate_snapshot, money_days))
    if not summary:
        return None
    return alternative, overrides, checked, summary
