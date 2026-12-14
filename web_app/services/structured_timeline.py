from datetime import datetime, timedelta
from time import time


def route_for_view(leg):
    chosen = leg.get("selected")
    if chosen and chosen["expires_at"] > time():
        return chosen["selection"], chosen["snapshot"], "user_selected"
    group = leg.get("group")
    if not group or leg.get("group_expiry", 0) <= time() or not group["route_options"]:
        return None, None, None
    option = group["route_options"][0]
    selection = {field: group[field] for field in ("leg_id", "route_search_id", "from_confirmation_ref",
                                                   "to_confirmation_ref")}
    field = "estimate_ref" if option["estimate_only"] else "selected_route_ref"
    selection[field] = option.get("estimate_ref") or option["route_ref"]
    return selection, option, "recommended"


def _instant(value):
    return datetime.fromisoformat(value) if value else None


def calculate_timeline(stops, legs, window):
    scheduled, issues = [], []
    start, end = (_instant(window.get(key)) for key in ("start_at", "end_at"))
    previous_departure = None

    def conflict(stop, message):
        issues.append({"code": "TIMELINE_CONFLICT", "message": message, "details": {"stop_id": stop["stop_id"]}})

    for index, stop in enumerate(stops):
        result = dict(stop)
        constraints = stop["time_constraints"]
        arrival = _instant(stop.get("arrival_at"))
        departure = _instant(stop.get("departure_at"))
        stay = stop.get("stay_duration_s")
        duration_source = stop["duration_source"]
        arrival_source = "user_specified" if arrival else "unknown"
        departure_source = "user_specified" if departure else "unknown"
        earliest_arrival = _instant(constraints.get("earliest_arrival_at"))
        earliest_departure = _instant(constraints.get("earliest_departure_at"))
        predicted = None
        if index and previous_departure and legs[index - 1]["duration_s"] is not None:
            predicted = previous_departure + timedelta(seconds=legs[index - 1]["duration_s"])
            if earliest_arrival:
                predicted = max(predicted, earliest_arrival)
            if arrival and arrival < predicted:
                conflict(stop, "用户指定的到达时间早于所选交通方案的最早到达时间")
            elif arrival is None:
                arrival, arrival_source = predicted, "backend_calculated"
        if not index and departure is None and start:
            departure, departure_source = start, "backend_calculated"
        if stay is None and arrival and departure and arrival_source == departure_source == "user_specified":
            if departure >= arrival:
                stay = int((departure - arrival).total_seconds())
                duration_source = "derived_from_user_times"
        if departure is None and arrival and stay is not None:
            departure, departure_source = arrival + timedelta(seconds=stay), "backend_calculated"
            if earliest_departure and departure < earliest_departure:
                departure = earliest_departure
        if arrival and departure:
            seconds = (departure - arrival).total_seconds()
            if seconds < 0 or (stay is not None and seconds < stay):
                conflict(stop, "到离时间无法覆盖本站停留时长")
        for instant, low, high in ((arrival, "earliest_arrival_at", "latest_arrival_at"),
                                   (departure, "earliest_departure_at", "latest_departure_at")):
            if instant and ((_instant(constraints.get(low)) and instant < _instant(constraints[low]))
                            or (_instant(constraints.get(high)) and instant > _instant(constraints[high]))
                            or (start and instant < start) or (end and instant > end)):
                conflict(stop, "计算时间超出用户指定的时段")
        result.update(arrival_at=arrival.isoformat() if arrival else None, arrival_source=arrival_source,
                      departure_at=departure.isoformat() if departure else None, departure_source=departure_source,
                      stay_duration_s=stay, duration_source=duration_source)
        scheduled.append(result)
        previous_departure = departure

    # Check whether the known remaining travel/stay can meet a later fixed deadline.
    latest = end
    for index in range(len(stops) - 1, -1, -1):
        stop, calculated = stops[index], scheduled[index]
        limits = [value for value in (latest, _instant(stop["time_constraints"].get("latest_departure_at")),
                                       _instant(stop.get("departure_at"))) if value is not None]
        latest_departure = min(limits) if limits else None
        explicit_arrival = _instant(stop.get("arrival_at"))
        latest_arrival = _instant(stop["time_constraints"].get("latest_arrival_at"))
        if latest_departure and calculated["stay_duration_s"] is not None:
            derived = latest_departure - timedelta(seconds=calculated["stay_duration_s"])
            latest_arrival = min(latest_arrival, derived) if latest_arrival else derived
        elif index == len(stops) - 1 and latest_departure and calculated["stay_duration_s"] is None:
            latest_arrival = min(latest_arrival, latest_departure) if latest_arrival else latest_departure
        if explicit_arrival:
            latest_arrival = min(latest_arrival, explicit_arrival) if latest_arrival else explicit_arrival
        if latest_departure and _instant(calculated["departure_at"]) and _instant(calculated["departure_at"]) > latest_departure:
            conflict(stop, "已有出发时间无法满足下游的时间约束")
        if index:
            duration = legs[index - 1]["duration_s"]
            latest = latest_arrival - timedelta(seconds=duration) if latest_arrival and duration is not None else None
    return scheduled, issues
