"""Opt-in browser acceptance with real GLM and Amap, on a temporary database."""

import argparse
from datetime import datetime
import json
import re
import secrets
import socket
import tempfile
import time
import traceback
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import requests
import uvicorn
from playwright.sync_api import expect, sync_playwright

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run_glm_page import create_app


def payload(response, expected):
    body = response.json()
    if response.status != expected:
        code = (body.get("error") or {}).get("code", "UNKNOWN")
        raise AssertionError(f"HTTP {response.status} {code}")
    return body["data"]


def capture(element, path):
    element.screenshot(path=str(path), animations="disabled")


def verify_structured(page, url, output, upstream):
    panel = page.locator("#plannerV4")
    stops = panel.locator(".v4-stop")
    agent = lambda response: response.url.endswith("/api/agent") and response.request.method == "POST"

    def interact(action):
        with page.expect_response(agent, timeout=95000) as event:
            action()
        response = event.value
        assert "authorization" not in response.request.all_headers()
        assert response.request.post_data_json["plan_view"] == "structured_trip"
        data = payload(response, 200)
        print(json.dumps({"v4_status": data["status"], "roles": [stop["role"] for stop in data["trip_plan"]["stops"]],
                          "candidates": [len(item["candidates"]) for item in data["trip_plan"]["stop_candidates"]],
                          "legs": [{"options": len(group["route_options"]),
                                    "mode": group["requested_mode"], "error": (group.get("error") or {}).get("code")}
                                   for group in data["leg_routes"]]}), flush=True)
        return data

    page.get_by_label("出行需求", exact=True).last.fill(
        "明天早上8点从深圳大学粤海校区出发，去梧桐山徒步3小时，"
        "结束后在附近找一家人均80元以内的餐厅吃饭，预留1小时，最后返回深大。"
    )
    data = interact(lambda: panel.get_by_role("button", name="让 Agent 规划").click())
    expect(page.locator("[data-legacy-workspace]")).to_be_hidden()
    expect(panel.locator("[data-v4-chat]")).to_contain_text("人均80元")
    plan = data["trip_plan"]
    origin, mountain, restaurant, end = plan["stops"]
    assert [stop["role"] for stop in plan["stops"]] == ["origin", "destination", "waypoint", "return"]
    assert mountain["activity_type"] == "hiking" and mountain["stay_duration_s"] == 10800
    assert restaurant["activity_type"] == "dining" and origin["stop_id"] != end["stop_id"]
    assert restaurant["stay_duration_s"] == 3600
    ids = [stop["stop_id"] for stop in plan["stops"]]

    def confirm_place(index, name):
        card = stops.nth(index)
        card.get_by_role("button", name=re.compile(r"^(选择候选地点|搜索地点)$")).click()
        return interact(lambda: card.locator(".v4-places").get_by_role("button", name=name).first.click())

    for index, label in ((0, re.compile(r"深圳大学.*粤海校区")), (1, re.compile(r"梧桐山"))):
        if not data["trip_plan"]["stops"][index]["place"]:
            data = confirm_place(index, label)
    assert not data["trip_plan"]["stops"][2]["place"]
    assert not data["trip_plan"]["stops"][3]["arrival_at"]
    assert all(ids[2] not in (group["from_stop_id"], group["to_stop_id"]) for group in data["leg_routes"])
    nearby = next(group for group in data["trip_plan"]["stop_candidates"] if group["stop_id"] == ids[2])
    assert 0 < len(nearby["candidates"]) <= 3
    expect(page.locator("#v4HeroDestination strong")).to_have_text("梧桐山")
    dining_choices = stops.nth(2).locator(".v4-dining")
    expect(dining_choices.get_by_role("button", name=re.compile("^选择 "))).to_have_count(len(nearby["candidates"]))
    expect(dining_choices).to_contain_text("人均价格待核实")
    expect(stops.nth(2).locator(".v4-search")).to_have_count(0)
    capture(dining_choices, output / "V4-01-restaurant-pending.png")
    cards = panel.locator(".v4-leg")
    first = cards.first
    if not data["leg_routes"][0]["route_options"]:
        print("Initial outbound transit returned no usable options; verifying with a real cycling estimate", flush=True)
        first.get_by_role("button", name="更换交通方式").click()
        data = interact(lambda: first.get_by_label("交通方式").select_option("cycling"))
    else:
        first.get_by_role("button", name="比较路线").click()
    assert data["leg_routes"][0]["route_options"], "Amap returned no usable outbound options"
    nonrecommended = first.locator(".v4-option").filter(has=page.get_by_role("button", name="选择此路线"))
    if nonrecommended.count():
        data = interact(lambda: nonrecommended.first.get_by_role("button", name="选择此路线").click())
    else:
        data = interact(lambda: first.get_by_role("button", name="采用推荐方案").click())
    expect(first.locator(".v4-option")).to_have_count(0)
    saved_first_route = data["trip_plan"]["legs"][0]["selection"]
    weather_anchor = data["trip_plan"]["stops"][1]["place"]
    first_leg_before = data["trip_plan"]["legs"][0]["leg_id"]
    data = interact(lambda: dining_choices.get_by_role("button", name=re.compile(
        re.escape(nearby["candidates"][0]["data"]["name"])
    )).first.click())
    assert data["trip_plan"]["stops"][1]["place"] == weather_anchor
    assert data["trip_plan"]["legs"][0]["leg_id"] == first_leg_before
    assert data["trip_plan"]["legs"][0]["selection"] == saved_first_route
    assert data["trip_plan"]["stops"][1]["stay_duration_s"] == 10800
    assert data["trip_plan"]["stops"][2]["stop_id"] == ids[2]
    expect(stops.nth(2).locator(".v4-search")).to_have_count(0)
    if not data["trip_plan"]["stops"][3]["place"]:
        data = interact(lambda: stops.nth(3).get_by_role("button", name="使用已确认起点").click())
    assert [stop["stop_id"] for stop in data["trip_plan"]["stops"]] == ids
    assert all(stop["place"] for stop in data["trip_plan"]["stops"])
    assert len(data["leg_routes"]) == 3, "Confirmed stops did not produce three route groups"
    assert any(host == "restapi.amap.com" and path.endswith("/place/around") for host, path, *_ in upstream)
    assert data["trip_plan"]["stops"][0]["place"]["coordinates"] == data["trip_plan"]["stops"][3]["place"]["coordinates"]

    middle = cards.nth(1)
    middle.get_by_role("button", name=re.compile(r"^(比较路线|更换交通方式)$")).click()
    data = interact(lambda: middle.get_by_label("交通方式").select_option("cycling"))
    middle_id = data["trip_plan"]["legs"][1]["leg_id"]
    cycling = next(group["route_options"][0] for group in data["leg_routes"] if group["leg_id"] == middle_id)
    assert cycling["estimate_only"] and "geometry" not in cycling and "segments" not in cycling
    data = interact(lambda: middle.get_by_role("button", name="采用推荐方案").click())
    expect(panel.locator("[data-v4-map] canvas")).to_have_attribute("data-modes", "")
    last = cards.last
    last.get_by_role("button", name="比较路线").click()
    data = interact(lambda: last.get_by_label("交通方式").select_option("cycling"))
    last_id = data["trip_plan"]["legs"][-1]["leg_id"]
    return_estimate = next(group["route_options"][0] for group in data["leg_routes"] if group["leg_id"] == last_id)
    pairs = [row[-1] for row in upstream if row[1].endswith("/direction/bicycling")][-2:]
    assert len(pairs) == 2 and pairs[0] != pairs[1] and pairs[0]["destination"] == pairs[1]["origin"]
    assert cycling["estimate_ref"] != return_estimate["estimate_ref"]
    print(json.dumps({"cycling_audit": [
        {"leg_id": identifier, **pair, "distance_m": option["distance_m"], "duration_s": option["duration_s"]}
        for identifier, pair, option in zip([middle_id, last_id], pairs, [cycling, return_estimate])
    ]}), flush=True)
    data = interact(lambda: last.get_by_label("交通方式").select_option("transit"))
    if not data["leg_routes"][-1]["route_options"]:
        print("Return transit returned no usable options; using the verified cycling estimate", flush=True)
        data = interact(lambda: last.get_by_label("交通方式").select_option("cycling"))
    alternative = last.get_by_role("button", name="选择此路线")
    if alternative.count() and data["trip_plan"]["legs"][0]["selection"].get("selected_route_ref") == data["leg_routes"][0].get("recommended_route_ref"):
        data = interact(lambda: alternative.first.click())
    else:
        last.get_by_role("button", name="收起路线").click()
        data = interact(lambda: last.get_by_role("button", name="采用推荐方案").click())
    middle.get_by_role("button", name="更换路线").click()
    walking = interact(lambda: middle.get_by_label("交通方式").select_option("walking"))
    walking_group = next(group for group in walking["leg_routes"] if group["leg_id"] == middle_id)
    if walking_group["route_options"]:
        data = interact(lambda: middle.get_by_role("button", name="采用推荐方案").click())
    else:
        interact(lambda: middle.get_by_label("交通方式").select_option("cycling"))
        data = interact(lambda: middle.get_by_role("button", name="采用推荐方案").click())
    assert all(leg.get("selection_basis") == "user_selected" for leg in data["trip_plan"]["legs"])
    groups_by_leg = {group["leg_id"]: group for group in data["leg_routes"]}
    for leg in data["trip_plan"]["legs"]:
        group = groups_by_leg[leg["leg_id"]]
        if len(group["route_options"]) > 1 and leg["selection"].get("selected_route_ref") != group.get("recommended_route_ref"):
            break
    else:
        print("No non-recommended route selected; check upstream option counts.", flush=True)
        assert all(len(group["route_options"]) == 1 for group in groups_by_leg.values())
    advice_panel = panel.locator("[data-v4-advice]")
    advice_response = lambda r: r.url.endswith("/api/v3/trip-advice")
    def read_advice(event, minutes):
        advice = payload(event.value, 200)
        categories = {item["category"]: item for item in advice["items"]}
        assert len(categories) == 5 and advice["weather_stops"] == 4
        assert len(categories["transport"]["evidence"]) == 3
        assert any("4/4 个小时记录" in fact for fact in categories["weather"]["evidence"]), categories["weather"]
        assert "出发" in categories["schedule"]["evidence"][0]
        assert "先确定出发时间" not in categories["schedule"]["content"]
        transport_evidence = " ".join(categories["transport"]["evidence"])
        if "步行 · 42.4 分钟 · 3.18 公里" in transport_evidence:
            assert categories["transport"]["level"] == "reminder"
            assert "步行约" in categories["transport"]["content"]
        assert "180 分钟" in " ".join(categories["activity"]["evidence"])
        assert f"{minutes} 分钟" in " ".join(categories["activity"]["evidence"])
        assert "人均价格无法核实" in " ".join(categories["risk"]["evidence"])
        # Weather varies by date. The UI shows warnings first, then reminders in response order.
        visible = [item for level in ("warning", "reminder")
                   for item in advice["items"] if item["level"] == level][:3]
        cards_shown = advice_panel.locator(".v4-advice-item")
        expect(cards_shown).to_have_count(len(visible))
        for index, item in enumerate(visible):
            expect(cards_shown.nth(index).locator("h4")).to_contain_text(item["title"])
            expect(cards_shown.nth(index).locator("p")).to_have_text(item["content"])
        if not visible:
            expect(advice_panel.locator(".v4-advice-overall")).to_have_text(advice["overall"])
        return advice

    with page.expect_response(lambda r: r.url.endswith("/api/weather/forecast"), timeout=35000):
        panel.get_by_role("button", name="查询沿途天气").click()
    with page.expect_response(advice_response, timeout=100000) as first_advice:
        advice_panel.get_by_role("button", name="生成综合建议").click()
    read_advice(first_advice, 60)
    initial_arrival = data["trip_plan"]["stops"][-1]["arrival_at"]
    schedule = panel.locator("[data-v4-schedule]")
    schedule.get_by_text("调整日期与出发时间").click()
    expect(schedule.get_by_label("出发时间（可选）")).to_have_value("08:00")
    with page.expect_response(advice_response, timeout=100000) as departure_advice:
        departure_edited = interact(lambda: schedule.get_by_label("出发时间（可选）").fill("07:30"))
    changed = read_advice(departure_advice, 60)
    assert "07:30" in next(item for item in changed["items"] if item["category"] == "schedule")["evidence"][0]
    assert departure_edited["trip_plan"]["stops"][0]["departure_source"] == "user_specified"
    assert (datetime.fromisoformat(initial_arrival) - datetime.fromisoformat(
        departure_edited["trip_plan"]["stops"][-1]["arrival_at"])).total_seconds() == 1800
    initial_arrival = departure_edited["trip_plan"]["stops"][-1]["arrival_at"]
    calls = sum(host == "restapi.amap.com" for host, *_ in upstream)
    panel.get_by_label("出行需求").fill("其他安排保持原样，只把用餐停留从60分钟改成75分钟。")
    with page.expect_response(advice_response, timeout=120000) as changed_advice:
        edited = interact(lambda: panel.get_by_role("button", name="让 Agent 规划").click())
    read_advice(changed_advice, 75)
    assert edited["trip_plan"]["stops"][2]["stay_duration_s"] == 4500
    assert edited["trip_plan"]["stops"][-1]["arrival_at"] != initial_arrival
    assert sum(host == "restapi.amap.com" for host, *_ in upstream) == calls
    dining = stops.nth(2)
    dining.get_by_role("button", name="展开详情").click()
    dining.get_by_label("停留时间（分钟）").fill("60")
    with page.expect_response(advice_response, timeout=100000) as reset_advice:
        data = interact(lambda: dining.get_by_role("button", name="更新停留").click())
    read_advice(reset_advice, 60)
    assert data["trip_plan"]["stops"][-1]["arrival_at"] == initial_arrival
    dining.get_by_role("button", name="收起详情").click()
    final_advice = read_advice(reset_advice, 60)
    assert final_advice["plan_revision"] == data["trip_plan"]["plan_context"]["revision"]
    capture(advice_panel, output / "V4-08-advice.png")
    print(json.dumps({"verified_advice": final_advice}, ensure_ascii=False), flush=True)
    before_failure = advice_panel.locator(".v4-advice-item").all_text_contents()
    failure_url = "**/api/v3/trip-advice"
    def simulate_advice_failure(route):
        route.fulfill(status=502, json={"success": False, "error": {
            "code": "GLM_NETWORK_ERROR", "message": "模拟建议刷新失败"
        }})
    page.route(failure_url, simulate_advice_failure)
    try:
        advice_panel.get_by_role("button", name="更新综合建议").click()
        expect(advice_panel.locator("[data-v4-advice-status]")).to_contain_text("上次成功的建议")
        assert advice_panel.locator(".v4-advice-item").all_text_contents() == before_failure
        print("Mock 502 refresh preserved the visible real advice", flush=True)
    finally:
        page.unroute(failure_url, simulate_advice_failure)
    expect(stops.nth(1).locator(".v4-stop-time").filter(has_text="天气 ·")).to_contain_text("活动时段")
    for index in range(4):
        weather = stops.nth(index).locator(".v4-stop-time").filter(has_text="天气 ·")
        expect(weather).to_be_visible()
        expect(weather).not_to_contain_text(re.compile(r"查询中|待定|失败|暂无预报"), timeout=45000)
    assert any(host == "api.open-meteo.com" and status == 200 for host, _, status, *_ in upstream)
    for previous, leg, following in zip(data["trip_plan"]["stops"], data["trip_plan"]["legs"],
                                        data["trip_plan"]["stops"][1:]):
        assert leg["from_stop_id"] == previous["stop_id"] and leg["to_stop_id"] == following["stop_id"]
    panel.get_by_text("智能体能力与数据来源", exact=True).click()
    expect(panel.locator("[data-v4-skills]")).to_contain_text("已生成综合出行建议")
    expect(panel.locator("[data-v4-skills]")).to_contain_text("返回周边候选")
    expect(panel.locator("[data-v4-skills]")).to_contain_text("返回到访及活动时段预报")
    capture(panel, output / "V4-02-selected-routes.png")
    no_new_amap = sum(host == "restapi.amap.com" for host, *_ in upstream)
    upstream_count = len(upstream)
    preview_card = panel.locator("[data-v4-preview-card]")
    save = panel.get_by_role("button", name="确认并保存", exact=True)
    expect(save).to_be_hidden()
    with page.expect_response(lambda r: r.url.endswith("/api/v3/trips") and r.request.method == "POST") as draft:
        panel.get_by_role("button", name="生成行程预览").click()
    expect(preview_card).to_be_visible()
    expect(save).to_be_visible()
    assert payload(page.request.get(url + "/api/v3/trips"), 200)["items"] == []
    assert page.evaluate("""() => {
        const preview = document.querySelector('[data-v4-preview-card]');
        const generated = document.querySelector('[data-v4-preview]');
        const next = preview.nextElementSibling;
        const history = document.querySelector('[data-v4-saved-list]');
        return Boolean(generated.compareDocumentPosition(preview) & Node.DOCUMENT_POSITION_FOLLOWING)
           && next.matches('[data-v4-preview-actions]')
           && Boolean(next.compareDocumentPosition(history) & Node.DOCUMENT_POSITION_FOLLOWING);
    }""")
    assert draft.value.request.post_data_json == {"plan_context": data["trip_plan"]["plan_context"]}
    preview = payload(draft.value, 201)
    assert preview["candidate"]["travel_advice"] == final_advice
    options = {option.get("route_ref") or option.get("estimate_ref"): option
               for group in data["leg_routes"] for option in group["route_options"]}
    for leg, original in zip(preview["candidate"]["legs"], data["trip_plan"]["legs"], strict=True):
        ref = original["selection"].get("selected_route_ref") or original["selection"].get("estimate_ref")
        assert (leg["route"] or leg["route_estimate"]) == {
            key: value for key, value in options[ref].items() if key not in ("route_ref", "estimate_ref")
        }
    print(json.dumps({
        "verified_legs": [{key: leg[key] for key in ("leg_id", "from_stop_id", "to_stop_id",
                                                    "distance_m", "duration_s", "transport_mode")}
                          for leg in preview["candidate"]["legs"]],
        "verified_stops": [{key: stop[key] for key in ("stop_id", "name", "arrival_at", "departure_at",
                                                     "stay_duration_s")}
                           for stop in preview["candidate"]["stops"]]
    }, ensure_ascii=False), flush=True)
    expect(preview_card.get_by_text("天气依据", exact=True)).to_be_visible()
    for width in (320, 390, 1440):
        page.set_viewport_size({"width": width, "height": 920})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        capture(panel.locator("[data-v4-preview-panel]"), output / f"V4-03-draft-{width}.png")

    # Exercise a local HTTP failure without making a failed request to the real providers.
    confirm_pattern = "**/api/v3/plan-proposals/*/confirm"
    def simulate_failed_confirm(route):
        route.fulfill(status=503, json={"success": False, "error": {
            "code": "SERVICE_UNAVAILABLE", "message": "模拟保存暂时不可用"
        }})
    page.route(confirm_pattern, simulate_failed_confirm)
    saved_preview_text = preview_card.inner_text()
    try:
        save.click()
        expect(panel.locator("[data-v4-save-feedback]")).to_contain_text("可以重试")
        expect(preview_card).to_be_visible()
        expect(save).to_be_enabled()
        assert preview_card.inner_text() == saved_preview_text
        assert payload(page.request.get(url + "/api/v3/trips"), 200)["items"] == []
        print("Mock 503 retained Draft and allowed Confirm retry", flush=True)
    finally:
        page.unroute(confirm_pattern, simulate_failed_confirm)
    with page.expect_response(lambda r: r.url.endswith("/confirm")) as confirmed:
        save.click()
    saved = payload(confirmed.value, 200)
    trip = saved["trip_id"]
    saved_list = panel.locator("[data-v4-saved-list]")
    expect(saved_list.get_by_role("button")).to_have_count(1)
    expect(panel.locator("[data-v4-plan-state]")).to_have_text("已保存")
    page.reload()
    expect(panel.locator("[data-v4-plan-state]")).to_have_text("已保存")
    with page.expect_response(lambda r: f"/api/v3/trips/{trip}?view=structured_trip" in r.url) as read:
        panel.locator("[data-v4-saved-list]").get_by_role("button").first.click()
    detail = payload(read.value, 200)
    assert detail["legs"] == preview["candidate"]["legs"]
    assert detail["stops"] == preview["candidate"]["stops"]
    with page.expect_response(lambda r: "/revisions/1?view=structured_trip" in r.url) as read_revision:
        panel.get_by_label("历史版本").dispatch_event("change")
    history = payload(read_revision.value, 200)
    assert history["legs"] == detail["legs"] and history["stops"] == detail["stops"]
    assert history["travel_advice"] == detail["travel_advice"] == final_advice
    expect(panel.locator("[data-v4-snapshot] [data-v4-snapshot-advice]")).to_be_visible()
    assert sum(host == "restapi.amap.com" for host, *_ in upstream) == no_new_amap
    capture(panel.locator("[data-v4-snapshot]"), output / "V4-04-history.png")
    for width in (320, 390):
        page.set_viewport_size({"width": width, "height": 844})
        overflow = page.evaluate("""() => [...document.querySelectorAll('body *')]
            .filter(element => element.getBoundingClientRect().right > innerWidth + 1)
            .slice(0, 12).map(element => [element.tagName, element.id, element.className])""")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, overflow)
        capture(panel, output / f"V4-05-history-{width}.png")
    # Create a later revision through the existing rename operation so the browser can restore version 1.
    headers = {"Origin": url, "Idempotency-Key": str(uuid4())}
    edit = page.request.post(url + f"/api/v3/trips/{trip}/proposals", headers=headers, data={
        "base_revision_no": 1, "operations": [{"op": "rename", "title": history["title"] + "（复核）"}]
    })
    assert edit.status == 201, f"rename draft returned {edit.status}"
    edited = edit.json()["data"]
    rename = page.request.post(url + f"/api/v3/plan-proposals/{edited['id']}/confirm",
                               headers={**headers, "Idempotency-Key": str(uuid4())}, data={
        "expected_base_revision_no": 1, "preview_token": edited["preview_token"]
    })
    assert rename.status == 200 and rename.json()["data"]["revision_no"] == 2
    with page.expect_response(lambda r: f"/api/v3/trips/{trip}/revisions" in r.url) as reloaded:
        panel.locator("[data-v4-saved-list]").get_by_role("button").first.click()
    assert payload(reloaded.value, 200)["items"][0]["revision_number"] == 2
    expect(panel.get_by_label("历史版本")).to_have_value("2")
    expect(panel.get_by_label("历史版本")).to_be_enabled()
    panel.get_by_label("历史版本").select_option("1")
    restore_button = panel.get_by_role("button", name="预览恢复此版本")
    with page.expect_response(lambda r: r.url.endswith("/revisions/1/restore-proposals")) as restore:
        restore_button.click()
    restored_preview = payload(restore.value, 201)
    assert restored_preview["candidate"]["title"] == history["title"]
    capture(panel.locator("[data-v4-snapshot]"), output / "V4-06-restore-preview.png")
    with page.expect_response(lambda r: r.url.endswith("/confirm")) as applied:
        panel.get_by_role("button", name="确认恢复此版本").click()
    assert payload(applied.value, 200)["revision_no"] == 3
    expect(panel.locator("[data-v4-snapshot] [data-v4-snapshot-title]")).to_contain_text("已保存行程")
    final = page.request.get(url + f"/api/v3/trips/{trip}?view=structured_trip")
    newest = payload(final, 200)
    assert newest["current_revision"] == 3 and newest["revision"]["restored_from_revision_no"] == 1
    assert newest["stops"] == history["stops"] and newest["legs"] == history["legs"]
    assert newest["travel_advice"] == final_advice and len(upstream) == upstream_count
    assert sum(host == "restapi.amap.com" for host, *_ in upstream) == no_new_amap
    capture(panel.locator("[data-v4-snapshot]"), output / "V4-07-restored.png")
    print("V4 draft=201 confirm=200 detail=200 history=200 restore=201/200, revision 3 matches version 1,"
          " three route snapshots verified, no new Amap calls", flush=True)


