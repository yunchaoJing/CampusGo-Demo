from pydantic import BaseModel, Field

from .common import Coordinates, NonBlank, ProviderData


class SearchRequest(BaseModel):
    keyword: str = Field(min_length=1, max_length=100)
    city: str = "深圳"


class LocationQuery(SearchRequest):
    keyword: NonBlank = Field(max_length=100)
    city: NonBlank = Field(default="深圳", max_length=40)


class LocationCandidate(Coordinates, ProviderData):
    name: NonBlank
    address: str = ""
    type: str = ""
    wgs84_latitude: float | None = Field(default=None, ge=-90, le=90)
    wgs84_longitude: float | None = Field(default=None, ge=-180, le=180)


class LocationResult(ProviderData):
    exact_match: list[LocationCandidate]
    fuzzy_match: list[LocationCandidate]
    requires_confirmation: bool
