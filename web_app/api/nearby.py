from ..schemas.common import Failure, Success
from ..schemas.nearby import NearbyFlatQuery, NearbyQuery, NearbyResult
from ..services import registry
from .contract import ERROR_RESPONSES, module_router

router = module_router("nearby")


@router.post("/api/nearby", response_model=Success[NearbyResult],
             responses={**ERROR_RESPONSES, 501: {"model": Failure}})
def search_places(body: NearbyQuery | NearbyFlatQuery):
    return registry.nearby.search_places(body)
