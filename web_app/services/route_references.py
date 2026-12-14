import hashlib
import json
import secrets
from datetime import datetime
from time import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from .. import storage
from ..schemas.agent import LegRoutes
from ..schemas.common import Coordinates
from ..schemas.route import RouteEstimate, RouteOption
from .base import ServiceError

ROUTE_TTL = 15 * 60
EXPIRED_RETENTION = 60 * 60


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _coordinates(place):
    return Coordinates.model_validate(place.model_dump())


def active_session(db, actor):
    row = db.execute(
        "SELECT expires_at FROM sessions WHERE token = ? AND user_id = ? AND expires_at > ?",
        (actor.token, actor.user_id, storage.now()),
    ).fetchone()
    if row is None:
        raise ServiceError(401, "AUTH_REQUIRED", "请重新登录")
    return int(datetime.fromisoformat(row["expires_at"]).timestamp())


def issue_group(actor, origin, destination, mode, options=(), error=None, *, leg_id=None):
    refs = [place.model_extra["confirmation_ref"] for place in (origin, destination)]
    leg_id = leg_id or uuid5(NAMESPACE_URL, ":".join(("campusgo-leg", actor.session_digest, *refs)))
    group = LegRoutes(
        leg_id=leg_id, requested_mode=mode, route_search_id=uuid4(),
        from_confirmation_ref=refs[0], to_confirmation_ref=refs[1], error=error,
    )
    if not options:
        return group
    with storage.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time())
        session_expiry = active_session(db, actor)
        expires_at = min(now + ROUTE_TTL, session_expiry)
        for ref in refs:
            row = db.execute(
                """SELECT expires_at FROM agent_place_candidates
                   WHERE reference=? AND user_id=? AND session_digest=? AND expires_at>?""",
                (ref, actor.user_id, actor.session_digest, now),
            ).fetchone()
            if row is None:
                raise ServiceError(422, "INVALID_PLACE_REFERENCE", "请重新选择已确认地点")
            expires_at = min(expires_at, row["expires_at"])
        db.execute("DELETE FROM agent_route_candidates WHERE expires_at <= ?", (now - EXPIRED_RETENTION,))
        for option in options[:3]:
            field, prefix = ("estimate_ref", "er_") if isinstance(option, RouteEstimate) else ("route_ref", "rr_")
            ref = prefix + secrets.token_urlsafe(24)
            db.execute(
                """INSERT INTO agent_route_candidates
                   (reference_digest,user_id,session_digest,leg_id,route_search_id,requested_mode,
                    from_reference_digest,to_reference_digest,origin_json,destination_json,snapshot_json,
                    created_at,expires_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_digest(ref), actor.user_id, actor.session_digest, str(leg_id), str(group.route_search_id), mode,
                 _digest(refs[0]), _digest(refs[1]), _coordinates(origin).model_dump_json(),
                 _coordinates(destination).model_dump_json(), option.model_dump_json(exclude={field}), now, expires_at),
            )
            group.route_options.append(option.model_copy(update={field: ref}))

    recommended = group.route_options[0]
    group.recommendation_reason = f"预计 {recommended.duration_s} 秒"
    if isinstance(recommended, RouteOption):
        group.recommended_route_ref = recommended.route_ref
        if recommended.transfer_count is not None:
            group.recommendation_reason += f"，换乘 {recommended.transfer_count} 次"
        if recommended.walking_distance_m is not None:
            group.recommendation_reason += f"，步行 {recommended.walking_distance_m:g} 米"
    else:
        group.recommended_estimate_ref = recommended.estimate_ref
    return group


def load_selection(db, actor, selection):
    details = {"leg_id": str(selection.leg_id)}
    reference = selection.selected_route_ref or selection.estimate_ref
    row = db.execute(
        """SELECT * FROM agent_route_candidates
           WHERE reference_digest=? AND user_id=? AND session_digest=?""",
        (_digest(reference), actor.user_id, actor.session_digest),
    ).fetchone()
    if row is None:
        raise ServiceError(422, "INVALID_ROUTE_REFERENCE", "请在当前会话重新查询路线", details)
    if row["expires_at"] <= int(time()):
        raise ServiceError(410, "ROUTE_REFERENCE_EXPIRED", "路线选择已过期，请重新查询", details)
    if (row["leg_id"] != str(selection.leg_id) or row["route_search_id"] != str(selection.route_search_id)
            or row["from_reference_digest"] != _digest(selection.from_confirmation_ref)
            or row["to_reference_digest"] != _digest(selection.to_confirmation_ref)):
        raise ServiceError(409, "ROUTE_SELECTION_MISMATCH", "路线选择与候选组或路段不一致", details)
    data = json.loads(row["snapshot_json"])
    if (data.get("estimate_only") is True) != (selection.estimate_ref is not None):
        raise ServiceError(409, "ROUTE_SELECTION_MISMATCH", "路线引用类型与候选不一致", details)
    model = RouteEstimate if selection.estimate_ref else RouteOption
    return row, model.model_validate(data)


def resolve_selections(db, actor, draft):
    """Return verified snapshots keyed by the ordered pair's position inside this draft only."""
    active_session(db, actor)
    resolved = {}
    for selection in draft.route_selections:
        details = {"leg_id": str(selection.leg_id)}
        row, option = load_selection(db, actor, selection)
        origin, destination = (Coordinates.model_validate_json(row[field])
                               for field in ("origin_json", "destination_json"))
        matches = [
            index for index, (start, end) in enumerate(zip(draft.stops, draft.stops[1:]))
            if start.coordinates is not None and end.coordinates is not None
            and _coordinates(start.coordinates) == origin and _coordinates(end.coordinates) == destination
            and start.outbound_mode == row["requested_mode"]
        ]
        if len(matches) != 1 or matches[0] in resolved:
            raise ServiceError(409, "ROUTE_SELECTION_MISMATCH", "路线选择与相邻站点、方向或模式不一致", details)
        resolved[matches[0]] = (selection.leg_id, option)
    return resolved
