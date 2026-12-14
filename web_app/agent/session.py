"""Agent request limits and place references backed by the existing session database."""

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from time import time

from .. import storage
from ..schemas.agent import AgentQuery
from ..schemas.common import Evidence
from ..schemas.location import LocationCandidate
from ..services.base import ServiceError

REQUESTS_PER_WINDOW = 6
WINDOW_SECONDS = 60
CANDIDATE_TTL_SECONDS = 30 * 60
REFERENCE_PATTERN = re.compile(r"[A-Za-z0-9_-]{32}")


@dataclass(frozen=True)
class AgentSession:
    user_id: int
    token: str = field(repr=False)

    def ensure_active(self) -> None:
        if storage.user_for_token(self.token) != self.user_id:
            raise ServiceError(401, "AUTH_REQUIRED", "请登录后使用出行助手")

    def admit(self) -> None:
        self.ensure_active()
        now = int(time())
        with storage.connection() as db:
            row = db.execute("""
                INSERT INTO agent_request_limits(user_id, window_start, request_count)
                VALUES (:user_id, :now, 1)
                ON CONFLICT(user_id) DO UPDATE SET
                    window_start = CASE WHEN window_start <= :cutoff THEN excluded.window_start ELSE window_start END,
                    request_count = CASE WHEN window_start <= :cutoff THEN 1 ELSE request_count + 1 END
                WHERE window_start <= :cutoff OR request_count < :limit
                RETURNING request_count
            """, {"user_id": self.user_id, "now": now, "cutoff": now - WINDOW_SECONDS,
                  "limit": REQUESTS_PER_WINDOW}).fetchone()
            if row is None:
                start = db.execute("SELECT window_start FROM agent_request_limits WHERE user_id = ?",
                                   (self.user_id,)).fetchone()["window_start"]
                raise ServiceError(429, "AGENT_RATE_LIMITED", "出行助手请求过于频繁，请稍后重试",
                                   {"retry_after_seconds": max(1, start + WINDOW_SECONDS - now)})

    @property
    def session_digest(self) -> str:
        return hashlib.sha256(self.token.encode()).hexdigest()

    def confirmed_places(self, query: AgentQuery) -> dict[str, LocationCandidate]:
        places = {}
        now = int(time())
        evidence_by_role = {
            "confirmed_origin": query.confirmed_origin, "confirmed_destination": query.confirmed_destination,
        }
        if query.confirmed_stops:
            evidence_by_role = {}
            for index, evidence in enumerate(query.confirmed_stops):
                role = ("confirmed_origin" if index == 0 else "confirmed_destination"
                        if index == len(query.confirmed_stops) - 1 else f"confirmed_stop_{index}")
                evidence_by_role[role] = evidence
        with storage.connection() as db:
            for name, evidence in evidence_by_role.items():
                if evidence is None:
                    continue
                reference = (evidence.data.model_extra or {}).get("confirmation_ref")
                row = None
                if isinstance(reference, str) and REFERENCE_PATTERN.fullmatch(reference):
                    row = db.execute("""
                        SELECT candidate_json FROM agent_place_candidates
                        WHERE reference = ? AND user_id = ? AND session_digest = ? AND expires_at > ?
                    """, (reference, self.user_id, self.session_digest, now)).fetchone()
                if row is None:
                    raise ServiceError(422, "INVALID_PLACE_REFERENCE", "请从当前会话的地点候选中重新选择")
                places[name] = LocationCandidate.model_validate_json(row["candidate_json"])
        return places

    def issue_candidates(self, candidates: list[Evidence[LocationCandidate]]) -> None:
        if not candidates:
            return
        now = int(time())
        with storage.connection() as db:
            db.execute("DELETE FROM agent_place_candidates WHERE expires_at <= ?", (now,))
            for evidence in candidates:
                reference = secrets.token_urlsafe(24)
                candidate = evidence.data.model_copy(update={"confirmation_ref": reference})
                db.execute("""
                    INSERT INTO agent_place_candidates(reference, user_id, session_digest, expires_at, candidate_json)
                    VALUES (?, ?, ?, ?, ?)
                """, (reference, self.user_id, self.session_digest, now + CANDIDATE_TTL_SECONDS,
                      candidate.model_dump_json()))
                evidence.data = candidate
