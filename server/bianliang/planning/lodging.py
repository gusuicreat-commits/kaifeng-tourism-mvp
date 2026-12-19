from copy import deepcopy
from datetime import timedelta
from statistics import median

from bianliang.expenses.calculation import calculate
from bianliang.planning.costs import active_payments
from bianliang.planning.prepare import value
from bianliang.providers.coordinates import distance_m, gcj02_point
from bianliang.providers.flyai import COORDINATE_BASIS, DISPLAY_REFERENCE, booking_url, planning_location
from bianliang.requirements.fields import budget_categories


NEAREST_HOTELS = 3
ALTERNATIVE_COUNT = 3
URBAN_LONGITUDE = (114.20, 114.45)
URBAN_LATITUDE = (34.73, 34.88)
LODGING_MESSAGE = "暂时查不到合适的酒店，请自己选择或填写已订酒店"
LODGING_MESSAGES = {
    "hotel_night_in_past": "该晚已过，无法查询在售酒店，可选择“我已订好”",
    "hotel_no_quote": "飞猪暂时没有可用的参考价，你可以自己选酒店或填写已订酒店",
    "hotel_no_usable_location": "查到价格的酒店还缺位置资料，暂时排不进行程。你可以自己选酒店或填写已订酒店",
    "hotel_over_budget": "按当前价格估算，查询到的酒店超出住宿可用预算，请自己选择或填写已订酒店",
    "hotel_night_paid": "这晚已记过住宿付款，系统不另挑酒店，请选择或填写已订的那家",
}


def point(location):
    return gcj02_point(location.get("lon"), location.get("lat"), location.get("coordinate_system"))


def urban_point(location):
    location = point(location)
    if location and URBAN_LONGITUDE[0] <= location[0] <= URBAN_LONGITUDE[1] and URBAN_LATITUDE[0] <= location[1] <= URBAN_LATITUDE[1]:
        return location
    return None


def hotel_options(result, night):
    if result.status != "ok":
        reason = {"not_configured": "hotel_not_configured", "empty": "hotel_no_quote",
                  "out_of_range": "hotel_night_in_past"}.get(result.status, "hotel_query_failed")
        return [], reason
    data = result.data
    quotes = [hotel for hotel in data.get("hotels", [])
              if type(hotel.get("price_minor")) is int and hotel["price_minor"] >= 0]
    if not quotes:
        return [], "hotel_no_quote"
    options = []
    for hotel in quotes:
        location = planning_location(hotel.get("location") or {})
        if not urban_point(location):
            continue
        quote = {"amount_minor": hotel["price_minor"], "unit": "room_night", "known": True}
        if hotel.get("price_basis", data.get("price_basis")) != "room_night":
            quote["price_basis"] = DISPLAY_REFERENCE
        coordinate_basis = {"coordinate_basis": COORDINATE_BASIS} if location["coordinate_system"] == "gcj02" else {}
        options.append({
            "night_date": str(night), "kind": "hotel_candidate", "hotel_id": hotel["hotel_id"],
            "place": {"place_id": None, "label": hotel["name"], "address": hotel.get("address"), **location},
            "quote": quote, **coordinate_basis,
            "provider_snapshot_id": str(result.snapshot_id), "quoted_at": result.fetched_at.isoformat(),
            "booking_url": booking_url(hotel.get("booking_url")), "rating": hotel.get("rating"), "stars": hotel.get("stars"),
            "booked": False, "booking": "not_booked",
        })
    return options, None if options else "hotel_no_usable_location"


def missing_nights(dates, existing):
    # 改条件时选中的日期可以不连续，住宿必须能同时衔接两侧的日子。
    return [night for night, following in zip(dates, dates[1:])
            if following == night + timedelta(days=1) and str(night) not in existing]


def search_missing(dates, document, lodging, hotels, before_query):
    existing = {row["night_date"] for row in lodging.get("overnights", [])}
    options, failures = {}, {}
    for night in missing_nights(dates, existing):
        party = value(document, "party")
        adults = (party.get("breakdown") or {}).get("adult") or party["size"]
        before_query()
        result = hotels.flyai_hotel_search(night, night + timedelta(days=1), adults)
        rows, reason = hotel_options(result, night)
        if reason:
            failures[str(night)] = {"lodging_reason": reason, "provider_status": result.status,
                                    "provider_snapshot_id": str(result.snapshot_id),
                                    "message": LODGING_MESSAGES.get(reason, LODGING_MESSAGE)}
        else:
            options[str(night)] = rows
    return options, failures


