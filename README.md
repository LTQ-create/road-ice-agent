# 路观冰哨 · 道路结冰风险研判 Agent

面向**公路运营养护企业**和**交通运输主管部门**的冬季道路结冰风险研判与核查调度辅助系统。

区域冻雨或寒潮预警发出后，管养单位面对的不是"要不要防冰"，而是"有限的巡检力量先投到哪里"。
路观冰哨在既有重点路段台账上，把**路温预测**、**现场实测证据**和**观测时效**合成到路段一级，
回答三个问题：这段路的证据够不够判、缺哪一项、现在该先查哪一段。

> 参赛作品：第十一届华为 ICT 大赛 · 创新赛 · 中国区 · **赛题 2（基于华为云 AgentArts）**
> 参赛与赛题的事实记录见 [HUAWEI-ICT.md](HUAWEI-ICT.md)。

---

## 目录

- [它解决什么问题](#它解决什么问题)
- [快速开始](#快速开始)
- [在 macOS 上开发](#在-macos-上开发)
- [项目结构](#项目结构)
- [规则版本与决策逻辑](#规则版本与决策逻辑)
- [公开数据与实验](#公开数据与实验)
- [验证与诚实边界](#验证与诚实边界)

---

## 它解决什么问题

道路结冰预警链条上通常已有三样东西：气象部门的区域预警、管养单位的重点路段台账、现场的巡查队伍。
缺的是把它们连起来的一环——**区域预警不能直接变成"先查哪座桥"**，因为：

- 同一次冻雨里，桥面、背阴匝道和向阳直道的路面温度能差好几度；
- 台账上的重点路段很多，一个班组同一时段只能跑一段；
- 现场能不能判，取决于路温和干湿状态**是否都有有效观测**，缺一项就只是"无法判断"，而不是"低风险"。

路观冰哨的做法是：把每条路段的证据状态显式建模（有效 / 缺失 / 已过期 / 同刻冲突），
再据此输出**有序核查清单**——该去现场核查的、该补测的、该继续跟踪的，分开排。
系统同时区分"实测风险"和"预测支撑的提前核查"，避免把模型预测说成已发生的结冰。

**谁在用：** 养护企业用它安排巡检与处置、回填现场结果；主管部门用它掌握辖区重点路段的风险、
核查进度和处置依据。值班员是操作角色之一，不是产品的目标客户本身。

---

## 快速开始

### Windows

首次安装（PowerShell，项目根目录）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Set-Location frontend
npm ci
npm run build
Set-Location ..
```

启动：

```powershell
powershell -ExecutionPolicy Bypass -File .\start-demo.ps1
```

打开 <http://127.0.0.1:8000>。

### 手动启动（开发用）

```powershell
# 终端一：后端（自动重载）
.\.venv\Scripts\python.exe -m uvicorn backend.app.server:app --reload --host 127.0.0.1 --port 8000

# 终端二：前端
Set-Location frontend
npm run dev
```

Vite 默认 <http://127.0.0.1:5173>，`/api` 已代理到后端。

页面从本机加载 JS、CSS 和 GeoJSON，**不需要在线地图、付费天气 API 或企业数据**。
没有配置华为云凭据时，本地全部演示流程仍可运行。

---

## 在 macOS 上开发

后端、测试、实验脚本是纯 Python，跨平台可直接运行；前端是标准 Vite 工程。
原型的部署脚本（`start-demo.ps1`）与宣传片的配音管线是 Windows 专用的，Mac 上用下面的等价命令。

```bash
# 1. 后端环境
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

# 2. 跑测试（务必在仓库根目录执行；pytest.ini 已配 testpaths 与 pythonpath）
pytest -q

# 3. 起服务
uvicorn backend.app.server:app --reload --host 127.0.0.1 --port 8000

# 4. 前端
cd frontend
npm ci
npm run dev        # 开发模式；或 npm run build 后由后端直接托管 dist
```

### 实验脚本的跨平台注意事项

`scripts/` 下 70 余个回放实验脚本依赖**本地数据缓存** `.cache/`，该目录不进 Git
（原始数据体积在 GB 级，且涉及第三方数据集的再分发限制）。在 Mac 上首次运行时：

- 只读缓存的脚本会因缺数据直接报错，不会静默给出错误结论；
- 需要下载的脚本里，`fmi_meps_archive.py` 和 `fmi_traffic_archive.py` **写死了 `curl.exe`**，
  macOS 上需改为 `curl` 或改用 Python 下载；
- 所有实验产物写到 `artifacts/<experiment-name>/`，该目录同样不进 Git；
  **每个实验的关键指标与运行元数据**已收录在 `experiments/results/`（见下）。

### 在两个平台间同步

`.cache/` 和 `artifacts/` 不随仓库同步。若需要在 Mac 上复现某个具体实验，
按 `experiments/README.md` 里该实验条目记录的源 URL 与 `run.json` 里的 sha256 重新取数，
`run.json` 会校验输入是否一致。

---

## 项目结构

```
.
├── backend/                  后端：校验、规则引擎、持久化、AgentArts 适配、FastAPI
│   ├── app/
│   │   ├── risk_engine.py    ★ 单一规则源码（本机与 AgentArts 代码节点共用）
│   │   ├── inspections.py    核查案件编排（含 0.4.1 的 30 分钟现场冷却）
│   │   ├── main.py           FastAPI 应用与评估流程
│   │   ├── storage.py        SQLite 状态持久化（单事务）
│   │   └── agentarts.py      华为云 AgentArts 调用适配与结果校验
│   ├── tests/                53 项后端测试
│   └── requirements.txt
├── frontend/                 中文控制台（React + TypeScript + Vite），离线矢量地图
├── agentarts/                华为云 AgentArts 节点代码与配置蓝图
│   └── exported/             ★ 由 backend/app/risk_engine.py 自动导出，勿手改
├── data/                     模拟路网 GeoJSON、演示场景、公开数据回放样例
├── docs/                     API 契约、数据来源登记、演示与验证报告
├── scripts/
│   ├── export_agentarts.py   从单一规则源码导出 AgentArts 节点
│   ├── verify_agentarts.py   云端验收（缺配置时明确 blocked，不伪装成功）
│   ├── browser_smoke.py      Edge 端到端流程验证
│   └── fmi_*.py iem_*.py jiangsu_*.py    回放实验（见 experiments/）
├── experiments/              实验索引与精选结果（指标 CSV / run.json，可复现）
├── promo-film/               90 秒项目宣传片（Remotion 工程，双版本）
└── HUAWEI-ICT.md             参赛事实记录：赛题要求、赛程、提交状态
```

**关键约束：** `backend/app/risk_engine.py` 是规则的唯一事实源。
`agentarts/exported/risk_node.py` 由 `scripts/export_agentarts.py` 从它自动生成——
改规则只改前者，然后重新导出，不要直接编辑导出物。

---

## 规则版本与决策逻辑

当前版本 **0.4.1**。

### 证据状态

每条路段的两个必要字段（路面温度、干湿状态）各自判定：

| 状态 | 含义 |
|---|---|
| `valid` | 有效期内、同刻无冲突的最新观测 |
| `missing` | 完全没有该字段的观测 |
| `stale` | 有观测但已超过 30 分钟有效期 |
| `conflict` | 同一时刻存在互相矛盾的多个来源 |

**任何非 `valid` 状态都导致"无法判断"，而不是"低风险"。** 这是本项目最重要的语义边界：
证据不足 ≠ 安全。

### 风险等级

- `high`：有效路温 ≤ 0°C 且路面湿润
- `watch`：有效路温 0–2°C 且路面湿润
- `low`：干燥，或路温 > 2°C
- `unknown`：存在证据缺口

### 核查清单（`inspection_queue`）

按优先级排序输出，任务携带 `priority`（数值越小越紧急）：

| 优先级 | 任务类型 | 触发条件 |
|---|---|---|
| 0 | `verify_surface` | 高风险，需现场确认路面实况 |
| 1 | `collect_evidence` | 已测到 ≤ 0°C 但干湿状态未明 |
| 2 | `check_before_freezing` | 实测 > 0°C 且湿润，预测 30 分钟内降至 ≤ 0°C |
| 3 | `monitor_trend` | 关注级，跟踪后续变化 |
| 4–5 | `collect_evidence` | 其他证据缺口（湿润缺路温等） |

同一优先级内，重点路段（`priority_site`）优先，再按路段编号排序。

### 0.4.1 的现场工作量口径

回放实验里所有告警策略都是按"一个班组对一条路 30 分钟内只出一趟车"计工作量的。
0.4.0 的原型按"证据签名变化"开案，观测密集时会重复派发，与实验口径不一致。0.4.1 修正为：

- 同一路段 **30 分钟冷却内不重复派发同状态核查**；
- 新任务**更紧急**时仍立即开新案（升级是新信息，不是重复）；
- 任务证据未变时沿用原核查记录，导出的数据集记录班组实际收到的任务与当时证据。

### 预测与实测的分离

`check_before_freezing` 是**提前核查建议**，不是已发生结冰的判定。
若路温观测在预测发出之后才收到，该预测退出当前清单（旧预测不再代表最新认知），
已生成的核查记录仍可追溯。迟到的观测按 `received_at` 参与判断，不追溯篡改历史。

---

## 公开数据与实验

主项目之外，仓库里有一套**回放实验**（`scripts/` + `experiments/`），用来回答一个具体问题：
**在真实路面观测数据上，"提前 30 分钟的路段级结冰预警"能做到什么程度，以及策略怎么设计才不虚。**

所有实验都遵守同一条因果约束：**只用签发时刻及之前可得的观测与标签**，
结果写入 `artifacts/<experiment>/`，并用 `run.json` 记录输入数据的 sha256。

### 数据来源

| 族 | 数据源 | 用途 |
|---|---|---|
| `fmi_*`（52 个） | 芬兰路况气象站（Traficom，CC-BY-4.0）+ FMI 官方 30 分钟路温预报 + Meteosat 卫星 + MEPS 预报 | T+30 路温基准与特征增量测试 |
| `iem_*`（11 个） | 爱荷华州 IEM / NOAA MADIS RWIS 存档；密歇根训练、印第安纳外部留出 | 结冰起报告警、阈值策略、跨网络迁移 |
| `jiangsu_*`（7 个） | 江苏 5 分钟路况站公开数据集（Zenodo 20794320）+ ERA5-Land | 复现并改进每周重拟合路温基准 |
| `roadsurf_fmi_reference.py` | FMI RoadSurf 物理路面模型 | 物理模型对照 |

### 主要结论（详见 [experiments/README.md](experiments/README.md)）

1. **江苏路温基准**：222,658 个窗口，30 分钟路温 MAE 从"沿用当前值"的 **0.44°C** 降到
   每周重拟合模型的 **0.20°C**，**97.9%** 的窗口误差在 ±1°C 内。
2. **加入移动补测（实测路温 + 降温趋势）提升判别力**：密歇根留出期平均精度（AP）
   从 **0.0362 提升到 0.0431**，固定阈值下命中事件 **19 → 27**。
3. **逐站自适应阈值会吃掉这个收益**：站点内相对分位归一化把"该站长期高风险"当成常态，
   把绝对风险信号消掉；改用**全局的在线速率控制（ACI 式）**后，同一留出期命中 **27 → 36**，
   任务量还低于预算（21.7 任务/天 vs 预算 36.2 任务/天），单任务效率优于静态阈值。
4. **跨网络零样本迁移不可行**（负结果）：密歇根训练的模型在印第安纳 14 个可核实事件上
   得分全部塌缩到 ~0（AP 0.0006–0.0019）。加权 conformal 重校准也无法恢复——
   这是概念漂移，不是协变量漂移。**这正是产品必须做本地校准和滚动更新的理由。**

---

## 验证与诚实边界

### 怎么验证

```bash
pytest -q                                    # 53 项后端测试
cd frontend && npm run build                 # 前端构建
python scripts/export_agentarts.py           # 导出 AgentArts 节点
python scripts/verify_agentarts.py           # 云端验收（需配置）
```

`verify_agentarts.py` 在缺少 URL / API Key / 工作流版本 / 模型 ID 时会以非零状态退出并报告
`blocked`，**不会把本地回退算成华为云验收成功**。

### 明确的能力边界

以下内容在本仓库中是**模拟或未完成**的，不应被表述为已实现：

| 项目 | 状态 |
|---|---|
| 业务场景数据（路网、观测、车辆轨迹） | 模拟，`simulated: true` |
| AgentArts 云端部署 | **未完成**：账号公测审批未通过，蓝图标记 `not_deployed` |
| 摄像头接入、车辆自动采样、自动派工 | 演示叙事，无运行实现 |
| 结冰检出率、误报工单、有效提前量的现场效果 | **未验证**，回放指标不能替代现场验证 |
| 长春试点 | 拟议方案，未落地 |
| 跨网络/跨地区模型迁移 | 已验证不可行（见实验结论 4） |

回放实验使用的是芬兰、美国、江苏的公开观测数据，**不是中国高速公路的实测效果**。
模型的绝对精度指标反映的是这些数据集上的表现；在中国的落地效果需要本地数据重新验证。