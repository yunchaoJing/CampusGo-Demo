import os

from pydantic import ValidationError

from route_planner import RouteError, plan_cycling_estimate, plan_route
from weather_mcp import wgs84_to_gcj02

from ..schemas.common import Coordinates
from ..schemas.route import RouteEstimate, RouteOption, RouteQuery, RouteResult, RouteStep, Segment, TransitSegment
from .base import ServiceError

_ERROR_STATUS = {
    "MISSING_API_KEY": (503, "MISSING_AMAP_KEY", "路线服务尚未配置高德 Web 服务 Key"),
    "UNSUPPORTED_MODE": (501, "UNSUPPORTED_TRANSPORT_MODE", "目前路线服务仅支持步行和公交"),
    "INVALID_COORDINATE": (422, "INVALID_COORDINATES", "路线坐标无效"),
    "MISSING_CITY": (422, "INVALID_INPUT", "公交查询需要起点城市"),
    "INVALID_CITY": (422, "INVALID_INPUT", "公交城市无效"),
    "NO_ROUTE": (404, "NO_ROUTE", "没有查到可用路线"),
    "RATE_LIMITED": (429, "RATE_LIMITED", "高德路线查询已达调用限制"),
    "HTTP_TIMEOUT": (504, "AMAP_TIMEOUT", "高德路线查询超时"),
    "JSON_PARSE_ERROR": (502, "INVALID_PROVIDER_RESPONSE", "高德路线响应无法解析"),
    "INVALID_PROVIDER_RESPONSE": (502, "INVALID_PROVIDER_RESPONSE", "高德路线响应缺少有效数据"),
}


def _amap_coordinates(point: Coordinates) -> tuple[float, float]:
    longitude, latitude = point.longitude, point.latitude
    if point.coordinate_system == "WGS84":
        longitude, latitude = wgs84_to_gcj02(longitude, latitude)
    return latitude, longitude


def _extend_geometry(geometry: list[Coordinates], polyline: str) -> None:
    if not isinstance(polyline, str) or not polyline.strip():
        raise ValueError("Missing route polyline")
    for position in polyline.split(";"):
        longitude, latitude = map(float, position.split(","))
        point = Coordinates(longitude=longitude, latitude=latitude, coordinate_system="GCJ-02")
        if not geometry or geometry[-1] != point:
            geometry.append(point)


def _transit_steps(segments):
    for segment in segments:
        if segment["unsupported_parts"] or (not segment["walking"] and not segment["buslines"]):
            raise ValueError("Incomplete transit segment")
        walking = segment["walking"]
        if walking and (walking["distance_m"] != 0 or walking["duration_s"] != 0 or walking["steps"]):
            # Amap gives geometry for the detailed walking steps of a transfer.
            yield walking["instruction"] or "步行换乘", walking, [part["polyline"] for part in walking["steps"]]
        if segment["buslines"]:
            line = segment["buslines"][0]
            yield line["name"], line, [line["polyline"]]


def _route_option(result: dict, mode: str) -> RouteOption:
    geometry: list[Coordinates] = []
    steps: list[RouteStep] = []
    sections = (
        ((step["instruction"], step, [step["polyline"]]) for step in result["steps"])
        if mode == "walking" else _transit_steps(result["segments"])
    )
    for instruction, section, polylines in sections:
        if not polylines:
            raise ValueError("Missing route geometry for step")
        steps.append(RouteStep(instruction=instruction, distance_m=section["distance_m"],
                               duration_s=section["duration_s"]))
        for polyline in polylines:
            _extend_geometry(geometry, polyline)
    return RouteOption(distance_m=result["distance_m"], duration_s=result["duration_s"], steps=steps,
                       geometry=geometry, coordinate_system="GCJ-02", cost_cny=result.get("cost_cny"))


_LINE_MODES = {
    "普通公交线路": "bus", "公交线路": "bus", "普通公交": "bus", "地铁线路": "subway", "地铁": "subway",
}


