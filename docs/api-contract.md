# 本地 API 契约

当前接口仅接受模拟观测；完整类型及错误字段见运行中的 `/docs` 与 `/openapi.json`。

| 接口 | 行为 |
|---|---|
| GET `/api/health` | 当前进程的启动、云配置及最近调用状态；不返回凭证或调用 URL |
| GET `/api/workflow` | 只读返回 AgentArts 导出蓝图与运行时 5 节点拓扑及 `deployment_status`（`not_deployed` / `configured`） |
| GET `/api/scenarios` | 五个场景（A–E）、固定时刻、步骤及模拟输入 |
| POST `/api/scenarios/{id}/runs` | 创建新运行并完成首次评估，201；重置使用同接口，旧运行保留 |
| GET `/api/runs/{run_id}` | 完整运行：路网、观测、当前评估（含 `workflow_trace`）、`workflow_runs`、事件、历史、执行模式 |
| POST `/api/runs/{run_id}/evaluate` | 合并新观测、评估并原子保存整个状态快照，200 |
| POST `/api/runs/{run_id}/inspections/{case_id}/receipt` | 将模拟现场结果绑定到核查任务，200 |
| POST `/api/runs/{run_id}/inspections/control` | 用 `road_id` 和当前 `evaluation_id` 登记低风险对照核查，200 |
| GET `/api/runs/{run_id}/inspection-dataset` | 下载当前运行的结构化核查样本 JSON |
| GET `/api/replay/ice-warning?dataset=mi\|in` | 只读回放公开数据实验的告警策略结果；不写状态、不参与线上判定 |

评估请求示例（实际时间不得早于本运行当前时刻）：

```json
{
  "as_of":"2026-01-15T22:05:00Z",
  "observations":[{
    "road_id":"R03",
    "observed_at":"2026-01-15T22:05:00Z",
    "surface_temperature_c":-1.0,
    "surface_wet":true,
    "source_kind":"mobile",
    "source_label":"模拟巡检车 M01",
    "simulated":true
  }]
}
```

可选 `weather` 只改变背景展示；`step_index` 与 `mobile_position_index` 用于预设步骤与轨迹位置。不要提交步骤的 `title`、`description` 等展示字段。仅轨迹变化可以不传观测。

时间必须带时区，统一存储 UTC、显示北京时间；时刻倒退需创建新运行。拒绝未来观测、未知路段、无测量值记录、非有限数值、错误类型与非模拟标记；校验失败返回 422 且不保存任何状态。未知运行或场景返回 404。证据不足是正常业务结果 `unknown`，不是 HTTP 错误。

`assessment` 包含：`as_of`、`rule_version`、`simulated`、`risks`、`metrics`。每个风险包含字段证据、所选来源与时间、缺失/过期/冲突信息、等级、理由和建议；`evaluation` 包含唯一 ID、实际生成时间、解释及 `execution`。执行模式为 `local_rules` 或 `agentarts`；后者仅在真实请求及结果对照通过时出现。

仅最新且年龄 ≤1800 秒的非空字段进入判定。相同时间同值可并列来源；同刻异值冲突则无法判断。空字段表示“不提交该值”，不会删除旧观测。气温不用于推导路温；0°C、2°C、30分钟均为演示工程参数。

覆盖统计使用至少一项有效、无冲突路面字段的路段；完整度使用每路段两项必要字段。轨迹位置不计入指标。事件保存当次证据副本；等级不变不新增事件，证据失效记录 `evidence_lost`，不当作 `cleared`。同一运行的评估串行处理，SQLite 单事务保存完整状态，页面各区引用同一评估 ID。

规则 0.4.0 在 `assessment.inspection_queue` 返回有序核查任务。依次安排高风险现场核查、已测到 0°C 或以下但干湿状态未明的补测、基于预测的提前核查、趋势跟踪、湿润路段缺路温的补测、其他证据缺口。同一优先级先列台账中标记为 `priority_site` 的重点路段，再按编号排序。早期评估可能缺少该字段。

规则 0.4.1 在核查任务中显式返回 `priority`（数值越小越紧急），并让核查清单遵守现场工作量口径：同一路段在 30 分钟冷却内不重复派发同一状态的核查；若证据更新后任务更紧急，仍立即开新案。任务证据未变时沿用原核查记录，导出数据集因此记录班组实际收到的任务和当时证据。

评估请求可以携带 `surface_forecasts`。每个路段最多提交一条预测，字段为 `road_id`、`issued_at`、`target_at`、`surface_temperature_c`、`model_id` 和可省略的 `simulated: true`。目标时刻为发报后 30 分钟，评估时刻须在发报时刻和目标时刻之间，含发报、不含目标。重试同一份预测可正常使用，较旧或同刻冲突的预测返回 422。已有且有效的预测随当前运行保留。在预测发报后取得更新路温时，旧预测退出当次展示和核查排序。

