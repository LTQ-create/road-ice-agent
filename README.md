# 路观冰哨 · 道路结冰风险研判与核查调度 Agent

这个仓库是我在参加**第十一届华为 ICT 大赛·创新赛（赛题 2：基于华为云 AgentArts）**期间做的系统与实验记录（参赛说明见 [HUAWEI-ICT.md](HUAWEI-ICT.md)）。

做这个项目的出发点很直接：寒潮或冻雨预警发下来之后，高速养护班组其实最头疼的不是“要不要防冰”，而是“手里只有一两支巡检队伍，这么多桥面和匝道到底先查哪一段”。气象站是公里级的，同一个降温过程里桥面、背阴匝道和向阳直道的路面温度能差好几度；而如果只测到气温没测到干湿状态，直接给“低风险”反而是误导。

所以我把整套系统拆成了两部分：**一个可本地运行的前后端核查调度台**，以及**一套基于真实公开路况数据跑因果回放实验的脚本**。

---

## 系统是怎么工作的

1. **四态证据显式建模**：把每条路段的两个核心观测（路温、路面干湿状态）拆成 `valid`（有效）、`missing`（缺失）、`stale`（超过 30 分钟过期）和 `conflict`（同刻冲突）四种状态。只要不是 `valid`，系统就只给 `unknown（证据不足，无法判断）`，不把缺观测当成安全。
2. **风险分级与有序核查队列**：
   - `high`（有效路温 ≤ 0°C 且湿润）-> `verify_surface`（优先级 0，立即现场确认）
   - 路温 ≤ 0°C 但干湿未明 -> `collect_evidence`（优先级 1，优先补测证据）
   - `check_before_freezing`（当前 > 0°C 且湿润、预测 30 分钟内降至 ≤ 0°C）-> 提前核查建议（优先级 2，与已发生实测结冰严格区分）
   - `watch`（0–2°C 且湿润）-> `monitor_trend`（优先级 3）
3. **防止重复派工的 30 分钟冷却机制（v0.4.1）**：最早 0.4.0 原型只要观测变化就会重新开案，观测密集时会反复派车。后来对照回放实验里“一个班组对同一路段 30 分钟只出一趟车”的口径，改成 30 分钟冷却期内不重复派发同状态核查，只有新任务优先级更高（风险升级）时才立刻新开案件。
4. **单一规则事实源**：核心判定全部写在 `backend/app/risk_engine.py`，`agentarts/exported/risk_node.py` 通过 `scripts/export_agentarts.py` 自动导出，避免本地规则和云端工作流节点两份代码漂移。

---

## 技术栈与目录结构

- **后端**：Python + FastAPI + Pydantic + SQLite（单事务状态持久化）+ pytest（53 项后端单元测试）
- **前端**：React 19 + TypeScript + Vite + 离线矢量地图 GeoJSON（不依赖在线地图和付费天气 API，开箱即可本地演示）
- **云端工作流适配**：华为云 AgentArts 代码节点导出与鉴权校验

```text
road-ice-agent/
├── backend/
│   ├── app/
│   │   ├── risk_engine.py    # 核心规则唯一源码（本地服务与 AgentArts 节点共用）
│   │   ├── inspections.py    # 核查队列编排（含 30 分钟冷却与升级逻辑）
│   │   ├── main.py / server.py
│   │   ├── storage.py        # SQLite 持久化
│   │   └── agentarts.py      # 华为云 AgentArts 适配与结果校验
│   └── tests/                # 53 项后端测试
├── frontend/                 # React + TypeScript + Vite 调度控制台
├── agentarts/                # 导出的工作流蓝图与代码节点
├── data/                     # 模拟路网 GeoJSON、场景配置与回放样例
├── scripts/                  # AgentArts 导出/验收脚本 + 70+ 组数据回放实验脚本
├── experiments/              # 实验目录索引与已归档 CSV / run.json 指标
└── docs/                     # API 契约、数据源记录与验证报告
```

---

## 本地启动方式

### macOS / Linux

```bash
# 1. 后端环境与 53 项单元测试
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
pytest -q

# 2. 启动后端 (默认端口 8000)
uvicorn backend.app.server:app --reload --host 127.0.0.1 --port 8000

# 3. 另开终端启动前端 (或 npm run build 后直接由后端托管 dist)
cd frontend
npm ci
npm run dev
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Set-Location frontend; npm ci; npm run build; Set-Location ..
powershell -ExecutionPolicy Bypass -File .\start-demo.ps1
```

---

## 公开数据回放实验（主要结果）

为了验证“提前 30 分钟路段级预警”到底能不能站得住，我用芬兰 Traficom/FMI、美国 IEM/NOAA RWIS（密歇根与印第安纳）以及江苏 5 分钟路况站公开数据集跑了严格因果回放（只使用签发时刻及之前可得的数据，具体指标见 [experiments/README.md](experiments/README.md)）：

1. **江苏 30 分钟路温预测基准（222,658 个时间窗口）**：每周滚动重拟合把 T+30 路温预测 MAE 从直接沿用当前值的 **0.44°C** 降到 **0.20°C**，**97.9%** 的窗口误差落在 ±1°C 以内。
2. **移动补测特征增益**：在密歇根留出期测试中，加入实测路温与降温趋势后，平均精度（AP）从 **0.0362 提升至 0.0431**，固定阈值命中事件从 **19 次升至 27 次**。
3. **全局在线速率控制（ACI）替代逐站分位归一化**：逐站分位归一化会把长期高风险站点当成常态从而抹掉绝对风险；改用全局在线速率控制后，同一留出期命中事件从 **27 次提升到 36 次**，同时日均任务量压在 **21.7 任务/天**（低于 36.2 的预算上限）。
4. **跨路网零样本迁移负结果**：密歇根训练模型直接迁移到印第安纳 14 个可核实事件上效果塌缩（AP 0.0006–0.0019），证明必须做本地校准与滚动更新。

---

## 如实说明能力边界

- 当前演示环境中的路网、实时观测与车辆轨迹为模拟数据（`simulated: true`），真实摄像头接入和自动派工不在本仓库运行实现内；
- 华为云 AgentArts 云端部署因赛题账号公测审批未通过暂标记为未部署（`scripts/verify_agentarts.py` 在缺少云端配置时会显式返回 `blocked`，不会拿本地回退冒充云端验收）；
- 上述回放实验结论基于公开观测数据集统计，如用于国内特定高速公路段，仍需结合本地实测数据重新校准。
