# P0-A 变更提案：产品与实验打通

> 状态：**待主控审批**（11-27 提案，批准后 11-28 实施）
> 提案日期：2026-11-25
> 影响范围：后端新增只读接口 + 新增 ACI 策略模块 + 前端回放视图替换
> **本文档不含代码改动，仅需审批方案**

---

## 1. 要解决的问题

当前 Demo 里有两处互相矛盾的数字：

| 位置 | 内容 | 问题 |
|---|---|---|
| `data/exact-ice-replay.json` → 前端回放卡片 | `both` 821 任务 / **24** 命中；`physical_boosted` 585 / 23 | 来自**逐站滚动**策略的旧结果 |
| 初赛材料 / `experiments/results/` | `local_thermal` 静态 739 / **27**；ACI 955 / **36** | 来自最新实验 |

评委在 Demo 里看到 24，在材料里看到 36，会直接质疑数据真实性。
根因不是数字错了，而是**前端读的是一份 2026-11-23 冻结的静态 JSON，
而实验在 11-24 又推进了一轮**。

**目标**：前端不再持有任何硬编码指标，改为从后端只读接口取数；
后端接口的计算逻辑与 `experiments/results/` 的产物同源、可核对。

---

## 2. 方案总览（三层）

```
data/replay/ledger-mi.csv.gz      ← 逐次签发分数账本（提交进 Git，1.16 MB）
        │
        ▼
backend/app/replay.py             ← 只读回放引擎（纯函数，无状态）
  ├── cooldown_selection()        ← 与 scripts/iem_alert_physical_comparison.py 同规则
  ├── static_cutoff_policy()      ← 静态阈值
  └── aci_policy()                ← ACI 速率控制（新增模块）
        │
        ▼
GET /api/replay/ice-warning       ← 返回 JSON，含指标 + 边界声明
        │
        ▼
frontend 回放卡片                 ← 渲染接口返回值，删除对 exact-ice-replay.json 的依赖
```

### 2.1 为什么用"账本文件"而不是"重跑模型"

重跑 `local_thermal` 需要：原始归档 213 MB + 训练 4 折 GBDT + 约 **132 秒**。
干净克隆不该为此付出这个代价。

**关键发现**：36 次命中只依赖 5 个字段——`station`、`issued_at`、`score`、
`ice`、`first_ice_at`。把留出期 201,489 行压成账本后：

| 形式 | 体积 | 能否复现 739/27 与 955/36 |
|---|---|---|
| 原始 `predictions.csv.gz` | 33.3 MB | 是 |
| **账本 CSV.gz（5 字段，分数保留 6 位小数）** | **1.16 MB** | **是（已实测）** |

实测验证（分数四舍五入到 6 位后重跑两个策略）：

```
static (739, 27)    aci (955, 36)      ← 与 experiments/results/ 完全一致
```

**这回答了 P0-A 的第一个可行性问题：最小输入 1.16 MB，可以进 Git。**

### 2.2 为什么 ACI 可以作为"可调用模块"

ACI 的阈值更新是**单行递推**，不依赖历史批次、不需要重新训练：

```python
theta = clip(theta + gamma * ((score > theta) - target_rate), 0.0, 1.0)
```

参数只有 4 个：`theta_0 = 0.175292`、`gamma = 0.01`、`target_rate = 0.008536`、
`cooldown = 30 min`。全部来自 `experiments/results/iem-online-threshold/run.json`。

**这意味着答辩时可以直接解释**："阈值从 0.1753 起，每次签发若未触发就把阈值调低
0.01×目标率，若触发就调高 0.01×(1−目标率)，30 分钟内同一路段只派一次车。
累计 955 次派工，其中 36 次落在结冰事件前 30 分钟内。"

---

## 3. 模块边界

### 3.1 新增文件

| 文件 | 职责 | 与现有代码的关系 |
|---|---|---|
| `backend/app/replay.py` | 只读回放引擎：读账本、跑策略、算指标、返回带边界声明的结果 | **不 import** `risk_engine.py`；两者并列 |
| `data/replay/ledger-mi.csv.gz` | 密歇根留出期逐次分数账本 | 由新脚本 `scripts/export_replay_ledger.py` 生成 |
| `data/replay/ledger-in.csv.gz` | 印第安纳外部留出账本（87,762 行，gzip 后 **0.31 MB**） | 同上 |
| `scripts/export_replay_ledger.py` | 从 `artifacts/` 导出上述账本，写入 sha256 清单 | 一次性工具，不进产品运行时 |
| `backend/tests/test_replay.py` | 接口与策略单测 | 与 `test_api.py` 同级 |

