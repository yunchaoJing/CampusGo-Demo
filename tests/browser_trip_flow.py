"""Optional browser regression. Run with Playwright and Microsoft Edge installed."""

import os
import socket
import tempfile
import time
from threading import Thread
from pathlib import Path
from unittest.mock import Mock, patch

import uvicorn
import requests
from playwright.sync_api import expect, sync_playwright

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from web_app import storage
from web_app.main import app
from tests.test_route_provider import TRANSIT, WALK
from tests.browser_agent_flow import verify_agent
from tests.browser_planner_v4 import verify_planner_v4
from tests.browser_route_options import verify_route_options


def amap_nearby_fixture(url, *, params, timeout):
    assert url.endswith("/v3/place/around")
    response = Mock(status_code=200, ok=True, headers={})
    keyword = params.get("keywords")
    if keyword == "触发限流":
        response.status_code = 429
        response.ok = False
        response.headers = {"Retry-After": "17"}
    elif keyword == "没有结果":
        response.json.return_value = {"status": "1", "pois": []}
    else:
        assert params["location"] == "113.930000,22.500000" and params["radius"] == 1000
        assert keyword == "咖啡店"
        response.json.return_value = {"status": "1", "pois": [
            {"name": "浏览器测试咖啡店", "address": "校园路 1 号", "location": "113.931,22.501",
             "distance": "0", "type": "餐饮服务;咖啡厅", "typecode": "050500"},
        ]}
    return response


