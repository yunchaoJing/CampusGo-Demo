from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Module = Literal["location", "weather", "route", "nearby", "recommendation", "agent"]
Source = Literal["real", "mock"]
Capability = Literal["ready", "mock", "unavailable", "not_implemented"]
CoordinateSystem = Literal["GCJ-02", "WGS84"]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
T = TypeVar("T")


class Coordinates(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    coordinate_system: CoordinateSystem


class ProviderData(BaseModel):
    """Preserve supplementary fields emitted by the existing MCP tools."""

    model_config = ConfigDict(extra="allow")


class Evidence(BaseModel, Generic[T]):
    source: Source
    data: T


class ResponseMeta(BaseModel):
    source: Source
    module: Module


class ErrorMeta(BaseModel):
    source: Literal["none"] = "none"
    module: Module


class ToolError(BaseModel):
    code: str
    message: str
    details: dict | None = None


class Success(BaseModel, Generic[T]):
    success: Literal[True] = True
    data: T
    error: None = None
    meta: ResponseMeta


class Failure(BaseModel):
    success: Literal[False] = False
    data: None = None
    error: ToolError
    meta: ErrorMeta
