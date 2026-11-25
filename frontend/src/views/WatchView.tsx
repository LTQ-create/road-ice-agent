import { useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Eye, Workflow } from 'lucide-react';
import type { DispatchRecord, Finding, ForecastInput, ObservationInput, Run } from '../types';
import type { CanvasMode, RetiredForecast } from '../lib/useWatch';
import { ActionQueue } from '../components/ActionQueue';
import { CommandDock } from '../components/CommandDock';
import { InjectForecastDialog, InjectObservationDialog } from '../components/Dialogs';
import { MapStage } from '../components/MapStage';
import { RoadInspector } from '../components/RoadInspector';
import { WorkflowCanvas } from '../components/WorkflowCanvas';

interface Props {
  run: Run;
  dispatches: Record<string, DispatchRecord>;
  canvasMode: CanvasMode;
  selectedRoadId: string | null;
  hoveredRoadId: string | null;
  changedRoads: string[];
  retiredForecasts: RetiredForecast[];
  pulseSeq: number;
  busy: boolean;
  autoplay: boolean;
  hasNextStep: boolean;
  nextStepSkipped: boolean;
  nextStepTitle?: string;
  showInject: boolean;
  injectRoad: string | null;
  showForecast: boolean;
  onCanvasMode: (mode: CanvasMode) => void;
  onSelectRoad: (roadId: string | null) => void;
  onHoverRoad: (roadId: string | null) => void;
  onNextStep: () => void;
  onToggleAutoplay: () => void;
  onOpenInject: (roadId?: string) => void;
  onCloseInject: () => void;
  onOpenForecast: () => void;
  onCloseForecast: () => void;
  onInjectObservation: (asOf: string, obs: ObservationInput) => Promise<boolean>;
  onInjectForecast: (fc: ForecastInput) => Promise<boolean>;
  onAdvance: (minutes: number) => void;
  onReset: () => void;
  onDispatch: (caseId: string, crewLabel: string, note: string) => Promise<boolean>;
  onReceipt: (caseId: string, finding: Finding, notes: string) => Promise<boolean>;
  onControlCheck: (roadId: string) => Promise<boolean>;
}

