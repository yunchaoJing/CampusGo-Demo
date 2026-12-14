from copy import deepcopy
from math import asin, cos, radians, sin, sqrt
import logging
from time import sleep, time
from uuid import uuid4

from ..agent.structured_intent import understand
from ..schemas.common import Coordinates, Evidence, ResponseMeta, Success
from ..schemas.location import LocationCandidate, LocationQuery
from ..schemas.nearby import NearbyQuery
from ..schemas.structured_trip import StopFacts, StructuredAgentResult, StructuredOperations
from ..schemas.trips import TripLeg, TripSnapshot, TripStop
from .base import ServiceError
from .route_references import active_session, issue_group, load_selection
from .structured_store import PLAN_TTL, check_revision, complete, load_plan, operation_scope, release, reserve
from .structured_timeline import calculate_timeline, route_for_view
from .trip_repository import encode, transaction


def _error(message):
    return ServiceError(422, "INVALID_INPUT", message)


def _find(rows, field, identifier):
    for item in rows:
        if item[field] == str(identifier):
            return item
    raise _error("指定的站点或路段不在当前行程")


logger = logging.getLogger(__name__)


def _generic_dining(query):
    text = "".join((query or "").split())
    return text in {"", "餐厅", "餐馆", "午餐", "晚餐", "午饭", "吃饭", "附近美食", "餐饮", "附近吃饭", "周边美食"} or text.endswith(
        ("附近餐厅", "附近的餐厅", "附近餐馆", "附近的餐馆", "周边餐厅", "周边的餐厅")
    )


def _nearby_anchor(stops, index):
    return next((stop for stop in stops[:index] if stop["role"] == "destination"),
                stops[index - 1] if index else None)


def _stop(definition):
    data = definition.model_dump(mode="json", exclude_unset=True)
    data.update(stop_id=str(uuid4()), place_status="unresolved", place=None, confirmation_ref=None,
                activity_source="user_explicit" if definition.activity_type else None,
                duration_source="user_specified" if definition.stay_duration_s is not None else "unknown",
                time_constraints=data.get("time_constraints") or {}, candidates=[],
                nearby_after_previous=definition.activity_type == "dining" and _generic_dining(definition.place_query))
    return data


def _validate_structure(state):
    stops = state["stops"]
    if len(stops) > 20:
        raise _error("每份行程最多 20 个停靠点")
    if stops and (stops[0]["role"] != "origin" or any(stop["role"] == "origin" for stop in stops[1:])):
        raise _error("起点必须唯一且位于首位")
    if any(stop["role"] == "return" for stop in stops[:-1]):
        raise _error("返程站必须位于末位")
    if sum(stop["role"] == "destination" for stop in stops) > 1:
        raise _error("完整行程只能指定一个主要目的地")
    start, end = (state["time_window"].get(key) for key in ("start_at", "end_at"))
    if start and end:
        from datetime import datetime
        if datetime.fromisoformat(start) > datetime.fromisoformat(end):
            raise _error("行程开始时间不能晚于结束时间")


def _sync_legs(state):
    pairs = {(leg["from_stop_id"], leg["to_stop_id"]): leg for leg in state["legs"]}
    legs = []
    for origin, destination in zip(state["stops"], state["stops"][1:]):
        pair = (origin["stop_id"], destination["stop_id"])
        refs = [origin.get("confirmation_ref"), destination.get("confirmation_ref")]
        leg = pairs.get(pair) or {"leg_id": str(uuid4()), "from_stop_id": pair[0], "to_stop_id": pair[1],
                                  "requested_mode": state.get("default_mode")}
        if leg.get("endpoints") != refs:
            leg.update(endpoints=refs, group=None, group_expiry=0, selected=None)
            if not leg.get("explicit_mode"):
                leg["requested_mode"] = state.get("default_mode")
                if origin["place"] and destination["place"] and not leg["requested_mode"]:
                    leg["requested_mode"] = _suggest_mode(origin["place"], destination["place"])
        legs.append(leg)
    state["legs"] = legs


def _suggest_mode(origin, destination):
    start, end = (place["coordinates"] for place in (origin, destination))
    lat1, lat2 = radians(start["latitude"]), radians(end["latitude"])
    dlon = radians(end["longitude"] - start["longitude"])
    angle = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    km = 12742 * asin(min(1, sqrt(angle)))
    return "walking" if km <= 2 else "cycling" if km <= 6 else "transit"


