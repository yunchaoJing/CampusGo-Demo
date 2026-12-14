from ..schemas.common import ToolError
from .base import ServiceError
from .route_references import issue_group


def plan_leg_routes(request, actor, confirmed, mode, city):
    from .registry import route

    stops = list(confirmed.values())
    pairs = list(zip(stops, stops[1:]))
    requests = {item.leg_index: item.requested_mode for item in request.leg_requests}
    groups = []
    limited = None
    for index, (origin, destination) in enumerate(pairs):
        if requests and index not in requests:
            continue
        actor.ensure_active()
        requested_mode = requests.get(index, mode)
        options, error = [], limited
        if error is None:
            try:
                options = route.get_candidates(origin, destination, requested_mode, city)
            except ServiceError as exc:
                error = exc.error
                if exc.status == 429:
                    limited = error
        if not options and error is None:
            error = ToolError(code="NO_ROUTE", message="没有查到可用路线")
        groups.append(issue_group(actor, origin, destination, requested_mode, options, error))
    return groups


def route_summary(groups):
    """Send the model only route facts needed for explanation."""
    return [{
        "requested_mode": group.requested_mode,
        "recommendation_reason": group.recommendation_reason,
        "error": group.error.model_dump() if group.error else None,
        "route_options": [option.model_dump(exclude={
            "route_ref", "estimate_ref", "geometry", "segments", "steps",
        }) for option in group.route_options],
    } for group in groups]
