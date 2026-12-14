"""Browser-only fixtures for the shared Agent and Draft route contract."""

from copy import deepcopy
from uuid import UUID

from playwright.sync_api import expect, sync_playwright


def point(longitude):
    return {"latitude": 22.53, "longitude": longitude, "coordinate_system": "GCJ-02"}


def candidate(name, longitude, ref):
    return {"source": "real", "data": {**point(longitude), "name": name,
                                          "confirmation_ref": ref * 32}}


def segment(start, end, mode, distance, duration, transit=None):
    return {"mode": mode, "distance_m": distance, "duration_s": duration,
            "geometry": [start, end], "start_location": start, "end_location": end, "transit": transit}


def option(parts, ref):
    mode = "walking" if len(parts) == 1 else "transit"
    distance = sum(part["distance_m"] for part in parts)
    duration = sum(part["duration_s"] for part in parts)
    return {
        "requested_mode": mode, "route_ref": "rr_" + ref * 32, "estimate_only": False,
        "distance_m": distance, "duration_s": duration, "coordinate_system": "GCJ-02", "segments": parts,
        "geometry": [parts[0]["start_location"], *(part["end_location"] for part in parts)],
        "steps": [{"instruction": part["mode"], "distance_m": part["distance_m"],
                   "duration_s": part["duration_s"]} for part in parts],
        "walking_distance_m": parts[0]["distance_m"], "transfer_count": 0 if mode == "walking" else 1,
    }


def group(leg, search, origin, destination, options):
    result = {
        "leg_id": str(UUID(int=leg)), "route_search_id": str(UUID(int=search)),
        "from_confirmation_ref": origin["data"]["confirmation_ref"],
        "to_confirmation_ref": destination["data"]["confirmation_ref"],
        "requested_mode": options[0]["requested_mode"], "route_options": options,
        "recommendation_reason": "示例：耗时和接驳距离较短",
    }
    if options[0]["estimate_only"]:
        result["recommended_estimate_ref"] = options[0]["estimate_ref"]
    else:
        result["recommended_route_ref"] = options[0]["route_ref"]
    return result


