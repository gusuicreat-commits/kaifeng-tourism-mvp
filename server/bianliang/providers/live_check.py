"""Run explicitly with real credentials supplied through the environment."""

import argparse
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from bianliang.content.models import Place
from bianliang.db import SessionLocal
from bianliang.providers.coordinates import place_point
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore


def print_result(result):
    data = result.data
    if result.capability == "route" and data:
        numbers = " ".join(f"{mode}={row['minutes']}min/{row['distance_m']}m" for mode, row in data["modes"].items())
    elif result.capability in ("hotel_search", "poi_search") and data:
        numbers = f"count={len(data['hotels'] if isinstance(data, dict) else data)}"
    else:
        numbers = "-"
    if result.capability == "weather_daily" and data:
        values = []
        for name in ("temp_min", "temp_max"):
            try:
                values.append(f"{name}={float(data[name]):g}")
            except (TypeError, ValueError, OverflowError):
                values.append(f"{name}=unknown")
        numbers = " ".join(values)
    reason = result.error.code if result.error else None
    if reason is None and isinstance(data, dict):
        reason = data.get("reason")
    print(result.provider, result.capability, result.status, str(result.from_cache).lower(), numbers, reason or "-")


def run_checks(service, origin, destination, *, today: date, skip_hotels=False):
    for mode in ("walk", "transit"):
        if not service.amap.key:
            print("amap route not_configured false - not_configured")
        else:
            print_result(service.amap.route(origin, destination, mode, today, time(9)))
    print_result(service.amap.amap_poi_search("开封北站"))
    if not service.qweather.configured:
        print("qweather weather_daily not_configured false - not_configured")
    elif origin:
        print_result(service.qweather.qweather_daily(*origin, today))
    else:
        print_result(service.qweather.coordinate_gap("清明上河园", today))
    if not skip_hotels:
        print_result(service.flyai.flyai_hotel_search(today + timedelta(days=1), today + timedelta(days=2), 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-hotels", action="store_true")
    args = parser.parse_args()
    with SessionLocal() as session:
        places = {name: session.scalar(select(Place).where(Place.name == name).order_by(Place.place_id).limit(1))
                  for name in ("清明上河园", "开封府")}
        origin, destination = (place_point(places[name]) for name in ("清明上河园", "开封府"))
    with ProviderService(SnapshotStore(SessionLocal)) as service:
        run_checks(service, origin, destination, today=datetime.now(ZoneInfo("Asia/Shanghai")).date(), skip_hotels=args.skip_hotels)


if __name__ == "__main__":
    main()