def _option_with_segments(result: dict, mode: str) -> RouteOption:
    if mode == "walking":
        option = _route_option(result, mode)
        segments = [Segment(mode="walking", distance_m=option.distance_m, duration_s=option.duration_s,
                            geometry=option.geometry, start_location=option.geometry[0],
                            end_location=option.geometry[-1])]
        return RouteOption.model_validate({**option.model_dump(), "segments": segments, "requested_mode": mode,
                                           "estimate_only": False, "walking_distance_m": option.distance_m})

    geometry = []
    segments = []
    steps = []
    rides = []
    for instruction, section, polylines in _transit_steps(result["segments"]):
        points = []
        for polyline in polylines:
            _extend_geometry(points, polyline)
        if len(points) < 2:
            raise ValueError("Missing segment geometry")
        transit = None
        segment_mode = "walking"
        if "polyline" in section:
            segment_mode = _LINE_MODES.get(section["type"])
            if segment_mode is None:
                raise ValueError("Unrecognized transit line")
            transit = TransitSegment(
                line_name=section["name"], line_type=section["type"],
                departure_stop=section["departure_stop"] or None, arrival_stop=section["arrival_stop"] or None,
            )
            rides.append(section["id"] or section["name"])
        segments.append(Segment(
            mode=segment_mode, distance_m=section["distance_m"], duration_s=section["duration_s"],
            geometry=points, start_location=points[0], end_location=points[-1], transit=transit,
        ))
        # Keep the pre-existing step projection for Page Chat cards.
        steps.append(RouteStep(instruction=instruction, distance_m=section["distance_m"],
                               duration_s=section["duration_s"],
                               transit=transit and transit.model_dump(exclude={"line_name", "transfer_info"})))
        geometry.extend(points[1:] if geometry and geometry[-1] == points[0] else points)
    transfers = None if any(previous == following for previous, following in zip(rides, rides[1:])) else max(0, len(rides) - 1)
    walking = result["walking_distance_m"]
    if walking is None:
        walking = sum(segment.distance_m for segment in segments if segment.mode == "walking")
    return RouteOption(
        distance_m=result["distance_m"], duration_s=result["duration_s"], steps=steps, geometry=geometry,
        coordinate_system="GCJ-02", cost_cny=result["cost_cny"], segments=segments, estimate_only=False,
        requested_mode="transit", transfer_count=transfers, walking_distance_m=walking,
    )


def _candidate_order(option: RouteOption):
    return (option.duration_s, option.transfer_count if option.transfer_count is not None else float("inf"),
            option.walking_distance_m if option.walking_distance_m is not None else float("inf"), option.distance_m)


def _service_error(exc: RouteError) -> ServiceError:
    status, code, message = _ERROR_STATUS.get(exc.code, (502, "UPSTREAM_ERROR", "高德路线服务暂不可用"))
    return ServiceError(status, code, message, exc.detail)


class AmapRouteProvider:
    @property
    def configured(self) -> bool:
        return bool((os.getenv("AMAP_KEY") or "").strip())

    def __call__(self, query: RouteQuery, /) -> RouteResult:
        try:
            origin = _amap_coordinates(query.origin)
            destination = _amap_coordinates(query.destination)
            result = plan_route(
                *origin, *destination, mode=query.mode, city=query.city,
                validate_transit=lambda candidate: _route_option(candidate, "transit"),
            )
            return RouteResult(mode=query.mode, routes=[_route_option(result, query.mode)])
        except RouteError as exc:
            # The planner already limits details to a numeric infocode or retry interval.
            raise _service_error(exc) from None
        except (ValidationError, AttributeError, KeyError, TypeError, ValueError, OverflowError):
            raise ServiceError(502, "INVALID_PROVIDER_RESPONSE", "高德路线响应缺少有效步骤、轨迹或指标") from None

    def candidates(self, origin: Coordinates, destination: Coordinates, mode: str, city: str):
        points = (*_amap_coordinates(origin), *_amap_coordinates(destination))
        try:
            if mode == "cycling":
                return [RouteEstimate.model_validate(plan_cycling_estimate(*points))]
            if mode == "walking":
                return [_option_with_segments(plan_route(*points, mode=mode), mode)]
            options = []

            def collect(candidate):
                options.append(_option_with_segments(candidate, "transit"))

            plan_route(*points, mode=mode, city=city, validate_transit=collect, collect_transit=True)
            return sorted(options, key=_candidate_order)[:3]
        except RouteError as exc:
            raise _service_error(exc) from None
        except (ValidationError, AttributeError, KeyError, TypeError, ValueError, OverflowError):
            raise ServiceError(502, "INVALID_PROVIDER_RESPONSE", "高德路线响应缺少有效步骤、轨迹或指标") from None
