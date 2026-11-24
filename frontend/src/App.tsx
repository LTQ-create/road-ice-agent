import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { api } from './api';
import iceWarningReplay from '../../data/ice-warning-replay.json';
import exactIceReplay from '../../data/exact-ice-replay.json';
import { RoadMap, riskColors } from './RoadMap';
import type { Evidence, EvaluateInput, InspectionCase, InspectionFinding, InspectionTask, ReceiptInput, RiskLevel, Run, Scenario } from './types';

const labels: Record<RiskLevel, string> = { low: '低风险', watch: '关注', high: '高风险', unknown: '无法判断' };
const evidenceLabels = { valid: '有效', missing: '缺失', stale: '已过期', conflict: '存在冲突' };
const actionLabels: Record<InspectionTask['kind'], string> = {
  verify_surface: '现场核查',
  collect_evidence: '补充证据',
  monitor_trend: '跟踪变化',
  check_before_freezing: '提前核查',
  control_check: '对照核查',
};
const findingLabels: Record<InspectionFinding, string> = {
  ice_present: '发现结冰',
  no_ice_found: '未发现结冰',
  inconclusive: '无法确认',
};
const time = (value: string, full = false) => new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', ...(full ? { year: 'numeric' as const } : {}), month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
}).format(new Date(value));
const utcMinute = (value: string) => value.slice(0, 16).replace('T', ' ');
const percent = (value: number) => `${Math.round(value * 100)}%`;

function Icon({ name, size = 19 }: { name: string; size?: number }) {
  const paths: Record<string, string> = {
    map: 'm3 5 6-2 6 2 6-2v16l-6 2-6-2-6 2V5Zm6-2v16m6-14v16',
    route: 'M7 7h10a4 4 0 0 1 0 8H7m0 0 3-3m-3 3 3 3M7 7a2 2 0 1 0 0 .01',
    cloud: 'M7 18a5 5 0 1 1 .7-9.95 6 6 0 0 1 11.6 2A4 4 0 0 1 18 18H7Z',
    reset: 'M4 10a8 8 0 1 1 1 8M4 4v6h6',
    arrow: 'M4 12h16m-6-6 6 6-6 6',
    shield: 'M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6l-8-3Zm-4 9 3 3 5-6',
    chevron: 'm9 5 7 7-7 7',
    check: 'm5 12 4 4L19 6',
    info: 'M12 8h.01M12 11v6M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
    print: 'M7 8V3h10v5M7 17H4V9h16v8h-3M7 14h10v7H7v-7Z',
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name] || paths.info} /></svg>;
}
function Badge({ level }: { level: RiskLevel }) {
  return <span className={`risk-badge ${level}`}><i />{labels[level]}</span>;
}

function IceWarningReplay() {
  return <details className="card forecast-replay" data-testid="ice-warning-replay">
    <summary>公开数据回放 · 冰水混合膜核查<Icon name="chevron" size={15} /></summary>
    <p>IEM 测站 {iceWarningReplay.station} 的两个发报时点。超过阈值时建议核查未来 30 分钟可能出现的冰水混合膜。</p>
    <div className="forecast-replay-table">
      <table>
        <thead><tr>
          <th scope="col">发报时刻（UTC）</th>
          <th scope="col">预报至（UTC）</th>
          <th scope="col">模型得分</th>
          <th scope="col">核查阈值</th>
          <th scope="col">回放建议</th>
        </tr></thead>
        <tbody>{iceWarningReplay.forecasts.map(forecast => <tr key={forecast.issued_at}>
          <td><time dateTime={forecast.issued_at}>{utcMinute(forecast.issued_at)}</time></td>
          <td><time dateTime={forecast.target_at}>{utcMinute(forecast.target_at)}</time></td>
          <td>{forecast.score.toFixed(4)}</td>
          <td>{forecast.threshold.toFixed(4)}</td>
          <td>{forecast.suggest_verification ? '建议现场核查' : '继续观测'}</td>
        </tr>)}</tbody>
      </table>
    </div>
    <p>回放用固定站读数模拟移动测温与路面状态上报。<a href={iceWarningReplay.audit.source} target="_blank" rel="noreferrer">IEM 测站数据</a></p>
  </details>;
}

