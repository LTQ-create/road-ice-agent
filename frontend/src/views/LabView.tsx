import { AlertTriangle, ChevronDown, Lock, RotateCcw } from 'lucide-react';
import { ENDPOINTS } from '../api';
import type { Health, IceWarningReplay, ReplaySummary, WorkflowMeta } from '../types';
import { pct } from '../lib/format';

interface Props {
  health: Health | null;
  workflowMeta: WorkflowMeta | null;
  miReplay: IceWarningReplay | null;
  inReplay: IceWarningReplay | null;
  replaySummary: ReplaySummary | null;
  probesReady: boolean;
  onRefresh: () => void;
}

const DAILY_BUDGET_TASKS = 36.2;
const STATIC_REACHABLE_HITS = 30;
const STATIC_REACHABLE_EVENTS = 469;

function leadText(lm: { p10: number; p50: number; p90: number; max: number } | null | undefined) {
  if (!lm) return '—';
  return `P50 ${lm.p50.toFixed(1)}m / P90 ${lm.p90.toFixed(1)}m`;
}

export function LabView({
  health,
  workflowMeta,
  miReplay,
  inReplay,
  replaySummary,
  probesReady,
  onRefresh,
}: Props) {
  const baseM = miReplay?.baseline.metrics;
  const ctrlM = miReplay?.controller?.metrics;
  const matchM = miReplay?.matched_workload_static;

  const deltaTotal = ctrlM && baseM ? ctrlM.events_hit - baseM.events_hit : null;
  const deltaFromVolume = matchM && baseM ? matchM.events_hit - baseM.events_hit : null;
  const deltaFromAdapt = ctrlM && matchM ? ctrlM.events_hit - matchM.events_hit : null;

  const policyBars = miReplay
    ? [
        {
          id: 'base',
          label: miReplay.baseline.label,
          tasks: miReplay.baseline.metrics.tasks,
          perDay: miReplay.baseline.metrics.tasks_per_day ?? 0,
          hits: miReplay.baseline.metrics.events_hit,
          rate: miReplay.baseline.metrics.detection_rate ?? 0,
          prec: miReplay.baseline.metrics.task_precision ?? 0,
          p90: miReplay.baseline.metrics.lead_minutes?.p90 ?? null,
          tone: 'base',
        },
        ...(miReplay.controller
          ? [
              {
                id: 'aci',
                label: miReplay.controller.label,
                tasks: miReplay.controller.metrics.tasks,
                perDay: miReplay.controller.metrics.tasks_per_day ?? 0,
                hits: miReplay.controller.metrics.events_hit,
                rate: miReplay.controller.metrics.detection_rate ?? 0,
                prec: miReplay.controller.metrics.task_precision ?? 0,
                p90: miReplay.controller.metrics.lead_minutes?.p90 ?? null,
                tone: 'aci',
              },
            ]
          : []),
        ...(miReplay.matched_workload_static
          ? [
              {
                id: 'matched',
                label: '同工作量静态阈值对照',
                tasks: miReplay.matched_workload_static.tasks,
                perDay: miReplay.matched_workload_static.tasks_per_day ?? 0,
                hits: miReplay.matched_workload_static.events_hit,
                rate: miReplay.matched_workload_static.detection_rate ?? 0,
                prec: miReplay.matched_workload_static.task_precision ?? 0,
                p90: null,
                tone: 'match',
              },
            ]
          : []),
      ]
    : [];

  const maxHits = Math.max(40, ...policyBars.map(b => b.hits));
  const maxDaily = Math.max(DAILY_BUDGET_TASKS, ...policyBars.map(b => b.perDay));
  const budgetPct = (DAILY_BUDGET_TASKS / maxDaily) * 100;
  const maxLead = Math.max(30, ...policyBars.map(b => b.p90 ?? 0));

  return (
    <main className="page">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1>公开数据离线回放与系统契约</h1>
            <p>透明披露离线回放边界与华为云 AgentArts 部署状态；离线回放不代表中国公路实测或试点效果。</p>
          </div>
          <button type="button" className="btn-outline sm" onClick={onRefresh}>
            <RotateCcw size={13} />
            刷新探测
          </button>
        </div>

        {/* 1. 核心公开数据离线回放 Bento 区 */}
        <section className="replay-bento-wrap" aria-label="公开数据离线回放">
          {!probesReady ? (
            <div className="card">
              <div className="replay-skeleton" aria-busy="true">
                <div className="sk-bar w80" />
                <div className="sk-bar w100" />
                <div className="sk-bar w60" />
              </div>
            </div>
          ) : !miReplay ? (
            <div className="card empty-state">
              <p>回放数据暂不可用（后端只读回放接口未返回有效账本；前端绝不回退到任何硬编码数字）。</p>
              <button type="button" className="btn-outline sm" onClick={onRefresh}>
                <RotateCcw size={13} />
                重试加载
              </button>
            </div>
          ) : (
            <>
              {/* 常驻不可折叠的 disclaimer.zh 诚实边界条 */}
              <div className="redline-banner" role="note">
                <AlertTriangle size={16} />
                <div>
                  <strong>离线回放诚实边界（非中国公路实测或试点效果）</strong>
                  <p>{miReplay.disclaimer.zh}</p>
                </div>
                <span className="badge ok mono">实时只读账本</span>
              </div>

              {/* Bento 主体：左密歇根策略对比，右江苏路温 + 印第安纳零样本负结果 */}
              <div className="bento-main">
                {/* 密歇根策略对照大卡 */}
                <section className="card bento-mi">
                  <div className="card-head">
                    <div>
                      <h2>密歇根结冰告警策略对照（{miReplay.source.network}）</h2>
                      <div className="replay-meta mono">
                        <span>{miReplay.source.stations} 站</span>
                        <span>·</span>
                        <span>{miReplay.source.events} 可核实事件</span>
                        <span>·</span>
                        <span>{miReplay.source.window_days?.toFixed(1)} 天</span>
                        <span>·</span>
                        <span>SHA256 {miReplay.ledger_sha256.slice(0, 10)}…</span>
                      </div>
                    </div>
                    <span className="badge muted mono">预算 {DAILY_BUDGET_TASKS}/天</span>
                  </div>

                  {/* 命中 + 日均预算条形图 */}
                  <div className="bar-list">
                    {policyBars.map(item => (
                      <div key={item.id} className={`bar-row tone-${item.tone}`}>
                        <div className="bar-top">
                          <strong>{item.label}</strong>
                          <span className="mono">
                            <b>{item.hits}</b> 命中（{pct(item.rate, 1)}） · {item.tasks} 任务 · 精度 {pct(item.prec, 2)}
                          </span>
                        </div>
                        <div className="bar-track">
                          <div className="bar-fill hits" style={{ width: `${(item.hits / maxHits) * 100}%` }} />
                        </div>
                        <div className="bar-sub-row">
                          <span className="mono muted">日均 {item.perDay.toFixed(1)} 任务/天</span>
                          <div className="budget-track">
                            <div className="budget-fill" style={{ width: `${Math.min(100, (item.perDay / maxDaily) * 100)}%` }} />
                            <i className="budget-mark" style={{ left: `${budgetPct}%` }} title={`预算上限 ${DAILY_BUDGET_TASKS} 任务/天`} />
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>

                  {/* 机制拆解：P90 提前量 + 净增量 + 6.4% 静态可达上限 */}
                  <div className="mi-sub-grid">
                    {baseM?.lead_minutes && ctrlM?.lead_minutes && (
                      <div className="mi-mini-card">
                        <div className="lc-label">
                          <span>P90 提前量</span>
                          <span className="mono lc-gain">
                            {baseM.lead_minutes.p90.toFixed(1)}m → <b>{ctrlM.lead_minutes.p90.toFixed(1)}m</b>
                          </span>
                        </div>
                        <div className="lead-bars">
                          <div className="lb-row">
                            <span className="muted">固定</span>
                            <div className="bar-track sm">
                              <div className="bar-fill muted-fill" style={{ width: `${(baseM.lead_minutes.p90 / maxLead) * 100}%` }} />
                            </div>
                            <span className="mono">{baseM.lead_minutes.p90.toFixed(1)}m</span>
                          </div>
                          <div className="lb-row">
                            <span className="lb-aci">ACI</span>
                            <div className="bar-track sm">
                              <div className="bar-fill ice-fill" style={{ width: `${(ctrlM.lead_minutes.p90 / maxLead) * 100}%` }} />
                            </div>
                            <span className="mono">{ctrlM.lead_minutes.p90.toFixed(1)}m</span>
                          </div>
                        </div>
                      </div>
                    )}

                    {deltaTotal !== null && deltaFromVolume !== null && deltaFromAdapt !== null && deltaTotal > 0 && (
                      <div className="mi-mini-card">
                        <div className="lc-label">
                          <span>+{deltaTotal} 净命中拆解</span>
                          <span className="mono muted">
                            任务量 +{deltaFromVolume} · 自适应 +{deltaFromAdapt}
                          </span>
                        </div>
                        <div className="decomp-bar">
                          <div className="db-vol mono" style={{ flex: Math.max(1, deltaFromVolume) }}>
                            +{deltaFromVolume} 任务量
                          </div>
                          <div className="db-adapt mono" style={{ flex: Math.max(1, deltaFromAdapt) }}>
                            +{deltaFromAdapt} 自适应
                          </div>
                        </div>
                        <p className="mini-note">
                          静态可达上限 <b className="mono">{STATIC_REACHABLE_HITS}/{STATIC_REACHABLE_EVENTS}（6.4%）</b>；同刻行序 ACI 区间 <code className="mono">36–38</code>。
                        </p>
                      </div>
                    )}
                  </div>

                  {/* 紧凑明细表 */}
                  <div className="table-wrap">
                    <table className="tbl compact">
                      <thead>
                        <tr>
                          <th>策略</th>
                          <th>任务</th>
                          <th>日均</th>
                          <th>命中</th>
                          <th>占比(上限)</th>
                          <th>精度</th>
                          <th>提前量</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr>
                          <td><strong>{miReplay.baseline.label}</strong></td>
                          <td className="mono">{miReplay.baseline.metrics.tasks}</td>
                          <td className="mono">{miReplay.baseline.metrics.tasks_per_day?.toFixed(1) ?? '—'}</td>
                          <td className="mono">{miReplay.baseline.metrics.events_hit}</td>
                          <td className="mono">{miReplay.baseline.metrics.detection_rate != null ? pct(miReplay.baseline.metrics.detection_rate, 1) : '—'}</td>
                          <td className="mono">{miReplay.baseline.metrics.task_precision != null ? pct(miReplay.baseline.metrics.task_precision, 2) : '—'}</td>
                          <td className="mono">{leadText(miReplay.baseline.metrics.lead_minutes)}</td>
                        </tr>
                        {miReplay.controller && (
                          <tr className="row-hi">
                            <td><strong>{miReplay.controller.label}</strong></td>
                            <td className="mono">{miReplay.controller.metrics.tasks}</td>
                            <td className="mono">{miReplay.controller.metrics.tasks_per_day?.toFixed(1) ?? '—'}</td>
                            <td className="mono">{miReplay.controller.metrics.events_hit}</td>
                            <td className="mono">{miReplay.controller.metrics.detection_rate != null ? pct(miReplay.controller.metrics.detection_rate, 1) : '—'}</td>
                            <td className="mono">{miReplay.controller.metrics.task_precision != null ? pct(miReplay.controller.metrics.task_precision, 2) : '—'}</td>
                            <td className="mono">{leadText(miReplay.controller.metrics.lead_minutes)}</td>
                          </tr>
                        )}
                        {miReplay.matched_workload_static && (
                          <tr>
                            <td><strong>同工作量静态阈值对照</strong></td>
                            <td className="mono">{miReplay.matched_workload_static.tasks}</td>
                            <td className="mono">{miReplay.matched_workload_static.tasks_per_day?.toFixed(1) ?? '—'}</td>
                            <td className="mono">{miReplay.matched_workload_static.events_hit}</td>
                            <td className="mono">
                              {miReplay.matched_workload_static.detection_rate != null
                                ? pct(miReplay.matched_workload_static.detection_rate, 1)
                                : '—'}
                            </td>
                            <td className="mono">
                              {miReplay.matched_workload_static.task_precision != null
                                ? pct(miReplay.matched_workload_static.task_precision, 2)
                                : '—'}
                            </td>
                            <td className="mono">—</td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </section>

                {/* 右列：江苏三站 30m 路温 + 印第安纳零样本负结果 */}
                <div className="bento-side">
                  <section className="card" aria-label="江苏三站 30 分钟路温离线回放摘要">
                    <div className="card-head">
                      <h2>江苏三站 30 分钟路温预测</h2>
                      <span className="badge muted">公开数据离线回放</span>
                    </div>
                    <div className="js-metrics compact">
                      <div className="js-stat">
                        <span>30 分钟 MAE</span>
                        <strong className="mono js-accent">0.44°C → 0.20°C</strong>
                        <small>沿用当前值 → 每周重拟合</small>
                      </div>
                      <div className="js-stat">
                        <span>±1°C 窗口占比</span>
                        <strong className="mono js-ok">97.9%</strong>
                        <small>222,658 评估窗口（基线 88.9%）</small>
                      </div>
                    </div>
                    <div className="js-bars">
                      <div className="lb-row">
                        <span className="muted">persistence</span>
                        <div className="bar-track sm">
                          <div className="bar-fill muted-fill" style={{ width: '88%' }} />
                        </div>
                        <span className="mono">0.44°C</span>
                      </div>
                      <div className="lb-row">
                        <span className="lb-aci">weekly_refit</span>
                        <div className="bar-track sm">
                          <div className="bar-fill ok-fill" style={{ width: '40%' }} />
                        </div>
                        <span className="mono">0.20°C</span>
                      </div>
                    </div>
                    <p className="js-cite muted">
                      静引自 <code>experiments/results/jiangsu-road-temperature-benchmark/pooled-metrics.csv</code>（非中国公路实测）。
                    </p>
                  </section>

                  {inReplay && (
                    <section className="card transfer-card" aria-label="印第安纳跨网络零样本迁移检验">
                      <div className="card-head">
                        <h2>跨网络零样本迁移检验</h2>
                        <span className="badge warn mono">dataset=in</span>
                      </div>
                      <div className="in-kpi-row mono">
                        <div>
                          <span>留出站点</span>
                          <strong>{inReplay.source.stations}</strong>
                        </div>
                        <div>
                          <span>结冰事件</span>
                          <strong>{inReplay.source.events}</strong>
                        </div>
                        <div>
                          <span>触发任务</span>
                          <strong>{inReplay.baseline.metrics.tasks}</strong>
                        </div>
                        <div className="in-zero">
                          <span>零样本命中</span>
                          <strong>{inReplay.baseline.metrics.events_hit}/{inReplay.source.events}</strong>
                        </div>
                      </div>
                      <p className="in-note">
                        密歇根模型直接迁移至印第安纳（{inReplay.source.network}）命中 <b className="mono">0/{inReplay.source.events}</b>（
                        <code>controller</code> / <code>matched_workload_static</code> / <code>lead_minutes</code> 均显式为 <code>null</code>），
                        实证跨区域零样本迁移不可行，必须依托本地校准与一线核查回执闭环。
                      </p>
                    </section>
                  )}
                </div>
              </div>
            </>
          )}
        </section>

        {/* 2. 紧凑 AgentArts 蓝图与部署状态条 */}
        <section className="card">
          <div className="card-head">
            <h2>华为云 AgentArts 编排蓝图（GET /api/workflow）</h2>
            <span className={`badge ${health?.cloud_configured ? 'ok' : 'warn'} mono`}>
              {health?.cloud_configured
                ? 'cloud_configured: true'
                : `deployment_status: ${workflowMeta?.deployment_status ?? 'not_deployed'} · 公测审批中`}
            </span>
          </div>

          <div className="bp-grid">
            {(workflowMeta?.blueprint_nodes ?? []).map((n, i, arr) => (
              <div key={n.id} className="bp-step">
                <div className={`bp-node ${n.id === 'risk_node' ? 'is-auth' : ''}`}>
                  <div className="bp-id mono">
                    {n.id === 'risk_node' && <Lock size={11} />}
                    {n.id}
                  </div>
                  <div className="bp-type">{n.type}</div>
                </div>
                {i < arr.length - 1 && <span className="bp-arr" aria-hidden="true">→</span>}
              </div>
            ))}
          </div>

          <div className="fact-strip">
            <div>
              <span>服务健康</span>
              <strong className="mono">{health ? `${health.status} · v${health.version} · ${health.data_mode}` : '未连接'}</strong>
            </div>
            <div>
              <span>规则单一事实源</span>
              <strong className="mono">
                {workflowMeta?.workflow_version ?? 'road-ice-demo-0.4.1'} · v{workflowMeta?.rule_version ?? '0.4.1'}
              </strong>
            </div>
            <div>
              <span>最近云端调用</span>
              <strong>{health?.last_cloud_call?.message ?? '尚未进行真实华为云调用'}</strong>
            </div>
          </div>
        </section>

        {/* 3. 默认折叠的开发者接口契约 */}
        <details className="dev-details">
          <summary>
            <span>开发者接口契约与扩展位（{ENDPOINTS.length} 项 · 含 GET /api/replays/summary 预留）</span>
            <ChevronDown size={14} className="dev-chev" />
          </summary>
          <div className="dev-body">
            <div className="table-wrap">
              <table className="tbl">
                <thead>
                  <tr>
                    <th>状态</th>
                    <th>接口</th>
                    <th>用途</th>
                    <th>负责方</th>
                    <th>未就绪降级</th>
                  </tr>
                </thead>
                <tbody>
                  {ENDPOINTS.map(ep => {
                    const live =
                      ep.status === 'live' ||
                      (ep.key === 'replaysSummary' && replaySummary !== null) ||
                      (ep.key === 'replayIce' && miReplay !== null);
                    return (
                      <tr key={ep.key}>
                        <td>
                          <span className={`badge ${live ? 'ok' : 'warn'}`}>{live ? '已接入' : '预留'}</span>
                        </td>
                        <td className="mono">
                          <span className="m-tag">{ep.method}</span> {ep.path}
                        </td>
                        <td>{ep.purpose}</td>
                        <td className="muted">{ep.owner}</td>
                        <td className="muted">{live ? '正常运行' : ep.fallback ?? '—'}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </details>
      </div>
    </main>
  );
}
