from typing import Annotated, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, FiniteFloat, model_validator

from .common import Coordinates, NonBlank

PlaceCategory = Literal["dining", "park", "attraction", "mall"]
CATEGORY_NAMES = {"dining": "餐饮", "park": "公园", "attraction": "景点", "mall": "商场"}
_CATEGORY_ALIASES = {label: code for code, label in CATEGORY_NAMES.items()}


def _normalize_category(value: object) -> object:
    if isinstance(value, str):
        return _CATEGORY_ALIASES.get(value.strip(), value.strip())
    return value


SearchCategory = Annotated[PlaceCategory, BeforeValidator(_normalize_category)]


class NearbyCenter(Coordinates):
    latitude: float = Field(ge=-90, le=90, strict=True)
    longitude: float = Field(ge=-180, le=180, strict=True)
    coordinate_system: Literal["GCJ-02", "WGS84"] = "GCJ-02"


class NearbyFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    keyword: str = Field(default="", max_length=100)
    category: SearchCategory | None = None
    radius_m: int = Field(2000, ge=1, le=5000, strict=True)
    limit: int = Field(10, ge=1, le=25, strict=True)

    @model_validator(mode="after")
    def require_search_filter(self) -> Self:
        if not self.keyword and self.category is None:
            raise ValueError("请填写关键词或选择分类")
        return self


class NearbyQuery(NearbyFilters):
    center: NearbyCenter


class NearbyFlatQuery(NearbyFilters, NearbyCenter):
    def to_query(self) -> NearbyQuery:
        coordinates = {"latitude", "longitude", "coordinate_system"}
        return NearbyQuery(
            center=NearbyCenter(**self.model_dump(include=coordinates)),
            **self.model_dump(exclude=coordinates),
        )


class NearbyPlace(Coordinates):
    name: NonBlank
    address: str | None
    category: PlaceCategory | None
    distance_m: FiniteFloat | None = Field(ge=0)
    coordinate_system: Literal["GCJ-02"]
    type: str | None
    typecode: str | None


class NearbyResult(BaseModel):
    places: list[NearbyPlace]
