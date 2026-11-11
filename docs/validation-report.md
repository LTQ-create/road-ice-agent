# 验证报告

验证日期：2026-10-26。环境：Windows、Python 3.12.2、Node.js 24.15.0、npm 11.12.1、Microsoft Edge 156.0.4314.42。

## 已验证

| 项目 | 方法 | 实际结果 |
|---|---|---|
| 后端 | `.venv\Scripts\python.exe -m pytest -q` | **39 passed**；含 1 条第三方 Starlette TestClient/httpx 弃用警告，不影响本轮测试 |
| 前端 | `npm run build`（包含 TypeScript 检查） | **通过**；Vite 7.3.7 生产构建成功 |
| 真实浏览器 | `scripts/browser_smoke.py`，本机 Edge | **9 项流程检查通过**；无页面/控制台错误，无外部页面资源请求，实际 API 响应均成功 |
| 单一规则导出 | Python 3.9 语法解析及导出节点本机执行对照 | **通过**；低/关注/高/缺失/过期输入与本地同源函数结果一致。此项不等于华为云端沙箱已运行 |
| SQLite | 重建应用实例后读取已有运行 | **通过**；观测、评估、事件与历史保留 |
| Windows 启动脚本重启 | 停止原服务，按 README 使用 `start-demo.ps1` 重启，再运行真实浏览器验收 | **通过**；本机8000端口重新启动，最终构建9项浏览器检查再次通过 |

## 三个场景与异常验证

全部输入均为项目构造的模拟数据，未使用真实道路标签。

| 实验 | 预期行为 | 实际结果 |
|---|---|---|
| A：路温 3 → 1 → −1°C、保持湿润 | 低风险 → 关注 → 高风险 | 后端及浏览器均通过 |
| B：在 R03 增加有效移动观测 | 覆盖 2/6 → 3/6；必要字段 4/12 → 6/12；R03 无法判断 → 高风险 | 后端及浏览器均通过 |
| B：车辆经过 R04，但不提交观测 | R04 无法判断；覆盖维持 3/6 | 后端及浏览器均通过 |
| C：相同天气，路温分别 3°C 和 −1°C | R01 低风险；R02 高风险 | 后端及浏览器均通过 |
| 手动输入 | 发出实际计算请求；地图、详情、预警同步 | 浏览器录入 R03 为 3°C、干燥，实际返回并显示低风险 |
| 推进35分钟 | 观测过期、覆盖降为0、无法判断；记录证据失效而非风险解除 | 后端及浏览器均通过 |
| 缺失、同刻冲突、未来时间、错误字段类型、未知路段 | 缺失/冲突产生无法判断；非法请求422且不保存部分状态 | 后端测试通过 |
| 同等级重复计算与重置 | 不重复报警；新运行恢复基线且不污染旧运行 | 后端及浏览器均通过 |

39项自动测试包含边界值 0°C、2°C、1800秒/1801秒，逐字段最新观测选择，旧事件证据保留，SSE完整/分片结果解析，以及云端结果、版本、HTTP错误和超时的回退。

## 尚未完成：真实华为云验收

`scripts/verify_agentarts.py` 已运行，输出 **blocked**：当前没有发布的工作流、调用 URL、API Key、工作流版本及模型 ID，没有发出云请求。账号持有人也确认尚未准备这些配置。

已交付实际代码节点、结束节点、提示词、样例和逐节点蓝图；账号持有人完成开通、配置和发布后，按 `agentarts/README.md` 执行四类输入的真实云调用。只有全部真实请求及规则对照通过，才将此项标为通过。

适配器测试使用 MockTransport，只证明本地适配与错误处理，不证明已接入华为、不计入真实云验收。模型身份记录为工作流配置声明，不冒充独立认证。

## 演示证据与复现

- `artifacts/browser-verification.json`：真实浏览器检查、API响应和资源请求记录。
- `artifacts/cloud-verification.json`：真实云验收状态，当前 blocked。
- `artifacts/overview.png`、`artifacts/mobile-observation.png`、`artifacts/cooperation.png`：界面截图。
- `artifacts/demo.webm`：浏览器实际操作的无声短录屏；五至八分钟讲解脚本见 `docs/demo-and-pilot.md`。

以上本机证据默认忽略 Git 提交；交付时可单独提供，不包含云密钥。

可选浏览器复现（使用已安装的 Edge，需要保持本地服务运行）：

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-browser.txt
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Get-Location) '.cache\ms-playwright'
.\.venv\Scripts\python.exe -m playwright install ffmpeg
.\.venv\Scripts\python.exe scripts\browser_smoke.py
```

在 Codex 受限执行环境中，Windows异步事件循环与Vite文件路径解析需要获准的本机执行环境；本轮已在该环境完成检查，没有通过修改测试或降低检查制造通过。

## 当前能力边界

- 当前规则只用于模拟观测流程与核查优先级展示，未校准，不能据此报告预测准确率、概率或事故下降。
- 代码节点本机一致性通过不证明云端发布成功；本地回退不会记为华为调用成功。
- 合作页的数据边界是拟议试点方案，未实现可信数据空间或“不出域”技术保证。
- 2026-10-26 验证时，本地 Git 已初始化，目标远程仓库读取返回 404。
