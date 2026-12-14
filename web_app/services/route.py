from ..schemas.route import RouteQuery, RouteResult
from .base import Service, ServiceError
from .route_provider import AmapRouteProvider


class RouteService(Service[RouteQuery, RouteResult]):
    module = "route"
    result_model = RouteResult

    @property
    def capability(self):
        if isinstance(self.provider, AmapRouteProvider) and not self.provider.configured:
            return "unavailable"
        return super().capability

    def get_route(self, request: RouteQuery):
        return self.run(request)

    def get_candidates(self, origin, destination, mode, city="深圳"):
        if self.capability == "unavailable":
            raise ServiceError(503, "MISSING_AMAP_KEY", "路线服务尚未配置高德 Web 服务 Key")
        if self.capability != "ready" or not isinstance(self.provider, AmapRouteProvider):
            raise ServiceError(501, "SERVICE_UNAVAILABLE", "真实路线候选服务暂不可用")
        return self.provider.candidates(origin, destination, mode, city)
