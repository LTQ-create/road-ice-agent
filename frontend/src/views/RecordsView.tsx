import { useMemo, useState } from 'react';
import { motion } from 'motion/react';
import { Download } from 'lucide-react';
import type { DispatchRecord, Finding, RiskLevel, Run } from '../types';
import {
  EVIDENCE_LABEL,
  FINDING_LABEL,
  RISK_LABEL,
  TASK_LABEL,
  clock,
  pct,
  shortId,
  temp,
  wetLabel,
} from '../lib/format';

interface Props {
  run: Run;
  dispatches: Record<string, DispatchRecord>;
  busy: boolean;
  onReceipt: (caseId: string, finding: Finding, notes: string) => Promise<boolean>;
  onExport: () => void;
  onJumpRoad: (roadId: string) => void;
}

export function RecordsView({ run, dispatches, busy, onReceipt, onExport, onJumpRoad }: Props) {
  const [sub, setSub] = useState<'ledger' | 'oversight'>('ledger');
  const [filter, setFilter] = useState<'all' | 'pending' | 'done' | 'control'>('all');
  const [inlineCaseId, setInlineCaseId] = useState<string | null>(null);
  const [finding, setFinding] = useState<Finding>('ice_present');
  const [notes, setNotes] = useState('');

  const names = useMemo(
    () => Object.fromEntries(run.roads.features.map(f => [f.properties.road_id, f.properties.name])),
    [run.roads.features],
  );
  const cases = useMemo(
    () => Object.values(run.inspection_cases ?? {}).sort((a, b) => b.issued_at.localeCompare(a.issued_at)),
    [run.inspection_cases],
  );
  const stats = useMemo(() => {
    const total = cases.length;
    const dispatched = cases.filter(c => dispatches[c.case_id]).length;
    const done = cases.filter(c => c.receipt).length;
    const ice = cases.filter(c => c.receipt?.finding === 'ice_present').length;
    const noIce = cases.filter(c => c.receipt?.finding === 'no_ice_found').length;
    const control = cases.filter(c => c.task.kind === 'control_check').length;
    return { total, dispatched, done, ice, noIce, control };
  }, [cases, dispatches]);

  const rows = cases.filter(c => {
    if (filter === 'pending') return !c.receipt;
    if (filter === 'done') return Boolean(c.receipt);
    if (filter === 'control') return c.task.kind === 'control_check';
    return true;
  });

  const roads = run.roads.features.map(f => f.properties);
  const history = run.history;
  const events = run.events.toReversed();

  const chartW = 560;
  const chartH = 144;
  const padX = 34;
  const padY = 18;
  const xAt = (i: number) => (history.length <= 1 ? chartW / 2 : padX + (i / (history.length - 1)) * (chartW - padX * 2));
  const yAt = (v: number) => padY + (1 - v) * (chartH - padY * 2);

  return (
    <main className="page">
      <div className="page-inner">
        <div className="page-head">
          <div>
            <h1>核查台账与监管复盘</h1>
            <p>
              供养护企业留痕校准与交通运输主管部门复盘辖区态势。当前为模拟样本（<code>simulated: true</code>）。
            </p>
          </div>

          <div className="page-head-right">
            <div className="seg-control" role="tablist" aria-label="台账与复盘切换">
              {(
                [
                  ['ledger', `核查台账 (${cases.length})`],
                  ['oversight', `监管复盘 (${history.length} 轮)`],
                ] as const
              ).map(([key, label]) => {
                const active = sub === key;
                return (
                  <button
                    key={key}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    className={`seg-ctl-btn ${active ? 'active' : ''}`}
                    onClick={() => setSub(key)}
                  >
                    {active && (
                      <motion.span
                        layoutId="records-seg-pill"
                        className="seg-ctl-bg"
                        transition={{ type: 'spring', stiffness: 460, damping: 34 }}
                      />
                    )}
                    <span className="seg-ctl-label">{label}</span>
                  </button>
                );
              })}
            </div>

            <button type="button" className="btn-solid sm" onClick={onExport} disabled={busy}>
              <Download size={14} />
              导出数据集
            </button>
          </div>
        </div>

        {sub === 'ledger' ? (
          <>
            <div className="kpi-row">
              <div className="kpi-card">
                <span>已开立案件</span>
                <strong className="mono">{stats.total}</strong>
                <small>含 30 分钟冷却对账</small>
              </div>
              <div className="kpi-card">
                <span>本页模拟已派</span>
                <strong className="mono">{stats.dispatched}</strong>
                <small>仅本页内存记录</small>
              </div>
              <div className="kpi-card">
                <span>已入库回执</span>
                <strong className="mono">{stats.done}</strong>
                <small>后端持久化留痕</small>
              </div>
              <div className="kpi-card k-high">
                <span>发现结冰</span>
                <strong className="mono">{stats.ice}</strong>
                <small>ice_present</small>
              </div>
              <div className="kpi-card k-low">
                <span>未见结冰 / 对照</span>
                <strong className="mono">
                  {stats.noIce} / {stats.control}
                </strong>
                <small>对照防选择偏差</small>
              </div>
            </div>

            <section className="card">
              <div className="card-head">
                <div className="filter-row">
                  {(
                    [
                      ['all', `全部 (${cases.length})`],
                      ['pending', `待回执 (${cases.length - stats.done})`],
                      ['done', `已回执 (${stats.done})`],
                      ['control', `低风险对照 (${stats.control})`],
                    ] as const
                  ).map(([k, label]) => (
                    <button
                      key={k}
                      type="button"
                      className={`f-pill ${filter === k ? 'active' : ''}`}
                      onClick={() => setFilter(k)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <span className="muted mono">
                  run {shortId(run.run_id)} · v{run.assessment.rule_version}
                </span>
              </div>

              {rows.length === 0 ? (
                <div className="empty-state">当前筛选下暂无核查案件。</div>
              ) : (
                <div className="table-wrap">
                  <table className="tbl">
                    <thead>
                      <tr>
                        <th>开立</th>
                        <th>路段</th>
                        <th>任务</th>
                        <th>开立时风险</th>
                        <th>开立时证据快照</th>
                        <th>预测</th>
                        <th>派发</th>
                        <th>现场回执</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map(c => {
                        const t = c.evidence.surface_temperature_c;
                        const w = c.evidence.surface_wet;
                        const disp = dispatches[c.case_id];
                        const editing = inlineCaseId === c.case_id;
                        return (
                          <tr key={c.case_id}>
                            <td className="mono">{clock(c.issued_at)}</td>
                            <td>
                              <button type="button" className="link" onClick={() => onJumpRoad(c.task.road_id)}>
                                <span className="mono">{c.task.road_id}</span> {names[c.task.road_id]}
                              </button>
                            </td>
                            <td>
                              <div>{TASK_LABEL[c.task.kind]}</div>
                              <small className="muted mono">
                                P{c.task.priority} · {c.task.kind === 'control_check' ? '人工对照' : '清单'}
                              </small>
                            </td>
                            <td>
                              <span className={`pill level-${c.task.risk_level}`}>{RISK_LABEL[c.task.risk_level]}</span>
                            </td>
                            <td className="mono">
                              {t.state === 'valid' ? temp(t.value as number) : EVIDENCE_LABEL[t.state]} ·{' '}
                              {w.state === 'valid' ? wetLabel(w.value as boolean) : EVIDENCE_LABEL[w.state]}
                            </td>
                            <td className="mono">
                              {c.forecast ? `${temp(c.forecast.surface_temperature_c)} (${clock(c.forecast.target_at)})` : '—'}
                            </td>
                            <td>
                              {disp ? (
                                <span className="q-tag ice">
                                  {disp.channel === 'backend' ? '已派' : '模拟已派'} · {disp.crew_label}
                                </span>
                              ) : (
                                <span className="muted">—</span>
                              )}
                            </td>
                            <td>
                              {c.receipt ? (
                                <div>
                                  <span className={`q-tag finding-${c.receipt.finding}`}>
                                    {FINDING_LABEL[c.receipt.finding]}
                                  </span>
                                  {c.receipt.notes && <div className="muted note-sm">{c.receipt.notes}</div>}
                                </div>
                              ) : editing ? (
                                <form
                                  className="inline-form"
                                  onSubmit={async e => {
                                    e.preventDefault();
                                    const ok = await onReceipt(c.case_id, finding, notes);
                                    if (ok) {
                                      setInlineCaseId(null);
                                      setNotes('');
                                    }
                                  }}
                                >
                                  <select value={finding} onChange={e => setFinding(e.target.value as Finding)}>
                                    <option value="ice_present">发现结冰</option>
                                    <option value="no_ice_found">未见结冰</option>
                                    <option value="inconclusive">无法确认</option>
                                  </select>
                                  <input value={notes} onChange={e => setNotes(e.target.value)} placeholder="备注" maxLength={300} />
                                  <button type="submit" className="btn-solid xs" disabled={busy}>
                                    保存
                                  </button>
                                  <button type="button" className="btn-outline xs" onClick={() => setInlineCaseId(null)}>
                                    取消
                                  </button>
                                </form>
                              ) : (
                                <button
                                  type="button"
                                  className="btn-outline xs"
                                  disabled={busy}
                                  onClick={() => {
                                    setInlineCaseId(c.case_id);
                                    setFinding('ice_present');
                                    setNotes('');
                                  }}
                                >
                                  填回执
                                </button>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        ) : (
          <>
            <section className="card">
              <div className="card-head">
                <h2>六路段风险演进泳道</h2>
                <span className="muted">斜纹紫 = 无法判断（缺证据）；「提前」= 触发冰点前提前核查</span>
              </div>
              <div className="lane-wrap">
                <table className="lane-tbl">
                  <thead>
                    <tr>
                      <th>路段</th>
                      {history.map((h, i) => (
                        <th key={h.evaluation_id} className="mono">
                          #{i + 1} · {clock(h.as_of)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {roads.map(r => (
                      <tr key={r.road_id}>
                        <td>
                          <button type="button" className="link" onClick={() => onJumpRoad(r.road_id)}>
                            <span className="mono">{r.road_id}</span> {r.name}
                          </button>
                        </td>
                        {history.map(h => {
                          const lv: RiskLevel = h.risk_levels[r.road_id] ?? 'unknown';
                          const adv = Boolean(h.forecast_checks?.[r.road_id]);
                          return (
                            <td key={h.evaluation_id}>
                              <div className={`lane-cell level-${lv}`}>
                                {RISK_LABEL[lv]}
                                {adv && <small>提前</small>}
                              </div>
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <div className="two-col">
              <section className="card">
                <div className="card-head">
                  <h2>观测覆盖率与字段完整度</h2>
                  <span className="muted">冰蓝 = 路段覆盖 · 翠绿虚线 = 字段完整度</span>
                </div>
                <svg className="trend-svg" viewBox={`0 0 ${chartW} ${chartH}`} role="img" aria-label="覆盖趋势">
                  {[0, 0.5, 1].map(v => (
                    <g key={v}>
                      <line x1={padX} x2={chartW - padX} y1={yAt(v)} y2={yAt(v)} stroke="rgba(255,255,255,0.08)" />
                      <text x={padX - 6} y={yAt(v) + 4} textAnchor="end" className="axis-txt mono">
                        {pct(v)}
                      </text>
                    </g>
                  ))}
                  {history.length > 1 && (
                    <>
                      <polyline
                        fill="none"
                        stroke="#38bdf8"
                        strokeWidth="2.2"
                        points={history.map((h, i) => `${xAt(i).toFixed(1)},${yAt(h.metrics.coverage).toFixed(1)}`).join(' ')}
                      />
                      <polyline
                        fill="none"
                        stroke="#10b981"
                        strokeWidth="2.2"
                        strokeDasharray="5 4"
                        points={history.map((h, i) => `${xAt(i).toFixed(1)},${yAt(h.metrics.completeness).toFixed(1)}`).join(' ')}
                      />
                    </>
                  )}
                  {history.map((h, i) => (
                    <g key={h.evaluation_id}>
                      <circle cx={xAt(i)} cy={yAt(h.metrics.coverage)} r="3.6" fill="#38bdf8" />
                      <circle cx={xAt(i)} cy={yAt(h.metrics.completeness)} r="3.2" fill="#10b981" />
                      <text x={xAt(i)} y={chartH - 2} textAnchor="middle" className="axis-txt mono">
                        #{i + 1}
                      </text>
                    </g>
                  ))}
                </svg>
              </section>

              <section className="card">
                <div className="card-head">
                  <h2>风险变更事件</h2>
                  <span className="muted mono">{events.length} 条</span>
                </div>
                {events.length === 0 ? (
                  <div className="empty-state">尚无等级变更事件。</div>
                ) : (
                  <ul className="ev-log">
                    {events.map(ev => (
                      <li key={ev.event_id} className={`level-${ev.risk_level}`}>
                        <div className="evl-top">
                          <span className="mono">{clock(ev.as_of)}</span>
                          <button type="button" className="link" onClick={() => onJumpRoad(ev.road_id)}>
                            {ev.road_id} {names[ev.road_id]}
                          </button>
                          <strong>{ev.title}</strong>
                          <span className="mono muted">
                            {ev.previous_level ? `${RISK_LABEL[ev.previous_level]} → ` : ''}
                            {RISK_LABEL[ev.risk_level]}
                          </span>
                        </div>
                        <p>{ev.reasons.join('；')}</p>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
          </>
        )}
      </div>
    </main>
  );
}
