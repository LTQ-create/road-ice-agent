import { useEffect, useRef, useState } from 'react';
import { Plus, TrendingDown, X } from 'lucide-react';
import type { ForecastInput, ObservationInput, Run, SourceKind } from '../types';
import { addMinutes, clock } from '../lib/format';

/** 原生 <dialog> 模态管理 + 不支持 closedby="any" 时的点击外部轻关降级 */
function useNativeModal(open: boolean, onClose: () => void) {
  const ref = useRef<HTMLDialogElement | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (open && !el.open) {
      el.showModal();
    } else if (!open && el.open) {
      el.close();
    }
  }, [open]);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const handleClose = () => {
      el.returnValue = '';
      onClose();
    };
    el.addEventListener('close', handleClose);

    /* Fallback for browsers without closedby="any" (e.g. Safari) */
    const hasClosedBy = 'closedBy' in HTMLDialogElement.prototype;
    let pressedOutside = false;
    const isOutside = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const onPointerDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const onPointerUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e)) el.close();
    };
    if (!hasClosedBy) {
      el.addEventListener('pointerdown', onPointerDown);
      el.addEventListener('pointerup', onPointerUp);
    }

    return () => {
      el.removeEventListener('close', handleClose);
      if (!hasClosedBy) {
        el.removeEventListener('pointerdown', onPointerDown);
        el.removeEventListener('pointerup', onPointerUp);
      }
    };
  }, [onClose]);

  return ref;
}

