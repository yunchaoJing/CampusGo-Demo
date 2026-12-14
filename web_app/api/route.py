from ..schemas.common import Failure, Success
from ..schemas.route import RouteQuery, RouteResult
from ..services import registry
from .contract import ERROR_RESPONSES, module_router

router = module_router("route")


@router.post("/api/routes", response_model=Success[RouteResult],
             responses={**ERROR_RESPONSES, 501: {"model": Failure}})
def get_route(body: RouteQuery):
    return registry.route.get_route(body)
