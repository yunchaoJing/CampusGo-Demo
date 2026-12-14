import logging
from collections.abc import Callable
from typing import Generic, TypeVar

from pydantic import BaseModel, ValidationError

from ..schemas.common import Capability, Module, ResponseMeta, Source, Success, ToolError

Query = TypeVar("Query", bound=BaseModel)
Result = TypeVar("Result", bound=BaseModel)
INPUT_ERROR_CODES = {
    "EMPTY_CITY", "EMPTY_KEYWORD", "INVALID_COORDINATE_SYSTEM", "INVALID_COORDINATES",
    "INVALID_DATE", "INVALID_HOUR", "INVALID_LATITUDE", "INVALID_LONGITUDE",
    "INVALID_TIME_RANGE", "DATE_OUT_OF_RANGE", "PAST_DATE_NOT_SUPPORTED",
}
logger = logging.getLogger(__name__)


class ServiceError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.error = ToolError(code=code, message=message, details=details)


class Service(Generic[Query, Result]):
    module: Module
    result_model: type[Result]

    def __init__(
        self, provider: Callable[[Query], Result | dict] | None = None, *, source: Source = "real",
    ):
        self.provider = provider
        self.source = source

    @property
    def capability(self) -> Capability:
        if self.provider is None:
            return "not_implemented"
        return "mock" if self.source == "mock" else "ready"

    def run(self, query: Query) -> Success[Result]:
        provider = self.provider
        if provider is None:
            raise ServiceError(501, "SERVICE_UNAVAILABLE", "服务暂未接入", {"status": "not_implemented"})
        try:
            data = self.result_model.model_validate(provider(query))
        except ServiceError:
            raise
        except ValidationError as exc:
            raise ServiceError(502, "INVALID_PROVIDER_RESPONSE", "上游返回的数据与接口不匹配") from exc
        except Exception as exc:
            logger.warning("Module %s failed with %s", self.module, type(exc).__name__)
            raise ServiceError(502, "PROVIDER_ERROR", "上游服务暂不可用") from exc
        source = self.source
        if getattr(query, "has_mock_evidence", False) or getattr(data, "has_mock_evidence", False):
            source = "mock"
        return Success[self.result_model](data=data, meta=ResponseMeta(source=source, module=self.module))


def unwrap_mcp(result: dict) -> dict:
    if result.get("success") is True:
        return {key: value for key, value in result.items() if key != "success"}
    code = result.get("error_code") or "UPSTREAM_ERROR"
    infocode = result.get("infocode")
    status = 502
    if code in INPUT_ERROR_CODES:
        status = 422
    elif code == "MISSING_AMAP_KEY":
        status = 503
    elif code in ("RATE_LIMITED", "AMAP_RATE_LIMITED") or str(infocode) == "10045":
        status = 429
    elif code.endswith("_TIMEOUT"):
        status = 504
    details = {field: result[field] for field in (
        "infocode", "retry_after_seconds", "today", "max_supported_date",
    ) if field in result}
    raise ServiceError(status, code, result.get("error") or "上游服务暂不可用", details or None)