def verify_trip_flow(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(5000)
        places = {
            "地点甲": {"name": "地点甲", "address": "南山区", "type": "学校;高等院校",
                       "latitude": 22.50, "longitude": 113.93, "coordinate_system": "GCJ-02"},
            "地点乙": {"name": "地点乙", "address": "罗湖区", "type": "公园",
                       "latitude": 22.56, "longitude": 114.13, "coordinate_system": "GCJ-02"},
        }
        calls = []

        def search(route):
            query = route.request.post_data_json["keyword"]
            candidates = list(places.values()) if query == "地点甲" else [places[query]]
            route.fulfill(json={"success": True, "exact_match": [], "fuzzy_match": candidates})

        def weather(route):
            payload = route.request.post_data_json
            calls.append(payload)
            if payload["start_hour"] == 12:
                route.fulfill(json={"success": False, "error": "天气上游暂时不可用"})
                return
            rainy = payload["longitude"] == places["地点乙"]["longitude"]
            rows = [
                {"time": f"{payload['date']}T{hour:02d}:00", "temperature": 22 + hour / 10,
                 "precipitation_probability": 65 if rainy and hour in (15, 16) else 20,
                 "precipitation": 0.7 if rainy and hour == 18 else 0, "wind_speed": 8}
                for hour in range(payload["start_hour"], payload["end_hour"] + 1)
            ]
            route.fulfill(json={"success": True, "weather": rows,
                                "summary": {"data_quality": {"complete": True}}})

        page.route("**/api/location/search", search)
        page.route("**/api/weather", weather)
        page.goto(url + "?view=legacy")
        expect(page.locator("#capabilitiesStatus")).to_contain_text("综合出行建议 待接入")
        expect(page.locator("#capabilitiesStatus")).not_to_contain_text("路线规划")
        expect(page.locator("#nearbyPanel")).to_be_hidden()
        weather_button = page.locator("#weather")
        expect(weather_button).to_be_disabled()
        page.fill("#keyword", "地点甲")
        page.click("#search")
        expect(page.locator(".candidate")).to_have_count(2)
        expect(page.locator(".candidate").first).to_contain_text("高等院校")
        page.locator(".candidate").first.click()
        expect(page.locator("#placeResults")).to_be_hidden()
        expect(page.locator("#searchForm")).to_be_hidden()
        expect(page.locator("#destinationName")).to_have_text("地点甲")
        expect(page.locator("#nearbyPanel")).to_be_visible()
        expect(page.locator("#nearbyForm")).to_be_hidden()
        page.locator("#nearbyPanel summary").click()
        expect(page.locator("#nearbyForm")).to_be_visible()
        page.get_by_role("button", name="咖啡店", exact=True).click()
        page.select_option("#nearbyRadius", "1000")
        page.click("#nearbySearch")
        expect(page.locator("#nearbyResults")).to_contain_text("浏览器测试咖啡店")
        expect(page.locator("#nearbyResults")).to_contain_text("校园路 1 号")
        expect(page.locator("#nearbyResults")).to_contain_text("咖啡厅")
        expect(page.locator("#nearbyResults")).to_contain_text("0 米")
        page.fill("#nearbyKeyword", "没有结果")
        page.click("#nearbySearch")
        expect(page.locator("#nearbyStatus")).to_contain_text("附近暂未找到符合条件的地点")
        expect(page.locator("#nearbyResults li")).to_have_count(0)
        page.fill("#nearbyKeyword", "触发限流")
        page.click("#nearbySearch")
        expect(page.locator("#nearbyStatus")).to_contain_text("建议等待 17 秒")
        weather_button.click()
        expect(page.locator(".temperature")).to_have_text("22.8–24 °C")
        expect(page.locator(".rain-note")).to_have_count(0)
        expect(page.locator(".station-forecast table")).to_have_count(0)

        page.click("#changeDestination")
        expect(page.locator("#nearbyPanel")).to_be_hidden()
        expect(page.locator("#searchForm")).to_be_visible()
        expect(page.locator(".temperature")).to_have_count(0)
        page.fill("#keyword", "地点乙")
        page.click("#search")
        page.locator(".candidate").click()
        expect(page.locator("#destinationName")).to_have_text("地点乙")
        expect(page.locator("#nearbyCenter")).to_contain_text("地点乙")
        expect(page.locator("#nearbyStatus")).to_be_empty()
        weather_button.click()
        expect(page.locator(".rain-note")).to_contain_text("15:00–16:00、18:00")
        assert calls[-1]["longitude"] == 114.13 and calls[-1]["latitude"] == 22.56

        page.fill("#date", "2026-12-08")
        page.select_option("#start", "12")
        expect(page.locator(".temperature")).to_have_count(0)
        weather_button.click()
        expect(page.locator('[data-stop-weather][data-weather-state="error"]')).to_have_text("天气上游暂时不可用")
        expect(page.locator("#confirmRoutes")).to_be_hidden()
        page.select_option("#start", "15")
        page.select_option("#end", "17")
        weather_button.click()
        expect(page.locator(".rain-note")).to_contain_text("15:00–16:00")
        assert (calls[-1]["date"], calls[-1]["start_hour"], calls[-1]["end_hour"]) == ("2026-12-08", 15, 17)

        page.click("#previewRoutes")
        page.click("#authSwitch")
        page.fill("#username", "浏览器测试")
        password = "temporary-test-password"
        page.fill("#password", password)
        page.click("#authSubmit")
        expect(page.locator("#authMsg")).to_contain_text("注册成功")
        page.fill("#password", password)
        page.click("#authSubmit")
        expect(page.locator("#accountName")).to_have_text("浏览器测试")
        saves = []
        page.on("request", lambda request: saves.append(request) if
                request.url.endswith("/api/plans") and request.method == "POST" else None)
        page.click("#previewRoutes")
        expect(page.locator("#routePreview .preview-stop")).to_contain_text("地点乙")
        expect(page.locator("#confirmRoutes")).to_be_enabled()
        assert page.request.get(url + "/api/plans").json()["plans"] == []
        with page.expect_request(lambda request: request.url.endswith("/api/plans") and request.method == "POST") as saved:
            page.locator("#confirmRoutes").evaluate("(button) => { button.click(); button.click(); }")
        assert saved.value.post_data_json["destination_lon"] == 114.13
        expect(page.locator("#plans")).to_contain_text("2026-12-08 · 15:00–17:00")
        expect(page.locator("#confirmRoutes")).to_be_hidden()
        expect(page.locator(".plan-row")).to_have_count(1)
        assert len(saves) == 1

        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            expect(page.locator(".rain-note")).to_be_visible()
        page.reload()
        expect(page.locator("#accountName")).to_have_text("浏览器测试")
        expect(page.locator("#plans")).to_contain_text("2026-12-08 · 15:00–17:00")
        page.locator(".delete-plan").click()
        expect(page.locator("#deleteDescription")).to_have_text("确定删除这条出行计划吗？删除后无法恢复。")
        page.click("#cancelDelete")
        expect(page.locator(".plan-row")).to_have_count(1)
        page.route("**/api/plans/*", lambda route: route.fulfill(
            status=503, json={"detail": "删除服务暂时不可用"},
        ), times=1)
        page.locator(".delete-plan").click()
        page.click("#confirmDelete")
        expect(page.locator("#deleteError")).to_have_text("删除服务暂时不可用")
        expect(page.locator(".plan-row")).to_have_count(1)
        page.click("#confirmDelete")
        expect(page.locator("#plansFeedback")).to_have_text("出行计划已删除。")
        expect(page.locator(".plan-row")).to_have_count(0)
        expect(page.locator("#plansEmpty")).to_contain_text("还没有保存出行计划")
        page.reload()
        expect(page.locator("#plansEmpty")).to_be_visible()
        expect(page.locator(".plan-row")).to_have_count(0)
        page.click("#logout")
        expect(page.locator("#accountName")).to_have_text("游客")
        assert not errors, errors
        browser.close()


def amap_fixture(url, *, params, timeout, **kwargs):
    if url.endswith("/v3/place/around"):
        return amap_nearby_fixture(url, params=params, timeout=timeout)
    origin = params["origin"].split(",")[0]
    destination = params["destination"].split(",")[0]
    if origin == "113.950000":
        return Mock(status_code=429, headers={"Retry-After": "17"})
    if destination == "113.970000":
        raise requests.Timeout("browser fixture")
    if destination == "113.960000":
        return Mock(status_code=200, json=Mock(return_value={"status": "1", "route": {"paths": []}}))
    if url.endswith("/v3/direction/walking"):
        return Mock(status_code=200, json=Mock(return_value=WALK))
    assert url.endswith("/v3/direction/transit/integrated")
    return Mock(status_code=200, json=Mock(return_value=TRANSIT))


def verify_routes(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        places = {"深圳大学": 113.93, "公园": 113.94, "途经咖啡店": 113.95,
                  "无路线地点": 113.96, "超时地点": 113.97, "观景点": 113.98, "新终点": 113.99}
        route_requests, weather_requests, nearby_requests, destination_requests = [], [], [], []

        def place(name):
            return {"name": name, "address": "深圳", "coordinate_system": "GCJ-02",
                    "longitude": places[name], "latitude": 22.53}

        def search(route):
            name = route.request.post_data_json["keyword"]
            route.fulfill(json={"success": True, "data": {"exact_match": [place(name)], "fuzzy_match": []}})

        def destination(route):
            name = route.request.post_data_json["keyword"]
            destination_requests.append(name)
            route.fulfill(json={"success": True, "exact_match": [place(name)], "fuzzy_match": []})

        def nearby(route):
            payload = route.request.post_data_json
            current = payload["longitude"]
            nearby_requests.append(payload)
            name = "途经咖啡店" if current == 113.94 else "观景点" if current == 113.93 else "新终点"
            route.fulfill(json={"success": True, "meta": {"source": "real"},
                                "data": {"places": [{**place(name), "distance_m": 50}]}})

        def weather(route):
            payload = route.request.post_data_json
            weather_requests.append(payload)
            longitude = payload["longitude"]
            if longitude == 113.95:
                route.fulfill(json={"success": False, "error": "模拟预报暂不可用"})
                return
            if longitude == 113.98:
                route.fulfill(json={"success": True, "weather": []})
                return
            hours = range(payload["start_hour"], payload["end_hour"] + 1)
            route.fulfill(json={"success": True, "weather": [
                {"time": f"{payload['date']}T{hour:02d}:00", "temperature": 22 if longitude == 113.93 else 24,
                 "precipitation_probability": 20, "precipitation": 0, "wind_speed": 8}
                for hour in hours
            ], "summary": {"data_quality": {"complete": True}}})

        def log_routes(request):
            if request.url.endswith("/api/routes") and request.method == "POST":
                data = request.post_data_json
                route_requests.append((data["origin"]["longitude"], data["destination"]["longitude"]))

        page.on("request", log_routes)
        page.route("**/api/location", search)
        page.route("**/api/location/search", destination)
        page.route("**/api/nearby", nearby)
        page.route("**/api/weather", weather)
        page.goto(url + "?view=legacy")
        page.get_by_role("link", name="路线规划").click()
        stops = page.locator(".route-stop")

        def choose_origin(name):
            row = stops.first
            row.locator("[data-keyword]").fill(name)
            row.locator("[data-search]").click()
            row.locator(".candidate").get_by_text(name).click()

        def choose_destination(name):
            if page.locator("#changeDestination").is_visible():
                page.click("#changeDestination")
            page.fill("#keyword", name)
            page.click("#search")
            page.locator("#candidates .candidate").get_by_text(name).click()

        choose_origin("深圳大学")
        choose_destination("公园")
        expect(stops.last.locator("[data-keyword]")).to_be_hidden()
        expect(stops.last.locator("[data-stop-status]")).to_contain_text("已选 公园")
        page.click("#findRoutes")
        query = page.locator("#routeResults")
        expect(query).to_contain_text("1.1 公里")
        expect(query).to_contain_text("全程交通约 11 分钟")
        expect(query).not_to_contain_text("向东步行")
        assert destination_requests == ["公园"]
        expect(page.locator("#tripMapCanvas")).to_have_attribute("data-segments", "1")
        request_count = len(route_requests)
        for mode, label in (("cycling", "骑行"), ("subway", "地铁")):
            stops.first.locator("[data-mode]").select_option(mode)
            expect(query).to_contain_text(f"{label}路线待接入")
            expect(page.locator("#tripMapCanvas")).to_have_attribute("data-segments", "0")
        assert len(route_requests) == request_count
        stops.first.locator("[data-mode]").select_option("walking")
        expect(query).to_contain_text("1.1 公里")
        for name, message in (("无路线地点", "没有查到可用路线"), ("超时地点", "路线查询超时")):
            choose_destination(name)
            expect(query).to_contain_text(message)
        choose_destination("公园")
        expect(query).to_contain_text("1.1 公里")
        endpoint = stops.last.locator(".station-nearby")
        assert not endpoint.evaluate("(panel) => panel.open")
        endpoint.locator("summary").click()
        endpoint.get_by_role("button", name="咖啡店", exact=True).click()
        endpoint.get_by_role("button", name="搜索周边").click()
        endpoint.get_by_role("button", name="加入行程").click()
        assert not endpoint.evaluate("(panel) => panel.open")
        expect(stops.last).to_contain_text("已选 公园")
        expect(query.locator(".route-leg")).to_have_count(2)
        expect(query.locator(".route-leg").first).to_contain_text("深圳大学 → 途经咖啡店")
        expect(query.locator(".route-leg").last).to_contain_text("17 秒")
        assert nearby_requests[-1]["longitude"] == 113.94 and nearby_requests[-1]["keyword"] == "咖啡店"

        old_count = len(route_requests)
        origin = stops.first.locator(".station-nearby")
        origin.locator("summary").click()
        origin.get_by_role("button", name="景点", exact=True).click()
        origin.get_by_role("button", name="搜索周边").click()
        origin.get_by_role("button", name="加入行程").click()
        assert not origin.evaluate("(panel) => panel.open")
        expect(query.locator(".route-leg")).to_have_count(3)
        assert route_requests[old_count:] == [(113.93, 113.98), (113.98, 113.95)]
        assert nearby_requests[-1]["longitude"] == 113.93 and nearby_requests[-1]["category"] == "attraction"

        old_count = len(route_requests)
        new_waypoint = stops.nth(1).locator(".station-nearby")
        new_waypoint.locator("summary").click()
        new_waypoint.get_by_role("button", name="餐饮", exact=True).click()
        new_waypoint.get_by_role("button", name="搜索周边").click()
        new_waypoint.get_by_role("button", name="设为终点").click()
        assert not new_waypoint.evaluate("(panel) => panel.open")
        expect(page.locator("#destinationName")).to_have_text("新终点")
        expect(query.locator(".route-leg").last).to_contain_text("途经咖啡店 → 新终点")
        assert route_requests[old_count:] == [(113.95, 113.99)]
        assert nearby_requests[-1]["longitude"] == 113.98 and nearby_requests[-1]["category"] == "dining"
        assert destination_requests == ["公园", "无路线地点", "超时地点", "公园"]
        expect(page.locator("#tripMapCanvas")).to_have_attribute("data-stops", "4")
        expect(page.locator("#tripMapCanvas")).to_have_attribute("data-segments", "2")

        page.fill("#date", "2026-12-10")
        expect(page.locator("#routeDateLabel")).to_contain_text("2026-12-10")
        page.evaluate("""() => {
            window.weatherStates = [];
            new MutationObserver(records => {
              for (const record of records) weatherStates.push(record.target.dataset.weatherState);
            }).observe(document.querySelector('#routeStops'),
              {subtree: true, attributes: true, attributeFilter: ['data-weather-state']});
        }""")
        page.click("#weather")
        expect(stops.first.locator("[data-stop-weather]")).to_contain_text("22 °C")
        expect(stops.nth(1).locator("[data-stop-weather]")).to_have_attribute("data-weather-state", "empty")
        expect(stops.nth(2).locator("[data-stop-weather]")).to_have_attribute("data-weather-state", "error")
        expect(stops.last.locator("[data-stop-weather]")).to_contain_text("24 °C")
        assert "loading" in page.evaluate("weatherStates")
        assert {item["longitude"] for item in weather_requests} == {113.93, 113.95, 113.98, 113.99}
        assert {item["date"] for item in weather_requests} == {"2026-12-10"}

        credentials = {"username": "路线浏览器测试", "password": "browser-test-password"}
        assert page.request.post(url + "/api/auth/register", data=credentials).ok
        page.click("#previewRoutes")
        expect(page.locator("#auth")).to_be_visible()
        page.fill("#username", credentials["username"])
        page.fill("#password", credentials["password"])
        page.click("#authSubmit")
        expect(page.locator("#accountName")).to_have_text(credentials["username"])
        page.click("#previewRoutes")
        expect(page.locator("#routePreview")).to_be_visible()
        expect(page.locator("#routePreviewResults .route-leg")).to_have_count(3)
        expect(page.locator("#routePreviewResults .preview-stop")).to_have_count(4)
        expect(page.locator("#routePreviewResults")).to_contain_text("行程注意事项")
        expect(page.locator("#routePreviewNote")).to_contain_text("2026-12-10")
        expect(page.locator("#routePreviewResults")).to_contain_text("查询次数受限")
        expect(page.locator("#routePreviewResults .preview-stop").last).to_contain_text("24 °C")
        expect(page.locator("#confirmRoutes")).to_be_enabled()
        assert page.locator("#routePreview > :last-child").get_by_role("button", name="确认并保存行程").count() == 1
        assert page.request.get(url + "/api/v3/trips").json()["data"]["items"] == []
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            expect(page.locator("#confirmRoutes")).to_be_visible()
        page.click("#confirmRoutes")
        expect(page.locator("#routeSavedFeedback")).to_contain_text("行程已保存")
        page.reload()
        saved = page.locator("#savedTripList")
        saved.get_by_text("深圳大学 → 新终点").click()
        expect(saved).to_contain_text("途经咖啡店 → 新终点")
        expect(saved).to_contain_text("查询次数受限")
        assert len(page.request.get(url + "/api/v3/trips").json()["data"]["items"]) == 1
        assert not errors, errors
        browser.close()


def main():
    with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        config = uvicorn.Config(app, log_level="warning")
        server = uvicorn.Server(config)
        with (
            patch.object(storage, "DB_PATH", Path(directory) / "browser.sqlite"),
            patch.dict(os.environ, {"AMAP_KEY": "browser-fixture-only", "AMAP_JS_KEY": ""}),
            patch("requests.get", side_effect=amap_fixture),
        ):
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if time.monotonic() >= deadline or not thread.is_alive():
                        raise RuntimeError("Browser test server did not start")
                    time.sleep(0.05)
                verify_trip_flow(f"http://127.0.0.1:{port}")
                verify_routes(f"http://127.0.0.1:{port}")
                verify_agent(f"http://127.0.0.1:{port}")
                verify_route_options(f"http://127.0.0.1:{port}")
                verify_planner_v4(f"http://127.0.0.1:{port}")
            finally:
                server.should_exit = True
                thread.join(timeout=10)
    print("CampusGo V3.1 browser regression and V4 Mock Planner flows passed.")


if __name__ == "__main__":
    main()
