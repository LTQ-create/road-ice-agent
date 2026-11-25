import { Clock, Pause, Play, Plus, RotateCcw, SkipForward, TrendingDown } from 'lucide-react';
import type { Run } from '../types';
import { clock } from '../lib/format';

interface Props {
  run: Run;
  busy: boolean;
  autoplay: boolean;
  hasNextStep: boolean;
  nextStepSkipped: boolean;
  nextStepTitle?: string;
  onNextStep: () => void;
  onToggleAutoplay: () => void;
  onOpenInject: () => void;
  onOpenForecast: () => void;
  onAdvance: (minutes: number) => void;
  onReset: () => void;
}

export function CommandDock({
  run,
  busy,
  autoplay,
  hasNextStep,
  nextStepSkipped,
  nextStepTitle,
  onNextStep,
  onToggleAutoplay,
  onOpenInject,
  onOpenForecast,
  onAdvance,
  onReset,
}: Props) {
  const curMs = new Date(run.as_of).getTime();

  return (
    <div className="floating-dock" role="toolbar" aria-label="值守推演与干预操作栏">
      <div className="fd-steps" aria-label="剧本步骤">
        {run.scenario.steps.map((step, i) => {
          const cur = i === run.step_index;
          const done = i < run.step_index;
          const skipped = i > run.step_index && new Date(step.as_of).getTime() < curMs;
          return (
            <span
              key={i}
              className={`fd-dot ${cur ? 'cur' : ''} ${done ? 'done' : ''} ${skipped ? 'skipped' : ''}`}
              title={`${i + 1}. ${step.title} (${clock(step.as_of)})${skipped ? ' · 已越过' : ''}`}
            >
              {i + 1}
            </span>
          );
        })}
      </div>

      <span className="fd-sep" aria-hidden="true" />

      <button
        type="button"
        className="fd-btn primary"
        disabled={busy || !hasNextStep || nextStepSkipped}
        onClick={onNextStep}
        title={!hasNextStep ? '已完成剧本' : nextStepSkipped ? '时钟已越过，请重置' : `执行：${nextStepTitle}`}
      >
        <SkipForward size={13} />
        {hasNextStep ? (nextStepSkipped ? '已越过' : '下一步') : '已完成'}
      </button>

      <button
        type="button"
        className={`fd-btn ${autoplay ? 'is-on' : ''}`}
        disabled={busy || !hasNextStep || nextStepSkipped}
        onClick={onToggleAutoplay}
        title="每 2.8 秒自动推进"
      >
        {autoplay ? <Pause size={12} /> : <Play size={12} />}
        {autoplay ? '暂停' : '自动'}
      </button>

      <span className="fd-sep" aria-hidden="true" />

      <button type="button" className="fd-btn" disabled={busy} onClick={onOpenInject}>
        <Plus size={13} />
        补测
      </button>
      <button type="button" className="fd-btn" disabled={busy} onClick={onOpenForecast}>
        <TrendingDown size={13} />
        预测
      </button>
      <button
        type="button"
        className="fd-btn warn mono"
        disabled={busy}
        onClick={() => onAdvance(35)}
        title="推进模拟时钟 +35 分钟，检验 30 分钟观测时效过期"
      >
        <Clock size={13} />
        +35m 过期
      </button>

      <button type="button" className="fd-icon" disabled={busy} onClick={onReset} title="重置当前场景" aria-label="重置当前场景">
        <RotateCcw size={14} />
      </button>
    </div>
  );
}
