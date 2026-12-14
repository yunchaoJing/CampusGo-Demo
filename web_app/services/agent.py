import os

from ..agent.session import AgentSession
from ..schemas.agent import AgentQuery, AgentResult
from ..schemas.common import ResponseMeta, Success
from .base import Service, ServiceError


class AgentService(Service[AgentQuery, AgentResult]):
    module = "agent"
    result_model = AgentResult

    @property
    def capability(self):
        if self.provider is None and os.getenv("ZHIPU_API_KEY", "").strip():
            return "ready"
        return super().capability

    def run(self, request: AgentQuery, *, actor: AgentSession | None = None):
        key = os.getenv("ZHIPU_API_KEY", "").strip()
        if self.provider is not None or not key:
            return super().run(request)
        if actor is None:
            raise ServiceError(401, "AUTH_REQUIRED", "请登录后使用出行助手")
        actor.ensure_active()
        if request.has_mock_evidence:
            raise ServiceError(422, "MOCK_NOT_ALLOWED", "请使用真实地点重新确认")
        confirmed = actor.confirmed_places(request)
        if request.confirmed_stops is not None:
            references = {place.model_extra["confirmation_ref"] for place in confirmed.values()}
            if len(references) != len(confirmed):
                raise ServiceError(422, "INVALID_INPUT", "行程中的已确认站点不能重复")
        actor.admit()

        from ..agent.glm_agent import run_glm_agent

        result = run_glm_agent(request, key, actor=actor, confirmed=confirmed)
        actor.ensure_active()
        actor.issue_candidates(result.candidates)
        return Success[AgentResult](data=result, meta=ResponseMeta(source="real", module="agent"))

    def process_user_request(self, request: AgentQuery, *, actor: AgentSession):
        return self.run(request, actor=actor)
