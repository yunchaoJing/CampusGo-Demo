from typing import Literal, Self

from pydantic import BaseModel, Field, FiniteFloat, field_validator, model_serializer, model_validator

from .common import CoordinateSystem, Coordinates, NonBlank

TravelMode = Literal["walking", "transit", "driving"]
PlanningMode = Literal[TravelMode, "cycling"]
CandidateMode = Literal["walking", "transit", "cycling"]
SegmentMode = Literal["walking", "cycling", "bus", "subway"]


class RouteQuery(BaseModel):
    origin: Coordinates
    destination: Coordinates
    mode: TravelMode = "walking"
    city: NonBlank = Field(default="深圳", max_length=40)

    @field_validator("origin", "destination", mode="before")
    @classmethod
    def numeric_coordinates(cls, value):
        if isinstance(value, dict) and any(isinstance(value.get(field), bool) for field in ("latitude", "longitude")):
            raise ValueError("经纬度必须是数字")
        return value


class RouteStep(BaseModel):
    instruction: NonBlank
    distance_m: FiniteFloat = Field(ge=0)
    duration_s: int = Field(ge=0)
    transit: "TransitStep | None" = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.transit is None:
            data.pop("transit", None)
        return data


class TransitStep(BaseModel):
    line_type: NonBlank | None = None
    departure_stop: NonBlank | None = None
    arrival_stop: NonBlank | None = None


class TransferInfo(BaseModel):
    instruction: NonBlank


class TransitSegment(TransitStep):
    line_name: NonBlank | None = None
    transfer_info: TransferInfo | None = None


class Segment(BaseModel):
    mode: SegmentMode
    distance_m: FiniteFloat = Field(ge=0)
    duration_s: int = Field(ge=0)
    geometry: list[Coordinates] = Field(min_length=2)
    start_location: Coordinates
    end_location: Coordinates
    transit: TransitSegment | None = None

    @model_validator(mode="after")
    def check_segment(self) -> Self:
        if self.start_location != self.geometry[0] or self.end_location != self.geometry[-1]:
            raise ValueError("分段端点必须与轨迹一致")
        if self.transit is not None and self.mode not in ("bus", "subway"):
            raise ValueError("仅公交和地铁分段可包含线路信息")
        return self


class RouteOption(BaseModel):
    distance_m: FiniteFloat = Field(ge=0)
    duration_s: int = Field(ge=0)
    steps: list[RouteStep] = Field(min_length=1)
    geometry: list[Coordinates] = Field(min_length=2)
    coordinate_system: CoordinateSystem
    cost_cny: FiniteFloat | None = Field(default=None, ge=0)
    segments: list[Segment] | None = Field(default=None, min_length=1)
    requested_mode: CandidateMode | None = None
    route_ref: str | None = None
    estimate_only: Literal[False] | None = None
    walking_distance_m: FiniteFloat | None = Field(default=None, ge=0)
    transfer_count: int | None = Field(default=None, ge=0)

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        for field in ("segments", "requested_mode", "route_ref", "estimate_only"):
            if getattr(self, field) is None:
                data.pop(field, None)
        if self.segments is None:
            for field in ("walking_distance_m", "transfer_count"):
                if getattr(self, field) is None:
                    data.pop(field, None)
        return data

    @model_validator(mode="after")
    def check_geometry(self) -> Self:
        if any(point.coordinate_system != self.coordinate_system for point in self.geometry) or any(
            point.coordinate_system != self.coordinate_system
            for segment in self.segments or () for point in segment.geometry
        ):
            raise ValueError("路线点与整条路线的坐标系必须一致")
        if self.estimate_only is False and (self.segments is None or self.requested_mode is None):
            raise ValueError("完整候选需要交通方式与分段")
        return self


class RouteEstimate(BaseModel):
    estimate_only: Literal[True] = True
    requested_mode: Literal["cycling"] = "cycling"
    duration_s: int = Field(ge=0)
    distance_m: FiniteFloat | None = Field(default=None, ge=0)
    estimate_ref: str | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.estimate_ref is None:
            data.pop("estimate_ref", None)
        return data


class RouteResult(BaseModel):
    mode: TravelMode
    routes: list[RouteOption] = Field(min_length=1)
