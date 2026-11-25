import { useEffect, useMemo, useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Check, ChevronDown, Flag, Plus, Send, TrendingDown, X } from 'lucide-react';
import type { DispatchRecord, Evidence, Finding, Run } from '../types';
import {
  EVIDENCE_LABEL,
  FINDING_LABEL,
  RISK_HINT,
  RISK_LABEL,
  SOURCE_LABEL,
  TASK_LABEL,
  TTL_SECONDS,
  ageLabel,
  clock,
  minutesBetween,
  shortId,
  temp,
  wetLabel,
} from '../lib/format';

interface Props {
  run: Run;
  roadId: string;
  dispatches: Record<string, DispatchRecord>;
  busy: boolean;
  initialFocus?: 'dispatch' | 'receipt' | null;
  onClose: () => void;
  onOpenInject: (roadId: string) => void;
  onDispatch: (caseId: string, crewLabel: string, note: string) => Promise<boolean>;
  onReceipt: (caseId: string, finding: Finding, notes: string) => Promise<boolean>;
  onControlCheck: (roadId: string) => Promise<boolean>;
}

function TtlRing({ ev }: { ev: Evidence }) {
  const newestAge = ev.sources.length ? Math.min(...ev.sources.map(s => s.age_seconds)) : TTL_SECONDS;
  const remain = ev.state === 'valid' ? Math.max(0, Math.min(1, 1 - newestAge / TTL_SECONDS)) : 0;
  const r = 14;
  const c = 2 * Math.PI * r;
  const offset = c * (1 - remain);
  const remainMin = Math.max(0, Math.round((TTL_SECONDS - newestAge) / 60));

  return (
    <div className={`ttl-ring state-${ev.state}`} title="证据 30 分钟有效期">
      <svg width="36" height="36" viewBox="0 0 36 36">
        <circle cx="18" cy="18" r={r} className="ttl-bg" />
        <circle
          cx="18"
          cy="18"
          r={r}
          className="ttl-arc"
          strokeDasharray={c}
          strokeDashoffset={offset}
          transform="rotate(-90 18 18)"
        />
      </svg>
      <span className="mono ttl-num">
        {ev.state === 'valid' ? `${remainMin}m` : ev.state === 'stale' ? '过期' : ev.state === 'conflict' ? '冲突' : '缺失'}
      </span>
    </div>
  );
}