def _lookup_place(db, actor, reference):
    row = db.execute(
        """SELECT candidate_json FROM agent_place_candidates
           WHERE reference=? AND user_id=? AND session_digest=? AND expires_at>?""",
        (reference, actor.user_id, actor.session_digest, int(time())),
    ).fetchone()
    if row is None:
        raise ServiceError(422, "INVALID_PLACE_REFERENCE", "请重新选择已确认地点")
    return LocationCandidate.model_validate_json(row["candidate_json"])


def _set_place(stop, evidence):
    source = evidence.model_extra or {}
    stop.update(place_status="confirmed", confirmation_ref=source["confirmation_ref"], place={
        "name": evidence.name, "address": evidence.address or None,
        "coordinates": Coordinates.model_validate(evidence.model_dump()).model_dump(),
        "source_poi_id": source.get("source_poi_id") or source.get("id"),
    })


def _clear_place(stop):
    stop.update(place_status="unresolved", confirmation_ref=None, place=None, candidates=[])
    stop.pop("lookup_error", None)
    stop.pop("replacement_place_query", None)


def _sync_nearby(state):
    for index, stop in enumerate(state["stops"]):
        if (stop.get("activity_type") == "dining" and not stop["confirmation_ref"]
                and _generic_dining(stop.get("place_query"))):
            if not stop.get("nearby_after_previous"):
                _clear_place(stop)
            stop["nearby_after_previous"] = True
            stop["place_query"] = None
        if not stop.get("nearby_after_previous"):
            continue
        center = _nearby_anchor(state["stops"], index)
        anchor = center.get("confirmation_ref") if center else None
        if stop.get("nearby_anchor_ref") != anchor:
            stop.pop("lookup_error", None)
            if stop.get("nearby_anchor_ref") is not None:
                _clear_place(stop)
            stop["nearby_anchor_ref"] = anchor


def _reuse_origin(db, actor, state):
    if not state["stops"]:
        return
    origin = next((stop for stop in state["stops"] if stop["role"] == "origin"), None)
    for stop in state["stops"]:
        if stop.get("reuse_origin"):
            if not origin or not origin["confirmation_ref"]:
                _clear_place(stop)
            elif stop.get("confirmation_ref") != origin["confirmation_ref"]:
                _set_place(stop, _lookup_place(db, actor, origin["confirmation_ref"]))


def _confirm(db, state, actor, operation):
    stop = _find(state["stops"], "stop_id", operation.stop_id)
    reference = operation.confirmation_ref
    if operation.reuse_confirmed_stop_id:
        source = _find(state["stops"], "stop_id", operation.reuse_confirmed_stop_id)
        if source is stop or not source.get("confirmation_ref"):
            raise ServiceError(422, "INVALID_PLACE_REFERENCE", "请选择另一个已确认站点")
        reference = source["confirmation_ref"]
    elif reference not in {item["data"]["confirmation_ref"] for item in stop["candidates"]}:
        raise ServiceError(422, "INVALID_PLACE_REFERENCE", "地点候选不属于此停靠点")
    _set_place(stop, _lookup_place(db, actor, reference))
    stop.pop("lookup_error", None)
    stop.pop("replacement_place_query", None)
    stop["reuse_origin"] = bool(operation.reuse_confirmed_stop_id and stop["role"] == "return"
                                and str(operation.reuse_confirmed_stop_id) == state["stops"][0]["stop_id"])


def _select(db, state, actor, selection):
    leg = _find(state["legs"], "leg_id", selection.leg_id)
    group = leg.get("group")
    details = {"leg_id": leg["leg_id"]}
    if group is None or group["route_search_id"] != str(selection.route_search_id):
        raise ServiceError(409, "ROUTE_SELECTION_MISMATCH", "候选组与当前路段不符", details)
    row, snapshot = load_selection(db, actor, selection)
    if row["requested_mode"] != leg["requested_mode"] or leg["endpoints"] != [
        selection.from_confirmation_ref, selection.to_confirmation_ref,
    ]:
        raise ServiceError(409, "ROUTE_SELECTION_MISMATCH", "候选方式或确认地点已经改变", details)
    leg["selected"] = {
        "selection": selection.model_dump(mode="json"), "snapshot": snapshot.model_dump(mode="json"),
        "expires_at": row["expires_at"],
    }


