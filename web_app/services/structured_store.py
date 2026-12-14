import hashlib
import json
from time import time
from uuid import uuid4

from .base import ServiceError
from .route_references import active_session
from .trip_repository import encode

PLAN_TTL = 2 * 60 * 60
IN_FLIGHT_TTL = 5 * 60


def load_plan(db, actor, plan_id):
    row = db.execute(
        """SELECT * FROM agent_structured_plans
           WHERE id=? AND user_id=? AND session_digest=? AND expires_at>?""",
        (str(plan_id), actor.user_id, actor.session_digest, int(time())),
    ).fetchone()
    if row is None:
        raise ServiceError(404, "PLAN_NOT_FOUND", "未找到当前会话的行程规划")
    return row, json.loads(row["plan_json"])


def check_revision(row, revision):
    if row["revision"] != revision:
        raise ServiceError(409, "STALE_PLAN_REVISION", "行程已更新，请读取最新版本后重试",
                           {"current_revision": row["revision"]})


def operation_scope(actor, context, key):
    return (actor.user_id, actor.session_digest, str(context.plan_id) if context else "new", key)


def reserve(db, actor, scope, payload, plan_expiry=None):
    expiry = active_session(db, actor)
    now = int(time())
    db.execute("DELETE FROM agent_plan_operations WHERE expires_at<=?", (now,))
    db.execute("DELETE FROM agent_structured_plans WHERE expires_at<=?", (now,))
    fingerprint = hashlib.sha256(encode(payload).encode()).hexdigest()
    row = db.execute(
        """SELECT fingerprint, response_json FROM agent_plan_operations
           WHERE (user_id,session_digest,scope,request_key)=(?,?,?,?)""", scope,
    ).fetchone()
    if row is not None:
        if row["fingerprint"] != fingerprint:
            raise ServiceError(409, "IDEMPOTENCY_KEY_REUSED", "该操作键已用于不同请求")
        if row["response_json"] is not None:
            return None, json.loads(row["response_json"])
        raise ServiceError(409, "PLAN_OPERATION_IN_PROGRESS", "该操作仍在处理，请用原操作键重试",
                           {"retry_after_seconds": 2})
    reservation = str(uuid4())
    db.execute("INSERT INTO agent_plan_operations VALUES (?,?,?,?,?,?,?,NULL)",
               (*scope, fingerprint, reservation, min(expiry, plan_expiry or expiry, now + IN_FLIGHT_TTL)))
    return reservation, None


def complete(db, scope, reservation, response, expiry):
    result = db.execute(
        """UPDATE agent_plan_operations SET response_json=?, expires_at=?
           WHERE (user_id,session_digest,scope,request_key)=(?,?,?,?) AND reservation=? AND expires_at>?""",
        (encode(response), expiry, *scope, reservation, int(time())),
    )
    if result.rowcount != 1:
        raise ServiceError(409, "PLAN_OPERATION_IN_PROGRESS", "该操作的执行窗口已失效，请读取当前规划",
                           {"retry_after_seconds": 2})


def release(db, scope, reservation):
    db.execute(
        """DELETE FROM agent_plan_operations
           WHERE (user_id,session_digest,scope,request_key)=(?,?,?,?) AND reservation=? AND response_json IS NULL""",
        (*scope, reservation),
    )
