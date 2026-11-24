# 路观 · 道路结冰预警 Agent

面向公路运营养护企业和交通运输主管部门。通过本地 Web 和可配置的华为 AgentArts 工作流，演示按路段汇总证据、安排核查和回放路温预测。

业务场景采用模拟观测和人工构造路网。公开数据回放使用 IEM 路面传感器档案，得分用于比较历史核查阈值。实际华为接入状态以页面执行模式与 `artifacts/cloud-verification.json` 为准。

## Windows 启动

已在 Python 3.12.2、Node.js 24.15.0、npm 11.12.1 环境实施。首次安装在 PowerShell 中执行：

```powershell
Set-Location 'E:\李天麒\bingxue'
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-lock.txt
Set-Location frontend
npm ci
npm run build
Set-Location ..
```

启动本地演示（不需要激活 venv）：

```powershell
powershell -ExecutionPolicy Bypass -File .\start-demo.ps1
```

打开 <http://127.0.0.1:8000>，`Ctrl+C` 停止。若系统禁止脚本，可直接执行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.server:app --host 127.0.0.1 --port 8000
```

页面从本机加载 JS、CSS 和 GeoJSON，不需要在线地图、付费天气 API 或企业数据。没有 AgentArts 配置时，本地全部演示流程仍可运行。

## 开发

终端一在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.server:app --reload --host 127.0.0.1 --port 8000
```

终端二执行：

```powershell
Set-Location frontend
npm run dev
```

使用 Vite 输出的本地地址（默认 <http://127.0.0.1:5173>）；`/api` 已代理到后端。更新前端后重新 `npm run build`，再重启演示服务，以刷新生产构建。

## 演示与验收

- 默认场景 B：先选 R03，再点击“车辆提交移动观测”；覆盖从 2/6 变为 3/6，R03 从无法判断变为高风险。继续下一步，R04 只有车辆经过，仍无法判断。
- 场景 A：点击两次“下一步”，R01 按 3°C → 1°C → −1°C 变化；这是显式输入重放，不是气温到路温的预测。
- 场景 C：比较 R01 与 R02，相同气象背景下因路温不同产生不同结果。
- 场景 E：验证预报发出后才送达的移动测温。查看采集和接收时刻，以及核查建议如何更新。
- 展开页面底部的“公开数据回放 · 冰水混合膜核查”，可比较 IEM RALI4 两条历史发报的模型得分、上一冬季校准阈值和现场核查建议。移动测温及路面状态上报以测站记录模拟。
- 展开“公开数据验证 · 测站 Ice 核查”，可查看密歇根留出期的核查任务、命中、已核实误触发、未核实任务及下一冬季复核。
- 手动提交会将模拟时钟推进一分钟；留空字段不会删除旧观测。推进时刻超过下一预设步骤时，先重置再重放。
- 规则 0.4.1 起，同一路段 30 分钟内不重复派发同一状态的核查任务；证据更新后若任务更紧急（例如从跟踪趋势变为现场核查），仍立即开新案。核查任务携带 `priority`，与队列排序使用同一口径。
- “仅推进 35 分钟”用于过期验证：证据失效产生无法判断，不当作风险解除。
- 重置创建新的运行，旧运行仍保存在本机 SQLite；页面仅展示当前运行的历史与事件。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
Set-Location frontend
npm run build
Set-Location ..
.\.venv\Scripts\python.exe scripts\export_agentarts.py
.\.venv\Scripts\python.exe scripts\verify_agentarts.py
```

云端验收缺配置或调用失败时，检查脚本以非零状态退出，不会把本地回退算成华为验收成功。可选真实浏览器验证及录屏见 `docs/validation-report.md`。

## 华为 AgentArts

参见 `agentarts/README.md`。根目录 `.env.example` 包含所需配置名；复制为 `.env` 后在本机填入，勿把密钥放入聊天、前端或 Git。无需为本地演示配置云服务。

单一规则源码是 `backend/app/risk_engine.py`；导出脚本生成代码节点、结束节点、提示词、样例与配置蓝图。蓝图是逐节点配置说明，**不是官方可直接导入 DSL**。模型只能解释代码结果；云端规则不一致、超时或调用失败均明确回退。

## 工程与资料

- `frontend/`：中文控制台、离线矢量地图与合作说明页。
- `backend/app/`：校验、单一规则、持久化、AgentArts 适配与 FastAPI。
- `data/`：人工构造路网、模拟场景和公开档案回放样例。
- `agentarts/`：实际节点代码和云端配置步骤。
- `docs/`：API 契约、来源登记、演示脚本、验证报告。
- `runtime/`：本机 SQLite（忽略提交）；`artifacts/`：本机验收证据与录屏（忽略提交）。

项目源码仓库为 [LTQ-create/road-ice-agent](https://github.com/LTQ-create/road-ice-agent)。

后续先核验企业可提供字段与数据用途，再决定是否增加风险因子、视觉识别或预测模型，并使用独立核查标签开展真实效果评估。
