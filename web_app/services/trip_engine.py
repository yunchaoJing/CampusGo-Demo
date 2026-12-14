import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pydantic import ValidationError

from ..schemas.trips import ConfirmInput, EditInput, PlanProposal, PlanRevision, RestoreInput, TripDraftInput, TripPlan, TripSnapshot
from .base import ServiceError
from .route_references import active_session, resolve_selections
from .trip_draft import RouteProvider, apply_operations, build_snapshot, diff_snapshots, new_stops, snapshot_view
from .trip_repository import TripRepository, encode, transaction

PROPOSAL_TTL = timedelta(hours=24)


def _owned(row):
    if row is None:
        raise ServiceError(404, "NOT_FOUND", "未找到该行程、方案或历史版本")
    return row


def _check_version(plan, expected):
    if plan["current_revision"] != expected:
        raise ServiceError(409, "STALE_REVISION", "行程已有新版本，请重新预览",
                           {"current_revision": plan["current_revision"]})


def _preview_token(repo, proposal):
    payload = encode([
        "campusgo-trip-preview-v1", proposal["id"], proposal["user_id"], proposal["trip_id"],
        proposal["base_revision_no"], proposal["expires_at"], proposal["candidate_json"],
    ])
    return hmac.new(repo.signing_key(), payload.encode(), hashlib.sha256).hexdigest()


def _proposal_status(proposal, now):
    if proposal["status"] == "pending" and datetime.fromisoformat(proposal["expires_at"]) <= now:
        return "expired"
    return proposal["status"]


def _proposal_summary(row, now):
    fields = {field: row[field] for field in PlanProposal.model_fields}
    fields["status"] = _proposal_status(row, now)
    return PlanProposal.model_validate(fields).model_dump(mode="json")


def _proposal_view(repo, row, now, *, structured=False):
    summary = _proposal_summary(row, now)
    snapshot = TripSnapshot.model_validate_json(row["candidate_json"])
    candidate = snapshot_view(snapshot, structured)
    diff = json.loads(row["diff_json"])
    if structured:
        for section, entity in (("stops", "stop"), ("legs", "leg")):
            by_id = {item[f"{entity}_id"]: item for item in candidate[section]}
            for change in diff:
                if change["entity"] == entity and change["operation"] == "add":
                    change["after"] = by_id[change["entity_id"]]
    return {
        **summary,
        "preview_token": _preview_token(repo, row) if summary["status"] == "pending" else None,
        "candidate": candidate,
        "diff": diff,
        "review": {
            "blocking_issues": [],
            "warnings": [
                {"code": "ROUTE_DATA_GAP", "path": f"legs.{alert.leg_id}", "message": alert.description}
                for alert in snapshot.alerts
            ],
        },
    }


def _pending(row, now):
    status = _proposal_status(row, now)
    if status == "expired":
        raise ServiceError(410, "PROPOSAL_EXPIRED", "方案已过期，请重新生成预览")
    if status == "applied":
        raise ServiceError(409, "PROPOSAL_ALREADY_APPLIED", "该方案已确认",
                           {"trip_id": row["applied_trip_id"], "revision_no": row["applied_revision_no"]})
    if status == "discarded":
        raise ServiceError(409, "PROPOSAL_NOT_PENDING", "该方案已放弃")


def _revision_view(row):
    return PlanRevision.model_validate({field: row[field] for field in PlanRevision.model_fields}).model_dump(mode="json")


def _plan_view(row):
    return TripPlan.model_validate({field: row[field] for field in TripPlan.model_fields}).model_dump(mode="json")


def _page(rows, limit, project, cursor):
    items = [project(row) for row in rows[:limit]]
    next_cursor = None
    if len(rows) > limit:
        next_cursor = base64.urlsafe_b64encode(cursor(rows[limit - 1]).encode()).decode().rstrip("=")
    return {"items": items, "next_cursor": next_cursor}