### 3.2 明确不动的部分

| 文件 | 原因 |
|---|---|
| `backend/app/risk_engine.py` | **单一事实源**，规则版本 0.4.1。回放引擎与它无关，不共享代码 |
| `agentarts/exported/*` | 云端导出件，**绝不手改** |
| `data/exact-ice-replay.json` | 保留不删（历史证据），但前端不再引用 |
| `experiments/results/*` | 只读，作为接口的核对基准 |

### 3.3 为什么回放引擎不放进 `risk_engine.py`

`risk_engine.py` 要求"仅 JSON 兼容值与 Python 3.9 内置类型、无 import、无文件系统"
——它要能原样粘进 AgentArts 代码节点。回放引擎需要读文件、用 numpy，
放进去会破坏这个约束，进而破坏云端一致性校验。

**代价**：仓库里会有两套"结冰判断"代码（规则引擎 0.4.1 与回放引擎）。
**必须用测试锁死边界**：回放引擎的 docstring 与测试都要写明
"本模块不参与线上判定，仅用于回放演示"，且不得被 `main.py` 的评估路径调用。

---

## 4. API 契约

### 4.1 接口定义

```
GET /api/replay/ice-warning?dataset=mi
```

- 只读、无副作用、无请求体、不写 SQLite
- `dataset` ∈ {`mi`, `in`}，默认 `mi`
- 响应可缓存（`Cache-Control: public, max-age=3600`），因为结果是确定性的

### 4.2 响应结构

```jsonc
{
  "simulated": true,
  "data_mode": "offline_replay",
  "dataset": "mi",
  "source": {
    "network": "Michigan RWIS (IEM / NOAA MADIS)",
    "url": "https://mesonet.agron.iastate.edu/request/rwis/fe.phtml?network=MI_RWIS",
    "window_start_utc": "2026-02-15T00:00:00",
    "window_end_utc": "2026-04-01T00:00:00",
    "window_days": 44.0,
    "issuances": 201489,
    "stations": 99,
    "events": 469
  },
  "ledger_sha256": "…",
  "policy": {
    "id": "alert_rate_aci",
    "label": "ACI 在线速率控制",
    "parameters": {
      "theta_start": 0.1752920988658114,
      "gamma": 0.01,
      "target_alert_rate": 0.008536135369260775,
      "cooldown_minutes": 30
    },
    "rule": "每次签发后 theta ← clip(theta + gamma*((score>theta) - target_alert_rate), 0, 1)"
  },
  "metrics": {
    "tasks": 955,
    "events_hit": 36,
    "detection_rate": 0.076759,
    "task_precision": 0.037696,
    "verified_false_tasks": 407,
    "unverified_tasks": 512,
    "tasks_per_day": 21.7032,
    "lead_minutes": { "p10": 5.42, "p50": 11.92, "p90": 25.42, "max": 27.92 }
  },
  "baseline": {
    "id": "prior_calibration",
    "label": "静态固定阈值",
    "metrics": {
      "tasks": 739, "events_hit": 27,
      "detection_rate": 0.057569, "task_precision": 0.036536,
      "tasks_per_day": 16.7944,
      "lead_minutes": { "p10": 3.92, "p50": 11.92, "p90": 19.92, "max": 23.92 }
    }
  },
  "matched_workload_static": {
    "note": "把静态阈值放宽到 955 次任务量后的结果：说明增量主要来自工作量而非自适应",
    "tasks": 954, "events_hit": 35, "cutoff": 0.1482133104578888
  },
  "disclaimer": {
    "zh": "公开数据离线回放上限，非中国公路实测；移动测温与路面状态由固定站记录代理。",
    "must_show_in_ui": true
  }
}
```

### 4.3 字段设计的三条约束

