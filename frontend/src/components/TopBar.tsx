import { useEffect, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Check, ChevronDown, Clock, CloudRain, Command, Sparkles } from 'lucide-react';
import type { Health, Run, Scenario } from '../types';
import type { TabKey } from '../lib/useWatch';
import { clock, dateLabel, temp } from '../lib/format';
import { BrandMark } from './Icons';

interface Props {
  run: Run | null;
  scenarios: Scenario[];
  health: Health | null;
  tab: TabKey;
  busy: boolean;
  onTab: (tab: TabKey) => void;
  onSelectScenario: (id: string) => void;
  onOpenPalette: () => void;
}

const TABS: { key: TabKey; label: string }[] = [
  { key: 'workspace', label: '工作台' },
  { key: 'records', label: '台账与监管' },
  { key: 'system', label: '回放验证' },
];

const SCENARIO_ORDER = ['B', 'D', 'E', 'C', 'A'];
const SCENARIO_BRIEF: Record<string, { tag: string; purpose: string }> = {
  B: { tag: '推荐首看', purpose: '无法判断 ≠ 安全 · 车辆经过 ≠ 有效观测' },
  D: { tag: '冰点前预测', purpose: 'T+30 预测触发提前核查，不改判实测等级' },
  E: { tag: '迟到观测', purpose: '迟到实测到达后，旧预报自动退场' },
  C: { tag: '天气局限', purpose: '同气温降水下，不同路段实测路温差异' },
  A: { tag: '降温基线', purpose: '单路段 3°C → 1°C → −1°C 判级演进' },
};