def _restaurant_search(stop, fields):
    return (stop.get("activity_type") == "dining" and stop.get("role") == "waypoint"
            and set(fields) == {"place_query"} and bool(fields["place_query"]))


def _apply(actor, state, operations):
    results = []
    with transaction() as db:
        active_session(db, actor)
        for index, operation in enumerate(operations):
            before = deepcopy(state)
            stop_added = None
            stops = state["stops"]
            match operation.op:
                case "add_stop" | "move_stop":
                    if operation.op == "add_stop":
                        stop_added = stop = _stop(operation.stop)
                    else:
                        stop = _find(stops, "stop_id", operation.stop_id)
                        stops.remove(stop)
                    after = operation.after_stop_id
                    position = stops.index(_find(stops, "stop_id", after)) + 1 if after else 0
                    stops.insert(position, stop)
                case "remove_stop":
                    stops.remove(_find(stops, "stop_id", operation.stop_id))
                case "update_stop":
                    stop = _find(stops, "stop_id", operation.stop_id)
                    fields = operation.changes.model_dump(mode="json", exclude_unset=True)
                    if _restaurant_search(stop, fields):
                        stop["replacement_place_query"] = fields.pop("place_query")
                    elif "place_query" in fields and fields["place_query"] != stop.get("place_query"):
                        _clear_place(stop)
                        stop["reuse_origin"] = False
                    if "activity_type" in fields:
                        stop["nearby_after_previous"] = fields["activity_type"] == "dining" and (
                            stop.get("nearby_after_previous") or _generic_dining(fields.get("place_query", stop.get("place_query"))))
                        stop["activity_source"] = "user_explicit" if fields["activity_type"] else None
                    if "stay_duration_s" in fields:
                        stop["duration_source"] = "unknown" if fields["stay_duration_s"] is None else "user_specified"
                    stop.update(fields)
                case "confirm_place":
                    _confirm(db, state, actor, operation)
                case "set_leg_mode":
                    leg = _find(state["legs"], "leg_id", operation.leg_id)
                    if (leg["requested_mode"] != operation.requested_mode or not route_for_view(leg)[1]):
                        leg.update(requested_mode=operation.requested_mode, group=None, group_expiry=0, selected=None)
                    leg["explicit_mode"] = True
                case "select_route":
                    _select(db, state, actor, operation.selection)
                case "update_trip":
                    for field, value in operation.changes.model_dump(mode="json", exclude_unset=True).items():
                        if field in ("start_at", "end_at"):
                            if value is None:
                                state["time_window"].pop(field, None)
                            else:
                                state["time_window"][field] = value
                        else:
                            state[field] = value
            if not (operation.op == "update_stop" and stop.get("replacement_place_query")):
                _reuse_origin(db, actor, state)
                _sync_nearby(state)
                _sync_legs(state)
            result = {"op_index": index, "op": operation.op, "changed": before != state}
            if stop_added is not None:
                result["stop_id"] = stop_added["stop_id"]
            results.append(result)
    _validate_structure(state)
    for result in results:
        if "stop_id" in result:
            stop = _find(state["stops"], "stop_id", result["stop_id"])
            result.update(sequence=state["stops"].index(stop) + 1, role=stop["role"])
    return results


