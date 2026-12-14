from fastapi import APIRouter

from ..schemas.common import Success
from ..schemas.location import LocationQuery, LocationResult, SearchRequest
from ..services import registry
from .contract import ERROR_RESPONSES, module_router

router = module_router("location")
legacy_router = APIRouter()


@router.post("/api/location", response_model=Success[LocationResult], responses=ERROR_RESPONSES)
def search(body: LocationQuery):
    return registry.location.search_location(body)


@legacy_router.post("/api/location/search")
def legacy_search(body: SearchRequest):
    return registry.location.legacy(body)

router.include_router(legacy_router)
