import os

import module3_places_mcp

from weather_mcp import wgs84_to_gcj02

from ..schemas.nearby import CATEGORY_NAMES, NearbyQuery, PlaceCategory
from .base import ServiceError

_ERRORS = {
    "INVALID_INPUT": (422, "周边搜索参数不符合要求"),
    "MISSING_AMAP_KEY": (503, "周边搜索尚未配置高德 Web 服务 Key"),
    "RATE_LIMITED": (429, "高德周边搜索已达调用限制，请稍后重试"),
    "AMAP_TIMEOUT": (504, "周边搜索请求超时，请稍后重试"),
}


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _place_category(typecode: str | None) -> PlaceCategory | None:
    for code in (typecode or "").split("|"):
        # Match the specific park class before the broader attraction group.
        for category in ("park", "attraction", "dining", "mall"):
            key = module3_places_mcp.CATEGORY_TYPES[CATEGORY_NAMES[category]].rstrip("0")
            if len(code) == 6 and code.isascii() and code.isdecimal() and code.startswith(key):
                return category
    return None


def _raise_search_error(result: dict) -> None:
    code = result.get("error_code")
    status, message = _ERRORS.get(code, (502, "周边搜索服务暂不可用，请稍后重试"))
    details = {}
    wait = result.get("retry_after_seconds")
    if code == "RATE_LIMITED" and type(wait) is int and wait >= 0:
        details["retry_after_seconds"] = wait
    infocode = result.get("infocode")
    if isinstance(infocode, str) and len(infocode) == 5 and infocode.isascii() and infocode.isdecimal():
        details["infocode"] = infocode
    error = ServiceError(status, code if code in _ERRORS else "UPSTREAM_ERROR", message, details or None)
    # Private diagnostics for the dining retry policy, not part of /api/nearby.
    if code in {"AMAP_INVALID_RESPONSE", "AMAP_INVALID_JSON", "AMAP_NETWORK_ERROR", "AMAP_HTTP_ERROR"}:
        error.provider_code = code
    if code == "AMAP_HTTP_ERROR" and type(result.get("status_code")) is int:
        error.upstream_status = result["status_code"]
    raise error


class AmapNearbyProvider:
    @property
    def configured(self) -> bool:
        return bool((os.getenv("AMAP_KEY") or "").strip())

    def __call__(self, query: NearbyQuery) -> dict:
        latitude, longitude = query.center.latitude, query.center.longitude
        if query.center.coordinate_system == "WGS84":
            longitude, latitude = wgs84_to_gcj02(longitude, latitude)
        result = module3_places_mcp.search_places(
            latitude=latitude,
            longitude=longitude,
            keyword=query.keyword,
            category=CATEGORY_NAMES[query.category] if query.category else "",
            radius=query.radius_m,
            limit=query.limit,
        )
        if result.get("success") is not True:
            _raise_search_error(result)
        places = []
        for item in result["places"]:
            typecode = _text(item.get("typecode"))
            places.append({
                "name": item["name"],
                "address": _text(item.get("address")),
                "latitude": item["latitude"],
                "longitude": item["longitude"],
                "coordinate_system": "GCJ-02",
                "category": _place_category(typecode),
                "distance_m": item.get("distance_meters"),
                "type": _text(item.get("type")),
                "typecode": typecode,
            })
        return {"places": places}
