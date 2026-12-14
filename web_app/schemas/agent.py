from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_serializer, model_validator

from .common import Evidence, Module, NonBlank, ToolError
from .location import LocationCandidate
from .nearby import NearbyResult
from .recommendation import RecommendationResult
from .route import CandidateMode, RouteEstimate, RouteOption, RouteResult
from .weather import WeatherResult


class AgentMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: NonBlank = Field(max_length=2000)


class LegRequest(BaseModel):
    leg_index: int = Field(ge=0, le=18, strict=True)
    requested_mode: CandidateMode


class AgentQuery(BaseModel):
    message: NonBlank = Field(max_length=2000)
    history: list[AgentMessage] = Field(default_factory=list, max_length=20)
    confirmed_origin: Evidence[LocationCandidate] | None = None
    confirmed_destination: Evidence[LocationCandidate] | None = None
    route_view: Literal["leg_routes"] | None = None
    confirmed_stops: list[Evidence[LocationCandidate]] | None = Field(default=None, min_length=2, max_length=20)
    leg_requests: list[LegRequest] = Field(default_factory=list, max_length=19)

    @model_validator(mode="before")
    @classmethod
    def preserve_structured_boundary(cls, data):
        if isinstance(data, dict) and ("plan_view" in data or "plan_operations" in data):
            raise ValueError("结构化行程请求须符合 V4 格式")
        return data

    @model_validator(mode="after")
    def check_legs(self):
        if self.route_view is None and (self.confirmed_stops is not None or self.leg_requests):
            raise ValueError("多路段请求需要 leg_routes 视图")
        if self.confirmed_stops is not None and (self.confirmed_origin or self.confirmed_destination):
            raise ValueError("请使用一种地点确认方式")
        count = len(self.confirmed_stops) - 1 if self.confirmed_stops else int(
            self.confirmed_origin is not None and self.confirmed_destination is not None
        )
        indexes = [item.leg_index for item in self.leg_requests]
        if len(set(indexes)) != len(indexes) or any(index >= count for index in indexes):
            raise ValueError("路线请求须对应唯一的相邻确认地点")
        return self

    @property
    def has_mock_evidence(self) -> bool:
        return any(place is not None and place.source == "mock"
                   for place in (self.confirmed_origin, self.confirmed_destination, *(self.confirmed_stops or ())))


class LegRoutes(BaseModel):
    leg_id: UUID
    requested_mode: CandidateMode
    from_confirmation_ref: str
    to_confirmation_ref: str
    route_search_id: UUID
    recommended_route_ref: str | None = None
    recommended_estimate_ref: str | None = None
    recommendation_reason: str | None = None
    route_options: list[RouteOption | RouteEstimate] = Field(default_factory=list, max_length=3)
    error: ToolError | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.recommended_estimate_ref is None:
            data.pop("recommended_estimate_ref", None)
        return data


class AgentResult(BaseModel):
    status: Literal["needs_input", "needs_confirmation", "completed"]
    message: NonBlank
    missing_fields: list[str] = Field(default_factory=list)
    candidates: list[Evidence[LocationCandidate]] = Field(default_factory=list)
    tool_modules: list[Module] = Field(default_factory=list)
    weather: Evidence[WeatherResult] | None = None
    route: Evidence[RouteResult] | None = None
    nearby: Evidence[NearbyResult] | None = None
    recommendation: Evidence[RecommendationResult] | None = None
    leg_routes: list[LegRoutes] | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.leg_routes is None:
            data.pop("leg_routes", None)
        return data

    @property
    def has_mock_evidence(self) -> bool:
        results = (*self.candidates, self.weather, self.route, self.nearby, self.recommendation)
        return any(result is not None and result.source == "mock" for result in results)
