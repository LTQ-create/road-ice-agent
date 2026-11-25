import { useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Check, ChevronRight, Send, Workflow } from 'lucide-react';
import type { DispatchRecord, Run } from '../types';
import {
  EVIDENCE_LABEL,
  FINDING_LABEL,
  RISK_LABEL,
  TASK_LABEL,
  TASK_SHORT,
  pct,
  temp,
  wetLabel,
} from '../lib/format';

interface Props {
  run: Run;
  dispatches: Record<string, DispatchRecord>;
  selectedRoadId: string | null;
  hoveredRoadId: string | null;
  busy: boolean;
  onSelectRoad: (roadId: string) => void;
  onHoverRoad: (roadId: string | null) => void;
  onQuickDispatch: (roadId: string) => void;
  onQuickReceipt: (roadId: string) => void;
  onOpenWorkflow: () => void;
}

function AnimatedCounter({ value }: { value: string | number }) {
  return (
    <span className="num-slot mono">
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.span
          key={String(value)}
          initial={{ y: -8, opacity: 0 }}
          animate={{ y: 0, opacity: 1 }}
          exit={{ y: 8, opacity: 0 }}
          transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
          className="num-val"
        >
          {value}
        </motion.span>
      </AnimatePresence>
    </span>
  );
}

export function ActionQueue({
  run,
  dispatches,
  selectedRoadId,
  hoveredRoadId,
  busy,
  onSelectRoad,
  onHoverRoad,
  onQuickDispatch,
  onQuickReceipt,
  onOpenWorkflow,
}: Props) {
  const [view, setView] = useState<'queue' | 'all'>('queue');
  const roadsById = Object.fromEntries(run.roads.features.map(f => [f.properties.road_id, f.properties]));
  const risksById = Object.fromEntries(run.assessment.risks.map(r => [r.road_id, r]));
  const active = run.active_inspections ?? {};
  const cases = run.inspection_cases ?? {};
  const queue = run.assessment.inspection_queue;
  const trace = run.evaluation.workflow_trace;
  const m = run.assessment.metrics;

  return (
    <aside className="sidebar" aria-label="值守研判与核查清单">
      {/* 1. 紧凑态势指标条（原画布右上浮层收敛至此） */}
      <div className="sb-kpi mono" aria-label="路网覆盖与风险统计">
        <div className="sb-kpi-pair">
          <span className="sb-kpi-k">覆盖</span>
          <strong className="sb-kpi-v">
            <AnimatedCounter value={`${m.covered_count}/${m.road_count}`} />
          </strong>
          <span className="muted">({pct(m.coverage)})</span>
        </div>
        <span className="sb-kpi-sep" aria-hidden="true" />
        <div className="sb-kpi-pair">
          <span className="sb-kpi-k">证据</span>
          <strong className="sb-kpi-v">
            <AnimatedCounter value={`${m.complete_field_count}/${m.required_field_count}`} />
          </strong>
        </div>
        <span className="sb-kpi-sep" aria-hidden="true" />
        <div className="sb-kpi-counts">
          <span className={m.counts.high > 0 ? 'k-high' : 'muted'}>高 {m.counts.high}</span>
          <span className={m.counts.watch > 0 ? 'k-watch' : 'muted'}>关 {m.counts.watch}</span>
          <span className={m.counts.unknown > 0 ? 'k-unk' : 'muted'}>雾 {m.counts.unknown}</span>
        </div>
      </div>

      {/* 2. Agent 一句话研判结论 + 直达编排 */}
      <div className="agent-summary">
        <div className="as-head">
          <span className="as-title">
            <span className="as-dot" aria-hidden="true" />
            Agent 研判
          </span>
          <button type="button" className="as-trace-btn mono" onClick={onOpenWorkflow}>
            <Workflow size={12} />
            {trace ? `${trace.nodes.length} 节点 · ${trace.total_duration_ms.toFixed(1)}ms` : '编排'}
            <ChevronRight size={12} />
          </button>
        </div>
        <p className="as-body">{run.evaluation.explanation}</p>
      </div>

      {/* 3. 分段切换（layoutId 共享滑块） */}
      <div className="sb-segment" role="tablist" aria-label="列表视图切换">
        {(
          [
            ['queue', '核查清单', queue.length],
            ['all', '全部路段', run.assessment.risks.length],
          ] as const
        ).map(([key, label, count]) => {
          const isActive = view === key;
          return (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={isActive}
              className={`seg-btn ${isActive ? 'active' : ''}`}
              onClick={() => setView(key)}
            >
              {isActive && (
                <motion.span
                  layoutId="queue-seg-pill"
                  className="seg-bg"
                  transition={{ type: 'spring', stiffness: 460, damping: 34 }}
                />
              )}
              <span className="seg-inner">
                {label}
                <span className="seg-num mono">{count}</span>
              </span>
            </button>
          );
        })}
      </div>

      {/* 4. 焦点任务流（启用 layout FLIP 重排动画） */}
      <div className="sb-list">
        {view === 'queue' ? (
          queue.length === 0 ? (
            <div className="sb-empty">
              <Check size={18} />
              <p>当前规则下暂无待核查项，仍需保持例行观测（低风险不等于安全保证）。</p>
            </div>
          ) : (
            <ol className="q-list">
              <AnimatePresence initial={false}>
                {queue.map((task, idx) => {
                  const road = roadsById[task.road_id];
                  const risk = risksById[task.road_id];
                  const caseId = active[task.road_id];
                  const c = caseId ? cases[caseId] : undefined;
                  const dispatch = caseId ? dispatches[caseId] : undefined;
                  const selected = selectedRoadId === task.road_id;
                  const hovered = hoveredRoadId === task.road_id;
                  const tEv = risk?.evidence.surface_temperature_c;
                  const wEv = risk?.evidence.surface_wet;
                  const showActions = Boolean(c && !c.receipt && (selected || hovered || idx === 0));

                  return (
                    <motion.li
                      key={task.road_id}
                      layout="position"
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      exit={{ opacity: 0, scale: 0.96 }}
                      transition={{
                        layout: { type: 'spring', stiffness: 420, damping: 34 },
                        opacity: { duration: 0.18 },
                      }}
                      className={`q-item level-${task.risk_level} ${selected ? 'is-selected' : ''} ${
                        hovered ? 'is-hovered' : ''
                      }`}
                      onMouseEnter={() => onHoverRoad(task.road_id)}
                      onMouseLeave={() => onHoverRoad(null)}
                    >
                      <button type="button" className="q-hit" onClick={() => onSelectRoad(task.road_id)}>
                        <div className="q-row1">
                          <span className={`q-rank level-${task.risk_level} mono`}>{idx + 1}</span>
                          <span className="q-name">
                            <b className="mono">{task.road_id}</b> {road?.name}
                          </span>
                          <span className={`pill level-${task.risk_level}`}>{RISK_LABEL[task.risk_level]}</span>
                        </div>

                        <div className="q-row2">
                          <span className="q-kind">
                            {TASK_LABEL[task.kind]}
                            {risk?.advance_check && risk.surface_forecast && (
                              <span className="q-inline-tag mono">
                                T+30 {temp(risk.surface_forecast.surface_temperature_c)}
                              </span>
                            )}
                          </span>
                          <span className="mono q-ev">
                            {tEv?.state === 'valid' ? temp(tEv.value as number) : EVIDENCE_LABEL[tEv?.state ?? 'missing']}
                            {' · '}
                            {wEv?.state === 'valid' ? wetLabel(wEv.value as boolean) : EVIDENCE_LABEL[wEv?.state ?? 'missing']}
                          </span>
                        </div>

                        {(c?.receipt || dispatch || (c && c.task.kind !== task.kind) || task.priority_site) && (
                          <div className="q-row3">
                            {task.priority_site && <span className="q-tag">重点</span>}
                            {c && c.task.kind !== task.kind && (
                              <span className="q-tag ice">冷却沿用·{TASK_SHORT[c.task.kind]}</span>
                            )}
                            {dispatch && <span className="q-tag ice">模拟已派</span>}
                            {c?.receipt && (
                              <span className={`q-tag finding-${c.receipt.finding}`}>
                                {FINDING_LABEL[c.receipt.finding]}
                              </span>
                            )}
                          </div>
                        )}
                      </button>

                      <AnimatePresence initial={false}>
                        {showActions && (
                          <motion.div
                            className="q-actions"
                            initial={{ height: 0, opacity: 0 }}
                            animate={{ height: 'auto', opacity: 1 }}
                            exit={{ height: 0, opacity: 0 }}
                            transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
                          >
                            <div className="q-actions-inner">
                              <button
                                type="button"
                                className="q-act"
                                disabled={busy}
                                onClick={() => onQuickDispatch(task.road_id)}
                              >
                                <Send size={12} />
                                {dispatch ? '改派' : '派发'}
                              </button>
                              <button
                                type="button"
                                className="q-act primary"
                                disabled={busy}
                                onClick={() => onQuickReceipt(task.road_id)}
                              >
                                <Check size={12} />
                                填回执
                              </button>
                            </div>
                          </motion.div>
                        )}
                      </AnimatePresence>
                    </motion.li>
                  );
                })}
              </AnimatePresence>
            </ol>
          )
        ) : (
          <ul className="all-roads">
            {run.assessment.risks.map(r => {
              const road = roadsById[r.road_id];
              const selected = selectedRoadId === r.road_id;
              return (
                <li key={r.road_id}>
                  <button
                    type="button"
                    className={`ar-row ${selected ? 'is-selected' : ''} ${
                      hoveredRoadId === r.road_id ? 'is-hovered' : ''
                    }`}
                    onClick={() => onSelectRoad(r.road_id)}
                    onMouseEnter={() => onHoverRoad(r.road_id)}
                    onMouseLeave={() => onHoverRoad(null)}
                  >
                    <span className={`dot level-${r.risk_level}`} />
                    <div className="ar-main">
                      <div className="ar-name">
                        <b className="mono">{r.road_id}</b> {road?.name}
                        {road?.priority_site && <span className="q-tag">重点</span>}
                      </div>
                      <div className="ar-sub mono">
                        {r.evidence.surface_temperature_c.state === 'valid'
                          ? temp(r.evidence.surface_temperature_c.value as number)
                          : EVIDENCE_LABEL[r.evidence.surface_temperature_c.state]}
                        {' · '}
                        {r.evidence.surface_wet.state === 'valid'
                          ? wetLabel(r.evidence.surface_wet.value as boolean)
                          : EVIDENCE_LABEL[r.evidence.surface_wet.state]}
                      </div>
                    </div>
                    <span className={`pill level-${r.risk_level}`}>{RISK_LABEL[r.risk_level]}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {/* 5. 极简图例微条（收敛原画布左下角图例，保持画布清爽） */}
      <div className="sb-legend" aria-label="风险色标图例">
        <span><i className="lg level-high" />高风险</span>
        <span><i className="lg level-watch" />关注</span>
        <span><i className="lg level-low" />低风险</span>
        <span><i className="lg level-unknown" />无法判断≠安全</span>
        <span><i className="lg level-forecast" />T+30</span>
      </div>
    </aside>
  );
}