function ExactIceReplay() {
  const { case: sample, comparison, events, next_winter_events: laterEvents } = exactIceReplay;
  return <details className="card forecast-replay" data-testid="exact-ice-replay">
    <summary>公开数据验证 · 测站 Ice 核查<Icon name="chevron" size={15} /></summary>
    <p>密歇根测站 {sample.station} 在 <time dateTime={sample.prediction_time_utc}>{utcMinute(sample.prediction_time_utc)} UTC</time>
      {' '}触发核查建议。测站在 {sample.retrospective_outcome.lead_minutes.toFixed(1)} 分钟后报告 Ice。</p>
    <p>同一批 {events} 次可判定事件，两个模型均按此前 14 天的得分滚动更新阈值。</p>
    <div className="forecast-replay-table">
      <table>
        <thead><tr>
          <th scope="col">模型</th><th scope="col">核查任务</th><th scope="col">命中事件</th>
          <th scope="col">已核实误触发</th><th scope="col">未核实任务</th><th scope="col">中位提前量</th>
        </tr></thead>
        <tbody>{comparison.map(row => <tr key={row.model}>
          <th scope="row">{row.model === 'both' ? '传感器融合基线' : '加路温预测的树模型'}</th>
          <td>{row.tasks}</td><td>{row.events_hit}</td><td>{row.false_verified_tasks}</td><td>{row.unverified_tasks}</td>
          <td>{row.median_lead_minutes.toFixed(1)} 分钟</td>
        </tr>)}</tbody>
      </table>
    </div>
    <p>下一冬季样本有 {laterEvents} 次可判定事件，两种模型的命中数分别为
      {' '}{comparison.map(row => row.next_winter_events_hit).join(' 和 ')}。移动测温和路面状态使用测站记录模拟。</p>
    <p><a href={sample.source} target="_blank" rel="noreferrer">IEM 密歇根测站档案</a></p>
  </details>;
}

function EvidenceBlock({ title, evidence, unit }: { title: string; evidence: Evidence; unit?: string }) {
  const value = evidence.value === null ? '—' : typeof evidence.value === 'boolean' ? (evidence.value ? '湿润' : '干燥') : `${evidence.value}${unit || ''}`;
  return <div className="evidence-block">
    <div className="evidence-heading"><span>{title}</span><span className={`evidence-state ${evidence.state}`}>{evidenceLabels[evidence.state]}</span></div>
    <strong>{value}</strong>
    {evidence.sources.map(source => <div className="source-line" key={source.observation_id}>
      <span>{source.source_label} · 模拟</span>
      <time dateTime={source.observed_at}>{source.received_at && '采集 '}{time(source.observed_at)} · {Math.floor(source.age_seconds / 60)} 分钟前</time>
      {source.received_at && <time dateTime={source.received_at}>接收 {time(source.received_at)}</time>}
      {evidence.state === 'conflict' && <span>该来源值：{String(source.value)}</span>}
    </div>)}
    {!evidence.sources.length && <span className="source-line">尚无该字段的有效观测</span>}
  </div>;
}

