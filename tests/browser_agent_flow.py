"""Frontend Agent contract simulation exercised alongside the existing app."""
from playwright.sync_api import expect, sync_playwright


def verify_agent(url):
    def point(longitude):
        return {"latitude": 22.53, "longitude": longitude, "coordinate_system": "GCJ-02"}

    def candidate(name, longitude, reference):
        return {"source": "real", "data": {**point(longitude), "name": name, "address": "深圳",
                                          "confirmation_ref": reference}}

    origin = candidate("浏览器样本起点", 113.93, "session-signed-origin")
    destination = candidate("浏览器样本终点", 113.94, "session-signed-destination")

    def answer(status, message, **evidence):
        return {"success": True, "data": {"status": status, "message": message, **evidence},
                "meta": {"source": "real", "module": "agent"}}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        requests = []

        def agent(route):
            body = route.request.post_data_json
            requests.append(body)
            attempt = len(requests)
            if attempt == 1:
                route.fulfill(status=429, json={"error": {"code": "AGENT_RATE_LIMITED", "message": "fixture",
                                                         "details": {"retry_after_seconds": 17}}})
            elif attempt == 2:
                route.fulfill(status=502, json={"error": {"code": "UPSTREAM_ERROR", "message": "fixture"}})
            elif attempt == 3:
                route.fulfill(status=504, json={"error": {"code": "UPSTREAM_TIMEOUT", "message": "fixture"}})
            elif attempt == 4:
                route.fulfill(json=answer("needs_confirmation", "请分别确认起点与终点",
                                           candidates=[origin, destination], tool_modules=["location"]))
            elif attempt == 5:
                assert body["confirmed_origin"] == origin
                assert body["confirmed_destination"] == destination
                assert [item["role"] for item in body["history"]] == ["user", "assistant"]
                route.fulfill(json=answer("completed", "已找到步行方案与周边地点", tool_modules=["route", "weather", "nearby"],
                    route={"source": "real", "data": {"mode": "walking", "routes": [{
                        "duration_s": 660, "distance_m": 1100, "coordinate_system": "GCJ-02",
                        "geometry": [point(113.93), point(113.935), point(113.94)], "steps": []
                    }]}},
                    weather={"source": "real", "data": {**point(113.94), "date": "2027-01-02", "weather": [
                        {"time": f"2027-01-02T{hour:02d}:00", "temperature": 23,
                         "precipitation_probability": 0, "precipitation": 0, "wind_speed": 3, "humidity": 67}
                        for hour in range(8, 11)
                    ], "summary": {"data_quality": {"complete": True}}}},
                    nearby={"source": "real", "data": {"places": [
                        {**point(113.95), "name": "浏览器样本咖啡店", "address": "深圳"}
                    ]}}))
            else:
                assert "confirmed_destination" not in body
                route.fulfill(status=401, json={"error": {"code": "AUTH_REQUIRED", "message": "fixture"}})

        page.route("**/api/agent", agent)
        page.goto(url + "?view=legacy")
        credentials = {"username": "agent-browser", "password": "browser-test-password"}
        assert page.request.post(url + "/api/auth/register", data=credentials).ok
        page.get_by_role("link", name="出行助手", exact=True).click()
        page.fill("#agentMessage", "帮我规划校园出行")
        page.click("#agentSend")
        expect(page.locator("#auth")).to_be_visible()
        assert not requests
        page.fill("#username", credentials["username"])
        page.fill("#password", credentials["password"])
        page.click("#authSubmit")
        expect(page.locator("#accountName")).to_have_text(credentials["username"])
        page.fill("#date", "2027-01-02")
        page.select_option("#end", "10")
        page.evaluate("""() => {
            const log = document.querySelector('#agentLog');
            window.agentBusy = [];
            new MutationObserver(() => agentBusy.push(log.getAttribute('aria-busy')))
              .observe(log, {attributes: true, attributeFilter: ['aria-busy']});
        }""")
        for error in ("17 秒", "上游服务暂不可用", "响应超时"):
            page.click("#agentSend")
            expect(page.locator("#agentStatus")).to_contain_text(error)
        assert "true" in page.evaluate("agentBusy")
        page.click("#agentSend")
        expect(page.locator("#agentLog")).to_contain_text("请分别确认")
        expect(page.locator("#destination")).to_be_hidden()
        page.get_by_role("button", name="设为起点：浏览器样本起点").click()
        page.get_by_role("button", name="设为目的地：浏览器样本终点").click()
        expect(page.locator("#destinationName")).to_have_text("浏览器样本终点")
        expect(page.locator("#nearbyPanel summary")).to_have_text("探索周边")
        page.click("#agentContinue")
        expect(page.locator("#agentLog")).to_contain_text("已找到步行方案")
        expect(page.locator("#routeResults")).to_contain_text("1.1 公里")
        expect(page.locator("#tripMapCanvas")).to_have_attribute("data-segments", "1")
        expect(page.locator(".route-stop").last.locator("[data-stop-weather]")).to_contain_text("23 °C")
        expect(page.locator("#routePreview")).to_be_hidden()
        assert page.request.get(url + "/api/v3/trips").json()["data"]["items"] == []
        page.get_by_text("查看周边建议").click()
        page.locator("details").filter(has_text="查看周边建议").get_by_role("button", name="加入途经点").click()
        expect(page.locator(".route-stop").nth(1)).to_contain_text("浏览器样本咖啡店")
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            expect(page.locator("#agentSend")).to_be_visible()
        page.click("#changeDestination")
        page.fill("#agentMessage", "请重新选择终点")
        page.click("#agentSend")
        expect(page.locator("#agentStatus")).to_contain_text("登录已失效")
        expect(page.locator("#auth")).to_be_visible()
        expect(page.locator("#agentLog")).to_be_empty()
        assert not errors, errors
        browser.close()
