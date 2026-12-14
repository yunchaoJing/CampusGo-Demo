from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from ..schemas.common import Coordinates, Evidence, NonBlank
from ..schemas.location import LocationQuery
from ..schemas.nearby import NearbyFilters, NearbyQuery
from ..schemas.recommendation import RecommendationQuery
from ..schemas.route import RouteQuery, RouteResult, TravelMode
from ..schemas.weather import WeatherQuery, WeatherResult
from .tool_errors import MockEvidence, ReferenceNotFound

Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Hour = Annotated[int, Field(ge=0, le=23)]
ARGUMENT_CONFIG = ConfigDict(extra="forbid", strict=True)


@dataclass(frozen=True)
class ToolContext:
    """Trusted, request-scoped references supplied by the calling orchestrator."""

    places: Mapping[str, Coordinates] = field(default_factory=dict)
    weather_evidence: Mapping[str, Evidence[WeatherResult]] = field(default_factory=dict)
    route_evidence: Mapping[str, Evidence[RouteResult]] = field(default_factory=dict)

    def resolve_place(self, reference: str) -> Coordinates:
        if reference not in self.places:
            raise ReferenceNotFound
        return self.places[reference]

    @staticmethod
    def resolve_evidence(entries, reference):
        if reference is None:
            return None
        if reference not in entries:
            raise ReferenceNotFound
        evidence = entries[reference]
        if evidence.source != "real":
            raise MockEvidence
        return evidence


class ToolArguments(BaseModel):
    model_config = ARGUMENT_CONFIG

    def to_query(self, context: ToolContext) -> BaseModel:
        raise NotImplementedError


class SearchLocationArgs(LocationQuery, ToolArguments):
    def to_query(self, context: ToolContext) -> LocationQuery:
        return LocationQuery.model_validate(self.model_dump())


class GetWeatherArgs(ToolArguments):
    place_ref: Reference
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    start_hour: Hour
    end_hour: Hour

    @field_validator("date")
    @classmethod
    def check_date(cls, value: str) -> str:
        return date.fromisoformat(value).isoformat()

    @model_validator(mode="after")
    def check_period(self) -> Self:
        if self.end_hour < self.start_hour:
            raise ValueError("结束小时不能早于开始小时")
        return self

    def to_query(self, context: ToolContext) -> WeatherQuery:
        return WeatherQuery(
            **context.resolve_place(self.place_ref).model_dump(),
            date=self.date, start_hour=self.start_hour, end_hour=self.end_hour,
        )


class SearchPlacesArgs(NearbyFilters, ToolArguments):
    center_ref: Reference

    def to_query(self, context: ToolContext) -> NearbyQuery:
        return NearbyQuery(
            center=context.resolve_place(self.center_ref).model_dump(),
            **self.model_dump(exclude={"center_ref"}),
        )


class RoutePlanningArgs(ToolArguments):
    origin_ref: Reference
    destination_ref: Reference
    mode: TravelMode
    city: NonBlank = Field(default="深圳", max_length=40)

    def to_query(self, context: ToolContext) -> RouteQuery:
        return RouteQuery(
            origin=context.resolve_place(self.origin_ref),
            destination=context.resolve_place(self.destination_ref),
            mode=self.mode, city=self.city,
        )


class AssessRiskArgs(ToolArguments):
    purpose: NonBlank = Field(max_length=200)
    weather_evidence_id: Reference | None = None
    route_evidence_id: Reference | None = None

    @model_validator(mode="after")
    def require_evidence(self) -> Self:
        if self.weather_evidence_id is None and self.route_evidence_id is None:
            raise ValueError("至少需要一份天气或路线证据")
        return self

    def to_query(self, context: ToolContext) -> RecommendationQuery:
        return RecommendationQuery(
            purpose=self.purpose,
            weather=context.resolve_evidence(context.weather_evidence, self.weather_evidence_id),
            route=context.resolve_evidence(context.route_evidence, self.route_evidence_id),
        )