1. **`disclaimer.must_show_in_ui = true`**：前端必须在同一屏渲染，
   不允许折叠到 tooltip 或页脚。这是防止"数字漂到材料里、声明被丢掉"的机制。
2. **`matched_workload_static` 必须在响应里**：这是主动披露 ACI 增益主要来自工作量。
   如果评委自己算出来而接口没给，信任损失远大于主动说明。
3. **`tasks` 与 `events_hit` 是整数原值**，比率字段给 6 位小数，
   **不四舍五入成 "7.7%"**——格式化在前端做，避免精度在传输层丢失。

### 4.4 错误处理

| 情况 | 响应 |
|---|---|
| `dataset` 不在白名单 | `400`，明确列出允许值 |
| 账本文件缺失 | `503` + 说明"回放账本未随仓库分发"（不暴露路径） |
| 账本 sha256 不匹配 `data/replay/manifest.json` | `503` + "回放账本校验失败" （防篡改，也防误提交） |

---

## 5. 前端变更

### 5.1 改动点

| 文件 | 改动 |
|---|---|
| `frontend/src/api.ts` | 新增 `replay(dataset)` 方法 |
| `frontend/src/types.ts` | 新增 `ReplayResponse` 类型（与 4.2 一一对应） |
| `frontend/src/App.tsx` | 回放卡片改为从接口取数；删除 `import exactIceReplay` |
| `frontend/src/styles.css` | 新增免责声明条样式（醒目、不可折叠） |

### 5.2 卡片布局（替换现有 `ExactIceReplayCard`）

```
┌──────────────────────────────────────────────────────────────┐
│ 公开数据回放 · 结冰预警策略对比                     [展开/收起]│
├──────────────────────────────────────────────────────────────┤
│  ⚠ 公开数据离线回放上限，非中国公路实测                      │ ← 红色，常驻
├──────────────────────────────────────────────────────────────┤
│                     静态固定阈值        在线速率控制(ACI)     │
│  核查任务               739                955               │
│  命中事件                27                 36               │
│  检出率                5.76%              7.68%              │
│  任务精度              3.65%              3.77%              │
│  日均任务             16.79               21.70               │
│  提前量 P50            11.9 分钟          11.9 分钟          │
│  提前量 P90            19.9 分钟          25.4 分钟          │
├──────────────────────────────────────────────────────────────┤
│  同一工作量对照：静态阈值放宽到 954 次任务时命中 35 个        │
│  → ACI 的 36 次命中中，1 次来自自适应，8 次来自任务量增加      │
├──────────────────────────────────────────────────────────────┤
│  窗口 2026-02-15 → 04-01 · 99 站 · 469 个可核实事件          │
│  账本 sha256 前 12 位 · 查看策略定义                         │
└──────────────────────────────────────────────────────────────┘
```

### 5.3 加载与失败态

- 加载中：骨架屏，**不显示任何数字**（避免闪现旧值）
- 失败：显示"回放数据暂不可用" + 不显示任何指标（**绝不回退到内置硬编码**）

这一条很关键：如果失败时回退到旧 JSON，就等于把矛盾永久留在产品里。

---

## 6. 数据存放与 Git 策略

### 6.1 账本文件

| 文件 | 原始体积 | gizp 后 | 处置 |
|---|---|---|---|
| `data/replay/ledger-mi.csv.gz` | 7.73 MB | **1.16 MB** | 提交进 Git |
| `data/replay/ledger-in.csv.gz` | 3.49 MB | **0.31 MB** | 提交进 Git |
| `data/replay/manifest.json` | — | < 1 KB | 提交进 Git，含两个账本的 sha256 + 生成参数 |

**1.16 MB 可以进 Git。** 这满足"不引入超大原始数据文件"的约束
（对照：原始归档 213 MB，`predictions.csv.gz` 33 MB，均不进 Git）。

### 6.2 账本格式

```csv
station,issued_at,score,ice,first_ice_at
MC001,2026-02-15T00:02:05,0.0123456,0,
MC001,2026-02-15T00:07:05,0.0134567,1,2026-02-15T00:33:05
```

- `score`：**固定 6 位小数**。已实测四舍五入到 6 位后 27/36 不变。
- `ice`：`0` / `1` / 空（未核实）。空值必须保留——它决定未核实任务数。
- `first_ice_at`：仅有 `ice=1` 时填。