def _search_dining(nearby, stop_id, center, keyword):
    generic = _generic_dining(keyword)
    query = NearbyQuery(center=center, category="dining", keyword="餐厅" if generic else keyword, limit=8)
    for attempt in (1, 2):
        logger.info("dining stop=%s searching attempt=%d", stop_id, attempt)
        try:
            data = nearby.search_places(query)
        except ServiceError as exc:
            code = getattr(exc, "provider_code", exc.error.code)
            http = getattr(exc, "upstream_status", None)
            transient = code in {"AMAP_TIMEOUT", "AMAP_NETWORK_ERROR"} or http in {500, 502, 503, 504}
            retry = attempt == 1 and transient and exc.status != 429
            logger.warning("dining stop=%s code=%s http=%s attempt=%d retry=%s",
                           stop_id, code, http, attempt, retry)
            if code in {"AMAP_INVALID_JSON", "AMAP_INVALID_RESPONSE"}:
                raise ServiceError(502, "INVALID_PROVIDER_RESPONSE", "餐厅数据解析失败") from exc
            if not retry:
                raise
            sleep(0.4)
            continue
        if data.meta.source != "real":
            raise ServiceError(502, "INVALID_PROVIDER_RESPONSE", "未取得真实餐厅数据")
        if data.data.places:
            logger.info("dining stop=%s success count=%d", stop_id, len(data.data.places))
            return data
        logger.info("dining stop=%s empty attempt=%d", stop_id, attempt)
        if not generic or attempt == 2:
            raise ServiceError(404, "NO_RESULTS", "附近暂未找到符合条件的餐厅")
        # Match dining POIs even when the literal keyword has no hits.
        query = query.model_copy(update={"keyword": ""})


def _discover_places(actor, state, *, search_only=False):
    from .registry import location, nearby

    if not search_only:
        with transaction() as db:
            for stop in state["stops"]:
                reference = stop["confirmation_ref"]
                if reference is None and stop["candidates"]:
                    reference = stop["candidates"][0]["data"]["confirmation_ref"]
                if reference is not None:
                    try:
                        _lookup_place(db, actor, reference)
                    except ServiceError:
                        if not stop["confirmation_ref"]:
                            _clear_place(stop)
            _reuse_origin(db, actor, state)
        _sync_nearby(state)
        _sync_legs(state)
    for index, stop in enumerate(state["stops"]):
        replacement = stop.get("replacement_place_query")
        if not replacement and (search_only or stop["confirmation_ref"] or stop["candidates"] or stop.get("reuse_origin")):
            continue
        if not replacement and stop.get("lookup_error") and stop.get("nearby_after_previous"):
            continue
        try:
            if replacement or stop.get("nearby_after_previous"):
                anchor = _nearby_anchor(state["stops"], index)
                if not anchor or anchor["place"] is None:
                    continue
                keyword = replacement or stop.get("place_query")
                data = _search_dining(nearby, stop["stop_id"], anchor["place"]["coordinates"], keyword)
                module = "nearby"
                nearest = sorted(data.data.places, key=lambda item: (item.distance_m is None, item.distance_m or 0))[:3]
                candidates = [LocationCandidate.model_validate({
                    **item.model_dump(), "address": item.address or "", "type": item.type or "",
                }) for item in nearest]
            elif stop.get("place_query"):
                data = location.search_location(LocationQuery(keyword=stop["place_query"]))
                module = "location"
                candidates = [*data.data.exact_match, *data.data.fuzzy_match][:8]
            else:
                continue
        except ServiceError as exc:
            if replacement:
                raise
            issue = exc.error.model_dump(mode="json")
            if stop.get("nearby_after_previous"):
                issue["details"] = {**(issue.get("details") or {}), "stop_id": stop["stop_id"]}
            stop["lookup_error"] = issue
            if exc.status == 429:
                break
            continue
        stop.pop("replacement_place_query", None)
        if data.meta.source != "real" or not candidates:
            continue
        evidence = [Evidence[LocationCandidate](source="real", data=item) for item in candidates]
        actor.issue_candidates(evidence)
        stop["candidates"] = [item.model_dump(mode="json") for item in evidence]
        if not stop["confirmation_ref"]:
            stop["place_status"] = "needs_confirmation"
        stop.pop("lookup_error", None)
        if module not in state["tool_modules"]:
            state["tool_modules"].append(module)


