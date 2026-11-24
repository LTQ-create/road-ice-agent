# AgentArts 接入与真实验收

## 当前交付是什么

已提供可执行代码节点、结束节点、提示词、样例及逐节点配置蓝图。未提供预先发布的工作流，也不把配置蓝图冒充华为原生导入文件。实际服务开通、模型权限与发布需要账号持有人在自己的华为云控制台完成。

官方依据：

- [代码节点与 Python 3.9 限制](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0067.html)
- [工作流 API 调用与模型前置条件](https://support.huaweicloud.com/bestpractice-agentarts/agentarts_06_0022.html)
- [运行时调用参数](https://support.huaweicloud.com/api-agentarts/InvokeRuntime.html)

控制台聊天可用不等于 API 可用；官方说明工作流 API 不支持直接使用平台赠送的免费 Token。确认账号实际开通的 API 模型、地域和额度，不自动购买新资源。

## 创建工作流

1. 在本机根目录执行 `.\.venv\Scripts\python.exe scripts\export_agentarts.py`。每次修改规则后重新导出、重新发布并修改版本。
2. 在 AgentArts 创建工作流，开始节点新增必填 **String** 参数 `snapshot`。
3. 新增 Python 代码节点，命名 `risk_node`：输入 `snapshot` 引用开始节点；使用 `exported/risk_node.py`。若编辑器提供带类型的 `main` 签名，保留平台签名并粘贴导出函数体。输出 `result` 为 Object，`result_json` 为 String。
4. 新增大模型节点：选定已开通且可 API 调用的模型，将 `exported/llm-prompt.txt` 的占位符通过平台变量选择器绑定为 `risk_node.result_json`。输出最大 400 Token；模型支持时 temperature 设为 0。不得将模型文本作为风险结果。
5. 新增 Python 代码节点，使用 `exported/end_node.py`。输入 `result_json` 引用规则节点，`explanation` 引用大模型最终文本。`workflow_version` 固定为实际发布版本，例如 `road-ice-demo-0.4.1`。`model_id` 固定为实际选用的模型 ID。输出 `output_json` 为 String。
6. 结束节点原样输出 `output_json`，不要加入开场白或 Markdown 围栏。先用 `exported/sample-request.json` 中的 `snapshot` 调试，核对 `sample-expected-result.json`。
7. 提交版本并发布为 API，使用 API Key 认证。复制控制台实际显示的调用地址，不从地域名称猜测 URL。

## 本机配置

把根目录 `.env.example` 复制为 `.env`：

```dotenv
AGENTARTS_INVOKE_URL=https://实际控制台提供的调用地址
AGENTARTS_API_KEY=只填写密钥本身，不加Bearer前缀
AGENTARTS_WORKFLOW_VERSION=road-ice-demo-0.4.1
AGENTARTS_MODEL_ID=实际选用的模型ID
AGENTARTS_TIMEOUT_SECONDS=30
```

服务启动时读取配置，更改 `.env` 后重启本地服务。仅配置云服务时本机需要外网；无需让云端访问本机，首次也不需要 ECS、公网业务 API 或穿透工具。

## 结束节点契约

结束节点必须返回以下 JSON；`result` **直接引用代码节点结果**：

```json
{
  "result": {"rule_version": "0.4.1", "as_of": "...", "simulated": true, "risks": [], "inspection_queue": [], "metrics": {}},
  "explanation": "依据结构化结果生成的中文核查建议",
  "workflow_version": "实际工作流版本",
  "model_id": "实际选用的模型ID"
}
```

适配器支持 JSON、`data.text` 包装以及 SSE 增量输出。每次真实响应都与本地相同输入的完整结构化结果对照，并校验声明版本；通过才显示 AgentArts 模式。模型文本单独展示，不能更改地图、指标或预警等级。调用不自动重试；失败则使用本地规则与模板，保留明确失败状态。

## 正式验证

执行 `.\.venv\Scripts\python.exe scripts\verify_agentarts.py`，验收低风险、关注、高风险、无法判断、预测触发提前核查和迟到路温使旧预报退出核查清单六类输入。在控制台也可用 `exported/forecast-request.json` 和 `exported/late-upload-request.json` 分别试运行。全部真实调用与本地结果一致才通过。证据保存在 `artifacts/cloud-verification.json`，其中不保存密钥或调用 URL。

代码节点与模型运行于华为云。当前上传内容均为模拟数据；未来企业数据进入云端前，需先明确可用字段、用途、存放位置与许可。当前架构不构成“数据不出域”或可信数据空间实现。