def verify_route_options(url):
    origin = candidate("示例起点", 113.93, "a")
    middle = candidate("示例换乘点", 113.94, "b")
    destination = candidate("示例终点", 113.96, "c")

    def transit_options(end, ref_start):
        return [option([
            segment(point(113.93), point(113.931), "walking", 120 + i, 120),
            segment(point(113.931), point(113.934 + i * .001), "bus", 380 + i, 200, {
                "line_name": f"示例公交 {i + 1} 号线", "departure_stop": "示例上车站",
                "arrival_stop": "示例换乘站", "line_type": "公交", "transfer_info": None,
            }),
            segment(point(113.934 + i * .001), point(end), "subway", 700 + i, 300, {
                "line_name": f"示例地铁 {i + 4} 号线", "departure_stop": "示例换乘站",
                "arrival_stop": "示例下车站", "line_type": "地铁",
                "transfer_info": {"instruction": "示例站内换乘"},
            }),
        ], chr(ord(ref_start) + i)) for i in range(3)]

    estimate = {"estimate_ref": "er_" + "e" * 32, "estimate_only": True,
                "requested_mode": "cycling", "duration_s": 720, "distance_m": None}
    direct = group(1, 11, origin, destination, transit_options(113.96, "f"))
    groups = [group(2, 12, origin, middle, transit_options(113.94, "i")),
              group(3, 13, middle, destination, [estimate])]
    requests = []
    drafts = []
    saved = {}
    expiry_sent = False
    drift_sent = False

    def success(data, model=False):
        meta = {"source": "real", "module": "agent"} if model else {"api_version": "3"}
        return {"success": True, "data": data, "error": None, "meta": meta}

    def agent(route):
        body = route.request.post_data_json
        assert body["route_view"] == "leg_routes"
        requests.append(body)
        data = {"status": "completed", "message": "路线联调 Fixture", "route": None}
        if len(requests) == 1:
            data.update(status="needs_confirmation", candidates=[origin, middle, destination])
        elif len(requests) == 2:
            assert body["confirmed_origin"] == origin and body["confirmed_destination"] == destination
            data["leg_routes"] = [direct]
        else:
            assert body["confirmed_stops"] == [origin, middle, destination]
            assert "confirmed_origin" not in body and "confirmed_destination" not in body
            if len(requests) > 3:
                groups[0] = group(2, 14, origin, middle, transit_options(113.94, "l"))
            data["leg_routes"] = deepcopy(groups)
        route.fulfill(json=success(data, model=True))

    def trips(route):
        nonlocal expiry_sent, drift_sent
        if route.request.method == "GET":
            route.fulfill(json=success({"items": list(saved.values()), "next_cursor": None}))
            return
        raw = route.request.post_data_json
        assert route.request.headers["idempotency-key"]
        assert [stop["outbound_mode"] for stop in raw["stops"]] == ["transit", "cycling", None]
        assert len(raw["route_selections"]) == 2
        drafts.append(raw)
        stops = [{**stop, "id": str(UUID(int=i + 20))} for i, stop in enumerate(raw["stops"])]
        legs = []
        for index, selection in enumerate(raw["route_selections"]):
            bundle = groups[index]
            field = "selected_route_ref" if index == 0 else "estimate_ref"
            assert set(selection) == {"leg_id", "route_search_id", "from_confirmation_ref",
                                      "to_confirmation_ref", field}
            for key in ("leg_id", "route_search_id", "from_confirmation_ref", "to_confirmation_ref"):
                assert selection[key] == bundle[key]
            ref_key = "route_ref" if index == 0 else "estimate_ref"
            chosen = deepcopy(next(item for item in bundle["route_options"] if item[ref_key] == selection[field]))
            del chosen[ref_key]
            legs.append({
                "id": selection["leg_id"], "from_stop_id": stops[index]["id"], "to_stop_id": stops[index + 1]["id"],
                "route_status": "available", "requested_mode": bundle["requested_mode"],
                "transport_mode": bundle["requested_mode"], "route": chosen if index == 0 else None,
                "route_estimate": chosen if index == 1 else None,
            })
        if not expiry_sent:
            expiry_sent = True
            route.fulfill(status=410, json={"error": {"code": "ROUTE_REFERENCE_EXPIRED",
                          "details": {"leg_id": groups[0]["leg_id"]}}})
            return
        if not drift_sent:
            drift_sent = True
            legs[0]["route"]["duration_s"] += 600
        proposal = {"id": "fixture-proposal", "preview_token": "a" * 64, "base_revision_no": None,
                    "candidate": {"title": raw["title"], "travel_date": raw["travel_date"],
                                  "stops": stops, "legs": legs, "alerts": []}}
        saved["candidate"] = proposal["candidate"]
        route.fulfill(status=201, json=success(proposal))

    def save(route):
        assert route.request.post_data_json["preview_token"] == "a" * 64
        saved["itinerary"] = {"id": "fixture-trip", **saved.pop("candidate")}
        route.fulfill(json=success({"trip_id": "fixture-trip", "revision_no": 1}))

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        errors = []
        unexpected_routes = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/agent", agent)
        page.route("**/api/v3/trips", trips)
        page.route("**/api/v3/trips/fixture-trip", lambda route:
                   route.fulfill(json=success(saved["itinerary"])))
        page.route("**/api/v3/plan-proposals/fixture-proposal/confirm", save)
        page.route("**/api/routes", lambda route: (unexpected_routes.append(route.request.url), route.abort()))
        # Disable third-party map tiles and keep the canvas geometry observable.
        page.route("**/api/map/config", lambda route: route.fulfill(json={"key": ""}))
        page.route("**/api/weather/forecast", lambda route: route.fulfill(status=503, json={
            "error": {"code": "MOCK_WEATHER_UNAVAILABLE", "message": "浏览器路线 Fixture"}
        }))
        page.goto(url + "?view=legacy")
        credentials = {"username": "route-options-browser", "password": "browser-test-password"}
        assert page.request.post(url + "/api/auth/register", data=credentials).ok
        page.fill("#agentMessage", "路线联调 Fixture")
        page.click("#agentSend")
        page.fill("#username", credentials["username"])
        page.fill("#password", credentials["password"])
        page.click("#authSubmit")
        expect(page.locator("#accountName")).to_have_text(credentials["username"])
        page.fill("#date", "2027-01-02")
        page.click("#agentSend")
        page.get_by_role("button", name="设为起点：示例起点").click()
        page.get_by_role("button", name="设为目的地：示例终点").click()
        page.click("#agentContinue")
        cards = page.locator(".route-candidates")
        expect(cards.locator(".route-option")).to_have_count(3)
        expect(cards.locator(".recommended")).to_have_count(1)
        expect(cards.locator(".selected")).to_have_count(0)
        cards.get_by_role("button", name="选择公共交通方案 2").click()
        canvas = page.locator("#tripMapCanvas")
        expect(canvas).to_have_attribute("data-modes", "walking bus subway")
        before = canvas.evaluate("(canvas) => canvas.toDataURL()")
        cards.get_by_role("button", name="选择公共交通方案 3").click()
        expect(canvas).to_have_attribute("data-segments", "3")
        assert before != canvas.evaluate("(canvas) => canvas.toDataURL()")
        page.locator(".agent-card").filter(has_text="示例换乘点").get_by_role("button", name="加入途经点").click()
        expect(canvas).to_have_attribute("data-segments", "0")
        page.click("#agentContinue")
        expect(cards).to_have_count(2)
        cards.first.get_by_role("button", name="选择公共交通方案 2").click()
        cards.last.get_by_role("button", name="选择骑行估算").click()
        expect(canvas).to_have_attribute("data-segments", "3")
        expect(canvas).to_have_attribute("data-stops", "3")
        expect(cards.last).to_contain_text("无路线轨迹")
        page.click("#previewRoutes")
        expect(page.locator("#routeStatus")).to_contain_text("引用已失效")
        expect(cards.last.locator(".selected")).to_have_count(1)
        expect(page.locator("#routePreview")).to_be_hidden()
        page.click("#previewRoutes")
        assert len(drafts) == 1
        page.click("#agentContinue")
        cards.first.get_by_role("button", name="选择公共交通方案 3").click()
        expect(cards.last.locator(".selected")).to_have_count(1)
        page.click("#previewRoutes")
        expect(page.locator("#routeStatus")).to_contain_text("草案未保留已选路线")
        expect(page.locator("#routePreview")).to_be_hidden()
        page.click("#previewRoutes")
        expect(page.locator("#routePreview")).to_be_visible()
        expect(page.locator("#routePreviewResults")).to_contain_text("示例地铁 6 号线")
        expect(page.locator("#routePreviewResults")).to_contain_text("骑行估算")
        assert "itinerary" not in saved
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.click("#confirmRoutes")
        expect(page.locator("#routeSavedFeedback")).to_contain_text("行程已保存")
        page.reload()
        page.locator("#savedTripList summary").click()
        expect(page.locator("#savedTripList")).to_contain_text("示例地铁 6 号线")
        expect(page.locator("#savedTripList")).to_contain_text("骑行估算")
        page.get_by_role("button", name="在地图查看此行程").click()
        expect(canvas).to_have_attribute("data-modes", "walking bus subway")
        assert len(drafts) == 3
        assert not unexpected_routes, unexpected_routes
        assert not errors, errors
        browser.close()