class TripPlanEngine:
    """Plan proposals are private drafts. Only confirm() appends an official revision."""

    def __init__(self, route_provider: RouteProvider | None = None, *, clock=None):
        self.route_provider = route_provider
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def create_proposal(self, user_id: int, request: TripDraftInput, key: str, *, route_actor=None):
        return self._propose(user_id, "create", request, key, route_actor=route_actor)

    def create_structured_proposal(self, actor, request, key):
        from .structured_plan import snapshot_for_draft

        context = request.plan_context
        scope = encode(["structured_create", str(context.plan_id), actor.session_digest])
        fingerprint = hashlib.sha256(encode(request.model_dump(mode="json")).encode()).hexdigest()
        with transaction(write=True) as conn:
            active_session(conn, actor)
            repo = TripRepository(conn)
            replay = self._replay(repo, actor.user_id, scope, key, fingerprint, structured=True)
            if replay is not None:
                return replay
            try:
                snapshot = snapshot_for_draft(conn, actor, context)
            except ValidationError as exc:
                raise ServiceError(422, "PLAN_NOT_READY", "请核对行程时间和已确认地点") from exc
            now = self.clock()
            proposal = dict(id=str(uuid4()), user_id=actor.user_id, trip_id=None, kind="create",
                            base_revision_no=None, restored_from_revision_no=None, created_at=now.isoformat(),
                            expires_at=(now + PROPOSAL_TTL).isoformat())
            repo.save_proposal(proposal, snapshot, diff_snapshots(None, snapshot), scope, key, fingerprint)
            return _proposal_view(repo, repo.proposal(actor.user_id, proposal["id"]), now, structured=True)

    def edit_proposal(self, user_id: int, trip_id: str, request: EditInput, key: str):
        return self._propose(user_id, "edit", request, key, trip_id=trip_id)

    def restore_proposal(self, user_id: int, trip_id: str, revision_no: int, request: RestoreInput, key: str):
        return self._propose(user_id, "restore", request, key, trip_id=trip_id, restore_no=revision_no)

    def _propose(self, user_id, kind, request, key, *, trip_id=None, restore_no=None, route_actor=None):
        selected = kind == "create" and bool(request.route_selections)
        if selected and (route_actor is None or route_actor.user_id != user_id):
            raise ServiceError(401, "AUTH_REQUIRED", "请重新登录")
        scope = encode([kind, trip_id, restore_no, route_actor.session_digest] if selected
                       else [kind, trip_id, restore_no])
        fingerprint = hashlib.sha256(encode(request.model_dump(mode="json", exclude_unset=True)).encode()).hexdigest()
        base_no = request.base_revision_no if trip_id else None
        base = None
        historical = None
        selections = None
        with transaction() as conn:
            repo = TripRepository(conn)
            if selected:
                active_session(conn, route_actor)
            replay = self._replay(repo, user_id, scope, key, fingerprint)
            if replay is not None:
                return replay
            if selected:
                selections = resolve_selections(conn, route_actor, request)
            if trip_id is not None:
                _check_version(_owned(repo.plan(user_id, trip_id)), base_no)
                base = repo.snapshot(_owned(repo.revision(trip_id, base_no)))
                if restore_no is not None:
                    historical = repo.snapshot(_owned(repo.revision(trip_id, restore_no)))
        try:
            if kind == "create":
                candidate = build_snapshot(
                    request.model_dump(exclude={"stops", "route_selections"}), new_stops(request),
                    self.route_provider, selections=selections,
                )
            elif kind == "edit":
                fields, stops = apply_operations(base, request.operations)
                candidate = build_snapshot(fields, stops, self.route_provider, base)
                if all(operation.op == "rename" for operation in request.operations):
                    candidate = candidate.model_copy(update={"travel_advice": base.travel_advice})
            else:
                candidate = historical
        except ValidationError as exc:
            fields = [".".join(map(str, item["loc"])) for item in exc.errors()]
            raise ServiceError(422, "INVALID_INPUT", "请检查地点、行程时段或路线数据", {"fields": fields}) from exc
        diff = diff_snapshots(base, candidate)
        with transaction(write=True) as conn:
            repo = TripRepository(conn)
            if selected:
                active_session(conn, route_actor)
            replay = self._replay(repo, user_id, scope, key, fingerprint)
            if replay is not None:
                return replay
            if selected:
                resolve_selections(conn, route_actor, request)
            if trip_id is not None:
                _check_version(_owned(repo.plan(user_id, trip_id)), base_no)
            now = self.clock()
            proposal = dict(id=str(uuid4()), user_id=user_id, trip_id=trip_id, kind=kind,
                            base_revision_no=base_no, restored_from_revision_no=restore_no,
                            created_at=now.isoformat(), expires_at=(now + PROPOSAL_TTL).isoformat())
            repo.save_proposal(proposal, candidate, diff, scope, key, fingerprint)
            return _proposal_view(repo, repo.proposal(user_id, proposal["id"]), now)

    def _replay(self, repo, user_id, scope, key, fingerprint, *, structured=False):
        row = repo.proposal_request(user_id, scope, key)
        if row is None:
            return None
        if row["request_hash"] != fingerprint:
            raise ServiceError(409, "IDEMPOTENCY_KEY_REUSED", "该操作键已用于不同请求")
        return _proposal_view(repo, _owned(repo.proposal(user_id, row["proposal_id"])), self.clock(),
                              structured=structured)

    def confirm(self, user_id: int, proposal_id: str, request: ConfirmInput):
        with transaction(write=True) as conn:
            repo = TripRepository(conn)
            row = _owned(repo.proposal(user_id, proposal_id))
            now = self.clock()
            _pending(row, now)
            if not hmac.compare_digest(_preview_token(repo, row), request.preview_token):
                raise ServiceError(422, "INVALID_PREVIEW_TOKEN", "请重新打开方案预览再确认")
            if row["trip_id"] is not None:
                _check_version(_owned(repo.plan(user_id, row["trip_id"])), row["base_revision_no"])
            if row["base_revision_no"] != request.expected_base_revision_no:
                raise ServiceError(409, "STALE_REVISION", "确认请求的基线与方案不一致")
            snapshot = TripSnapshot.model_validate_json(row["candidate_json"])
            return repo.save_revision(row, snapshot, now.isoformat())

    def discard(self, user_id: int, proposal_id: str):
        with transaction(write=True) as conn:
            repo = TripRepository(conn)
            row = _owned(repo.proposal(user_id, proposal_id))
            if row["status"] != "discarded":
                now = self.clock()
                _pending(row, now)
                repo.discard(proposal_id, now.isoformat())
            return {"id": proposal_id, "status": "discarded"}

    def proposal(self, user_id: int, proposal_id: str):
        with transaction() as conn:
            repo = TripRepository(conn)
            return _proposal_view(repo, _owned(repo.proposal(user_id, proposal_id)), self.clock())

    def proposals(self, user_id, limit, before, trip_id, status):
        with transaction() as conn:
            repo = TripRepository(conn)
            if trip_id is not None:
                _owned(repo.plan(user_id, trip_id))
            now = self.clock()
            rows = repo.proposals(user_id, limit + 1, before, trip_id, status, now.isoformat())
            return _page(rows, limit, lambda row: _proposal_summary(row, now),
                         lambda row: f"{row['created_at']}/{row['id']}")

    def trip(self, user_id, trip_id, revision_no=None, *, structured=False):
        with transaction() as conn:
            repo = TripRepository(conn)
            plan = _owned(repo.plan(user_id, trip_id))
            revision = _owned(repo.revision(trip_id, revision_no or plan["current_revision"]))
            snapshot = repo.snapshot(revision)
            if structured and not all(stop.structured_stop for stop in snapshot.stops):
                raise ServiceError(409, "STRUCTURED_HISTORY_UNAVAILABLE", "请使用 V3.1 视图读取该历史版本")
            return {**_plan_view(plan), "revision": _revision_view(revision), **snapshot_view(snapshot, structured)}

    def trips(self, user_id, limit, before):
        with transaction() as conn:
            def project(row):
                fields = json.loads(row["snapshot_fields_json"])
                return {**_plan_view(row), **fields, "stop_count": row["stop_count"]}

            rows = TripRepository(conn).plans(user_id, limit + 1, before)
            return _page(rows, limit, project, lambda row: f"{row['updated_at']}/{row['id']}")

    def revisions(self, user_id, trip_id, limit, before):
        with transaction() as conn:
            repo = TripRepository(conn)
            _owned(repo.plan(user_id, trip_id))
            rows = repo.revisions(trip_id, limit + 1, before)
            return _page(rows, limit, _revision_view, lambda row: str(row["revision_number"]))

    def delete(self, user_id, trip_id):
        with transaction(write=True) as conn:
            repo = TripRepository(conn)
            _owned(repo.plan(user_id, trip_id))
            repo.delete(user_id, trip_id, self.clock().isoformat())
            return {"id": trip_id, "status": "deleted"}
