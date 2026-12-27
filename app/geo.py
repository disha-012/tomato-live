from math import asin, cos, radians, sin, sqrt

from app.config import settings


def metres(a_lat, a_lng, b_lat, b_lng) -> float:
    d_lat, d_lng = radians(b_lat - a_lat), radians(b_lng - a_lng)
    h = sin(d_lat / 2) ** 2 + cos(radians(a_lat)) * cos(radians(b_lat)) * sin(d_lng / 2) ** 2
    return 12742000 * asin(sqrt(h))


def seconds(a_lat, a_lng, b_lat, b_lng) -> float:
    return metres(a_lat, a_lng, b_lat, b_lng) / settings.RIDER_AVG_SPEED_MS