function InspectionReceiptPanel({
  cases, current, busy, onReceipt,
}: {
  cases: InspectionCase[];
  current?: string;
  busy: boolean;
  onReceipt: (caseId: string, input: ReceiptInput) => void;
}) {
  const [caseId, setCaseId] = useState(current ?? cases[0].case_id);
  const [finding, setFinding] = useState<InspectionFinding | ''>('');
  const [notes, setNotes] = useState('');
  const selectedCase = cases.find(item => item.case_id === caseId) ?? cases[0];
  const receipt = selectedCase.receipt;
  function submit(event: FormEvent) {
    event.preventDefault();
    if (finding && !receipt) onReceipt(selectedCase.case_id, { finding, notes });
  }
  return <section className="inspection-receipt" aria-label="现场核查回执" data-testid="inspection-receipt">
    <h3>现场核查回执 <span className="subtle-badge">模拟</span></h3>
    {cases.length > 1 && <label className="field">核查任务
      <select value={caseId} disabled={busy} onChange={event => {
        setCaseId(event.target.value);
        setFinding('');
        setNotes('');
      }}>
        {cases.map(item => <option key={item.case_id} value={item.case_id}>
          {time(item.issued_at)} · {actionLabels[item.task.kind]} · {item.receipt ? '已回执' : '待回执'}
        </option>)}
      </select>
    </label>}
    {receipt ? <div className="inspection-result" role="status">
      <strong>{findingLabels[receipt.finding]}</strong>
      <small>场景巡查时间 {time(receipt.inspected_at)}</small>
      {receipt.notes && <p>{receipt.notes}</p>}
    </div> : <form onSubmit={submit}>
      <label className="field">现场结果
        <select required value={finding} disabled={busy}
          onChange={event => setFinding(event.target.value as InspectionFinding | '')}>
          <option value="">请选择</option>
          {Object.entries(findingLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label className="field">现场备注<textarea maxLength={300} rows={2} value={notes}
        disabled={busy} onChange={event => setNotes(event.target.value)} /></label>
      <button className="button secondary" type="submit" disabled={busy || !finding}>保存核查回执</button>
    </form>}
  </section>;
}

export function App() {
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [selected, setSelected] = useState('R03');
  const [tab, setTab] = useState<'overview' | 'cooperation'>('overview');
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [cloudPanel, setCloudPanel] = useState(false);
  const [temperature, setTemperature] = useState('');
  const [wet, setWet] = useState('');
  const [air, setAir] = useState('');
  const [precipitation, setPrecipitation] = useState('');

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const list = await api.scenarios();
        if (!active) return;
        setScenarios(list.scenarios);
        const initial = await api.create('B');
        if (active) { setRun(initial); setSelected(initial.scenario.target_road_id); }
      } catch (cause) { if (active) setError(cause instanceof Error ? cause.message : '服务连接失败，请检查后端是否启动。'); }
      finally { if (active) setBusy(false); }
    })();
    return () => { active = false; };
  }, []);

  useEffect(() => {
    const risk = run?.assessment.risks.find(item => item.road_id === selected);
    setTemperature(risk?.evidence.surface_temperature_c.value?.toString() ?? '');
    setWet(risk?.evidence.surface_wet.value === null || risk?.evidence.surface_wet.value === undefined ? '' : String(risk.evidence.surface_wet.value));
    setAir(run?.weather.air_temperature_c.toString() ?? '');
    setPrecipitation(run?.weather.precipitation_mm_h.toString() ?? '');
  }, [selected, run?.evaluation.evaluation_id]);

  async function create(id: string) {
    setBusy(true); setError('');
    try { const next = await api.create(id); setRun(next); setSelected(next.scenario.target_road_id); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '场景加载失败'); }
    finally { setBusy(false); }
  }
  async function evaluate(input: EvaluateInput) {
    if (!run) return;
    setBusy(true); setError('');
    try { setRun(await api.evaluate(run.run_id, input)); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '评估失败'); }
    finally { setBusy(false); }
  }
  async function recordReceipt(caseId: string, input: ReceiptInput) {
    if (!run) return;
    setBusy(true); setError('');
    try { setRun(await api.recordReceipt(run.run_id, caseId, input)); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '回执保存失败'); }
    finally { setBusy(false); }
  }
  async function createControlInspection() {
    if (!run) return;
    setBusy(true); setError('');
    try { setRun(await api.createControlInspection(run.run_id, selected, run.evaluation.evaluation_id)); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '对照核查登记失败'); }
    finally { setBusy(false); }
  }
  function submitManual(event: FormEvent) {
    event.preventDefault();
    if (!run) return;
    if (temperature === '' && wet === '') { setError('请至少提供路温或湿润状态中的一项观测。'); return; }
    const asOf = new Date(Date.parse(run.as_of) + 60_000).toISOString();
    void evaluate({
      as_of: asOf,
      observations: [{ road_id: selected, observed_at: asOf, surface_temperature_c: temperature === '' ? null : Number(temperature), surface_wet: wet === '' ? null : wet === 'true', source_kind: 'manual', source_label: '模拟人工录入' }],
      weather: { air_temperature_c: Number(air), precipitation_mm_h: Number(precipitation) },
    });
  }

  const risk = run?.assessment.risks.find(item => item.road_id === selected);
  const cases = Object.values(run?.inspection_cases ?? {}).filter(item => item.task.road_id === selected).reverse();
  const currentCase = run?.active_inspections?.[selected];
  const preferredCase = currentCase ?? cases[0]?.case_id;
  const canRegisterControl = risk?.risk_level === 'low' && !currentCase &&
    !cases.some(item => item.task.kind === 'control_check' && item.evaluation_id === run?.evaluation.evaluation_id);
  const road = run?.roads.features.find(item => item.properties.road_id === selected);
  const metrics = run?.assessment.metrics;
  const execution = run?.evaluation.execution;
  const cloudReady = execution?.mode === 'agentarts';
  const nextStep = run?.scenario.steps[run.step_index + 1];
  const stepAvailable = nextStep && run && Date.parse(nextStep.as_of) >= Date.parse(run.as_of);

  return <div className="app-shell">
    <aside className="sidebar">
      <a href="/" className="brand" aria-label="路观首页"><span className="brand-mark"><Icon name="route" size={25} /></span><span>路观<small>ROAD ICE AGENT</small></span></a>
      <div className="workspace-label">企业合作演示工作台</div>
      <nav aria-label="主导航">
        <button className={tab === 'overview' ? 'nav-item active' : 'nav-item'} onClick={() => setTab('overview')}><Icon name="map" />风险与观测<span className="nav-dot" /></button>
        <button className={tab === 'cooperation' ? 'nav-item active' : 'nav-item'} onClick={() => setTab('cooperation')} data-testid="cooperation-tab"><Icon name="shield" />数据合作说明</button>
      </nav>
      <div className="sidebar-note"><span className="eyebrow">DEMO / 01</span><p>判断有据，<br />观测可追溯。</p><span>面向道路运营与养护</span></div>
      <button className="sidebar-cloud" onClick={() => setCloudPanel(true)}><span className={`status-dot ${cloudReady ? 'ready' : ''}`} /><div>{cloudReady ? 'AgentArts 已验证' : '本地规则模式'}<small>{cloudReady ? '真实调用 · 规则对照通过' : '华为云接入尚待验收'}</small></div><Icon name="chevron" size={15} /></button>
      <div className="sidebar-footer">v0.1.0 <span>模拟演示环境</span></div>
    </aside>

    <div className="main-shell">
      <header className="topbar"><div><span>应用工作台</span><b>/</b>道路结冰预警智能体</div><div className="topbar-right"><span className="simulation-tag"><i />模拟数据</span><span className="local-tag">WINDOWS · LOCAL</span></div></header>
      <main>
        {tab === 'overview' ? <>
          <div className="page-heading"><div><span className="eyebrow">OBSERVATION TO ACTION</span><h1>把观测空白，变成核查依据<span>。</span></h1><p>查看哪里缺少证据，以及新增路面观测如何改变判断。</p></div><button className="button secondary" disabled={busy || !run} onClick={() => run && void create(run.scenario_id)} data-testid="reset-scenario"><Icon name="reset" size={16} />重置场景</button></div>
          <div className="scenario-bar"><span className="section-label">演示场景</span><div className="scenario-options">{scenarios.map(item => <button key={item.id} className={run?.scenario_id === item.id ? 'scenario-option selected' : 'scenario-option'} disabled={busy} onClick={() => void create(item.id)} data-testid={`scenario-${item.id}`}><span>{item.id}</span>{item.title}</button>)}</div><button className="text-button" onClick={() => setCloudPanel(true)}><Icon name="cloud" size={16} />{cloudReady ? '华为云工作流' : '本地同源规则'}<Icon name="chevron" size={14} /></button></div>
          {error && <div className="error-banner" role="alert"><Icon name="info" />{error}<button onClick={() => setError('')} aria-label="关闭错误">×</button></div>}
          {!run ? <div className="loading-card"><span className={busy ? 'spinner' : ''} /><h2>{busy ? '正在加载演示路网' : '演示尚未加载'}</h2><p>{busy ? '读取模拟场景并完成首次后端评估' : '检查后端启动状态后重新加载。'}</p>{!busy && <button className="button primary" onClick={() => void create('B')}>重新连接</button>}</div> : <>
            <section className="metrics-grid" aria-label="观测与风险统计">
              <div className="metric-card"><div className="metric-title">有效观测覆盖<Icon name="route" size={17} /></div><div className="metric-value" data-testid="coverage">{percent(metrics!.coverage)}<span>{metrics!.covered_count} / {metrics!.road_count} 路段</span></div><div className="metric-track"><i style={{ width: percent(metrics!.coverage) }} /></div><small>至少一项有效且无冲突的路面字段</small></div>
              <div className="metric-card"><div className="metric-title">必要证据完整度<Icon name="check" size={17} /></div><div className="metric-value" data-testid="completeness">{percent(metrics!.completeness)}<span>{metrics!.complete_field_count} / {metrics!.required_field_count} 字段</span></div><div className="metric-track pale"><i style={{ width: percent(metrics!.completeness) }} /></div><small>按路温、湿润状态两项必要字段统计</small></div>
              <div className="metric-card"><div className="metric-title">需优先核查<span className="mini-dot high" /></div><div className="metric-value red">{metrics!.counts.high}<span>条高风险路段</span></div><div className="metric-foot">另有 <b>{metrics!.counts.watch}</b> 条路段处于关注状态</div><small>规则结果用于演示核查优先级</small></div>
              <div className="metric-card"><div className="metric-title">仍需补充证据<span className="mini-dot unknown" /></div><div className="metric-value slate">{metrics!.counts.unknown}<span>条无法判断路段</span></div><div className="metric-foot">低风险路段 <b>{metrics!.counts.low}</b> 条</div><small>证据不足不会被算作低风险</small></div>
            </section>

            <section className="main-grid">
              <div className="card map-card"><div className="card-header"><div><h2>道路风险地图 <span className="subtle-badge">示意路网</span></h2><p>点击路段，查看观测与判断依据</p></div><span className="clock"><i />场景时刻 {time(run.as_of)}<small>北京时间 · 固定时刻重放</small></span></div>
                <div className="map-container"><RoadMap run={run} selected={selected} onSelect={setSelected} /><div className="map-context">SCHEMATIC NETWORK<span>人工构造 · 不对应真实道路</span></div><div className="north-indicator">N<span>↑</span></div><div className="map-symbols"><span><i className="fixed-symbol" />固定观测点</span><span><i className="route-symbol" />模拟车辆轨迹</span></div></div>
                <div className="map-legend">{(['low', 'watch', 'high', 'unknown'] as RiskLevel[]).map(level => <span key={level}><i style={{ background: riskColors[level] }} />{labels[level]}<b>{metrics!.counts[level]}</b></span>)}</div>
              </div>

              <aside className="card road-detail" id="road-detail" data-testid="road-detail"><div className="detail-kicker"><span>路段证据档案</span><span>{selected}</span></div><h2>{road?.properties.name}</h2><div className="detail-meta"><span>{road?.properties.road_type}</span><Badge level={risk!.risk_level} /></div>
                <div className="evidence-pair"><EvidenceBlock title="路面温度" evidence={risk!.evidence.surface_temperature_c} unit="°C" /><EvidenceBlock title="路面状态" evidence={risk!.evidence.surface_wet} /></div>
                {risk?.surface_forecast && <div className="weather-context" data-testid="surface-forecast">
                  <span>30 分钟路温预测</span>
                  <div><b>{risk.surface_forecast.surface_temperature_c}°C<small>目标时刻 {time(risk.surface_forecast.target_at)}</small></b></div>
                  <p>{risk.advance_check && '建议提前核查 · '}{risk.surface_forecast.model_id}</p>
                </div>}
                <div className="weather-context"><span>同一区域气象背景</span><div><b>{run.weather.air_temperature_c}°C<small>气温</small></b><b>{run.weather.precipitation_mm_h} mm/h<small>降水</small></b></div><p>背景信息不替代路温观测</p></div>
                <div className="reason-box"><h3><Icon name="info" size={15} />为什么这样判断</h3>{risk!.reasons.map(reason => <p key={reason}>{reason}</p>)}</div><div className="suggestion"><span>建议下一步</span><p>{risk!.suggestion}</p></div>
                {canRegisterControl && <button type="button" className="button secondary" disabled={busy}
                  onClick={() => void createControlInspection()}>登记对照核查</button>}
                {cases.length > 0 && <InspectionReceiptPanel key={`${run.run_id}:${selected}:${preferredCase}`}
                  cases={cases} current={preferredCase} busy={busy} onReceipt={recordReceipt} />}
                <div className="detail-footer">规则 v{risk!.rule_version} · 演示工程参数，未经真实样本校准</div>
              </aside>
            </section>

            {run.assessment.inspection_queue && <section className="card inspection-card" aria-labelledby="inspection-title">
              <div className="card-header compact">
                <div><h2 id="inspection-title">路段核查清单</h2><p>按当前证据排序，点击路段查看依据</p></div>
                <a className="button secondary" href={`/api/runs/${encodeURIComponent(run.run_id)}/inspection-dataset`} download>
                  下载核查数据
                </a>
              </div>
              {run.assessment.inspection_queue.length ? <ol className="inspection-list" data-testid="inspection-queue">
                {run.assessment.inspection_queue.map(task => {
                  const caseId = run.active_inspections?.[task.road_id];
                  const receipt = caseId && run.inspection_cases?.[caseId]?.receipt;
                  return <li key={task.road_id} data-road-id={task.road_id} data-action={task.kind}>
                  <a href="#road-detail" onClick={() => setSelected(task.road_id)}>
                    <span className="inspection-road">
                      <strong>{run.roads.features.find(feature => feature.properties.road_id === task.road_id)?.properties.name ?? task.road_id}</strong>
                      <small>{task.road_id}{task.priority_site && ' · 重点管养路段'}</small>
                    </span>
                    <span className="inspection-action"><strong>{actionLabels[task.kind]}</strong><span>
                      {receipt ? `已回执 · ${findingLabels[receipt.finding]}` : task.suggestion}
                    </span></span>
                    <Badge level={task.risk_level} />
                  </a>
                </li>;
                })}
              </ol> : <p className="inspection-empty">暂无专项核查任务，继续例行观测。</p>}
            </section>}

            <section className="card scenario-player"><div className="player-heading"><span className="step-icon"><Icon name="route" size={23} /></span><div><div className="eyebrow">SCENARIO {run.scenario_id} · STEP {run.step_index + 1} / {run.scenario.steps.length}</div><h2>{run.scenario.steps[run.step_index].title}</h2><p>{run.scenario.steps[run.step_index].description}</p></div></div><div className="player-actions"><div className="step-dots">{run.scenario.steps.map((step, index) => <span title={step.title} key={step.title} className={index <= run.step_index ? 'done' : ''} />)}</div><button className="button primary" disabled={busy || !stepAvailable} onClick={() => nextStep && void evaluate({ as_of: nextStep.as_of, observations: nextStep.observations, surface_forecasts: nextStep.surface_forecasts, weather: nextStep.weather, mobile_position_index: nextStep.mobile_position_index, step_index: run.step_index + 1 })} data-testid="next-step">{busy ? '正在计算…' : nextStep ? (stepAvailable ? (run.scenario_id === 'B' && run.step_index === 0 ? '车辆提交移动观测' : `下一步：${nextStep.title}`) : '时刻已推进，请重置场景') : '场景步骤已完成'}{!busy && nextStep && <Icon name="arrow" size={17} />}</button></div></section>

            <section className="lower-grid">
              <div className="card input-card"><div className="card-header compact"><div><h2>尝试一条新观测</h2><p>修改后实际调用后端，重新计算当前运行</p></div><span className="subtle-badge">模拟输入</span></div><form onSubmit={submitManual}><label className="field wide">目标路段<select value={selected} onChange={event => setSelected(event.target.value)} disabled={busy}>{run.roads.features.map(feature => <option key={feature.properties.road_id} value={feature.properties.road_id}>{feature.properties.road_id} · {feature.properties.name}</option>)}</select></label><label className="field">路面温度 / °C<input type="number" step="0.1" value={temperature} onChange={event => setTemperature(event.target.value)} placeholder="本次不提交" data-testid="surface-temperature" /></label><label className="field">路面状态<select value={wet} onChange={event => setWet(event.target.value)} data-testid="surface-wet"><option value="">本次不提交</option><option value="true">湿润</option><option value="false">干燥</option></select></label><label className="field">气温 / °C<input type="number" step="0.1" required value={air} onChange={event => setAir(event.target.value)} /></label><label className="field">降水 / mm/h<input type="number" step="0.1" min="0" required value={precipitation} onChange={event => setPrecipitation(event.target.value)} /></label><div className="form-note">新观测时间为当前场景时刻 +1 分钟。字段留空时，既有有效观测仍会保留。气温、降水仅作背景展示。</div><button className="button primary wide" type="submit" disabled={busy} data-testid="evaluate-manual">{busy ? '正在计算…' : '提交观测并重新计算'}<Icon name="arrow" size={16} /></button></form><button className="freshness-check" disabled={busy} onClick={() => void evaluate({ as_of: new Date(Date.parse(run.as_of) + 35 * 60_000).toISOString() })} data-testid="expire-observations">检验过期数据：仅推进 35 分钟<Icon name="chevron" size={13} /></button></div>
              <div className="card events-card"><div className="card-header compact"><div><h2>预警与判断变化 <span className="count-chip">{run.events.length}</span></h2><p>只记录状态变化；同等级重复计算不重复报警</p></div><span className="subtle-badge">当前运行</span></div><div className="events-list" data-testid="events-list">{run.events.length ? [...run.events].reverse().map(event => <details className="event" key={event.event_id}><summary><span className={`event-dot ${event.risk_level}`} /><div><strong>{event.road_id}<span>{event.title}</span></strong><time>场景时刻 {time(event.as_of)}</time></div><Badge level={event.risk_level} /><Icon name="chevron" size={15} /></summary><div className="event-expanded"><p>{event.previous_level ? `${labels[event.previous_level]} → ${labels[event.risk_level]}` : '首次风险提示'}{event.event_type === 'evidence_lost' ? '；证据失效不代表风险解除。' : ''}</p>{event.reasons.map(reason => <p key={reason}>{reason}</p>)}{Object.entries(event.evidence).map(([field, evidence]) => <p key={field}>{field === 'surface_temperature_c' ? '路温' : '湿润状态'}：{evidenceLabels[evidence.state]}{evidence.sources.map(source => ` · ${source.source_label} / ${time(source.observed_at)}`).join('')}</p>)}<p>{event.suggestion}</p><small>生成时间：{time(event.generated_at, true)} · 规则 v{event.rule_version}<br />事件 ID：{event.event_id}</small></div></details>) : <div className="empty-state">本次运行尚无风险等级变化</div>}</div><div className="agent-summary"><div><Icon name="cloud" size={16} /><strong>{cloudReady ? 'AgentArts 智能体建议' : '本地结构化解释'}</strong><span>{cloudReady ? '真实调用已验证' : '云端未验收'}</span></div><p>{run.evaluation.explanation}</p></div></div>
            </section>
            <IceWarningReplay />
            <ExactIceReplay />
            <div className="run-footer"><span>运行 {run.run_id.slice(0, 8)} · 评估 {run.evaluation.evaluation_id.slice(0, 8)} · 记录保存在本机</span><button className="text-button" onClick={() => setTab('cooperation')}>下一步，讨论数据试点<Icon name="arrow" size={15} /></button></div>
          </>}
        </> : <Cooperation cloudReady={!!cloudReady} onBack={() => setTab('overview')} />}
      </main>
    </div>

    {cloudPanel && <div className="modal-backdrop" onClick={() => setCloudPanel(false)}><section role="dialog" aria-modal="true" aria-labelledby="cloud-title" className="cloud-modal" onClick={event => event.stopPropagation()}><button className="close-button" onClick={() => setCloudPanel(false)} aria-label="关闭接入状态">×</button><span className="eyebrow">EXECUTION STATUS</span><h2 id="cloud-title">华为云接入状态</h2><span className={`integration-status ${cloudReady ? 'verified' : ''}`}>{cloudReady ? '真实 AgentArts 调用与规则对照通过' : '尚未通过真实华为云接入验收'}</span><p>{execution?.message || '尚未调用'}</p><div className="workflow-preview"><span>模拟观测快照</span><Icon name="arrow" size={15} /><span>确定性规则</span><Icon name="arrow" size={15} /><span>解释与建议</span></div><dl><dt>当前执行模式</dt><dd>{cloudReady ? 'AgentArts 工作流' : '本地相同规则 + 模板解释'}</dd><dt>规则版本</dt><dd>{run?.assessment.rule_version || '—'}</dd><dt>工作流版本</dt><dd>{execution?.workflow_version || '未配置'}</dd><dt>模型 ID</dt><dd>{execution?.model_id || '未配置'}</dd><dt>调用请求 ID</dt><dd>{execution?.request_id || '尚无真实调用'}</dd></dl><p className="small-note">接入步骤见项目 AgentArts 文档。当前仅使用模拟数据；本地回退不会被标为华为调用成功。</p></section></div>}
    {busy && run && <div className="working-toast" role="status"><span className="spinner" />正在处理工作台请求…</div>}
  </div>;
}