### 6.3 生成与校验

`scripts/export_replay_ledger.py` 从 `artifacts/iem-local-thermal-transfer/` 导出，
并**自检**：导出后重跑静态与 ACI 两个策略，断言 `(739,27)` 与 `(955,36)`，
不通过则拒绝写出文件。

---

## 7. 验收对应（逐条对齐 7 项协议）

| # | 协议要求 | 本方案如何满足 |
|---|---|---|
| 1 | 干净克隆 `pytest -q` 53+ passed，`npm run build` 通过 | 新增 `test_replay.py`（预计 +8 项）；账本已入 Git，无 `.cache/` 依赖 |
| 2 | 前端每个数字与 `experiments/results/` 及接口 100% 一致 | 新增测试断言接口返回值 == `alert-quality.csv` 对应行；前端只渲染接口值 |
| 3 | 附 `run.json` 指纹；不破坏 `risk_engine.py`；不改 `agentarts/exported/` | 账本 manifest 含 sha256；`replay.py` 与 `risk_engine.py` 无 import 关系；`exported/` 零改动 |
| 4 | 标注 `simulated` / 离线回放边界，不引入超大文件 | 响应含 `simulated: true` + `data_mode: "offline_replay"` + `disclaimer`；账本 1.16 MB |
| 5 | （新增接口/模块单测） | `test_replay.py` 覆盖：策略数值、冷却边界、未核实计数、账本校验失败、参数越界 |
| 6 | 不引入第二次调参 | 所有参数从 manifest 读取，硬编码在测试中作为期望值 |
| 7 | 可回应"36 次怎么算" | 接口返回 `policy.rule` + `parameters`；`matched_workload_static` 主动披露归因 |

---

## 8. 工作量与风险

| 项 | 预估 |
|---|---|
| 账本导出脚本 + 自检 | 0.5 天 |
| `replay.py` 引擎 + 单测 | 0.5 天 |
| API 路由 + 契约测试 | 0.5 天 |
| 前端改造 + 样式 | 1 天 |
| 联调、`npm run build`、浏览器冒烟 | 0.5 天 |
| **合计** | **3 天**（11-27 批准 → 11-28 交付，需并行推进） |

### 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| 1.16 MB 账本被主控认为"过大" | 阻塞方案 | 备选：改为 API 启动时从 `experiments/results/` 的汇总表读取（但**无法复现 36 次命中的计算过程**，只能报数）。**建议接受 1.16 MB** |
| 前端失败态回退硬编码 | 矛盾数字复现 | 测试锁死：失败时断言页面不含 "24" |
| 两人同时改 `App.tsx` | 冲突 | 11-27 当天冻结 `App.tsx` 其他改动 |
| 印第安纳账本压缩后超预期 | 超出 Git 预算 | 实测 0.31 MB，无此风险；总账本 1.47 MB |

---

## 9. 需主控拍板的 3 件事

1. **1.16 MB 账本进 Git 是否可接受？**
   建议接受。这是"干净克隆能复现 36 次命中"的唯一低成本路径。

2. **`matched_workload_static`（35 命中 / 净增 1）是否放进前端可见区域？**
   建议放。理由见 4.3 第 2 条。

3. **`data/exact-ice-replay.json` 保留还是删除？**
   建议**保留不删**（历史证据 + 24/23 这两个数字仍可从它追溯），
   但前端与材料都不再引用。若主控要求"仓库里不得出现矛盾数字"，
   可把它移到 `docs/archive/` 并在文件头加注"已被 ACI 结果取代"。

---

## 10. 附：本次核实的事实（供审批参考）

| 问题 | 结论 |
|---|---|
| 最小输入体积 | **1.16 MB**（gzip CSV，5 字段，分数 6 位小数） |
| 能否干净克隆复现 | **能**。实测从账本重跑得 (739,27) 与 (955,36) |
| 是否需要 `.cache/` | **不需要**。账本自包含 |
| 是否需要重训模型 | **不需要**。分数已固化在账本 |
| ACI 是否可用单行递推复现 | **是**。4 个参数，无状态依赖 |
| 接口响应是否确定性 | **是**。同一账本 + 同一参数 → 同一结果，可缓存 |