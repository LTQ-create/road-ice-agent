"""Real-browser end-to-end smoke walkthrough for the Road Ice Agent workbench.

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
    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "kind": "real_browser",
        "status": "failed",
        "checks": checks,
    }
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="msedge", headless=True)
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900},
            device_scale_factor=1,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            reduced_motion="reduce",
            record_video_dir=str(output / "raw-video"),
            record_video_size={"width": 1440, "height": 900},
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
        page.on(
            "response",
            lambda response: responses.append({"path": response.url.replace(url, ""), "status": response.status})
            if "/api/" in response.url
            else None,
        )

        async def offline_page(route):
            if route.request.url.startswith(url + "/") or route.request.url == url:
                await route.continue_()
            else:
                external.append(route.request.url)
                await route.abort()

        await page.route("**/*", offline_page)

        async def evaluate_click(locator):
            async with page.expect_response(
                lambda r: r.url.endswith("/evaluate") and r.request.method == "POST"
            ) as resp:
                await locator.click()
            actual = await resp.value
            assert actual.status == 200, await actual.text()
            return await actual.json()

        try:
            # 1. Direct-to-Workspace Scenario B
            await page.goto(url, wait_until="networkidle")
            await expect(page.locator(".honesty-bar")).to_contain_text("not_deployed")
            await expect(page.locator(".sb-kpi")).to_contain_text("2/6")
            await expect(page.locator(".q-list")).to_contain_text("R03")
            checks.append("Direct-to-workspace Scenario B baseline: 2/6 covered, R03 unknown in queue, honesty bar visible")
            await page.screenshot(path=str(output / "workspace-b.png"))

            # 2. Step 2 mobile observation -> R03 high
            state = await evaluate_click(page.get_by_role("button", name="下一步"))
            assert state["assessment"]["metrics"]["covered_count"] == 3
            assert state["evaluation"]["workflow_trace"]["nodes"][1]["id"] == "risk_node"
            await expect(page.locator(".sb-kpi")).to_contain_text("3/6")
            await expect(page.locator(".q-list li").first).to_contain_text("R03")
            await expect(page.locator(".q-list li").first).to_contain_text("高风险")
            checks.append("Scenario B mobile submission: R03 high and ranked #1")

            # 3. Switch to backend-driven Agent Workflow Canvas
            await page.get_by_role("tab", name="Agent 编排").click()
            await expect(page.locator(".dag-node", has_text="规则引擎判级")).to_be_visible()
            await expect(page.locator(".wf-inspector")).to_contain_text("OUTPUT")
            checks.append("Workflow canvas: backend 5-node DAG and JSON IO inspector visible")
            await page.screenshot(path=str(output / "workflow-canvas.png"))

            # 4. Back to Map, record receipt on R03, then verify passage != observation & +35m expiry
            await page.get_by_role("tab", name="路网态势").click()
            await page.locator(".q-list li").first.get_by_role("button", name="填回执").click()
            await expect(page.locator(".inspector")).to_be_visible()
            async with page.expect_response(lambda r: r.url.endswith("/receipt")) as rec:
                await page.get_by_role("button", name="提交回执并入库").click()
            assert (await rec.value).status == 200
            await expect(page.locator(".inspector")).to_contain_text("回执结论：发现结冰")
            await page.get_by_role("button", name="关闭路段详情").click()
            checks.append("Receipt persisted for R03")

            passed = await evaluate_click(page.get_by_role("button", name="下一步"))
            assert passed["assessment"]["metrics"]["covered_count"] == 3
            expired = await evaluate_click(page.get_by_role("button", name="+35m 过期"))
            assert expired["assessment"]["metrics"]["counts"]["unknown"] == 6
            checks.append("Passage-only kept coverage at 3/6; +35m expired all evidence to unknown")

            # 5. Switch to Scenario E via topbar scenario popover
            await page.get_by_role("button", name="切换值守场景").click()
            async with page.expect_response(
                lambda r: r.url.endswith("/api/scenarios/E/runs") and r.request.method == "POST"
            ) as created_e:
                await page.get_by_role("option", name="迟到观测").click()
            assert (await created_e.value).status == 201
            await expect(page.locator(".q-list li").first).to_contain_text("冰点前提前核查")
            late = await evaluate_click(page.get_by_role("button", name="下一步"))
            assert late["assessment"]["inspection_queue"][0]["kind"] == "monitor_trend"
            checks.append("Scenario E: late upload supersedes pre-arrival forecast")

            # 6. Records & Oversight + Dataset export
            await page.get_by_role("button", name="台账与监管").click()
            await expect(page.get_by_role("heading", name="核查台账与监管复盘")).to_be_visible()
            async with page.expect_download() as downloaded:
                await page.get_by_role("button", name="导出数据集").click()
            file = output / "road-ice-inspections.json"
            await (await downloaded.value).save_as(str(file))
            dataset = json.loads(file.read_text(encoding="utf-8"))
            assert dataset["simulated"] is True
            checks.append("Records view and inspection dataset export verified")

            # 7. Replay Verification (MI + IN + Jiangsu)
            await page.get_by_role("button", name="回放验证").click()
            replay_card = page.get_by_label("公开数据离线回放")
            await expect(replay_card).to_contain_text("公开数据离线回放上限，非中国公路实测")
            await expect(replay_card).to_contain_text("739")
            await expect(replay_card).to_contain_text("955")
            await expect(replay_card).to_contain_text("954")
            await expect(replay_card).to_contain_text("dataset=in")
            await expect(replay_card).to_contain_text("跨网络零样本迁移检验")
            checks.append("Replay view: MI (739/27, 955/36, matched 954/35) and IN (0/14) rendered from live API")
            await page.screenshot(path=str(output / "system-replay.png"), full_page=True)

            assert not errors, errors
            assert not external, external
            assert all(r["status"] < 400 for r in responses), responses
            report.update(
                {
                    "status": "passed",
                    "browser": browser.version,
                    "console_errors": errors,
                    "external_page_requests": external,
                    "api_responses": responses,
                }
            )
        except Exception as error:
            report.update(
                {
                    "error": str(error),
                    "console_errors": errors,
                    "external_page_requests": external,
                    "api_responses": responses,
                }
            )
            await page.screenshot(path=str(output / "browser-failure.png"), full_page=True)
            raise
        finally:
            video = page.video
            await context.close()
            if video:
                await video.save_as(str(output / "demo.webm"))
            await browser.close()
            (output / "browser-verification.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    print(json.dumps({"status": report["status"], "checks": len(checks), "video": str(output / "demo.webm")}, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--output", default=str(ROOT / "artifacts"))
    options = parser.parse_args()
    asyncio.run(run_browser(options.url.rstrip("/"), Path(options.output)))
