# 路观冰哨 AgentArts 验证与录屏

使用本仓库 `agentarts/exported/` 下的模拟输入验证工作流 **0.4.1**（含 30 分钟单路段现场冷却）。标准样例、预测核查样例和迟到上传样例均可直接传给导出的 Python 节点。当前华为云 AgentArts 账号公测仍在审批中（`deployment_status: not_deployed`），云端执行记录与发布信息等待实际部署运行后填写。

## 搭建与验收

1. 在 AgentArts 新建工作流，按 `agentarts/exported/workflow-blueprint.json` 手工搭建节点。开始节点新增必填 String 参数 `snapshot`。
2. 规则代码节点粘贴 `agentarts/exported/risk_node.py`（由 `scripts/export_agentarts.py` 从 `backend/app/risk_engine.py` 导出，禁止手改），输出 Object 类型的 `result` 和 String 类型的 `result_json`。模型节点绑定 `result_json`，提示词用 `agentarts/exported/llm-prompt.txt`，选择具备发布版 API 调用权限的模型。
3. 输出代码节点粘贴 `agentarts/exported/end_node.py`，绑定 `result_json` 和模型输出 `explanation`，填写实际工作流版本（如 `road-ice-demo-0.4.1`）和模型 ID。结束节点原样输出 `output_json`。
4. 在控制台用 `agentarts/exported/sample-request.json`（及去掉 R01 路温字段的补测前对照输入）、`agentarts/exported/forecast-request.json` 与 `agentarts/exported/late-upload-request.json` 试运行。输入框填 JSON 里的 `inputs.snapshot` 字符串值。可在仓库根目录复制该值：

```powershell
# Windows PowerShell
(Get-Content -Raw -Encoding utf8 './agentarts/exported/sample-request.json' | ConvertFrom-Json).inputs.snapshot | Set-Clipboard
```

```bash
# macOS
python3 -c "import json; print(json.load(open('agentarts/exported/sample-request.json'))['inputs']['snapshot'])" | pbcopy
```

5. 补测前对照（R01 仅有湿润记录、缺路温）应返回 R01 待核（`unknown`）、R02 待核（`unknown`）。补测后（`sample-request.json`，为 R01 补充 −1°C 路表温度）应返回 R01 高风险（`high`）、R02 待核（`unknown`），对照 `agentarts/exported/sample-expected-result.json`。
6. 预测样例（`agentarts/exported/forecast-request.json`）的当前实测风险为关注，清单首项应为 `check_before_freezing`，输出中的 `surface_forecast` 应保留预测目标时刻及模型标识（对照 `forecast-expected-result.json`）。
   迟到上传样例（`agentarts/exported/late-upload-request.json`）的路温在发报后才送达，当前实测风险为关注，清单首项应为 `monitor_trend`，输出应包含该观测的接收时刻（对照 `late-upload-expected-result.json`）。
7. 提交版本并发布，用控制台给出的发布版调用示例复核，并在本机配置 `.env` 后运行 `python scripts/verify_agentarts.py`（全量通过并将证据写入 `artifacts/cloud-verification.json` 才记为云端验收通过；返回 `blocked` 不得计为通过）。截屏及录屏时隐藏认证信息。如果只完成试运行，在材料中标明试运行。

[华为云发布并部署工作流](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0053.html)  
[华为云通过 API 调用工作流](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0055.html)

## 约 90 秒录屏稿

- 0–15 秒，打开 AgentArts 工作流画布。旁白：“区域冻雨预警发出后，管养单位要分配巡检力量。这里用两个重点路段展示补充观测怎样改变核查顺序。”
- 15–35 秒，运行补测前样例，展开规则节点结果。旁白：“桥南 R01 有湿润记录，路温缺失，系统保持待核。匝道 R02 也缺少有效观测。”
- 35–65 秒，运行补测后样例，展示新增字段与输出。旁白：“我们为桥南补充一条模拟的 −1°C 路温。桥南提高为高风险，匝道仍待核。风险等级由规则节点计算，大模型把依据整理成核查说明。”
- 65–90 秒，展示实际版本和最终输出。旁白：“公路运营养护企业可按路段安排核查，交通运输主管部门可追溯判断依据。试点将记录现场结果、误报工单和核查提前量。”

## 上传前检查

登录赛事系统确认作品截止时间和附件限制。把填写稿转入赛题 2 最新 Word 模板，补齐队伍信息、团体合照、实际发布版本和演示附件。现有宣传短片可作场景介绍。上传后确认系统回执及附件清单。
