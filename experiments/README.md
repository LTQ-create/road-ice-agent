# 回放实验索引

本目录记录"路观冰哨"的算法侧研究：在**真实公开路面观测数据**上验证
"提前 30 分钟的路段级结冰预警"能做到什么程度，以及告警策略应当怎么设计。

> 结论摘要见 [README.md 的"公开数据与实验"一节](../README.md#公开数据与实验)。
> 本文件记录**每个结论的证据来源、复现方法和已知限制**。

---

## 共同实验规范

所有实验脚本都遵守同一套约束，这是结论可信的前提：

| 规范 | 说明 |
|---|---|
| **因果性** | 只用签发时刻（`issued_at`）及之前可得的观测与标签；标签必须已核实（`label_available_at`）才能参与校准 |
| **工作量口径** | 告警按"一个班组对一条路 30 分钟内只出一趟车"计（站级 30 分钟冷却） |
| **输入指纹** | `run.json` 记录输入数据的 sha256，可验证复现时数据是否一致 |
| **确定性** | 固定随机种子 + `threadpool_limits` 控制线程数 |
| **产物位置** | `artifacts/<experiment-name>/`（不进 Git）；关键指标副本收录在本目录 `results/` |

### 运行方式

```bash
# 必须在仓库根目录执行：脚本之间互相 import，且 sys.path 依赖仓库根
python scripts/<experiment>.py
```

### 数据缓存

脚本从 `.cache/` 读取已归档的原始数据（不进 Git）。缺数据时脚本会直接报错——
这是刻意设计，避免静默给出错误结论。各族的取数方式见下方。

---

## 四族数据源

### `fmi_*`（52 个脚本）

- **数据**：芬兰路况气象站观测（Traficom，CC-BY-4.0）+ FMI 官方 T+30 路温预报归档
  + 森林冠层/地形 TIFF + Meteosat 卫星（EUMETView WMS）+ MEPS 预报（thredds.met.no）+ Digitraffic 交通量
- **用途**：围绕固定芬兰站点建立 T+30 路温基准，逐项测试新特征（辐射、云、热传导、
  交通、邻站、多视野网络、风平流、热记忆等）能否改进误差
- **缓存位置**：`.cache/finland-reference/RWS_*.txt.part`

### `iem_*`（11 个脚本）

- **数据**：爱荷华州 IEM / NOAA MADIS RWIS 存档（`mesonet.agron.iastate.edu`）
- **设计**：密歇根网络用于训练与留出；印第安纳网络作为**外部独立留出集**
- **用途**：结冰起报（ice onset）告警、阈值策略设计、跨网络迁移检验
- **缓存位置**：`.cache/finland-reference/iem-*.csv`（注意：IEM 数据放在此目录是历史命名错位）

### `jiangsu_*`（7 个脚本）

- **数据**：江苏 5 分钟路况站公开数据集（Zenodo 记录 20794320）+ ERA5-Land 再分析热通量
- **用途**：复现并改进已归档的"每周重拟合"30 分钟路温基准
- **缓存位置**：`.cache/road-ice-jiangsu-20794320.zip`

### `roadsurf_fmi_reference.py`

- **数据**：上游 RoadSurf-Python（FMI 物理路面模型）
- **用途**：物理模型作为机器学习方法的对照参考（Espoo Nupuri 2022-10 案例）
- **引用**：Karsisto 2024, *Geosci. Model Dev.* 17, 4837–4853,
  [doi:10.5194/gmd-17-4837-2024](https://doi.org/10.5194/gmd-17-4837-2024)

---

## 精选结果（`results/`）

只收录**支撑结论的最小证据集**：指标表、运行元数据、方法笔记。
大体积的逐窗口预测文件（`predictions.csv.gz`，数十 MB）留在 `artifacts/`，不进 Git。

### 1. 江苏路温基准 `results/jiangsu-road-temperature-benchmark/`

| 文件 | 内容 |
|---|---|
| `pooled-metrics.csv` | 各模型在全体 / 近冰点 / 快速降温子集上的 MAE、RMSE、P95、±0.5°C 与 ±1°C 覆盖率 |
| `fold-metrics.csv` | 分折指标 |

**核心数字（全量 222,658 个窗口）：**

| 模型 | MAE (°C) | ±1°C 内占比 |
|---|---|---|
| persistence（沿用当前值） | 0.4435 | 88.9% |
| two_window_trend | 0.2631 | 96.4% |
| residual_tree | 0.2272 | 97.2% |
| adaptive_residual_60m | 0.2258 | 97.2% |
| **weekly_refit** | **0.2002** | **97.9%** |

**近冰点子集（37,543 窗口）**：weekly_refit MAE 0.1895，±1°C 内 98.7%。
**快速降温子集（9,960 窗口）**：weekly_refit MAE 0.5095；persistence 高达 1.4763——
这说明"沿用当前值"在骤降场景下会严重失效。

> **限制**：这是江苏三站的公开数据回放，不是中国高速公路全路网的实测效果。

### 2. 移动补测的增量 `results/iem-local-thermal-transfer/`

| 文件 | 内容 |
|---|---|
| `metrics.csv` | 各模型在留出期的 AP、任务数、命中、误触发 |
| `rolling-metrics.csv` | 逐站滚动阈值策略 |
| `transfer-metrics.csv` | 印第安纳外部留出集结果 |
| `comparison-verification.json` | 对照核查数据 |
| `run.json` | 数据指纹、折划分、策略定义 |

**核心数字（密歇根留出期，固定阈值）：**

| 模型 | AP | 命中事件 |
|---|---|---|
| both（基线） | 0.0362 | 19 |
| physical_boosted | — | 19 |
| **local_thermal（+实测路温、降温趋势、露点差）** | **0.0431** | **27** |

### 3. 阈值策略对比 `results/iem-causal-budget-policy/`

| 文件 | 内容 |
|---|---|
| `policy-metrics.csv` | 六种策略在留出期与外部留出集的任务数、命中、误触发 |
| `run.json` | 校准预算（833 任务）、调参分位数 |

**核心发现**：逐站滚动阈值把 `local_thermal` 的命中从 27 拉回 18——
站点内相对归一化消掉了绝对风险信号。

### 4. 在线速率控制 `results/iem-online-threshold/`

| 文件 | 内容 |
|---|---|
| `policy-metrics.csv` | ACI 式速率控制、协变量分位回归、站/全局收缩的对比 |
| `run.json` | γ 选择、分位数、方法定义 |
| `method-notes.md` | 核实过的公开文献出处（ACI、加权 conformal、分组校准缺陷等） |

**核心数字（`local_thermal`，密歇根留出期）：**

| 策略 | 任务数 | 命中 | 单任务效率 |
|---|---|---|---|
| 逐站滚动（旧） | 575 | 18 | 3.13% |
| 静态固定 | 739 | 27 | 3.65% |
| 全局滚动 | 644 | 21 | 3.26% |
| **ACI 速率控制（γ=0.01）** | **955** | **36** | **3.77%** |

γ 敏感度：γ ∈ [0.01, 0.5] 全部落在 30–37 次命中，不是单一调参值的产物。

> **重要更正（2026-11-25）**：27→36 的增益**不应**解释为自适应机制更优。
> 把**静态阈值**放宽到同样 955 次任务量，命中即达 **35**；
> ACI 相对同工作量静态的净增量**只有 1 个事件**。
> 9 个净增量中 8 个来自任务量增加。详见
> [`results/iem-alert-quality-profile/`](results/iem-alert-quality-profile/)
> 与 [告警质量画像](../docs/alert-quality-profile.md)。

### 4b. 告警质量画像 `results/iem-alert-quality-profile/`

在 27/36 这类"命中数"之外，补齐检出率分母、未核实任务、提前量分布与能力上限。

| 文件 | 内容 |
|---|---|
| `alert-quality.csv` | 6 策略 × 4 模型 × 2 留出集的检出率、精度、误报、未核实、提前量分位 |
| `lead-time-histogram.csv` | 提前量分箱分布 |
| `event-coverage.csv` | 469 个事件逐个：哪些策略命中、最佳提前量 |
| `event-reachability.csv` | 469 个事件逐个：结冰前 30 分钟窗口内的最高分 |
| `workload-detection-curve.csv` | 静态阈值 8 档分位的工作量-检出前沿 |
| `aci-gamma-sensitivity.csv` | ACI 在 7 档 γ 下的任务量/命中/精度 |
| `run.json` | 输入 sha256、策略参数、144 单元核对结果、可达上限、自助法区间 |

**三个必须知道的事实**：

1. **精度调不动**：静态阈值从 90 分位收紧到 99.5 分位，精度仅 2.77%→3.92%，
   而命中从 194 掉到 20。
2. **6.4% 上限**：469 个事件中，只有 30 个（6.4%）在结冰前 30 分钟内的最高分越过静态阈值。
3. **印第安纳 0 命中**：跨网络零样本迁移不可行，必须在目标路网本地校准。

**复现前提**：本画像读取父实验冻结的逐次分数
（`artifacts/iem-local-thermal-transfer/predictions.csv.gz` 与 `transfer-predictions.csv.gz`，
共约 43 MB，按约定不进 Git）。缺少这两个文件时脚本会直接报错并指明路径，
不会退化成只读汇总表——那会算出没有依据的数字。

### 5. 加权 conformal 迁移 `results/iem-weighted-transfer/`

| 文件 | 内容 |
|---|---|
| `transfer-policy-metrics.csv` | 三种加权变体 vs 无加权基线 |
| `run.json` | 密度比估计设置、有效样本量、**负结果结论** |

**核心结论（负结果，重要）：**

印第安纳 14 个可核实事件，在所有模型下的最高分都 ≈ 0（0.0000–0.0062）。
分数尾部相对密歇根塌缩 6–30 倍，AP 仅 0.0006–0.0019。
按 Tibshirani et al. 2019 的加权 conformal 重校准后，三种变体**全部 0 命中**。

**这是概念漂移，不是协变量漂移**——阈值侧的任何手段（静态、池化、因果、ACI、加权）
都无法恢复分数本身判为零的事件。跨网络零样本迁移不可行。

---

## 方法学参考（已核实）

以下文献出处已通过 arXiv 摘要页逐条核实，记录在
`results/iem-online-threshold/method-notes.md`：

| 方法 | 出处 |
|---|---|
| Adaptive Conformal Inference | Gibbs & Candès 2021, [arXiv:2106.00170](https://arxiv.org/abs/2106.00170) |
| ACI 的局限（只控带符号误差） | Vaze 2026, arXiv:2607.26577 |
| 分组条件化在线校准可能有害 | Sharma et al. 2026, arXiv:2611.06307 |
| 池化与分组校准可反向排序 | You et al. 2026, arXiv:2609.30781 |
| 序列相关下分位跟踪有偏 | Li, Lei & Wu 2026, arXiv:2611.28367 |
| 路温分位后处理 | Kirkwood et al. 2020, Phil. Trans. R. Soc. A |
| 协变量偏移下的加权 conformal | Tibshirani et al. 2019, [arXiv:1904.06019](https://arxiv.org/abs/1904.06019) |

> 这些是**方法学依据**，不是本项目已发表的成果。

---

## 脚本清单

`scripts/` 下 75 个 Python 文件，分三类：

- **`fmi_*.py`（52）**、**`iem_*.py`（11）**、**`jiangsu_*.py`（7）**：
  回放实验，各自对应 `artifacts/<同名目录>/`
- **`roadsurf_fmi_reference.py`**：物理模型对照
- **`export_agentarts.py` / `verify_agentarts.py` / `browser_smoke.py`**：
  产品侧的导出与验收工具，不是实验

脚本之间通过 import 复用（没有独立的 utils 模块），例如：

- `fmi_tolerance_replay.py` 提供 `prepare`，被 22 个脚本引用
- `fmi_multihorizon_replay.py` 提供 `replay` / `train_network`，被约 8 个引用
- `iem_exact_ice_replay.py` 提供 `measure` / `score_cutoff`，是本组核心库
- `iem_global_budget_policy.py` 提供 `tune_quantile`，被在线阈值实验复用

**因此新实验请从仓库根目录运行**，否则 import 会失败。

---

## 已知问题（供接手者）

| 问题 | 影响 | 建议 |
|---|---|---|
| `fmi_meps_archive.py`、`fmi_traffic_archive.py` 写死 `curl.exe` | 非 Windows 无法运行 | 改用 `curl` 或 Python 下载 |
| IEM 的 CSV 放在 `.cache/finland-reference/` 下 | 命名误导 | 迁移到 `.cache/iem/` |
| 芬兰站表 `FMI_LOCATIONS` 定义在 `jiangsu_road_temperature_benchmark.py` | 跨族耦合 | 抽到共享模块 |
| 75 个脚本仅 22 个有 argparse | 其余为固定配置的一次性实验 | 可接受；关键参数已记录在 `run.json` |
| 无独立的 `requirements-experiments.txt` | 依赖未声明 | 见下方清单 |

### 实验脚本的第三方依赖

```text
pandas
numpy
threadpoolctl
scikit-learn
scipy
torch          # 9 个脚本用于小型 MLP
Pillow         # 卫星图解码
matplotlib     # 仅 jiangsu_thermal_baseline
```

（产品侧依赖见 `backend/requirements.txt`，两者独立。）