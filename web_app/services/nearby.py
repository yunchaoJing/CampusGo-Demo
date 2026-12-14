from ..schemas.common import Capability
from ..schemas.nearby import NearbyFlatQuery, NearbyQuery, NearbyResult
from .base import Service
from .nearby_provider import AmapNearbyProvider


class NearbyService(Service[NearbyQuery, NearbyResult]):
    module = "nearby"
    result_model = NearbyResult

    @property
    def capability(self) -> Capability:
        if isinstance(self.provider, AmapNearbyProvider) and not self.provider.configured:
            return "unavailable"
        return super().capability

    def search_places(self, request: NearbyQuery | NearbyFlatQuery):
        query = request.to_query() if isinstance(request, NearbyFlatQuery) else request
        return self.run(query)