def verify(page, url, output, upstream, scenario):
    page.goto(url if scenario == "E" else url + "?view=legacy")
    user = "p02-" + secrets.token_hex(4)
    password = secrets.token_urlsafe(20)
    assert page.request.post(url + "/api/auth/register", data={"username": user, "password": password}).ok
    page.click("#login")
    page.fill("#username", user)
    page.fill("#password", password)
    page.click("#authSubmit")
    expect(page.locator("#accountName")).to_have_text(user)
    if scenario == "E":
        errors = []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        verify_structured(page, url, output, upstream)
        assert not errors, errors
        print("No uncaught browser JavaScript errors in V4", flush=True)
        return

    def chat(message):
        page.fill("#agentMessage", message)
        with page.expect_response(lambda response: response.url.endswith("/api/agent"), timeout=65000) as request:
            page.click("#agentSend")
        response = request.value
        assert response.request.post_data_json["route_view"] == "leg_routes"
        assert "authorization" not in response.request.all_headers()
        data = payload(response, 200)
        expect(page.locator("#agentLog")).to_have_attribute("aria-busy", "false")
        print(f"Agent {data['status']} candidates={len(data['candidates'])} legs={len(data.get('leg_routes') or [])}",
              flush=True)
        return data

    def picks(data, count):
        assert data["route"] is None
        groups = data["leg_routes"]
        assert len(groups) == count
        assert len({group["leg_id"] for group in groups}) == count
        for group in groups:
            if not 1 <= len(group["route_options"]) <= 3:
                raise AssertionError("Leg candidates unavailable: " + str((group.get("error") or {}).get("code")))
        return groups

    def save(groups, indexes, name):
        cards = page.locator(".route-candidates")
        expect(cards).to_have_count(len(groups))
        expected = []
        for index, (group, choice) in enumerate(zip(groups, indexes)):
            assert len({option.get("route_ref") or option.get("estimate_ref")
                        for option in group["route_options"]}) == len(group["route_options"])
            if group.get("recommended_route_ref") or group.get("recommended_estimate_ref"):
                expect(cards.nth(index).locator(".recommended")).to_have_count(1)
            option = group["route_options"][choice]
            cards.nth(index).locator(".route-option button").nth(choice).click()
            expect(cards.nth(index).locator(".route-option.selected")).to_have_count(1)
            ref = "estimate_ref" if option.get("estimate_only") else "route_ref"
            expected.append((group, option, ref))
        map_canvas = page.locator("#tripMapCanvas")
        expected_modes = [segment["mode"] for _, option, _ in expected for segment in option.get("segments") or ()]
        expect(map_canvas).to_have_attribute("data-modes", " ".join(expected_modes))
        capture(page.locator(".planner-layout"), output / f"{name}-planner.png")
        map_calls = lambda: sum(row[0] == "restapi.amap.com" for row in upstream)
        maps_before = map_calls()
        with page.expect_response(lambda r: r.url.endswith("/api/v3/trips") and r.request.method == "POST") as draft:
            page.click("#previewRoutes")
        data = payload(draft.value, 201)
        selections = draft.value.request.post_data_json["route_selections"]
        for group, option, ref in expected:
            selection = next(it for it in selections if it["leg_id"] == group["leg_id"])
            actual = next(leg for leg in data["candidate"]["legs"] if leg["id"] == group["leg_id"])
            assert selection["estimate_ref" if ref == "estimate_ref" else "selected_route_ref"] == option[ref]
            assert "geometry" not in selection
            assert actual["route_estimate" if ref == "estimate_ref" else "route"] == {
                key: value for key, value in option.items() if key != ref
            }
        expect(page.locator("#routePreview")).to_be_visible()
        expect(page.locator("#confirmStatus")).to_contain_text("可确认保存", timeout=30000)
        capture(page.locator("#routePreview"), output / f"{name}-preview.png")
        with page.expect_response(lambda r: r.url.endswith("/confirm")) as confirm:
            page.click("#confirmRoutes")
        trip = payload(confirm.value, 200)["trip_id"]
        expect(page.locator("#routeSavedFeedback")).to_contain_text("已保存")
        page.reload()
        # Several saved trips may share a title. Match the new ID by list order.
        with page.expect_response(lambda r: r.url.endswith(f"/api/v3/trips/{trip}")) as loaded:
            page.locator("#savedTripList summary").first.click()
        assert payload(loaded.value, 200)["legs"] == data["candidate"]["legs"]
        page.locator("#savedTripList details").first.get_by_role("button", name="在地图查看此行程").click()
        expect(map_canvas).to_have_attribute("data-modes", " ".join(expected_modes))
        assert map_calls() == maps_before
        capture(page.locator(".trip-map"), output / f"{name}-restored.png")
        print(json.dumps({"scenario": name, "draft": 201, "confirm": 200, "reload": 200,
                          "map_calls_after_selection": 0, "options": [
                              {"mode": o["requested_mode"], "m": o.get("distance_m"), "s": o["duration_s"],
                               "points": len(o.get("geometry") or []),
                               "segments": [s["mode"] for s in o.get("segments") or []]} for _, o, _ in expected
                          ]}), flush=True)

    def endpoints():
        result = chat("请搜索深圳大学粤海校区和深圳北站，列出地点候选，等我分别确认后再规划公共交通路线。")
        assert result["status"] == "needs_confirmation"
        page.get_by_role("button", name=re.compile(r"^设为起点：深圳大学.*粤海校区")).first.click()
        page.get_by_role("button", name="设为目的地：深圳北站", exact=True).first.click()

    if scenario == "D":
        page.fill("#keyword", "深圳大学粤海校区")
        with page.expect_response(lambda r: r.url.endswith("/api/location/search")) as location:
            page.click("#search")
        assert location.value.ok and location.value.json()["success"]
        page.locator("#candidates .candidate").first.click()
        with page.expect_response(lambda r: r.url.endswith("/api/weather"), timeout=25000) as weather:
            page.click("#weather")
        assert weather.value.ok and weather.value.json()["weather"]
        expect(page.locator(".temperature")).to_be_visible()
        origin = page.locator(".route-stop").first
        origin.locator("[data-keyword]").fill("深圳湾体育中心")
        with page.expect_response(lambda r: r.url.endswith("/api/location")) as search:
            origin.locator("[data-search]").click()
        payload(search.value, 200)
        origin.locator(".candidate").first.click()
        with page.expect_response(lambda r: r.url.endswith("/api/routes"), timeout=25000) as walking:
            page.click("#findRoutes")
        assert payload(walking.value, 200)["routes"][0]["geometry"]
        expect(page.locator("#tripMapCanvas")).not_to_have_attribute("data-segments", "0")
        page.locator("#nearbyPanel summary").click()
        page.get_by_role("button", name="咖啡店", exact=True).click()
        with page.expect_response(lambda r: r.url.endswith("/api/nearby")) as nearby:
            page.click("#nearbySearch")
        assert payload(nearby.value, 200)["places"]
        page.locator("#nearbyResults").get_by_role("button", name="加入行程").first.click()
        expect(page.locator(".route-stop")).to_have_count(3)
        expect(page.locator("#nearbyForm")).to_be_hidden()
        capture(page.locator(".planner-layout"), output / "D-weather-walking-nearby.png")
        print("D weather, walking, nearby and add-stop passed", flush=True)
        return

    endpoints()
    if scenario == "B":
        search = chat("保留已确认起终点。请用地点工具搜索深圳湾体育中心，返回该候选，等我加入途经点。")
        assert search["candidates"]
        page.locator(".agent-card").filter(has_text="深圳湾体育中心").get_by_role(
            "button", name="加入途经点", exact=True).first.click()
        expect(page.locator(".route-stop")).to_have_count(3)
        groups = picks(chat("按已确认顺序查询两段实际公共交通路线。起点到途经点、途经点到终点分别给出候选。"), 2)
        first = 1 if len(groups[0]["route_options"]) > 1 else 0
        save(groups, [first, 0], "B-multi")
    elif scenario == "C":
        groups = picks(chat("请调用路线工具查询已确认起点和终点之间的真实骑行估算，交通方式使用 cycling。"), 1)
        estimate = groups[0]["route_options"][0]
        assert estimate["estimate_only"] and "geometry" not in estimate
        save(groups, [0], "C-cycling")
    else:
        groups = picks(chat("请用已确认的起点和终点查询真实公共交通路线，返回可比较的多个方案。"), 1)
        chosen = next(index for index, option in enumerate(groups[0]["route_options"])
                      if option.get("route_ref") != groups[0]["recommended_route_ref"]
                      and any(seg["mode"] in ("bus", "subway") for seg in option.get("segments") or []))
        save(groups, [chosen], "A-transit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--scenarios", nargs="+", choices=("A", "B", "C", "D", "E"), default=["A", "B", "C", "D"])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    upstream = []
    send = requests.Session.send

    def observe(session, request, **kwargs):
        url = urlsplit(request.url)
        response = send(session, request, **kwargs)
        business_code = None
        if url.hostname == "restapi.amap.com":
            try:
                code = str(response.json().get("infocode"))
                business_code = code if code.isdecimal() else None
            except (ValueError, AttributeError):
                pass
        route_params = {}
        if url.hostname == "restapi.amap.com" and url.path.endswith("/direction/bicycling"):
            fields = parse_qs(url.query)
            route_params = {key: fields[key][0] for key in ("origin", "destination") if key in fields}
        upstream.append((url.hostname, url.path, response.status_code, business_code, route_params))
        print(f"upstream {url.hostname} {url.path} HTTP {response.status_code} code={business_code}", flush=True)
        return response

    with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = create_app(Path(directory) / "live.sqlite")
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        with patch.object(requests.Session, "send", new=observe):
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if time.monotonic() >= deadline or not thread.is_alive():
                        raise RuntimeError("Local server did not start")
                    time.sleep(.05)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel="msedge", headless=True)
                    failed = []
                    for scenario in args.scenarios:
                        page = browser.new_page(viewport={"width": 1440, "height": 920})
                        try:
                            verify(page, f"http://127.0.0.1:{port}", args.output, upstream, scenario)
                        except Exception as exc:
                            capture(page.locator("main"), args.output / f"{scenario}-failure.png")
                            print(f"{scenario} failed:\n{traceback.format_exc()}", flush=True)
                            failed.append(scenario)
                        finally:
                            page.context.close()
                    browser.close()
                    if failed:
                        raise SystemExit("Scenarios failed: " + ", ".join(failed))
            finally:
                server.should_exit = True
                thread.join(timeout=10)


if __name__ == "__main__":
    main()