export function TopBar({
  run,
  scenarios,
  health,
  tab,
  busy,
  onTab,
  onSelectScenario,
  onOpenPalette,
}: Props) {
  const [menuOpen, setMenuOpen] = useState(false);
  const switcherRef = useRef<HTMLDivElement | null>(null);

  const orderedScenarios = [
    ...SCENARIO_ORDER.map(id => scenarios.find(s => s.id === id)).filter((s): s is Scenario => Boolean(s)),
    ...scenarios.filter(s => !SCENARIO_ORDER.includes(s.id)),
  ];

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      if (switcherRef.current && !switcherRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuOpen(false);
    };
    window.addEventListener('pointerdown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen]);

  return (
    <header className="topbar">
      {/* 左区：品牌 + 场景切换器 */}
      <div className="tb-left">
        <button
          type="button"
          className="brand"
          onClick={() => onTab('workspace')}
          title="路观冰哨 · 返回工作台"
        >
          <BrandMark size={26} />
          <span className="brand-title">路观冰哨</span>
        </button>

        {run && (
          <>
            <span className="tb-divider" aria-hidden="true" />
            <div className="sc-switcher" ref={switcherRef}>
              <button
                type="button"
                className={`sc-trigger ${menuOpen ? 'is-open' : ''}`}
                disabled={busy}
                aria-haspopup="listbox"
                aria-expanded={menuOpen}
                aria-label="切换值守场景"
                onClick={() => setMenuOpen(v => !v)}
              >
                <span className="sc-code-pill mono">{run.scenario_id}</span>
                <span className="sc-trigger-title">{run.scenario.title}</span>
                <ChevronDown size={14} className={`sc-chev ${menuOpen ? 'is-open' : ''}`} />
              </button>

              <AnimatePresence>
                {menuOpen && (
                  <motion.div
                    className="sc-popover"
                    role="listbox"
                    aria-label="模拟值守场景列表"
                    initial={{ opacity: 0, y: -6, scale: 0.98 }}
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={{ opacity: 0, y: -6, scale: 0.98 }}
                    transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
                  >
                    <div className="sc-pop-head">
                      <span>切换模拟值守场景（A–E）</span>
                      <span className="mono muted">simulated: true</span>
                    </div>
                    <div className="sc-pop-list">
                      {orderedScenarios.map(s => {
                        const active = s.id === run.scenario_id;
                        const info = SCENARIO_BRIEF[s.id];
                        return (
                          <button
                            key={s.id}
                            type="button"
                            role="option"
                            aria-selected={active}
                            className={`sc-opt ${active ? 'is-active' : ''}`}
                            onClick={() => {
                              setMenuOpen(false);
                              if (!active) onSelectScenario(s.id);
                            }}
                          >
                            <span className={`sc-opt-code mono ${active ? 'is-active' : ''}`}>{s.id}</span>
                            <div className="sc-opt-body">
                              <div className="sc-opt-row">
                                <strong>{s.title}</strong>
                                {info?.tag && <span className="sc-opt-tag">{info.tag}</span>}
                              </div>
                              <span className="sc-opt-desc">{info?.purpose ?? s.subtitle}</span>
                            </div>
                            <span className="sc-opt-meta mono">
                              {active ? <Check size={14} className="sc-check" /> : `${s.steps.length}步`}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </>
        )}
      </div>

      {/* 中区：核心时序遥测 */}
      <div className="tb-center">
        {run ? (
          <div className="tb-telemetry mono">
            <span className="tb-clock">
              <Clock size={13} />
              {dateLabel(run.as_of)} {clock(run.as_of)}
            </span>
            <span className="tb-dot" aria-hidden="true">·</span>
            <span className="tb-weather">
              <CloudRain size={13} />
              {temp(run.weather.air_temperature_c)} / {run.weather.precipitation_mm_h.toFixed(1)}mm/h
            </span>
            <span className="tb-dot" aria-hidden="true">·</span>
            <span className="tb-step">
              步骤 {run.step_index + 1}/{run.scenario.steps.length}
            </span>
            <span className="tb-pill">模拟</span>
          </div>
        ) : (
          <span className="tb-subtitle">
            <Sparkles size={13} />
            冬季道路结冰风险研判 Agent 工作台 · v{health?.version ?? '0.1.0'}
          </span>
        )}
      </div>

      {/* 右区：3 视图导航 + ⌘K */}
      <div className="tb-right">
        <nav className="tb-nav" aria-label="主导航">
          {TABS.map(item => {
            const active = tab === item.key;
            const disabled = !run && item.key !== 'system';
            return (
              <button
                key={item.key}
                type="button"
                className={`tb-tab ${active ? 'active' : ''}`}
                disabled={disabled}
                onClick={() => onTab(item.key)}
              >
                {active && (
                  <motion.span
                    layoutId="topbar-nav-pill"
                    className="tb-tab-bg"
                    transition={{ type: 'spring', stiffness: 460, damping: 34 }}
                  />
                )}
                <span className="tb-tab-label">{item.label}</span>
              </button>
            );
          })}
        </nav>

        <button
          type="button"
          className="cmd-trigger mono"
          onClick={onOpenPalette}
          title="打开快捷命令面板（⌘K / Ctrl+K）"
        >
          <Command size={12} />
          <kbd className="kbd">⌘K</kbd>
        </button>
      </div>
    </header>
  );
}

export function HonestyFooter({ run, health }: { run: Run | null; health: Health | null }) {
  const mode = run?.evaluation.execution.mode ?? (health?.cloud_configured ? 'agentarts' : 'local_rules');
  const isLocal = mode === 'local_rules';
  return (
    <footer className="honesty-bar" role="note">
      <span className="hb-tag">SIMULATED</span>
      <span>全部路网、观测、派单与回执均为模拟数据（人工构造六路段示意路网）</span>
      <span className="hb-sep" aria-hidden="true">·</span>
      <span className="hb-warn">
        华为云 AgentArts：{health?.cloud_configured ? '已配置待验' : 'not_deployed（公测审批中）'}
      </span>
      <span className="hb-sep" aria-hidden="true">·</span>
      <span>本地同源规则引擎 v{run?.assessment.rule_version ?? '0.4.1'}</span>
      <span className="hb-sep" aria-hidden="true">·</span>
      <span>{isLocal ? '解释为本地模板（非 LLM 生成）' : '解释由云端 LLM 只读生成'}</span>
    </footer>
  );
}