function EvidenceCard({ title, ev, kind }: { title: string; ev: Evidence; kind: 'temp' | 'wet' }) {
  const display =
    ev.state === 'valid'
      ? kind === 'temp'
        ? temp(ev.value as number)
        : wetLabel(ev.value as boolean)
      : '—';

  return (
    <div className={`ev-card state-${ev.state}`}>
      <div className="ev-card-top">
        <div>
          <div className="ev-card-k">{title}</div>
          <div className="ev-card-v mono">{display}</div>
        </div>
        <TtlRing ev={ev} />
      </div>
      <div className="ev-card-state">
        <span className={`state-pill state-${ev.state}`}>{EVIDENCE_LABEL[ev.state]}</span>
        {ev.state === 'conflict' && <span className="state-note">同刻多源冲突</span>}
        {ev.state === 'stale' && <span className="state-note">超出 30 分钟</span>}
        {ev.state === 'missing' && <span className="state-note">暂无有效观测</span>}
      </div>
      {ev.sources.length > 0 && (
        <ul className="ev-sources">
          {ev.sources.map(src => {
            const delay = src.received_at ? minutesBetween(src.observed_at, src.received_at) : 0;
            return (
              <li key={src.observation_id}>
                <div className="src-head">
                  <span>
                    {src.source_label} · {SOURCE_LABEL[src.source_kind]}
                  </span>
                  <span className="mono">
                    {kind === 'temp' ? temp(src.value as number) : wetLabel(src.value as boolean)}
                  </span>
                </div>
                <div className="src-sub mono">
                  采集 {clock(src.observed_at)}（{ageLabel(src.age_seconds)}）
                  {src.received_at ? ` · 送达 ${clock(src.received_at)}${delay > 0 ? `（迟到 ${delay}m）` : ''}` : ''}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function RoadInspector({
  run,
  roadId,
  dispatches,
  busy,
  initialFocus,
  onClose,
  onOpenInject,
  onDispatch,
  onReceipt,
  onControlCheck,
}: Props) {
  const feature = run.roads.features.find(f => f.properties.road_id === roadId);
  const risk = run.assessment.risks.find(r => r.road_id === roadId);
  const activeCaseId = run.active_inspections?.[roadId];
  const allCases = useMemo(
    () =>
      Object.values(run.inspection_cases ?? {})
        .filter(c => c.task.road_id === roadId)
        .sort((a, b) => b.issued_at.localeCompare(a.issued_at)),
    [roadId, run.inspection_cases],
  );
  const activeCase = activeCaseId
    ? run.inspection_cases?.[activeCaseId]
    : allCases.find(c => c.task.kind === 'control_check' && !c.receipt);
  const activeDispatch = activeCase ? dispatches[activeCase.case_id] : undefined;
  const queuedTask = run.assessment.inspection_queue.find(t => t.road_id === roadId);

  const [panelTab, setPanelTab] = useState<'evidence' | 'action'>(
    initialFocus === 'dispatch' || initialFocus === 'receipt' ? 'action' : 'evidence',
  );
  const [crewLabel, setCrewLabel] = useState('模拟巡查班组');
  const [dispatchNote, setDispatchNote] = useState('');
  const [finding, setFinding] = useState<Finding>('ice_present');
  const [receiptNote, setReceiptNote] = useState('');
  const [showDispatchForm, setShowDispatchForm] = useState(initialFocus === 'dispatch');

  useEffect(() => {
    setPanelTab(initialFocus === 'dispatch' || initialFocus === 'receipt' ? 'action' : 'evidence');
    setShowDispatchForm(initialFocus === 'dispatch');
    setReceiptNote('');
    setDispatchNote('');
  }, [roadId, activeCase?.case_id, initialFocus]);

  if (!feature || !risk) return null;
  const props = feature.properties;
  const storedForecast = run.surface_forecasts?.[roadId];
  const supersededForecast = storedForecast && !risk.surface_forecast ? storedForecast : null;
  const hasPendingCase = Boolean(activeCase && !activeCase.receipt);

  return (
    <motion.aside
      className="inspector"
      aria-label={`${roadId} 路段详情`}
      initial={{ x: 28, opacity: 0 }}
      animate={{ x: 0, opacity: 1 }}
      exit={{ x: 28, opacity: 0 }}
      transition={{ type: 'spring', stiffness: 420, damping: 36 }}
    >
      <div className="inspector-head">
        <div className="ins-head-main">
          <div className="ins-id-row">
            <span className="mono ins-id">{props.road_id}</span>
            <h3 className="ins-name">{props.name}</h3>
            <span className={`pill level-${risk.risk_level}`}>{RISK_LABEL[risk.risk_level]}</span>
          </div>
          <div className="ins-meta-row">
            <span>{props.road_type}</span>
            {props.priority_site && <span className="site-tag">重点路段</span>}
            <span className="muted">{RISK_HINT[risk.risk_level]}</span>
          </div>
        </div>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭路段详情">
          <X size={16} />
        </button>
      </div>

      {/* 两页签分层切换（消灭 7 区块长表单墙） */}
      <div className="ins-tabs" role="tablist" aria-label="路段详情分页">
        {(
          [
            ['evidence', '研判与证据'],
            ['action', '处置与回执'],
          ] as const
        ).map(([key, label]) => {
          const active = panelTab === key;
          return (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={active}
              className={`ins-tab ${active ? 'active' : ''}`}
              onClick={() => setPanelTab(key)}
            >
              {active && (
                <motion.span
                  layoutId="inspector-tab-pill"
                  className="ins-tab-bg"
                  transition={{ type: 'spring', stiffness: 460, damping: 34 }}
                />
              )}
              <span className="ins-tab-label">
                {label}
                {key === 'action' && hasPendingCase && <i className="ins-tab-dot" aria-label="待办" />}
              </span>
            </button>
          );
        })}
      </div>

      <div className="inspector-body">
        <AnimatePresence mode="wait" initial={false}>
          {panelTab === 'evidence' ? (
            <motion.div
              key="tab-evidence"
              className="ins-pane"
              initial={{ opacity: 0, x: -8 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0, x: 8 }}
              transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
            >
              {/* 判级依据与行动建议 */}
              <div className={`verdict-card level-${risk.risk_level}`}>
                <ul className="reason-list">
                  {risk.reasons.map((item, i) => (
                    <li key={i}>{item}</li>
                  ))}
                </ul>
                <div className="verdict-suggest">
                  <strong>建议：</strong>
                  {queuedTask?.suggestion ?? risk.suggestion}
                </div>
              </div>

              {/* 双因子证据 */}
              <div className="ins-section-head">
                <span>现场实测证据（30 分钟有效）</span>
                <button type="button" className="ghost-sm" onClick={() => onOpenInject(roadId)} disabled={busy}>
                  <Plus size={12} />
                  为该路段补测
                </button>
              </div>
              <div className="ev-grid">
                <EvidenceCard title="路面温度" ev={risk.evidence.surface_temperature_c} kind="temp" />
                <EvidenceCard title="干湿状态" ev={risk.evidence.surface_wet} kind="wet" />
              </div>

              {/* 预测状态（按需展示） */}
              {(risk.surface_forecast || supersededForecast) && (
                <div className={`forecast-box ${supersededForecast ? 'is-superseded' : ''}`}>
                  <div className="fc-box-head">
                    <TrendingDown size={14} />
                    <strong>{supersededForecast ? '已有旧预报退出当前清单' : '30 分钟路温预测（模拟）'}</strong>
                  </div>
                  {risk.surface_forecast ? (
                    <>
                      <div className="fc-box-val mono">
                        预测 {clock(risk.surface_forecast.target_at)} 路温{' '}
                        <b>{temp(risk.surface_forecast.surface_temperature_c)}</b> · 发报 {clock(risk.surface_forecast.issued_at)}
                      </div>
                      <p className="fc-box-note">
                        {risk.advance_check
                          ? '触发「冰点前提前核查」建议；该预测不改变当前实测风险等级。'
                          : '未满足提前核查条件（需当前实测 > 0°C 且湿润、预测 ≤ 0°C）。'}
                      </p>
                    </>
                  ) : (
                    <p className="fc-box-note">
                      原预报（{clock(supersededForecast!.issued_at)} 发报，目标 {clock(supersededForecast!.target_at)} 预测{' '}
                      {temp(supersededForecast!.surface_temperature_c)}）因后续收到新路温观测而退出当前清单；历史案件仍可追溯。
                    </p>
                  )}
                </div>
              )}

              {/* 快捷跳转处置页签 */}
              {hasPendingCase && (
                <button type="button" className="btn-secondary full-w" onClick={() => setPanelTab('action')}>
                  <Check size={13} />
                  前往「处置与回执」处理在办案件 #{shortId(activeCase!.case_id)}
                </button>
              )}
            </motion.div>
          ) : (
            <motion.div
              key="tab-action"
              className="ins-pane"
              initial={{ opacity: 0, x: 8 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0, x: -8 }}
              transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
            >
              {activeCase ? (
                <div className="case-box">
                  <div className="case-top-row">
                    <span className="case-task-name">{TASK_LABEL[activeCase.task.kind]}</span>
                    <span className="mono muted">
                      #{shortId(activeCase.case_id)} · P{activeCase.task.priority}
                    </span>
                  </div>

                  <div className="case-lifecycle">
                    <span className="lc-step done">1. 开立 {clock(activeCase.issued_at)}</span>
                    <span className="lc-arrow" aria-hidden="true">→</span>
                    <span className={`lc-step ${activeDispatch ? 'done' : ''}`}>
                      2. {activeDispatch ? (activeDispatch.channel === 'backend' ? '已派单' : '模拟已派') : '待派发'}
                    </span>
                    <span className="lc-arrow" aria-hidden="true">→</span>
                    <span className={`lc-step ${activeCase.receipt ? 'done' : ''}`}>
                      3. {activeCase.receipt ? '已回执' : '待回执'}
                    </span>
                  </div>

                  {queuedTask && queuedTask.kind !== activeCase.task.kind && (
                    <div className="cooldown-banner">
                      当前路段处于 30 分钟冷却期内，新任务未更紧急，沿用原核查任务（不重复派车）。
                    </div>
                  )}

                  {activeDispatch && (
                    <div className="dispatch-note-box">
                      <div className="dn-top">
                        <strong>{activeDispatch.crew_label}</strong>
                        <span className="dn-badge">
                          {activeDispatch.channel === 'backend' ? '后端派单' : '本地模拟派单'}
                        </span>
                      </div>
                      {activeDispatch.note && <p>{activeDispatch.note}</p>}
                      {activeDispatch.channel === 'local_simulated' && (
                        <small>调度接口待接入：仅保存在本页内存，未触达真实班组。</small>
                      )}
                    </div>
                  )}

                  {!activeCase.receipt && (
                    <div className="dispatch-toggle-row">
                      <button
                        type="button"
                        className="ghost-sm"
                        onClick={() => setShowDispatchForm(v => !v)}
                        disabled={busy}
                      >
                        <Send size={12} />
                        {showDispatchForm ? '收起派发' : activeDispatch ? '修改模拟派发' : '登记派发核查'}
                      </button>
                    </div>
                  )}

                  <AnimatePresence initial={false}>
                    {showDispatchForm && !activeCase.receipt && (
                      <motion.form
                        className="sub-form"
                        initial={{ opacity: 0, height: 0 }}
                        animate={{ opacity: 1, height: 'auto' }}
                        exit={{ opacity: 0, height: 0 }}
                        transition={{ duration: 0.18 }}
                        onSubmit={async e => {
                          e.preventDefault();
                          const ok = await onDispatch(activeCase.case_id, crewLabel, dispatchNote);
                          if (ok) setShowDispatchForm(false);
                        }}
                      >
                        <label>
                          <span>执行班组（可自填）</span>
                          <input
                            type="text"
                            value={crewLabel}
                            onChange={e => setCrewLabel(e.target.value)}
                            placeholder="模拟巡查班组"
                            maxLength={60}
                          />
                        </label>
                        <label>
                          <span>派发备注（可选）</span>
                          <input
                            type="text"
                            value={dispatchNote}
                            onChange={e => setDispatchNote(e.target.value)}
                            placeholder="例如：重点核查桥面伸缩缝"
                            maxLength={120}
                          />
                        </label>
                        <button type="submit" className="btn-secondary" disabled={busy}>
                          <Send size={13} />
                          确认派发（无接口时记为本地模拟）
                        </button>
                      </motion.form>
                    )}
                  </AnimatePresence>

                  {activeCase.receipt ? (
                    <div className={`receipt-done finding-${activeCase.receipt.finding}`}>
                      <div className="rd-head">
                        <Check size={14} />
                        <strong>回执结论：{FINDING_LABEL[activeCase.receipt.finding]}</strong>
                        <span className="mono">{clock(activeCase.receipt.inspected_at)}</span>
                      </div>
                      {activeCase.receipt.notes && <p>{activeCase.receipt.notes}</p>}
                      <small>已写入后端记录，可从「台账与监管」导出。</small>
                    </div>
                  ) : (
                    <form
                      className="receipt-form"
                      onSubmit={async e => {
                        e.preventDefault();
                        await onReceipt(activeCase.case_id, finding, receiptNote);
                      }}
                    >
                      <div className="rf-title">填报现场核查回执</div>
                      <div className="finding-group" role="radiogroup" aria-label="现场核查结果">
                        {(['ice_present', 'no_ice_found', 'inconclusive'] as Finding[]).map(opt => (
                          <button
                            key={opt}
                            type="button"
                            className={`finding-btn f-${opt} ${finding === opt ? 'is-active' : ''}`}
                            onClick={() => setFinding(opt)}
                          >
                            {FINDING_LABEL[opt]}
                          </button>
                        ))}
                      </div>
                      <textarea
                        rows={2}
                        maxLength={300}
                        value={receiptNote}
                        onChange={e => setReceiptNote(e.target.value)}
                        placeholder="现场实况备注（选填，最多 300 字）"
                      />
                      <button type="submit" className="btn-primary" disabled={busy}>
                        <Check size={14} />
                        提交回执并入库
                      </button>
                    </form>
                  )}
                </div>
              ) : risk.risk_level === 'low' ? (
                <div className="control-box">
                  <p>
                    当前路段判定为<strong>低风险</strong>，不在核查清单中。为防止模型只验证高风险样本，可登记一条模拟对照核查。
                  </p>
                  <button type="button" className="btn-secondary" onClick={() => onControlCheck(roadId)} disabled={busy}>
                    <Flag size={13} />
                    登记低风险对照核查
                  </button>
                </div>
              ) : (
                <div className="empty-inline">当前无在办案件。</div>
              )}

              {allCases.length > 1 && (
                <details className="history-details">
                  <summary>
                    <span>本路段历史案件（{allCases.length} 条）</span>
                    <ChevronDown size={14} className="hd-chev" />
                  </summary>
                  <ul className="history-list">
                    {allCases.map(c => (
                      <li key={c.case_id} className={c.case_id === activeCase?.case_id ? 'is-current' : ''}>
                        <span className="mono">{clock(c.issued_at)}</span>
                        <span>{TASK_LABEL[c.task.kind]}</span>
                        <span className={`risk-dot-txt level-${c.task.risk_level}`}>{RISK_LABEL[c.task.risk_level]}</span>
                        <span className="mono">{c.receipt ? FINDING_LABEL[c.receipt.finding] : '未回执'}</span>
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </motion.aside>
  );
}
