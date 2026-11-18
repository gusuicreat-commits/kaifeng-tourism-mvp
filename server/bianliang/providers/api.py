from datetime import date as CalendarDate, time as ClockTime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from bianliang.content.models import Place
from bianliang.db import get_session
from bianliang.providers.coordinates import place_point
from bianliang.providers.schemas import Mode, ProviderResult
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore

router = APIRouter(prefix="/api/v2/providers", tags=["providers"])
DatabaseSession = Annotated[Session, Depends(get_session)]


def get_providers(session: DatabaseSession):
    with ProviderService(SnapshotStore(session=session)) as service:
        yield service


Providers = Annotated[ProviderService, Depends(get_providers)]
PlaceId = Annotated[str, Query(min_length=1)]


@router.get("/route", response_model=ProviderResult)
def route(from_place_id: PlaceId, to_place_id: PlaceId, mode: Mode, date: CalendarDate,
          time: ClockTime, service: Providers, session: DatabaseSession):
    origin, destination = (session.get(Place, identity) for identity in (from_place_id, to_place_id))
    result = service.amap.route(place_point(origin), place_point(destination), mode, date, time)
    session.commit()
    return result


@router.get("/poi", response_model=ProviderResult)
def poi(keywords: Annotated[str, Query(min_length=1, max_length=200)], service: Providers, session: DatabaseSession):
    if not keywords.strip():
        raise HTTPException(status_code=422, detail="keywords_required")
    result = service.amap.amap_poi_search(keywords)
    session.commit()
    return result


@router.get("/regeo", response_model=ProviderResult)
def regeo(lon: Annotated[float, Query(ge=-180, le=180)], lat: Annotated[float, Query(ge=-90, le=90)],
          service: Providers, session: DatabaseSession):
    result = service.amap.regeo(lon, lat)
    session.commit()
    return result


@router.get("/weather", response_model=ProviderResult)
def weather(place_id: PlaceId, date: CalendarDate, service: Providers, session: DatabaseSession):
    point = place_point(session.get(Place, place_id))
    result = service.qweather.qweather_daily(*point, date) if point else service.qweather.coordinate_gap(place_id, date)
    session.commit()
    return result


@router.get("/hotels", response_model=ProviderResult)
def hotels(check_in: CalendarDate, check_out: CalendarDate, adults: Annotated[int, Query(ge=1, le=20)],
           service: Providers, session: DatabaseSession,
           max_price: Annotated[Decimal | None, Query(gt=0, max_digits=10, decimal_places=2)] = None):
    if check_out <= check_in:
        raise HTTPException(status_code=422, detail="check_out_must_follow_check_in")
    result = service.flyai.flyai_hotel_search(check_in, check_out, adults, max_price)
    session.commit()
    return result