def _query_routes(actor, state, *, restaurant=None, preserve_on_error=False):
    from .registry import route

    limited = False
    for leg in state["legs"]:
        if restaurant and restaurant not in (leg["from_stop_id"], leg["to_stop_id"]):
            continue
        mode = leg["requested_mode"]
        if not mode or not all(leg["endpoints"]) or limited:
            continue
        if leg.get("selected") or (leg.get("group") and leg.get("group_expiry", 0) > time()):
            continue
        with transaction() as db:
            origin, destination = (_lookup_place(db, actor, ref) for ref in leg["endpoints"])
        error = None
        try:
            options = route.get_candidates(origin, destination, mode)
        except ServiceError as exc:
            if preserve_on_error:
                raise ServiceError(exc.status, exc.error.code,
                                   f"餐厅相邻路线查询失败，原行程已保留。{exc.error.message}", exc.error.details) from exc
            options, error = [], exc.error
            limited = exc.status == 429
        if preserve_on_error and not options:
            raise ServiceError(422, "NO_ROUTE", "餐厅相邻路线暂无可用方案，原行程已保留")
        group = issue_group(actor, origin, destination, mode, options, error, leg_id=leg["leg_id"]).model_dump(mode="json")
        group.update(from_stop_id=leg["from_stop_id"], to_stop_id=leg["to_stop_id"])
        expiry = int(time()) + 30
        if options:
            from ..schemas.trips import RouteSelection
            selection, _, _ = route_for_view({**leg, "group": group, "group_expiry": expiry})
            with transaction() as db:
                row, _ = load_selection(db, actor, RouteSelection.model_validate(selection))
            expiry = row["expires_at"]
            if "route" not in state["tool_modules"]:
                state["tool_modules"].append("route")
        leg.update(group=group, group_expiry=expiry, selected=None)


def project(state, plan_id, revision, operations=(), *, message=None, missing=()):
    legs, groups, issues = [], [], []
    for leg in state["legs"]:
        selection, option, basis = route_for_view(leg)
        group = leg.get("group")
        if group and (leg["group_expiry"] > time() or basis == "user_selected"):
            groups.append(group)
            if group.get("error"):
                issues.append(group["error"])
        status = ("available" if option else "blocked_by_place" if not all(leg["endpoints"])
                  else "unavailable" if group and leg["group_expiry"] > time() and group.get("error") else "awaiting_route")
        legs.append({**{field: leg[field] for field in ("leg_id", "from_stop_id", "to_stop_id", "requested_mode")},
                     "status": status, "transport_mode": leg["requested_mode"] if option else None,
                     "duration_s": option["duration_s"] if option else None,
                     "duration_source": ("route_estimate" if option["estimate_only"] else "route_option") if option else "unknown",
                     **({"selection": selection, "selection_basis": basis} if selection else {})})
    stops, time_issues = calculate_timeline(state["stops"], legs, state["time_window"])
    issues.extend(time_issues)
    groups_of_places = []
    unresolved = False
    for index, stop in enumerate(stops, 1):
        stop["sequence"] = index
        candidates = stop.pop("candidates")
        if candidates and (stop["place_status"] == "needs_confirmation" or stop.get("activity_type") == "dining"):
            groups_of_places.append({"stop_id": stop["stop_id"], "candidates": candidates})
        if stop["place_status"] != "confirmed":
            unresolved = True
        if "lookup_error" in stop:
            issues.append(stop.pop("lookup_error"))
        for private in ("nearby_after_previous", "nearby_anchor_ref", "reuse_origin", "replacement_place_query"):
            stop.pop(private, None)
    missing = list(dict.fromkeys([*missing, *([] if state["travel_date"] else ["travel_date"])]))
    status = "needs_confirmation" if unresolved else "needs_input" if missing or not stops else "completed"
    complete_timeline = bool(stops and all(stop["arrival_at"] is not None for stop in stops[1:])
                             and stops[0]["departure_at"] is not None and not unresolved
                             and all(leg["duration_s"] is not None for leg in legs))
    return StructuredAgentResult.model_validate({
        "status": status, "message": message or ("请确认尚未确定的停靠地点。" if unresolved else "已返回当前行程规划。"),
        "missing_fields": missing, "tool_modules": state["tool_modules"], "route": None, "leg_routes": groups,
        "operation_results": list(operations), "trip_plan": {
            "travel_advice": _current_advice(state, revision),
            "plan_context": {"plan_id": str(plan_id), "revision": revision}, "title": state["title"],
            "travel_date": state["travel_date"], "time_window": state["time_window"], "stops": stops, "legs": legs,
            "stop_candidates": groups_of_places, "issues": issues,
            "timeline_status": "conflict" if time_issues else "estimated" if complete_timeline else "partial",
        },
    })


