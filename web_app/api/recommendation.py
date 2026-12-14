from ..schemas.common import Failure, Success
from ..schemas.recommendation import RecommendationQuery, RecommendationResult
from ..services import registry
from .contract import ERROR_RESPONSES, module_router

router = module_router("recommendation")


@router.post("/api/recommendations", response_model=Success[RecommendationResult],
             responses={**ERROR_RESPONSES, 501: {"model": Failure}})
def recommend_outing(body: RecommendationQuery):
    return registry.recommendation.recommend_outing(body)