export function WatchView(props: Props) {
  const { run, canvasMode, selectedRoadId, onSelectRoad, onCanvasMode } = props;
  const [inspectorFocus, setInspectorFocus] = useState<'dispatch' | 'receipt' | null>(null);
  const hasInspector = canvasMode === 'map' && Boolean(selectedRoadId);

  return (
    <main className="workspace">
      <ActionQueue
        run={run}
        dispatches={props.dispatches}
        selectedRoadId={selectedRoadId}
        hoveredRoadId={props.hoveredRoadId}
        busy={props.busy}
        onSelectRoad={id => {
          setInspectorFocus(null);
          onCanvasMode('map');
          onSelectRoad(id);
        }}
        onHoverRoad={props.onHoverRoad}
        onQuickDispatch={id => {
          setInspectorFocus('dispatch');
          onCanvasMode('map');
          onSelectRoad(id);
        }}
        onQuickReceipt={id => {
          setInspectorFocus('receipt');
          onCanvasMode('map');
          onSelectRoad(id);
        }}
        onOpenWorkflow={() => {
          onSelectRoad(null);
          onCanvasMode('workflow');
        }}
      />

      <div className={`canvas-area ${hasInspector ? 'has-inspector' : ''}`}>
        {/* 浮层 1/2：顶部居中双画布切换胶囊（layoutId 共享滑块） */}
        <div className="mode-switch" role="tablist" aria-label="主画布视图切换">
          <button
            type="button"
            role="tab"
            aria-selected={canvasMode === 'map'}
            className={`ms-btn ${canvasMode === 'map' ? 'active' : ''}`}
            onClick={() => onCanvasMode('map')}
          >
            {canvasMode === 'map' && (
              <motion.span
                layoutId="canvas-mode-pill"
                className="ms-bg"
                transition={{ type: 'spring', stiffness: 460, damping: 34 }}
              />
            )}
            <span className="ms-inner">
              <Eye size={14} />
              路网态势
              <kbd className="ms-kbd mono">1</kbd>
            </span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={canvasMode === 'workflow'}
            className={`ms-btn ${canvasMode === 'workflow' ? 'active' : ''}`}
            onClick={() => {
              onSelectRoad(null);
              onCanvasMode('workflow');
            }}
          >
            {canvasMode === 'workflow' && (
              <motion.span
                layoutId="canvas-mode-pill"
                className="ms-bg"
                transition={{ type: 'spring', stiffness: 460, damping: 34 }}
              />
            )}
            <span className="ms-inner">
              <Workflow size={14} />
              Agent 编排
              {run.evaluation.workflow_trace && (
                <span className="ms-ms mono">{run.evaluation.workflow_trace.total_duration_ms.toFixed(1)}ms</span>
              )}
              <kbd className="ms-kbd mono">2</kbd>
            </span>
          </button>
        </div>

        {/* 主画布过渡：AnimatePresence mode="wait" */}
        <AnimatePresence mode="wait" initial={false}>
          {canvasMode === 'map' ? (
            <motion.div
              key="canvas-map"
              className="canvas-pane"
              initial={{ opacity: 0, scale: 0.99 }}
              animate={{ opacity: 1, scale: 1 }}
              exit={{ opacity: 0, scale: 0.99 }}
              transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
            >
              <MapStage
                run={run}
                selectedRoadId={selectedRoadId}
                hoveredRoadId={props.hoveredRoadId}
                changedRoads={props.changedRoads}
                retiredForecasts={props.retiredForecasts}
                pulseSeq={props.pulseSeq}
                onSelectRoad={id => {
                  setInspectorFocus(null);
                  onSelectRoad(id);
                }}
                onHoverRoad={props.onHoverRoad}
              />
            </motion.div>
          ) : (
            <motion.div
              key="canvas-workflow"
              className="canvas-pane"
              initial={{ opacity: 0, scale: 0.99 }}
              animate={{ opacity: 1, scale: 1 }}
              exit={{ opacity: 0, scale: 0.99 }}
              transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
            >
              <WorkflowCanvas run={run} pulseSeq={props.pulseSeq} />
            </motion.div>
          )}
        </AnimatePresence>

        {/* 右侧弹簧滑入详情抽屉 */}
        <AnimatePresence>
          {hasInspector && selectedRoadId && (
            <RoadInspector
              key="road-inspector"
              run={run}
              roadId={selectedRoadId}
              dispatches={props.dispatches}
              busy={props.busy}
              initialFocus={inspectorFocus}
              onClose={() => onSelectRoad(null)}
              onOpenInject={id => props.onOpenInject(id)}
              onDispatch={props.onDispatch}
              onReceipt={props.onReceipt}
              onControlCheck={props.onControlCheck}
            />
          )}
        </AnimatePresence>

        {/* 浮层 2/2：底部居中精简指挥胶囊 */}
        <CommandDock
          run={run}
          busy={props.busy}
          autoplay={props.autoplay}
          hasNextStep={props.hasNextStep}
          nextStepSkipped={props.nextStepSkipped}
          nextStepTitle={props.nextStepTitle}
          onNextStep={props.onNextStep}
          onToggleAutoplay={props.onToggleAutoplay}
          onOpenInject={() => props.onOpenInject()}
          onOpenForecast={props.onOpenForecast}
          onAdvance={props.onAdvance}
          onReset={props.onReset}
        />
      </div>

      <InjectObservationDialog
        open={props.showInject}
        run={run}
        defaultRoadId={props.injectRoad}
        busy={props.busy}
        onClose={props.onCloseInject}
        onSubmit={props.onInjectObservation}
      />

      <InjectForecastDialog
        open={props.showForecast}
        run={run}
        defaultRoadId={selectedRoadId ?? run.scenario.target_road_id}
        busy={props.busy}
        onClose={props.onCloseForecast}
        onSubmit={props.onInjectForecast}
      />
    </main>
  );
}