def _new_state(intent):
    window = intent.time_window
    state = {"title": intent.title, "travel_date": intent.travel_date.isoformat() if intent.travel_date else None,
             "time_window": window.model_dump(mode="json", exclude_none=True, include={"start_at", "end_at"}) if window else {},
             "stops": [], "legs": [], "tool_modules": [], "default_mode": intent.requested_mode}
    for proposed in intent.stops:
        stop = _stop(proposed)
        # A departure or return by itself is not an activity.
        activity = proposed.activity_type
        if proposed.role in ("origin", "return") and activity == "other" and proposed.activity_source != "user_explicit":
            activity = None
        stop.update(activity_type=activity,
                    activity_source=(proposed.activity_source or "user_implied") if activity else None,
                    duration_source=(proposed.duration_source if proposed.duration_source != "unknown" else "agent_estimate")
                    if proposed.stay_duration_s is not None else "unknown",
                    nearby_after_previous=proposed.activity_type == "dining" and (
                        proposed.nearby_after_previous or _generic_dining(proposed.place_query)),
                    reuse_origin=proposed.role == "return" and proposed.reuse_origin)
        state["stops"].append(stop)
    # Only normalize a new, unambiguous out-and-back hike. Never re-role an existing Plan.
    stops = state["stops"]
    if ([s["role"] for s in stops] == ["origin", "waypoint", "waypoint", "return"]
            and stops[1]["activity_type"] == "hiking" and stops[2]["activity_type"] == "dining"
            and stops[2]["nearby_after_previous"]):
        stops[1]["role"] = "destination"
    _validate_structure(state)
    _sync_legs(state)
    return state


def _envelope(result):
    return Success[StructuredAgentResult](data=result, meta=ResponseMeta(source="real", module="agent"))


def read(actor, plan_id):
    with transaction() as db:
        active_session(db, actor)
        row, state = load_plan(db, actor, plan_id)
    return _envelope(project(state, plan_id, row["revision"]))


def _current_advice(state, revision):
    advice = state.get("travel_advice")
    return advice if advice and advice["plan_revision"] == revision else None


def snapshot_for_draft(db, actor, context):
    row, state = load_plan(db, actor, context.plan_id)
    check_revision(row, context.revision)
    plan = project(state, context.plan_id, row["revision"]).trip_plan
    if (not plan.stops or not any(stop.role == "destination" for stop in plan.stops)
            or not plan.travel_date or plan.timeline_status == "conflict"):
        raise ServiceError(422, "PLAN_NOT_READY", "请先确认主要目的地、出行日期及行程时间")
    if any(stop.place is None for stop in plan.stops):
        raise ServiceError(422, "PLAN_NOT_READY", "请先确认所有停靠地点")
    for stop in plan.stops:
        _lookup_place(db, actor, stop.confirmation_ref)
    legs = []
    for leg in state["legs"]:
        selected = leg.get("selected")
        if selected is None:
            raise ServiceError(422, "PLAN_NOT_READY", "请先为每个路段选择方案", {"leg_id": leg["leg_id"]})
        if selected["expires_at"] <= time():
            raise ServiceError(410, "ROUTE_REFERENCE_EXPIRED", "路线选择已过期，请重新选择",
                               {"leg_id": leg["leg_id"]})
        option = selected["snapshot"]
        legs.append(TripLeg.model_validate({
            "id": leg["leg_id"], "from_stop_id": leg["from_stop_id"], "to_stop_id": leg["to_stop_id"],
            "route_status": "available", "requested_mode": leg["requested_mode"], "transport_mode": leg["requested_mode"],
            "route_estimate" if option["estimate_only"] else "route": option,
        }))
    stops = []
    for index, stop in enumerate(plan.stops):
        stops.append(TripStop.model_validate({
            **stop.place.model_dump(), "id": stop.stop_id, "sequence": stop.sequence,
            "arrival_at": stop.arrival_at, "departure_at": stop.departure_at, "stay_duration_s": stop.stay_duration_s,
            "notes": stop.notes or None, "outbound_mode": legs[index].requested_mode if index < len(legs) else None,
            "structured_stop": stop.model_dump(mode="json", include=set(StopFacts.model_fields)),
        }))
    return TripSnapshot.model_validate({
        "title": plan.title, "travel_date": plan.travel_date, **plan.time_window,
        "stops": stops, "legs": legs, "alerts": [], "travel_advice": plan.travel_advice,
    })


