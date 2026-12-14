from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from ..schemas.common import ErrorMeta, Failure, Module, ToolError
from ..services.base import ServiceError

ERROR_RESPONSES = {
    status: {"model": Failure}
    for status in (404, 422, 429, 502, 503, 504)
}


def error_response(module: Module, status: int, error: ToolError) -> JSONResponse:
    payload = Failure(error=error, meta=ErrorMeta(module=module))
    headers = {}
    if module == "agent":
        headers["Cache-Control"] = "no-store"
        if error.code == "PLAN_OPERATION_IN_PROGRESS":
            headers["Retry-After"] = str((error.details or {}).get("retry_after_seconds", 2))
    return JSONResponse(status_code=status, content=payload.model_dump(mode="json"), headers=headers)


def module_router(module: Module) -> APIRouter:
    class ContractRoute(APIRoute):
        def get_route_handler(self):
            handler = super().get_route_handler()

            async def handle(request: Request):
                try:
                    return await handler(request)
                except ServiceError as exc:
                    return error_response(module, exc.status, exc.error)
                except RequestValidationError as exc:
                    fields = [
                        {"field": ".".join(str(part) for part in item["loc"][1:]), "type": item["type"]}
                        for item in exc.errors()
                    ]
                    return error_response(module, 422, ToolError(
                        code="INVALID_INPUT", message="请检查请求参数", details={"fields": fields},
                    ))

            return handle

    return APIRouter(route_class=ContractRoute, tags=[module])
