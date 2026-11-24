"""One real-browser acceptance walkthrough and a silent Demo recording.

Requires the server at --url and the optional requirements-browser.txt.
Uses installed Microsoft Edge; does not download a full browser.
"""
import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".cache/ms-playwright"))

from playwright.async_api import async_playwright, expect


async def run_browser(url: str, output: Path):
    output.mkdir(parents=True, exist_ok=True)
    checks = []
    errors = []
    external = []
    responses = []
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "kind": "real_browser", "status": "failed", "checks": checks}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="msedge", headless=True)
        context = await browser.new_context(
            viewport={"width": 1440, "height": 1080}, device_scale_factor=1,
            locale="zh-CN", timezone_id="Asia/Shanghai", reduced_motion="reduce",
            record_video_dir=str(output / "raw-video"),
            record_video_size={"width": 1440, "height": 1080},
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
        page.on("response", lambda response: responses.append({"path": response.url.replace(url, ""), "status": response.status}) if "/api/" in response.url else None)

        async def offline_page(route):
            if route.request.url.startswith(url + "/") or route.request.url == url:
                await route.continue_()
            else:
                external.append(route.request.url)
                await route.abort()

        await page.route("**/*", offline_page)

        async def evaluate_click(locator):
            async with page.expect_response(lambda response: response.url.endswith("/evaluate") and response.request.method == "POST") as response:
                await locator.click()
            actual = await response.value
            assert actual.status == 200, await actual.text()
            state = await actual.json()
            await expect(page.locator(".working-toast")).to_have_count(0)
            return state

        async def top():
            await page.evaluate("window.scrollTo(0, 0)")
            await page.wait_for_timeout(700)

        async def create_click(locator, scenario_id):
            async with page.expect_response(lambda response: response.url.endswith("/api/scenarios/" + scenario_id + "/runs") and response.request.method == "POST") as response:
                await locator.click()
            actual = await response.value
            assert actual.status == 201, await actual.text()
            state = await actual.json()
            await expect(page.locator(".scenario-option.selected")).to_contain_text(state["scenario"]["title"])
            await expect(page.locator(".working-toast")).to_have_count(0)
            return state

        try:
            await page.goto(url, wait_until="networkidle")
            await expect(page.get_by_test_id("coverage")).to_contain_text("33%")
            await expect(page.get_by_test_id("road-detail")).to_contain_text("无法判断")
            await expect(page.locator(".road-label")).to_have_count(6)
            queue = page.get_by_test_id("inspection-queue")
            await expect(queue.locator('li[data-road-id="R03"]')).to_have_attribute("data-action", "collect_evidence")
            checks.append("B baseline: 2/6 covered; R03 unknown; six map road labels rendered")
            await page.screenshot(path=str(output / "overview.png"), full_page=True)
            await page.wait_for_timeout(2500)

            state = await evaluate_click(page.get_by_test_id("next-step"))
            original_id = state["run_id"]
            assert state["assessment"]["metrics"]["covered_count"] == 3
            await expect(page.get_by_test_id("coverage")).to_contain_text("50%")
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("高风险")
            await expect(queue.locator("li").first).to_have_attribute("data-road-id", "R03")
            await expect(queue.locator("li").first).to_have_attribute("data-action", "verify_surface")
            await queue.locator('li[data-road-id="R04"] a').click()
            await expect(page.get_by_test_id("road-detail")).to_contain_text("东侧匝道")
            await queue.locator('li[data-road-id="R03"] a').click()
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("高风险")
            checks.append("Inspection queue: B target moves to first and queue links select the corresponding road")
            checks.append("B mobile submission: real POST updated R03, coverage 3/6 and completeness 6/12")
            await top()
            await page.screenshot(path=str(output / "mobile-observation.png"), full_page=True)
            await page.wait_for_timeout(3000)

            state = await evaluate_click(page.get_by_test_id("next-step"))
            assert state["assessment"]["metrics"]["covered_count"] == 3
            await page.locator(".road-label").filter(has_text="R04").click()
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("无法判断")
            checks.append("B passage-only: R04 remains unknown and coverage does not increase")
            await top()
            await page.wait_for_timeout(2200)

            await page.get_by_label("目标路段").select_option("R03")
            await page.get_by_test_id("surface-temperature").fill("3")
            await page.get_by_test_id("surface-wet").select_option("false")
            state = await evaluate_click(page.get_by_test_id("evaluate-manual"))
            assert next(risk for risk in state["assessment"]["risks"] if risk["road_id"] == "R03")["risk_level"] == "low"
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("低风险")
            checks.append("Manual input: actual backend evaluation, selected detail and event update to low")
            await page.wait_for_timeout(1500)

            state = await evaluate_click(page.get_by_test_id("expire-observations"))
            assert state["assessment"]["metrics"]["counts"]["unknown"] == 6
            assert any(event["event_type"] == "evidence_lost" for event in state["events"])
            checks.append("Freshness: +35 minutes produces unknown and evidence_lost, not risk clearance")
            await page.wait_for_timeout(1500)

            reset = await create_click(page.get_by_test_id("reset-scenario"), "B")
            await expect(page.get_by_test_id("coverage")).to_contain_text("33%")
            await expect(page.get_by_test_id("road-detail")).to_contain_text("无法判断")
            assert original_id != reset["run_id"]
            checks.append("Reset: independent run returns to reproducible B baseline")

            await create_click(page.get_by_test_id("scenario-A"), "A")
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("低风险")
            await evaluate_click(page.get_by_test_id("next-step"))
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("关注")
            await evaluate_click(page.get_by_test_id("next-step"))
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("高风险")
            checks.append("A: 3C -> 1C -> -1C causes low -> watch -> high in rendered UI")
            await top()
            await page.wait_for_timeout(1800)

            await create_click(page.get_by_test_id("scenario-C"), "C")
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("高风险")
            await page.locator(".road-label").filter(has_text="R01").click()
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("低风险")
            checks.append("C: R02 high and R01 low under one shared weather context")
            await page.wait_for_timeout(1500)

            async with page.expect_response(lambda response: response.url.endswith("/inspections/control")) as response:
                await page.get_by_role("button", name="登记对照核查").click()
            assert (await response.value).status == 200
            control = page.get_by_test_id("inspection-receipt")
            await control.get_by_label("现场结果").select_option("no_ice_found")
            async with page.expect_response(lambda response: response.url.endswith("/receipt")) as response:
                await control.get_by_role("button", name="保存核查回执").click()
            assert (await response.value).status == 200
            await expect(control.get_by_role("status")).to_contain_text("未发现结冰")
            async with page.expect_download() as downloaded:
                await page.get_by_role("link", name="下载核查数据").click()
            download = await downloaded.value
            file = output / "road-ice-inspections.json"
            await download.save_as(str(file))
            dataset = json.loads(file.read_text(encoding="utf-8"))
            assert dataset["simulated"]
            assert any(row["selection"] == "manual_control" and row["inspection"]["finding"] == "no_ice_found"
                       for row in dataset["samples"])
            assert any(row["selection"] == "queue" and row["inspection"] is None for row in dataset["samples"])
            checks.append("Inspection dataset: reviewed low-risk control and pending queue entries stay distinct")

            await create_click(page.get_by_test_id("scenario-D"), "D")
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("关注")
            await expect(page.get_by_test_id("surface-forecast")).to_have_count(0)
            await evaluate_click(page.get_by_test_id("next-step"))
            await expect(page.get_by_test_id("surface-forecast")).to_contain_text("-0.2°C")
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("关注")
            await expect(queue.locator("li").first).to_have_attribute("data-action", "check_before_freezing")
            await page.screenshot(path=str(output / "advance-check.png"), full_page=True)
            await evaluate_click(page.get_by_test_id("next-step"))
            await expect(page.get_by_test_id("surface-forecast")).to_have_count(0)
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("高风险")
            await expect(queue.locator("li").first).to_have_attribute("data-action", "verify_surface")
            checks.append("D: 30-minute forecast adds advance check while measured level stays watch")

            receipt = page.get_by_test_id("inspection-receipt")
            pending_case = receipt.get_by_role("option", name="提前核查", exact=False)
            await receipt.get_by_label("核查任务").select_option(value=await pending_case.get_attribute("value"))
            await receipt.get_by_label("现场结果").select_option("ice_present")
            await receipt.get_by_label("现场备注").fill("模拟发现薄冰")
            async with page.expect_response(lambda response: response.url.endswith("/receipt")) as response:
                await receipt.get_by_role("button", name="保存核查回执").click()
            assert (await response.value).status == 200
            await expect(receipt.get_by_role("status")).to_contain_text("模拟发现薄冰")
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("高风险")
            checks.append("Inspection receipt: records against an earlier task after a new risk evaluation")
            await page.screenshot(path=str(output / "inspection-receipt.png"), full_page=True)

            replay = page.get_by_test_id("ice-warning-replay")
            await replay.locator("summary").click()
            await expect(replay.get_by_role("row", name="2025-12-01 17:10", exact=False)).to_contain_text("继续观测")
            await expect(replay.get_by_role("row", name="2025-12-01 20:40", exact=False)).to_contain_text("建议现场核查")
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("高风险")
            await replay.screenshot(path=str(output / "ice-warning-replay.png"))
            checks.append("IEM replay: point forecasts and recommendations are visible alongside the schematic demo")

            ice = page.get_by_test_id("exact-ice-replay")
            await ice.locator("summary").click()
            await expect(ice.get_by_role("row", name="加路温预测的树模型", exact=False)).to_contain_text("585")
            await expect(ice.get_by_role("row", name="加路温预测的树模型", exact=False)).to_contain_text("269")
            await expect(ice).to_contain_text("下一冬季样本有 2 次可判定事件")
            await ice.screenshot(path=str(output / "exact-ice-replay.png"))
            checks.append("Exact Ice validation: distinct sensor label, task counts and next-winter outcome")

            await create_click(page.get_by_test_id("scenario-E"), "E")
            await expect(queue.locator("li").first).to_have_attribute("data-action", "check_before_freezing")
            await evaluate_click(page.get_by_test_id("next-step"))
            await expect(queue.locator("li").first).to_have_attribute("data-action", "monitor_trend")
            await expect(page.get_by_test_id("surface-forecast")).to_have_count(0)
            await expect(page.get_by_test_id("road-detail")).to_contain_text("接收")
            await expect(page.get_by_test_id("road-detail").locator(".risk-badge")).to_have_text("关注")
            await page.get_by_test_id("road-detail").screenshot(path=str(output / "late-upload.png"))
            checks.append("Late upload: source receipt time is visible and the pre-arrival forecast stops producing a task")

            await page.get_by_test_id("cooperation-tab").click()
            await expect(page.get_by_role("heading", name="先从一条路段开始。")).to_be_visible()
            await expect(page.locator(".boundary-card")).to_contain_text("尚未实现可信数据空间")
            await top()
            await page.screenshot(path=str(output / "cooperation.png"), full_page=True)
            await page.wait_for_timeout(3000)
            checks.append("Cooperation page: trial request, field list and proposed boundary clearly visible")
            assert not errors, errors
            assert not external, external
            assert all(response["status"] < 400 for response in responses), responses
            report.update({"status": "passed", "browser": browser.version, "console_errors": errors, "external_page_requests": external, "api_responses": responses})
        except Exception as error:
            report.update({"error": str(error), "console_errors": errors, "external_page_requests": external, "api_responses": responses})
            await page.screenshot(path=str(output / "browser-failure.png"), full_page=True)
            raise
        finally:
            video = page.video
            await context.close()
            if video:
                await video.save_as(str(output / "demo.webm"))
            await browser.close()
            (output / "browser-verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], "checks": len(checks), "video": str(output / "demo.webm")}, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--output", default=str(ROOT / "artifacts"))
    options = parser.parse_args()
    asyncio.run(run_browser(options.url.rstrip("/"), Path(options.output)))