当实测路温高于 0°C、实测路面湿润且有效预测为 0°C 或以下时，`advance_check` 为 true，核查清单生成 `check_before_freezing` 建议，并在历史的 `forecast_checks` 保存预测依据。实测等级、覆盖指标和风险变化事件仍按路面观测计算。

观测可提供含时区的 `received_at`。接收时间须在采集和本次评估时刻之间。证据有效期按 `observed_at` 计算。若选用的路温在预测发出后才收到，该预测退出当前核查清单，已生成的核查记录仍可查阅。历史输入省略接收时间时，沿用采集时间。

运行返回 `active_inspections`（路段到当前任务 ID）和 `inspection_cases`（含任务发起时的评估及证据）。同一路段、核查类型和依据一致时复用任务。新观测或预测使依据变化时建立新任务，旧任务可继续回填。回执提交 `finding`（`ice_present`、`no_ice_found` 或 `inconclusive`）及可选 `notes`。模拟核查时点取当前场景时间，另存回执录入时间。同内容重试复用回执，冲突回执返回 409。回执为独立模拟记录，风险评估仍由观测入口更新。

对照核查可为当前未生成核查建议的低风险路段补录现场结果。相同路段和评估复用一次对照任务。数据文件保留任务来源、发起时的证据和预测、回执结果与时间。待回执任务的 `inspection` 为 null，现场备注保留在工作台。导出标记为模拟数据，人工选择的对照任务也保留选择来源。

---

## 只读回放接口 `GET /api/replay/ice-warning`

回答的问题是："955 次任务 / 36 次命中是怎么算出来的。" 数据来自随仓库分发的紧凑账本
`data/replay/ledger-{mi,in}.csv.gz`（逐次签发分数），因此干净克隆无需原始归档、无需重训模型
即可复现。**该接口不读取运行状态、不调用线上规则引擎，结果不构成任何实时风险判定。**

### 参数

| 参数 | 取值 | 默认 | 说明 |
|---|---|---|---|
| `dataset` | `mi`、`in` | `mi` | `mi`＝密歇根留出期；`in`＝印第安纳外部留出集 |

### 响应要点

- `simulated: true`、`data_mode: "offline_replay"`：始终为离线回放。
- `source`：数据网络、来源 URL、窗口起止、天数、签发数、站点数、可核实事件数。
- `ledger_sha256`：与 `data/replay/manifest.json` 的记录一致，可离线校验。
- `baseline`：静态固定阈值策略，含 `parameters.cutoff` 与 `rule`。
- `controller`：在线速率控制（ACI）策略，含 `gamma`、`target_alert_rate`、`rule`。
- `matched_workload_static`：把静态阈值放宽到与控制器**相同任务量**后的结果，
  用于说明命中增量中有多少来自工作量而非自适应机制。
- `disclaimer.must_show_in_ui: true`：前端必须在同一屏渲染边界说明。

`dataset=in` 没有已提交的控制器阈值与同工作量对照，因此
`controller`、`matched_workload_static`、`baseline.metrics.lead_minutes`
**显式返回 `null`**，键始终存在，不省略。

### 指标口径

| 字段 | 含义 |
|---|---|
| `tasks` | 派工次数（站级 30 分钟冷却内每站最多一次） |
| `events_hit` | 命中事件数（站点 × 首次结冰时刻去重） |
| `verified_false_tasks` | 已核实为"无结冰起始"的任务 |
| `unverified_tasks` | 归档未给出结论的任务；**未知，不是误报** |
| `task_precision` | `events_hit / tasks`，未核实任务计入分母 |
| `detection_rate` | `events_hit / source.events` |
| `tasks_per_day` | `tasks / source.window_days` |
| `lead_minutes` | 首次命中到事件时刻的分位（p10/p50/p90/max） |

### 状态码

| 情况 | 状态码 | 说明 |
|---|---|---|
| 正常 | 200 | 附带 `Cache-Control: public, max-age=3600` |
| `dataset` 不在白名单 | 400 | `detail` 列出允许值 |
| 账本或清单缺失 | 503 | 不暴露文件系统路径 |
| 账本 sha256 与清单不符 | 503 | 校验失败即拒绝服务，避免返回不可信数字 |

### 边界

回放为**公开数据离线回放上限**，非中国公路实测；移动测温与路面状态由固定站档案记录代理；
提前量相对归档报文时刻计算。可核对基线见
`experiments/results/iem-alert-quality-profile/alert-quality.csv`，接口逐项断言见
`backend/tests/test_replay.py`。
