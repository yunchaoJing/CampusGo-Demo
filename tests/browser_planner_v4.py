import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def verify_planner_v4(url):
    capture_dir = os.getenv("CAMPUSGO_V4_CAPTURE_DIR")

    def capture(panel, name):
        if capture_dir:
            output = Path(capture_dir)
            output.mkdir(parents=True, exist_ok=True)
            panel.screenshot(path=str(output / f"{name}.png"), animations="disabled")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        writes = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: writes.append(request.url)
                if request.method != "GET" and "/api/" in request.url else None)
        page.goto(url + "?view=mock")
        panel = page.locator("#plannerV4")
        stops = panel.locator(".v4-stop")
        expect(stops).to_have_count(4)
        expect(stops.first).to_contain_text("起点")
        expect(stops.last).to_contain_text("返程站")
        expect(stops.first.locator("h3")).to_have_text("深圳大学粤海校区")
        expect(stops.last.locator("h3")).to_have_text("深圳大学粤海校区")
        first_ids = stops.evaluate_all("nodes => nodes.map(node => node.dataset.stopId)")
        assert len(set(first_ids)) == 4
        restaurant = stops.nth(2)
        expect(restaurant).to_contain_text("地点待确认")
        expect(stops.last).to_contain_text("预计到达待定")
        expect(panel.locator("[data-v4-total]")).to_have_text("全程耗时待定")
        expect(stops.nth(1)).to_contain_text("+1 小时 15 分钟")
        capture(panel, "01-restaurant-pending-desktop")
        first_leg = panel.locator(".v4-leg").first
        first_leg.get_by_role("button", name="采用推荐方案").click()
        expect(first_leg).to_contain_text("少换乘")
        expect(panel.locator("[data-v4-map] canvas")).to_have_attribute("data-modes", "walking subway walking")
        restaurant.get_by_role("button", name="选择候选地点").click()
        expect(restaurant.locator(".v4-places button")).to_have_count(2)
        capture(panel, "02-restaurant-candidates-desktop")
        restaurant.get_by_role("button", name="梧桐山脚餐厅").click()
        expect(restaurant.locator(".v4-search")).to_have_count(0)
        panel.get_by_role("button", name="采用全部推荐方案").click()
        expect(panel.locator("[data-v4-total]")).to_have_text("预计全程 5 小时 18 分钟")
        expect(stops.last).to_contain_text("+5 小时 18 分钟")
        capture(panel, "03-relative-desktop")
        page.get_by_text("调整日期与出发时间", exact=True).click()
        page.get_by_label("出发时间（可选）").fill("09:00")
        expect(stops.first).to_contain_text("09:00 出发 · 用户指定")
        expect(stops.last).to_contain_text("14:18")
        panel.locator(".v4-leg").nth(1).get_by_role("button", name="在地图查看").click()
        expect(panel.locator("[data-v4-map] canvas")).to_have_attribute("data-modes", "walking")
        panel.locator(".v4-leg").last.get_by_role("button", name="在地图查看").click()
        assert panel.locator("[data-v4-map] canvas").get_attribute("data-modes") == "walking subway walking"
        panel.evaluate("(node) => node.scrollIntoView({block: 'start'})")
        capture(panel, "03-complete-desktop")
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert panel.get_by_role("button", name="采用全部推荐方案").evaluate(
                "(button) => button.scrollWidth <= button.clientWidth"
            )
            capture(panel, f"04-complete-{width}")
        page.set_viewport_size({"width": 1440, "height": 900})
        fixed_leg = panel.locator(".v4-leg").first.get_attribute("data-leg-id")
        restaurant.get_by_role("button", name="展开详情").click()
        restaurant.get_by_label("停留时间（分钟）").fill("45")
        restaurant.get_by_role("button", name="更新停留").click()
        expect(stops.last).to_contain_text("14:03")
        expect(panel.locator(".v4-leg").first).to_have_attribute("data-leg-id", fixed_leg)
        expect(panel.locator(".v4-leg").first).to_contain_text("少换乘")
        restaurant.get_by_role("button", name="收起详情").click()
        stops.nth(2).get_by_role("button", name="上移").press("Enter")
        expect(stops.nth(1)).to_contain_text("梧桐山脚餐厅")
        expect(stops.nth(1)).to_have_attribute("data-stop-id", first_ids[2])
        stops.nth(1).locator(".v4-drag").drag_to(stops.nth(2), target_position={"x": 40, "y": 39})
        expect(stops.nth(1)).to_have_attribute("data-stop-id", first_ids[1])
        stops.nth(1).get_by_role("button", name="下移").press("Enter")
        expect(stops.nth(2)).to_have_attribute("data-stop-id", first_ids[1])
        stops.nth(2).get_by_role("button", name="上移").press("Enter")
        expect(stops.nth(1)).to_have_attribute("data-stop-id", first_ids[1])
        stops.nth(1).get_by_role("button", name="展开详情").click()
        expect(stops.nth(1)).to_contain_text("罗湖区")
        stops.nth(1).get_by_role("button", name="收起详情").click()
        expect(stops.nth(1).locator(".v4-detail")).to_have_count(0)
        # Both search panels can stay open, and only the confirmed Stop collapses.
        for index, keyword in ((1, "公园"), (2, "咖啡")):
            stop = stops.nth(index)
            stop.get_by_role("button", name="更换地点").click()
            stop.get_by_role("textbox", name="地点名称").fill(keyword)
            stop.get_by_role("button", name="搜索", exact=True).click()
        expect(stops.nth(1).locator(".v4-places")).to_contain_text("深圳湾公园")
        expect(stops.nth(2).locator(".v4-places")).to_contain_text("校园咖啡馆")
        stops.nth(1).get_by_role("button", name="深圳湾公园").click()
        expect(stops.nth(1).locator("h3")).to_have_text("深圳湾公园")
        expect(stops.nth(1).locator(".v4-search")).to_have_count(0)
        expect(stops.nth(2).locator(".v4-search")).to_be_visible()
        stops.nth(2).get_by_role("button", name="收起搜索").click()
        leg = panel.locator(".v4-timeline-item").first.locator(".v4-leg")
        leg.get_by_role("button", name="比较路线").click()
        expect(leg.locator(".v4-option")).to_have_count(3)
        leg.locator(".v4-option").nth(1).get_by_role("button", name="选择此路线").click()
        expect(leg).to_contain_text("少步行")
        expect(leg.locator(".v4-option")).to_have_count(0)
        leg.get_by_role("button", name="更换路线").click()
        leg.get_by_role("combobox", name="交通方式").select_option("cycling")
        expect(leg.locator(".v4-option")).to_have_count(1)
        leg.get_by_role("button", name="采用推荐方案").click()
        expect(leg).to_contain_text("骑行估算")
        panel.get_by_role("button", name="添加途经点").click()
        expect(stops).to_have_count(5)
        new_id = stops.nth(3).get_attribute("data-stop-id")
        assert new_id and new_id not in first_ids
        stops.nth(3).get_by_role("button", name="展开详情").click()
        stops.nth(3).get_by_role("button", name="移除此站").click()
        expect(stops).to_have_count(4)
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(stops.last).to_be_visible()
        # Simulate another editor advancing the authoritative Mock Plan.
        page.evaluate("""async () => {
          const { setupPlannerPreview } = await import('/static/planner-v4.mjs');
          const { createMockPlanner } = await import('/static/planner-v4-mock.mjs');
          const api = createMockPlanner();
          await setupPlannerPreview(document.querySelector('#plannerV4'), api);
          const current = await api.read();
          await api.update({ plan_context: current.plan_context, plan_operations: [
            { op: 'update_trip', changes: { title: '另一窗口已调整标题' } }
          ] });
        }""")
        panel.get_by_role("button", name="添加途经点").click()
        expect(panel.locator("[data-v4-summary]")).to_contain_text("另一窗口已调整标题")
        expect(stops).to_have_count(4)
        panel.get_by_role("button", name="按最新行程重试").click()
        expect(stops).to_have_count(5)
        assert not writes, writes
        assert not errors, errors
        browser.close()
