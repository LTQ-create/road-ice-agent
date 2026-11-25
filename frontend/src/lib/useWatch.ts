import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, api } from '../api';
import type {
  DispatchRecord,
  EvaluateInput,
  Finding,
  ForecastInput,
  Health,
  IceWarningReplay,
  ObservationInput,
  ReplaySummary,
  Run,
  Scenario,
  WorkflowMeta,
} from '../types';
import { FINDING_LABEL, addMinutes, clock } from './format';

export type TabKey = 'workspace' | 'records' | 'system';
export type CanvasMode = 'map' | 'workflow';
export type ToastTone = 'info' | 'ok' | 'warn' | 'err';

export interface ToastItem {
  id: number;
  tone: ToastTone;
  text: string;
}

export interface RetiredForecast {
  roadId: string;
  targetAt: string;
  tempC: number;
  reason: 'late_observation' | 'expired';
  seq: number;
}

const LAST_RUN_KEY = 'road_ice_last_run_id_v3';
const DEFAULT_SCENARIO_ID = 'B';

function computeDelta(prev: Run | null, next: Run, seq: number) {
  const prevRisks = Object.fromEntries((prev?.assessment.risks ?? []).map(r => [r.road_id, r]));
  const changed: string[] = [];
  const retired: RetiredForecast[] = [];
  next.assessment.risks.forEach(r => {
    const old = prevRisks[r.road_id];
    if (
      !old ||
      old.risk_level !== r.risk_level ||
      old.advance_check !== r.advance_check ||
      old.evidence.surface_temperature_c.state !== r.evidence.surface_temperature_c.state ||
      old.evidence.surface_wet.state !== r.evidence.surface_wet.state ||
      old.evidence.surface_temperature_c.value !== r.evidence.surface_temperature_c.value ||
      old.evidence.surface_wet.value !== r.evidence.surface_wet.value
    ) {
      changed.push(r.road_id);
    }
    if (old?.surface_forecast && !r.surface_forecast) {
      const stillStored = next.surface_forecasts?.[r.road_id]?.issued_at === old.surface_forecast.issued_at;
      retired.push({
        roadId: r.road_id,
        targetAt: old.surface_forecast.target_at,
        tempC: old.surface_forecast.surface_temperature_c,
        reason: stillStored ? 'late_observation' : 'expired',
        seq,
      });
    }
  });
  return { changed, retired };
}

