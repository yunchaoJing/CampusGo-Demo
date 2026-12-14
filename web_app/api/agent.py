from uuid import UUID

from fastapi import Depends, Header, Request, Response

from .. import storage
from ..agent.session import AgentSession
from ..auth import session_token
from ..schemas.common import Failure, Success
from ..schemas.agent import AgentQuery, AgentResult
from ..schemas.structured_trip import StructuredAgentResult, StructuredConversation, StructuredOperations
from ..services import registry, structured_plan
from ..services.base import ServiceError
from .contract import ERROR_RESPONSES, module_router

router = module_router("agent")


def _session(request: Request) -> AgentSession:
    token = session_token(request, request.headers.get("Authorization"))
    user_id = storage.user_for_token(token)
    if not token or user_id is None:
        raise ServiceError(401, "AUTH_REQUIRED", "请登录后使用出行助手")
    return AgentSession(user_id, token)


@router.post("/api/agent", response_model=Success[StructuredAgentResult] | Success[AgentResult],
             responses={**ERROR_RESPONSES, 401: {"model": Failure}, 403: {"model": Failure},
                        404: {"model": Failure}, 409: {"model": Failure}, 501: {"model": Failure}})
def process_user_request(
    body: StructuredConversation | StructuredOperations | AgentQuery, request: Request, response: Response,
    actor: AgentSession = Depends(_session),
    idempotency_key: str | None = Header(
        None, alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._:-]{1,128}$",
        description="V4 Plan 操作和会修改现有 Plan 的自然语言请求必须提供。",
    ),
):
    response.headers["Cache-Control"] = "no-store"
    if isinstance(body, (StructuredConversation, StructuredOperations)):
        if not request.headers.get("Authorization"):
            origin = f"{request.url.scheme}://{request.url.netloc}"
            if request.headers.get("origin") != origin:
                raise ServiceError(403, "ORIGIN_DENIED", "请求来源不受信任")
        return structured_plan.execute(actor, body, idempotency_key)
    return registry.agent.process_user_request(body, actor=actor)


@router.get("/api/agent/plans/{plan_id}", response_model=Success[StructuredAgentResult],
            responses={401: {"model": Failure}, 404: {"model": Failure}})
def read_plan(plan_id: UUID, response: Response, actor: AgentSession = Depends(_session)):
    response.headers["Cache-Control"] = "no-store"
    return structured_plan.read(actor, plan_id)
