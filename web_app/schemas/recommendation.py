from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from .common import Evidence, NonBlank
from .route import RouteResult
from .weather import WeatherResult


class RecommendationQuery(BaseModel):
    purpose: NonBlank = Field(max_length=200)
    weather: Evidence[WeatherResult] | None = None
    route: Evidence[RouteResult] | None = None

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        if self.weather is None and self.route is None:
            raise ValueError("请提供天气或路线数据")
        return self

    @property
    def has_mock_evidence(self) -> bool:
        return any(input_data is not None and input_data.source == "mock"
                   for input_data in (self.weather, self.route))


class RecommendationResult(BaseModel):
    suitability: Literal["suitable", "caution", "avoid", "unknown"]
    risks: list[str]
    suggestions: list[str]
    precautions: list[str]
    selected_route_index: int | None = Field(default=None, ge=0)
