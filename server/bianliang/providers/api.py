from datetime import date as CalendarDate, time as ClockTime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from bianliang.content.models import Place
from bianliang.db import get_session
from bianliang.providers.coordinates import place_point
from bianliang.providers.schemas import Mode, ProviderResult
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore
from bianliang.workspace.api import OwnerRef
from bianliang.workspace.service import get_trip

router = APIRouter(prefix="/api/v2/providers", tags=["providers"])
trip_router = APIRouter(prefix="/api/v2/trips/{trip_id}/providers", tags=["providers"])
DatabaseSession = Annotated[Session, Depends(get_session)]


def get_providers(request: Request, session: DatabaseSession):
    with ProviderService(SnapshotStore(session=session, trip_id=request.path_params.get('trip_id'))) as service:
        yield service


Providers = Annotated[ProviderService, Depends(get_providers)]
PlaceId = Annotated[str, Query(min_length=1)]


def trip_amap(trip_id: UUID, owner: OwnerRef, service: Providers, session: DatabaseSession):
    get_trip(session, trip_id, owner, lock=True)
    return service.amap


@trip_router.get('/poi', response_model=ProviderResult)
def private_poi(keywords: Annotated[str, Query(min_length=1, max_length=200)], session: DatabaseSession, amap=Depends(trip_amap)):
    if not keywords.strip():
        raise HTTPException(422, 'keywords_required')
    result = amap.amap_poi_search(keywords)
    session.commit()
    return result


@trip_router.get('/regeo', response_model=ProviderResult)
def private_regeo(lon: Annotated[float, Query(ge=-180, le=180)], lat: Annotated[float, Query(ge=-90, le=90)],
                  session: DatabaseSession, amap=Depends(trip_amap)):
    result = amap.regeo(lon, lat)
    session.commit()
    return result


@router.get("/route", response_model=ProviderResult)
def route(from_place_id: PlaceId, to_place_id: PlaceId, mode: Mode, date: CalendarDate,
          time: ClockTime, service: Providers, session: DatabaseSession):
    origin, destination = (session.get(Place, identity) for identity in (from_place_id, to_place_id))
    # Both ends are catalog places: the record is shared and keeps no asker's date or time.
    result = service.amap.route(place_point(origin), place_point(destination), mode, date, time, public=True)
    session.commit()
    return result


@router.get("/poi", response_model=ProviderResult)
def poi(keywords: Annotated[str, Query(min_length=1, max_length=200)], service: Providers, session: DatabaseSession):
    if not keywords.strip():
        raise HTTPException(status_code=422, detail="keywords_required")
    result = service.amap.amap_poi_search(keywords, persist=False)
    session.commit()
    return result


@router.get("/regeo", response_model=ProviderResult)
def regeo(lon: Annotated[float, Query(ge=-180, le=180)], lat: Annotated[float, Query(ge=-90, le=90)],
          service: Providers, session: DatabaseSession):
    result = service.amap.regeo(lon, lat, persist=False)
    session.commit()
    return result


@router.get("/weather", response_model=ProviderResult)
def weather(place_id: PlaceId, date: CalendarDate, service: Providers, session: DatabaseSession):
    place = session.get(Place, place_id)
    point = place_point(place)
    result = service.qweather.qweather_daily(*point, date) if point else service.qweather.coordinate_gap(place_id, date, persist=place is not None)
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