function Cooperation({ cloudReady, onBack }: { cloudReady: boolean; onBack: () => void }) {
  return <div className="cooperation-page"><div className="page-heading"><div><span className="eyebrow">A SMALL PILOT, A CLEAR NEXT STEP</span><h1>先从一条路段开始<span>。</span></h1><p>用一小批可提供的观测，验证它能否补齐你关心的证据缺口。</p></div><button className="button secondary" onClick={() => window.print()}><Icon name="print" size={16} />打印合作说明</button></div><section className="pilot-hero card"><div><span className="subtle-badge">面向道路运营与养护</span><h2>让日常观测，成为<br />可追溯的路段核查依据。</h2><p>首轮讨论只需确定一至两条试点路段、一位业务联系人，以及现有系统能够导出的字段。暂不要求实时接口或全量轨迹。</p><button className="text-button" onClick={onBack}>返回场景，查看观测前后对比<Icon name="arrow" size={16} /></button></div><div className="pilot-output"><span className="eyebrow">PILOT OUTPUT</span><h3>企业收到什么</h3><p><Icon name="check" size={17} />附带证据的路段核查清单</p><p><Icon name="check" size={17} />缺失、过期和冲突观测清单</p><p><Icon name="check" size={17} />移动观测补充前后的覆盖对比</p><small>先验证观测价值；真实预测效果需独立标签评估。</small></div></section><section className="pilot-stages">{[{ number: '01', title: '先确认问题', tag: '无需交出业务数据', text: '确定试点路段与业务问题。用公开可得信息或示意数据梳理证据需求，不据此声称发现真实漏报。' }, { number: '02', title: '小批量离线验证', tag: '字段与用途先约定', text: '核验现有可导出字段、时间与许可。按约定处理小批量观测，比较覆盖、完整度和可核查性。' }, { number: '03', title: '有证据再扩大', tag: '双方认可后推进', text: '根据首轮结果决定是否扩展路段、时间或接口。训练、参赛展示与公开发布用途分别确认。' }].map(item => <article className="card pilot-stage" key={item.number}><span>{item.number}</span><h3>{item.title}</h3><b>{item.tag}</b><p>{item.text}</p></article>)}</section><section className="card boundary-card"><div className="card-header compact"><div><h2>最小数据需求与拟议接入路径</h2><p>下面是试点选项；尚未实现可信数据空间或“可用不可见”。</p></div><Icon name="shield" size={22} /></div><div className="boundary-flow"><div><span className="eyebrow">企业环境</span><h3>原始观测与轨迹</h3><p>由企业决定是否以及如何处理</p></div><Icon name="arrow" size={24} /><div><span className="eyebrow">按约定提供</span><h3>路段级观测</h3><p>路段 ID · 时间窗 · 类型与值<br />来源 · 质量说明</p></div><Icon name="arrow" size={24} /><div><span className="eyebrow">试点评估</span><h3>证据与核查清单</h3><p>仅处理约定字段与用途</p></div></div><div className="boundary-terms"><p><b>数据范围</b> 不默认索取车辆标识、连续原始轨迹或完整视频；路温和湿润状态须核实是否实际可提供。</p><p><b>用途与退出</b> 数据范围、存放位置、云端处理、期限、删除方式及成果使用先约定；扩大用途另行确认。</p><p><b>当前演示</b> 使用人工构造的六路段、固定点与车辆记录。{cloudReady ? '华为工作流真实调用已验证。' : '华为工作流真实接入尚待验收。'}没有真实企业数据或已验证预测准确率。</p></div></section><div className="pilot-ask"><Icon name="route" size={26} /><div><h3>下一步：共同确定一条试点路段</h3><p>路段与业务问题 → 联系人 → 可提供字段 → 小规模验证范围</p></div><span className="subtle-badge">先小规模验证</span></div></div>;
}