def execute(actor, request, key=None):
    context = request.plan_context
    operation_request = isinstance(request, StructuredOperations)
    if operation_request and key is None:
        raise _error("行程操作需要 Idempotency-Key")
    scope = operation_scope(actor, context, key) if key else None
    with transaction(write=bool(scope)) as db:
        session_expiry = active_session(db, actor)
        row, current = load_plan(db, actor, context.plan_id) if context else (None, None)
        expiry = row["expires_at"] if row else min(session_expiry, int(time()) + PLAN_TTL)
        reservation = None
        if scope:
            reservation, replay = reserve(db, actor, scope, request.model_dump(mode="json"), expiry)
            if replay is not None:
                return Success[StructuredAgentResult].model_validate(replay)
        if row:
            check_revision(row, context.revision)
    try:
        plan_id = str(context.plan_id) if context else str(uuid4())
        message, missing = None, ()
        operations, results = (), []
        state = deepcopy(current)
        if operation_request:
            operations = request.plan_operations
        else:
            actor.admit()
            summary = None if current is None else {
                "title": current["title"], "travel_date": current["travel_date"], "time_window": current["time_window"],
                "stops": [{field: value for field, value in stop.items() if field in {
                    "stop_id", "role", "activity_type", "stay_duration_s", "place_query", "arrival_at", "departure_at", "notes",
                }} for stop in current["stops"]],
                "legs": [{field: leg[field] for field in ("leg_id", "from_stop_id", "to_stop_id", "requested_mode")}
                         for leg in current["legs"]],
            }
            intent = understand(request, summary)
            message, missing = intent.message, intent.missing_fields
            if context:
                if missing or any(op.op in ("confirm_place", "select_route") for op in intent.operations):
                    message = ("请先补充修改所需信息或在页面明确选择地点、路线。"
                               if not missing else message)
                else:
                    operations = intent.operations
                if operations and not key:
                    raise _error("自然语言修改行程需要 Idempotency-Key")
                if not operations:
                    message += "\n本轮未修改行程。"
            else:
                state = _new_state(intent)
            if "agent" not in state["tool_modules"]:
                state["tool_modules"].append("agent")
        if operations:
            results = _apply(actor, state, operations)
            if not operation_request:
                message = "已按请求更新行程。请核对变化及待确认地点。"
        restaurant = None
        original_restaurant = None
        if current and len(operations) == 1 and operations[0].op == "confirm_place":
            stop_id = operations[0].stop_id
            original = _find(current["stops"], "stop_id", stop_id)
            if original.get("activity_type") == "dining":
                restaurant = str(stop_id)
                original_restaurant = original.get("confirmation_ref")
        candidate_search_only = bool(current and operations) and all(
            operation.op == "update_stop" and _restaurant_search(
                _find(current["stops"], "stop_id", operation.stop_id),
                operation.changes.model_dump(exclude_unset=True)
            )
            for operation in operations
        )
        # Searching for replacement candidates leaves all selected routes intact.
        if not context or operations:
            _discover_places(actor, state, search_only=candidate_search_only)
            if not candidate_search_only:
                _query_routes(actor, state, restaurant=restaurant, preserve_on_error=bool(original_restaurant))
        changed = current is None or state != current
        revision = (context.revision + int(changed)) if context else 1
        if context and changed:
            if candidate_search_only and _current_advice(state, context.revision):
                state["travel_advice"]["plan_revision"] = revision
            else:
                state.pop("travel_advice", None)
            state.pop("travel_advice_request", None)
        result = _envelope(project(state, plan_id, revision, results, message=message, missing=missing))
        with transaction(write=True) as db:
            active_session(db, actor)
            if context:
                latest, _ = load_plan(db, actor, plan_id)
                check_revision(latest, context.revision)
                if changed:
                    db.execute("UPDATE agent_structured_plans SET revision=?, plan_json=? WHERE id=?",
                               (revision, encode(state), plan_id))
            else:
                db.execute("INSERT INTO agent_structured_plans VALUES (?,?,?,?,?,?)",
                           (plan_id, actor.user_id, actor.session_digest, revision, expiry, encode(state)))
            if scope:
                complete(db, scope, reservation, result.model_dump(mode="json"), expiry)
        return result
    except Exception:
        if scope:
            with transaction(write=True) as db:
                release(db, scope, reservation)
        raise