export function InjectObservationDialog({
  open,
  run,
  defaultRoadId,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  run: Run;
  defaultRoadId?: string | null;
  busy: boolean;
  onClose: () => void;
  onSubmit: (asOf: string, obs: ObservationInput) => Promise<boolean>;
}) {
  const dialogRef = useNativeModal(open, onClose);
  const [roadId, setRoadId] = useState(defaultRoadId || run.scenario.target_road_id || 'R03');
  const [sourceKind, setSourceKind] = useState<SourceKind>('mobile');
  const [sourceLabel, setSourceLabel] = useState('模拟巡检车 M01');
  const [tempStr, setTempStr] = useState('-0.8');
  const [wetMode, setWetMode] = useState<'wet' | 'dry' | 'none'>('wet');
  const [stepClock, setStepClock] = useState<0 | 5>(0);
  const [observedAgoMin, setObservedAgoMin] = useState(0);
  const [delayMin, setDelayMin] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (defaultRoadId) setRoadId(defaultRoadId);
    if (open) setError(null);
  }, [defaultRoadId, open]);

  const handleKindChange = (kind: SourceKind) => {
    setSourceKind(kind);
    if (kind === 'mobile') setSourceLabel('模拟巡检车 M01');
    else if (kind === 'fixed') setSourceLabel(`模拟固定站 ${roadId}`);
    else setSourceLabel('模拟现场人工记录');
  };

  const applyPreset = (preset: 'ice' | 'dry' | 'temp_only' | 'late') => {
    setError(null);
    if (preset === 'ice') {
      setSourceKind('mobile');
      setSourceLabel('模拟巡检车 M01');
      setTempStr('-0.8');
      setWetMode('wet');
      setStepClock(0);
      setObservedAgoMin(0);
      setDelayMin(0);
    } else if (preset === 'dry') {
      setSourceKind('manual');
      setSourceLabel('模拟人工复核');
      setTempStr('1.2');
      setWetMode('dry');
      setStepClock(0);
      setObservedAgoMin(0);
      setDelayMin(0);
    } else if (preset === 'temp_only') {
      setSourceKind('mobile');
      setSourceLabel('模拟移动红外测温');
      setTempStr('-1.5');
      setWetMode('none');
      setStepClock(0);
      setObservedAgoMin(0);
      setDelayMin(0);
    } else {
      setSourceKind('mobile');
      setSourceLabel('模拟迟到移动测温');
      setTempStr('0.5');
      setWetMode('none');
      setStepClock(5);
      setObservedAgoMin(4);
      setDelayMin(4);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const parsedTemp = tempStr.trim() === '' ? null : Number(tempStr);
    if (parsedTemp !== null && Number.isNaN(parsedTemp)) {
      setError('路面温度请输入合法数字，或留空表示未测路温。');
      return;
    }
    const surfaceWet = wetMode === 'none' ? null : wetMode === 'wet';
    if (parsedTemp === null && surfaceWet === null) {
      setError('至少提供一项路面观测（路温或干湿）；轨迹经过不等于有效观测。');
      return;
    }
    if (observedAgoMin < 0 || delayMin < 0) {
      setError('采集提前分钟数与上传延迟不能为负数。');
      return;
    }
    if (delayMin > observedAgoMin) {
      setError('送达时刻不能晚于评估时刻（请保证上传延迟 ≤ 采集早于评估的分钟数）。');
      return;
    }
    const asOf = stepClock === 0 ? run.as_of : addMinutes(run.as_of, stepClock);
    const observedAt = addMinutes(asOf, -observedAgoMin);
    const receivedAt = delayMin > 0 ? addMinutes(observedAt, delayMin) : undefined;

    const ok = await onSubmit(asOf, {
      road_id: roadId,
      observed_at: observedAt,
      ...(receivedAt ? { received_at: receivedAt } : {}),
      surface_temperature_c: parsedTemp,
      surface_wet: surfaceWet,
      source_kind: sourceKind,
      source_label: sourceLabel.trim() || '模拟人工观测',
    });
    if (ok) onClose();
  };

  return (
    <dialog
      ref={dialogRef}
      className="native-dialog modal-card"
      aria-labelledby="inject-title"
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      <div className="modal-head">
        <div>
          <h1 id="inject-title" className="modal-title">
            注入模拟路面观测
          </h1>
          <p>所有输入均标记 simulated: true，立即触发规则引擎 v{run.assessment.rule_version} 重判。</p>
        </div>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭弹窗">
          <X size={16} />
        </button>
      </div>

      <div className="preset-bar">
        <span>快捷样例：</span>
        <button type="button" className="preset-chip" onClick={() => applyPreset('ice')}>
          零下湿润（高风险）
        </button>
        <button type="button" className="preset-chip" onClick={() => applyPreset('temp_only')}>
          仅零下路温（P1 补干湿）
        </button>
        <button type="button" className="preset-chip" onClick={() => applyPreset('dry')}>
          干燥 1.2°C（低风险）
        </button>
        <button type="button" className="preset-chip" onClick={() => applyPreset('late')}>
          迟到 4 分钟测温
        </button>
      </div>

      <form className="modal-form" onSubmit={handleSubmit}>
        <div className="form-row-2">
          <label>
            <span>目标路段</span>
            <select value={roadId} onChange={e => setRoadId(e.target.value)} autoFocus>
              {run.roads.features.map(f => (
                <option key={f.properties.road_id} value={f.properties.road_id}>
                  {f.properties.road_id} · {f.properties.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span>观测来源类型</span>
            <select value={sourceKind} onChange={e => handleKindChange(e.target.value as SourceKind)}>
              <option value="mobile">移动补测（巡检车）</option>
              <option value="fixed">固定观测点</option>
              <option value="manual">现场人工记录</option>
            </select>
          </label>
        </div>

        <label>
          <span>来源标签</span>
          <input
            type="text"
            value={sourceLabel}
            onChange={e => setSourceLabel(e.target.value)}
            maxLength={120}
            required
          />
        </label>

        <div className="form-row-2">
          <label>
            <span>路面温度 °C（可留空）</span>
            <input
              type="number"
              step="0.1"
              value={tempStr}
              onChange={e => setTempStr(e.target.value)}
              placeholder="留空表示未测路温"
            />
          </label>
          <label>
            <span>路面干湿状态</span>
            <select value={wetMode} onChange={e => setWetMode(e.target.value as 'wet' | 'dry' | 'none')}>
              <option value="wet">湿润</option>
              <option value="dry">干燥</option>
              <option value="none">未测（留空）</option>
            </select>
          </label>
        </div>

        <div className="form-row-3">
          <label>
            <span>评估时刻</span>
            <select value={stepClock} onChange={e => setStepClock(Number(e.target.value) as 0 | 5)}>
              <option value={0}>当前 {clock(run.as_of)}</option>
              <option value={5}>+5 分钟 {clock(addMinutes(run.as_of, 5))}</option>
            </select>
          </label>
          <label>
            <span>采集早于评估（分）</span>
            <input
              type="number"
              min={0}
              max={60}
              value={observedAgoMin}
              onChange={e => setObservedAgoMin(Number(e.target.value))}
            />
          </label>
          <label>
            <span>上传延迟（分）</span>
            <input
              type="number"
              min={0}
              max={60}
              value={delayMin}
              onChange={e => setDelayMin(Number(e.target.value))}
            />
          </label>
        </div>

        {error && <div className="form-error">{error}</div>}

        <div className="modal-foot">
          <button type="button" className="btn-ghost" onClick={onClose}>
            取消
          </button>
          <button type="submit" className="btn-primary" disabled={busy}>
            <Plus size={14} />
            注入并触发 Agent 重判
          </button>
        </div>
      </form>
    </dialog>
  );
}

export function InjectForecastDialog({
  open,
  run,
  defaultRoadId,
  busy,
  onClose,
  onSubmit,
}: {
  open: boolean;
  run: Run;
  defaultRoadId?: string | null;
  busy: boolean;
  onClose: () => void;
  onSubmit: (forecast: ForecastInput) => Promise<boolean>;
}) {
  const dialogRef = useNativeModal(open, onClose);
  const [roadId, setRoadId] = useState(defaultRoadId || run.scenario.target_road_id || 'R03');
  const [tempStr, setTempStr] = useState('-0.3');
  const [modelId, setModelId] = useState('模拟 30 分钟路温预测');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (defaultRoadId) setRoadId(defaultRoadId);
    if (open) setError(null);
  }, [defaultRoadId, open]);

  const issuedAt = run.as_of;
  const targetAt = addMinutes(issuedAt, 30);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const val = Number(tempStr);
    if (tempStr.trim() === '' || Number.isNaN(val)) {
      setError('请输入有效的预测路面温度数值。');
      return;
    }
    const ok = await onSubmit({
      road_id: roadId,
      issued_at: issuedAt,
      target_at: targetAt,
      surface_temperature_c: val,
      model_id: modelId.trim() || '模拟路温预测',
    });
    if (ok) onClose();
  };

  return (
    <dialog
      ref={dialogRef}
      className="native-dialog modal-card"
      aria-labelledby="fc-title"
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      <div className="modal-head">
        <div>
          <h1 id="fc-title" className="modal-title">
            导入 30 分钟模拟路温预测
          </h1>
          <p>预测与实测分离：仅当实测湿润且 &gt; 0°C、预测 ≤ 0°C 时触发提前核查，不改判实测风险等级。</p>
        </div>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭弹窗">
          <X size={16} />
        </button>
      </div>

      <form className="modal-form" onSubmit={handleSubmit}>
        <div className="form-row-2">
          <label>
            <span>目标路段</span>
            <select value={roadId} onChange={e => setRoadId(e.target.value)} autoFocus>
              {run.roads.features.map(f => (
                <option key={f.properties.road_id} value={f.properties.road_id}>
                  {f.properties.road_id} · {f.properties.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span>T+30 预测路温（°C）</span>
            <input type="number" step="0.1" value={tempStr} onChange={e => setTempStr(e.target.value)} required />
          </label>
        </div>

        <label>
          <span>预测来源标识</span>
          <input type="text" value={modelId} onChange={e => setModelId(e.target.value)} maxLength={120} required />
        </label>

        <div className="info-strip mono">
          发报时刻 {clock(issuedAt)} → 目标时刻 {clock(targetAt)}（固定 30 分钟时效）
        </div>

        {error && <div className="form-error">{error}</div>}

        <div className="modal-foot">
          <button type="button" className="btn-ghost" onClick={onClose}>
            取消
          </button>
          <button type="submit" className="btn-primary" disabled={busy}>
            <TrendingDown size={14} />
            导入预测并重判
          </button>
        </div>
      </form>
    </dialog>
  );
}