def anchor(day, *, first):
    rows = [row for row in day["activities"] if row.get("parent_activity_id") is None
            and row["kind"] not in ("rest", "unknown")]
    for row in rows if first else reversed(rows):
        location = point(row.get("place") or {})
        if location:
            return location
    return point(day["start" if first else "end"] or {})


def amount(option):
    return option["quote"]["amount_minor"]


def rank_hotels(options, anchors, available):
    def preference(option):
        distance = sum(distance_m(point(option["place"]), location) for location in anchors if location is not None)
        return (round(distance), -(option["rating"] or 0), -(option["stars"] or 0), option["hotel_id"])

    ranked = sorted((option for option in options if available is None or amount(option) <= available), key=preference)
    if not ranked or available is not None:
        return ranked
    nearby = ranked[:NEAREST_HOTELS]
    middle = median(amount(option) for option in nearby)
    selected = min(nearby, key=lambda option: (abs(amount(option) - middle), preference(option)))
    return [selected, *(option for option in ranked if option is not selected)]


def recommend(options, days, document, expenses, costs, *, exact=True):
    # exact=False：试排没排出来，费用里缺了景点门票等必付项，超预算时不报具体差额。
    budget = calculate(document, expenses["records"], costs)
    remaining = budget["remaining_minor"] if "lodging" in budget_categories(budget["included_categories"]) else None
    if remaining is not None:
        remaining -= budget["estimated_pending"]["known_total_minor"]
    nights = list(options)
    recommendations, failures = [], {}
    boundaries = {today["date"]: (anchor(today, first=False), anchor(tomorrow, first=True))
                  for today, tomorrow in zip(days, days[1:])}
    # 按入住日期记过住宿付款的晚上，游客多半已订好酒店：不另挑，请游客选或填已订的那家（付款已从剩余预算里扣掉）。
    paid = {str(day) for payment in active_payments(expenses["records"])
            if payment.net_minor > 0 and payment.effective.category == "lodging"
            for day in payment.effective.covered_dates or []}
    for night in nights:
        if night in paid:
            failures[night] = {"lodging_reason": "hotel_night_paid", "message": LODGING_MESSAGES["hotel_night_paid"],
                               "provider_snapshot_id": options[night][0]["provider_snapshot_id"]}
    nights = [night for night in nights if night not in paid]
    for index, night in enumerate(nights):
        reserved = sum(min(map(amount, options[later])) for later in nights[index + 1:])
        available = None if remaining is None else remaining - reserved
        ranked = rank_hotels(options[night], boundaries[night], available)
        if not ranked:
            failures[night] = {"lodging_reason": "hotel_over_budget", "message": LODGING_MESSAGES["hotel_over_budget"],
                               "provider_snapshot_id": options[night][0]["provider_snapshot_id"]}
            if exact:
                cheapest = min(map(amount, options[night]))
                shortfall_yuan = (cheapest - available + 99) // 100
                failures[night].update(
                    message=(f"按当前价格估算，查到的酒店最便宜每晚 ¥{(cheapest + 99) // 100}，预算还差约 ¥{shortfall_yuan}。"
                             "可以提高预算，或自己选择、填写已订酒店"),
                    cheapest_minor=cheapest, shortfall_minor=shortfall_yuan * 100)
            continue
        selected = {**ranked[0], "selection": "system_recommended", "alternatives": ranked[1:1 + ALTERNATIVE_COUNT]}
        recommendations.append(selected)
        if remaining is not None:
            remaining -= amount(selected)
    if remaining is not None:
        for selected in recommendations:
            selected["alternatives"] = [option for option in selected["alternatives"]
                                        if amount(option) <= amount(selected) + remaining]
    return recommendations, failures


def planned_stay(choice):
    if choice["booked"]:
        selection, booking = "selected", "user_booked"
    else:
        selection, booking = choice.get("selection", "selected"), "not_booked"
    return {**deepcopy(choice), **{key: choice["provenance"][key] for key in ("quoted_at", "booking_url", "coordinate_basis")
                                 if key in choice.get("provenance", {})}, "selection": selection, "booking": booking}