export function useWatch() {
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [health, setHealth] = useState<Health | null>(null);
  const [workflowMeta, setWorkflowMeta] = useState<WorkflowMeta | null>(null);
  const [miReplay, setMiReplay] = useState<IceWarningReplay | null>(null);
  const [inReplay, setInReplay] = useState<IceWarningReplay | null>(null);
  const [replaySummary] = useState<ReplaySummary | null>(null);
  const [probesReady, setProbesReady] = useState(false);
  const [bootError, setBootError] = useState<string | null>(null);
  const [booting, setBooting] = useState(true);

  const [run, setRun] = useState<Run | null>(null);
  const [savedRunId, setSavedRunId] = useState<string | null>(() => {
    try {
      return localStorage.getItem(LAST_RUN_KEY);
    } catch {
      return null;
    }
  });

  const [tab, setTab] = useState<TabKey>('workspace');
  const [canvasMode, setCanvasMode] = useState<CanvasMode>('map');
  const [selectedRoadId, setSelectedRoadId] = useState<string | null>(null);
  const [hoveredRoadId, setHoveredRoadId] = useState<string | null>(null);
  const [dispatches, setDispatches] = useState<Record<string, DispatchRecord>>({});
  const [pulseSeq, setPulseSeq] = useState(0);
  const [changedRoads, setChangedRoads] = useState<string[]>([]);
  const [retiredForecasts, setRetiredForecasts] = useState<RetiredForecast[]>([]);

  const [busy, setBusy] = useState(false);
  const [autoplay, setAutoplay] = useState(false);
  const [toast, setToast] = useState<ToastItem | null>(null);

  const toastTimer = useRef<number | null>(null);
  const seqRef = useRef(0);

  const notify = useCallback((tone: ToastTone, text: string) => {
    const id = Date.now() + Math.random();
    setToast({ id, tone, text });
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => {
      setToast(cur => (cur?.id === id ? null : cur));
    }, 4000);
  }, []);

  const dismissToast = useCallback(() => setToast(null), []);

  const persistRunId = useCallback((id: string | null) => {
    setSavedRunId(id);
    try {
      if (id) localStorage.setItem(LAST_RUN_KEY, id);
      else localStorage.removeItem(LAST_RUN_KEY);
    } catch {
      /* ignore */
    }
  }, []);

  const bumpPulse = useCallback((prev: Run | null, next: Run) => {
    seqRef.current += 1;
    const seq = seqRef.current;
    setPulseSeq(seq);
    const { changed, retired } = computeDelta(prev, next, seq);
    setChangedRoads(changed);
    if (retired.length) {
      setRetiredForecasts(retired);
      window.setTimeout(() => {
        setRetiredForecasts(cur => cur.filter(item => item.seq !== seq));
      }, 3600);
    }
  }, []);

  const refreshProbes = useCallback(async () => {
    setProbesReady(false);
    const [h, wf, mi, ind] = await Promise.allSettled([
      api.health(),
      api.workflow(),
      api.replayIceWarning('mi'),
      api.replayIceWarning('in'),
    ]);
    if (h.status === 'fulfilled') setHealth(h.value);
    if (wf.status === 'fulfilled') setWorkflowMeta(wf.value);
    setMiReplay(mi.status === 'fulfilled' ? mi.value : null);
    setInReplay(ind.status === 'fulfilled' ? ind.value : null);
    setProbesReady(true);
  }, []);

  const boot = useCallback(async () => {
    setBooting(true);
    setBootError(null);
    try {
      const list = await api.scenarios();
      setScenarios(list);
      const preferred = list.find(s => s.id === DEFAULT_SCENARIO_ID) ?? list[0];
      if (preferred) {
        const next = await api.createRun(preferred.id);
        setRun(next);
        setDispatches({});
        setSelectedRoadId(null);
        persistRunId(next.run_id);
        bumpPulse(null, next);
      }
    } catch (e) {
      setBootError(e instanceof Error ? e.message : '无法连接后端服务');
    } finally {
      setBooting(false);
    }
    await refreshProbes();
  }, [bumpPulse, persistRunId, refreshProbes]);

  useEffect(() => {
    void boot();
  }, [boot]);

  const formatErr = (e: unknown) => (e instanceof ApiError ? e.message : e instanceof Error ? e.message : '操作失败');

  const startScenario = useCallback(
    async (scenarioId: string) => {
      setAutoplay(false);
      setBusy(true);
      try {
        const next = await api.createRun(scenarioId);
        setRun(next);
        setTab('workspace');
        setDispatches({});
        setSelectedRoadId(null);
        persistRunId(next.run_id);
        bumpPulse(null, next);
        const dur = next.evaluation.workflow_trace?.total_duration_ms;
        notify('ok', `已切换至「场景 ${next.scenario.id} · ${next.scenario.title}」${dur != null ? ` (${dur.toFixed(1)}ms)` : ''}`);
      } catch (e) {
        notify('err', formatErr(e));
      } finally {
        setBusy(false);
      }
    },
    [bumpPulse, notify, persistRunId],
  );

  const resumeSavedRun = useCallback(async () => {
    if (!savedRunId) return;
    setBusy(true);
    try {
      const restored = await api.getRun(savedRunId);
      setRun(restored);
      setTab('workspace');
      setDispatches({});
      setSelectedRoadId(null);
      bumpPulse(null, restored);
      notify('info', '已恢复上次值守记录');
    } catch (e) {
      persistRunId(null);
      notify('warn', `无法恢复：${formatErr(e)}`);
    } finally {
      setBusy(false);
    }
  }, [bumpPulse, notify, persistRunId, savedRunId]);

  const runEvaluate = useCallback(
    async (input: EvaluateInput) => {
      if (!run) return null;
      setBusy(true);
      try {
        const next = await api.evaluate(run.run_id, input);
        bumpPulse(run, next);
        setRun(next);
        return next;
      } catch (e) {
        setAutoplay(false);
        notify('err', formatErr(e));
        return null;
      } finally {
        setBusy(false);
      }
    },
    [bumpPulse, notify, run],
  );

  const nextStepInfo = useMemo(() => {
    if (!run) return { step: null, index: -1, skipped: false };
    const idx = run.step_index + 1;
    const step = run.scenario.steps[idx] ?? null;
    if (!step) return { step: null, index: idx, skipped: false };
    const skipped = new Date(step.as_of).getTime() < new Date(run.as_of).getTime();
    return { step, index: idx, skipped };
  }, [run]);

  const nextStep = useCallback(async () => {
    if (!run || !nextStepInfo.step) return;
    if (nextStepInfo.skipped) {
      setAutoplay(false);
      notify('warn', '评估时钟已越过下一剧本时刻；后端禁止时钟倒退，请点击重置。');
      return;
    }
    const s = nextStepInfo.step;
    const next = await runEvaluate({
      as_of: s.as_of,
      observations: s.observations,
      surface_forecasts: s.surface_forecasts ?? [],
      weather: { air_temperature_c: s.weather.air_temperature_c, precipitation_mm_h: s.weather.precipitation_mm_h },
      step_index: nextStepInfo.index,
      mobile_position_index: s.mobile_position_index,
    });
    if (next) {
      const dur = next.evaluation.workflow_trace?.total_duration_ms;
      notify('info', `已推进：${s.title}（${clock(next.as_of)}${dur != null ? ` · ${dur.toFixed(1)}ms` : ''}）`);
    }
  }, [nextStepInfo, notify, run, runEvaluate]);

  const injectObservation = useCallback(
    async (asOf: string, observation: ObservationInput) => {
      if (!run) return false;
      const next = await runEvaluate({ as_of: asOf, observations: [observation] });
      if (next) {
        notify('ok', `已向 ${observation.road_id} 注入模拟观测并完成编排重判`);
        setSelectedRoadId(observation.road_id);
        return true;
      }
      return false;
    },
    [notify, run, runEvaluate],
  );

  const injectForecast = useCallback(
    async (forecast: ForecastInput) => {
      if (!run) return false;
      const next = await runEvaluate({ as_of: run.as_of, surface_forecasts: [forecast] });
      if (next) {
        notify('ok', `已为 ${forecast.road_id} 导入 30 分钟模拟预测`);
        setSelectedRoadId(forecast.road_id);
        return true;
      }
      return false;
    },
    [notify, run, runEvaluate],
  );

  const advanceMinutes = useCallback(
    async (minutes: number) => {
      if (!run) return;
      setAutoplay(false);
      const target = addMinutes(run.as_of, minutes);
      const next = await runEvaluate({ as_of: target });
      if (next) {
        const staleCount = next.assessment.risks.filter(r => r.data_issues.some(i => i.kind === 'stale')).length;
        notify(
          staleCount > 0 ? 'warn' : 'info',
          staleCount > 0
            ? `+${minutes} 分钟：${staleCount} 条路段观测超出 30 分钟有效期，已转为无法判断`
            : `时钟已推进至 ${clock(target)}`,
        );
      }
    },
    [notify, run, runEvaluate],
  );

  const resetScenario = useCallback(async () => {
    if (!run) return;
    await startScenario(run.scenario_id);
  }, [run, startScenario]);

  const submitDispatch = useCallback(
    async (caseId: string, crewLabel: string, note: string) => {
      if (!run) return false;
      const cleanCrew = crewLabel.trim() || '模拟巡查班组';
      setBusy(true);
      try {
        const record = await api.dispatch(run.run_id, caseId, { crew_label: cleanCrew, note: note.trim() || undefined });
        setDispatches(prev => ({ ...prev, [caseId]: record }));
        notify(
          'info',
          record.channel === 'backend'
            ? `已派发至 ${cleanCrew}`
            : `已记为本地模拟派单（${cleanCrew}）· 未触达真实班组`,
        );
        return true;
      } catch (e) {
        notify('err', formatErr(e));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [notify, run],
  );

  const submitReceipt = useCallback(
    async (caseId: string, finding: Finding, notes: string) => {
      if (!run) return false;
      setBusy(true);
      try {
        const next = await api.receipt(run.run_id, caseId, finding, notes);
        setRun(next);
        notify('ok', `现场回执已入库：${FINDING_LABEL[finding]}`);
        return true;
      } catch (e) {
        notify('err', formatErr(e));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [notify, run],
  );

  const createControlCheck = useCallback(
    async (roadId: string) => {
      if (!run) return false;
      setBusy(true);
      try {
        const next = await api.control(run.run_id, roadId, run.evaluation.evaluation_id);
        setRun(next);
        notify('ok', `已为低风险路段 ${roadId} 登记对照核查`);
        return true;
      } catch (e) {
        notify('err', formatErr(e));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [notify, run],
  );

  const exportDataset = useCallback(async () => {
    if (!run) return;
    setBusy(true);
    try {
      const data = await api.dataset(run.run_id);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `road-ice-inspections-${run.scenario_id}-${run.run_id.slice(0, 8)}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      notify('ok', `已导出 ${data.samples.length} 条核查样本（simulated: true）`);
    } catch (e) {
      notify('err', formatErr(e));
    } finally {
      setBusy(false);
    }
  }, [notify, run]);

  useEffect(() => {
    if (!autoplay) return;
    if (!run || !nextStepInfo.step || nextStepInfo.skipped) {
      setAutoplay(false);
      return;
    }
    if (busy) return;
    const id = window.setTimeout(() => {
      void nextStep();
    }, 2800);
    return () => window.clearTimeout(id);
  }, [autoplay, busy, nextStep, nextStepInfo.skipped, nextStepInfo.step, run]);

  return {
    scenarios,
    health,
    workflowMeta,
    miReplay,
    inReplay,
    replaySummary,
    probesReady,
    booting,
    bootError,
    retryBoot: boot,
    run,
    savedRunId,
    tab,
    setTab,
    canvasMode,
    setCanvasMode,
    selectedRoadId,
    setSelectedRoadId,
    hoveredRoadId,
    setHoveredRoadId,
    dispatches,
    pulseSeq,
    changedRoads,
    retiredForecasts,
    busy,
    autoplay,
    setAutoplay,
    toast,
    dismissToast,
    nextStepInfo,
    startScenario,
    resumeSavedRun,
    nextStep,
    injectObservation,
    injectForecast,
    advanceMinutes,
    resetScenario,
    submitDispatch,
    submitReceipt,
    createControlCheck,
    exportDataset,
    refreshProbes,
  };
}
