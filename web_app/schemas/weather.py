from datetime import date
from typing import Annotated, Literal, Self

from pydantic import BaseModel, FiniteFloat, Field, field_validator, model_validator

from .common import Coordinates, ProviderData


class WeatherRequest(BaseModel):
    latitude: float
    longitude: float
    date: str
    start_hour: int = Field(8, ge=0, le=23)
    end_hour: int = Field(20, ge=0, le=23)
    coordinate_system: Literal["GCJ-02", "WGS84"] = "GCJ-02"


class WeatherQuery(Coordinates):
    date: date
    start_hour: int = Field(8, ge=0, le=23)
    end_hour: int = Field(20, ge=0, le=23)

    @field_validator("date", mode="before")
    @classmethod
    def iso_date(cls, value):
        if isinstance(value, date):
            return value
        if not isinstance(value, str):
            raise ValueError("日期必须使用 YYYY-MM-DD 格式")
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("日期必须使用 YYYY-MM-DD 格式")
        return parsed

    @model_validator(mode="after")
    def check_hours(self) -> Self:
        if self.end_hour < self.start_hour:
            raise ValueError("结束小时不能早于开始小时")
        return self


class WeatherHour(ProviderData):
    time: str
    temperature: FiniteFloat
    humidity: float = Field(ge=0, le=100)
    precipitation: FiniteFloat = Field(ge=0)
    precipitation_probability: float = Field(ge=0, le=100)
    wind_speed: FiniteFloat = Field(ge=0)


class DataQuality(ProviderData):
    complete: bool


class WeatherSummary(ProviderData):
    data_quality: DataQuality


class WeatherResult(Coordinates, ProviderData):
    date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    timezone: str
    weather: list[WeatherHour] = Field(min_length=1)
    summary: WeatherSummary
