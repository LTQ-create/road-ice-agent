# 路观冰哨 · 道路结冰风险研判与核查调度 Agent

寒潮或冻雨预警发出后，高速公路养护班组最头疼的往往不是“要不要防冰”，而是“手里巡检队伍有限，这么多桥面、背阴匝道和直道到底先查哪一段”。区域气象预警是公里级的，同一时段桥面和直道的路面温度能差出好几度；如果只测到气温没测到干湿状态，直接给“低风险”反而是误导。

这个项目把路段级动态感知、混合检索知识库（RAG）与确定性安全规则引擎结合成了一套可运行的风险研判与核查调度 Agent，同时配有基于真实公开路况数据的因果回放实验，用来验证每一项调度策略的真实收益与能力边界。

---

## Agent 架构与核心工程实现

为了避免“大模型直接拍脑袋判结冰”的幻觉风险，我在系统里采用 **“LLM/ReAct 编排取证 + 确定性规则引擎强约束护栏”** 的双层架构：

1. **ReAct 状态机编排（`PLAN -> TOOL_CALL -> OBSERVE -> GUARDRAIL_VERIFY -> SYNTHESIZE -> DONE`）**：
   - 基于 `RoadIceAgentOrchestrator` 管理多步推理与工具调度，支持配置 OpenAI 兼容模型通过 Function Calling 自主规划，并在无外部模型配置时切换为同链路确定性规划器（`deterministic_planner`）保证本地离线可测。
   - **死循环拦截**：记录 `(tool_name, canonical_args)` 指纹，拦截重复工具调用并注入破环提示。
   - **Pydantic 参数校验与自纠（Self-Correction）**：所有工具入参均采用 `extra="forbid"` 的严格 Schema 校验，参数非法时返回结构化 `validation_error` 与修正提示，驱动 Agent 自动重试纠错。
2. **标准化 MCP 协议与主动周边感知工具集**：
   - 实现标准 **MCP (Model Context Protocol) JSON-RPC 2.0** 服务端（`initialize`、`tools/list`、`tools/call`），同时支持 HTTP `/api/mcp` 与 stdio 两种接入方式。
   - 封装 5 类领域工具：路段证据查询、基于路网 GeoJSON 质心距离的主动周边路段补测感知、确定性规则护栏核验、混合检索 SOP/案例查询、30 分钟防重派冷却队列查询。
3. **混合检索 RAG（BM25 + 向量相似度 + RRF 重排）**：
   - 围绕冬季桥梁/匝道除冰规程、融雪剂用量、证据缺失/冲突处置与历史案例构建知识库，通过中文 uni-gram/bi-gram 分词 + BM25 + TF-IDF 余弦向量双路召回，再用 RRF（Reciprocal Rank Fusion）结合风险等级与证据状态标签重排，输出带 `[SOP-xx]` / `[CASE-xx]` 溯源引用的处置建议。
4. **安全护栏与 SSE 流式多轮会话**：
   - **证据状态四态建模**：显式区分 `valid / missing / stale / conflict`，明确“证据不足 ≠ 低风险”，严禁将 `unknown` 降级为 `low`；将“冰前 30 分钟提前核查（`check_before_freezing`）”与已发生实测结冰严格解耦。
   - **流式推送与记忆压缩**：提供 `/api/runs/{run_id}/agent/investigate/stream` SSE 接口实时推送推理状态、工具结果与护栏修正过程；多轮对话支持 SQLite 持久化与基于 Token 预算的滑动窗口摘要压缩。
   - **30 分钟冷却防重派**：同一路段 30 分钟冷却期内不重复开出同状态核查单，仅当新风险优先级严格更高时立即破冰升级。

---

## 目录结构

```text
road-ice-agent/
├── backend/
│   ├── app/
│   │   ├── agent/            # ReAct 编排器、MCP JSON-RPC 2.0、混合检索 RAG、Pydantic 工具与 SSE/Chat 路由
│   │   ├── risk_engine.py    # 核心规则唯一源码（本地服务与 AgentArts 节点共用）
│   │   ├── inspections.py    # 核查队列编排（30 分钟冷却与升级逻辑）
│   │   ├── main.py / server.py / storage.py / agentarts.py
│   └── tests/                # 72 项后端测试（含 5 项 Agent/MCP/RAG/Eval 测试）
├── frontend/                 # React 19 + TypeScript + Vite 离线矢量地图调度台
├── data/
│   ├── knowledge/            # 冬季除冰 SOP 与历史结冰案例知识库
│   ├── eval/                 # 50 条 Agent 黄金评测集
│   └── roads.geojson / scenarios.json
├── scripts/
│   ├── eval_agent.py         # 50 条 Agent 评测集自动化脚本
│   └── fmi_*.py iem_*.py jiangsu_*.py    # 70+ 组公开数据因果回放实验脚本
└── experiments/              # 公开数据回放与 Agent 评测汇总指标
```

---

## 本地启动与测试

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

# 跑全量后端与 Agent 测试 (72 passed)
pytest -q

# 跑 50 条 Agent 黄金评测集
python -m scripts.eval_agent

# 启动后端 (默认端口 8000)
uvicorn backend.app.server:app --reload --host 127.0.0.1 --port 8000
```

前端可在 `frontend/` 下执行 `npm ci && npm run dev`（或 `npm run build` 后由后端直接托管）。

---

## 评测与实测结果

1. **Agent 工程评测（50 条黄金用例 + 72 项 Pytest）**：
   - `72/72` 后端测试全部通过（含混合检索 RAG、MCP 协议生命周期、Pydantic 参数自纠、死循环拦截、幻觉降级护栏拦截、SSE 流式与多轮记忆压缩）。
   - 离线规划模式下 50 条评测集：任务完成率 **100%**、规则护栏对齐率 **100%**、RAG 引用溯源率 **100%**、正常工具调用成功率 **100%**，7 条异常注入用例均完成自纠与死循环拦截。
2. **公开数据因果回放实验（详见 [experiments/README.md](experiments/README.md)）**：
   - **江苏 5 分钟路况站（222,658 个时间窗口）**：每周滚动重拟合把 T+30 路温预测 MAE 由 **0.44°C 降至 0.20°C**，**97.9%** 窗口误差在 ±1°C 内。
   - **美国 IEM/NOAA（密歇根留出期）**：加入移动补测特征后平均精度（AP）从 **0.0362 提升至 0.0431**，固定阈值命中事件 **19 → 27**；采用全局在线速率控制（ACI）后命中提升至 **36**，且日均派单控制在 **21.7 次/天**（低于 36.2 的预算上限）。
   - **跨路网迁移边界**：密歇根模型零样本迁移到印第安纳出现明显概念漂移塌缩（AP 0.0006–0.0019），验证了本地滚动校准的必要性。

---

## 能力边界说明

- 演示路网与实时轨迹数据为本地构造模拟（`simulated: true`），真实硬件传感器与自动派工车端系统未接入；
- 在未配置外部 `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` 时，Agent 自动运行 `deterministic_planner` 模式完成相同工具编排与护栏评测，不伪装云端大模型调用。
