from math import atan2, cos, isfinite, pi, radians, sin, sqrt


def wgs84_to_gcj02(lon: float, lat: float) -> tuple[float, float]:
    if not (72.004 <= lon <= 137.8347 and 0.8293 <= lat <= 55.8271):
        return lon, lat
    x, y = lon - 105, lat - 35
    delta_lat = -100 + 2*x + 3*y + 0.2*y*y + 0.1*x*y + 0.2*sqrt(abs(x))
    delta_lon = 300 + x + 2*y + 0.1*x*x + 0.1*x*y + 0.1*sqrt(abs(x))
    common = (20*sin(6*x*pi) + 20*sin(2*x*pi)) * 2/3
    delta_lat += common + (20*sin(y*pi) + 40*sin(y*pi/3))*2/3 + (160*sin(y*pi/12) + 320*sin(y*pi/30))*2/3
    delta_lon += common + (20*sin(x*pi) + 40*sin(x*pi/3))*2/3 + (150*sin(x*pi/12) + 300*sin(x*pi/30))*2/3
    rad_lat = radians(lat)
    magic = 1 - 0.00669342162296594323 * sin(rad_lat)**2
    delta_lat *= 180 / ((6378245 * (1 - 0.00669342162296594323)) / (magic * sqrt(magic)) * pi)
    delta_lon *= 180 / (6378245 / sqrt(magic) * cos(rad_lat) * pi)
    return lon + delta_lon, lat + delta_lat


def gcj02_point(lon, lat, coordinate_system) -> tuple[float, float] | None:
    coordinate_system = coordinate_system.strip().lower() if isinstance(coordinate_system, str) else None
    if lon is None or lat is None or coordinate_system not in ("gcj02", "wgs84"):
        return None
    lon, lat = float(lon), float(lat)
    if not isfinite(lon) or not isfinite(lat) or not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return None
    return wgs84_to_gcj02(lon, lat) if coordinate_system == "wgs84" else (lon, lat)


def place_point(place):
    if place is None:
        return None
    return gcj02_point(place.longitude, place.latitude, place.coordinate_system)


def distance_m(first, second):
    lon1, lat1, lon2, lat2 = map(radians, (*first, *second))
    a = sin((lat2-lat1)/2)**2 + cos(lat1)*cos(lat2)*sin((lon2-lon1)/2)**2
    return 6371008.8 * 2 * atan2(sqrt(a), sqrt(max(0, 1-a)))
