# 本地 API 契约

当前接口仅接受模拟观测；完整类型及错误字段见运行中的 `/docs` 与 `/openapi.json`。

| 接口 | 行为 |
|---|---|
| GET `/api/health` | 当前进程的启动、云配置及最近调用状态；不返回凭证或调用 URL |
| GET `/api/scenarios` | 三个场景、固定时刻、步骤及模拟输入 |
| POST `/api/scenarios/{id}/runs` | 创建新运行并完成首次评估，201；重置使用同接口，旧运行保留 |
| GET `/api/runs/{run_id}` | 完整运行：路网、观测、当前评估、事件、历史、执行模式 |
| POST `/api/runs/{run_id}/evaluate` | 合并新观测、评估并原子保存整个状态快照，200 |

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
