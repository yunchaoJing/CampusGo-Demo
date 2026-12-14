from ..schemas.recommendation import RecommendationQuery, RecommendationResult
from .base import Service


class RecommendationService(Service[RecommendationQuery, RecommendationResult]):
    module = "recommendation"
    result_model = RecommendationResult

    def recommend_outing(self, request: RecommendationQuery):
        return self.run(request)
