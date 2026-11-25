import { useEffect, useState } from 'react';
import { AlertTriangle, RotateCcw } from 'lucide-react';
import { CommandPalette } from './components/CommandPalette';
import { Toast } from './components/Toast';
import { HonestyFooter, TopBar } from './components/TopBar';
import { useWatch } from './lib/useWatch';
import { LabView } from './views/LabView';
import { RecordsView } from './views/RecordsView';
import { WatchView } from './views/WatchView';

function isEditableTarget(target: EventTarget | null) {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
}

export function App() {
  const w = useWatch();
  const isWorkspace = Boolean(w.run) && w.tab === 'workspace';

  const [paletteOpen, setPaletteOpen] = useState(false);
  const [showInject, setShowInject] = useState(false);
  const [injectRoad, setInjectRoad] = useState<string | null>(null);
  const [showForecast, setShowForecast] = useState(false);

  const openInjectFor = (roadId?: string) => {
    if (!w.run) return;
    w.setTab('workspace');
    setInjectRoad(roadId ?? w.selectedRoadId ?? w.run.scenario.target_road_id);
    setShowInject(true);
  };

  const openForecastModal = () => {
    if (!w.run) return;
    w.setTab('workspace');
    setShowForecast(true);
  };

  const jumpToRoad = (roadId: string) => {
    w.setCanvasMode('map');
    w.setSelectedRoadId(roadId);
    w.setTab('workspace');
  };

  /* 全局快捷键：Cmd/Ctrl + K、→、1/2、Esc（模态由原生 <dialog> 接管 Esc，此处仅处理非模态抽屉与导航） */
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setPaletteOpen(v => !v);
        return;
      }

      if (e.key === 'Escape' && !paletteOpen && !showInject && !showForecast && w.selectedRoadId) {
        e.preventDefault();
        w.setSelectedRoadId(null);
        return;
      }

      if (paletteOpen || showInject || showForecast || isEditableTarget(e.target)) return;
      if (!isWorkspace || !w.run) return;

      if (e.key === '1' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        w.setCanvasMode('map');
      } else if (e.key === '2' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        w.setSelectedRoadId(null);
        w.setCanvasMode('workflow');
      } else if (e.key === 'ArrowRight' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        if (!w.busy && w.nextStepInfo.step && !w.nextStepInfo.skipped) {
          e.preventDefault();
          void w.nextStep();
        }
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isWorkspace, paletteOpen, showForecast, showInject, w]);

  return (
    <div className={`app-shell ${isWorkspace ? 'is-workspace' : ''}`}>
      <TopBar
        run={w.run}
        scenarios={w.scenarios}
        health={w.health}
        tab={w.tab}
        busy={w.busy}
        onTab={w.setTab}
        onSelectScenario={w.startScenario}
        onOpenPalette={() => setPaletteOpen(true)}
      />

      {w.tab === 'system' ? (
        <LabView
          health={w.health}
          workflowMeta={w.workflowMeta}
          miReplay={w.miReplay}
          inReplay={w.inReplay}
          replaySummary={w.replaySummary}
          probesReady={w.probesReady}
          onRefresh={w.refreshProbes}
        />
      ) : w.booting && !w.run ? (
        <main className="boot-stage" aria-busy="true" aria-label="正在加载工作台">
          <div className="boot-skeleton">
            <div className="sk-sidebar">
              <div className="sk-bar w80" />
              <div className="sk-bar w100" />
              <div className="sk-bar w60" />
              <div className="sk-bar w100" />
            </div>
            <div className="sk-canvas">
              <div className="sk-pulse" />
              <span className="muted mono">正在初始化场景 B 模拟工作台…</span>
            </div>
          </div>
        </main>
      ) : !w.run ? (
        <main className="boot-stage">
          <div className="boot-err">
            <AlertTriangle size={20} />
            <div>
              <strong>无法连接后端服务</strong>
              <p>{w.bootError ?? '后端未返回有效运行态'}（请确认 127.0.0.1:8000 已启动）</p>
            </div>
            <button type="button" className="btn-outline sm" onClick={() => void w.retryBoot()}>
              <RotateCcw size={13} />
              重试连接
            </button>
          </div>
        </main>
      ) : w.tab === 'workspace' ? (
        <WatchView
          run={w.run}
          dispatches={w.dispatches}
          canvasMode={w.canvasMode}
          selectedRoadId={w.selectedRoadId}
          hoveredRoadId={w.hoveredRoadId}
          changedRoads={w.changedRoads}
          retiredForecasts={w.retiredForecasts}
          pulseSeq={w.pulseSeq}
          busy={w.busy}
          autoplay={w.autoplay}
          hasNextStep={Boolean(w.nextStepInfo.step)}
          nextStepSkipped={w.nextStepInfo.skipped}
          nextStepTitle={w.nextStepInfo.step?.title}
          showInject={showInject}
          injectRoad={injectRoad}
          showForecast={showForecast}
          onCanvasMode={w.setCanvasMode}
          onSelectRoad={w.setSelectedRoadId}
          onHoverRoad={w.setHoveredRoadId}
          onNextStep={w.nextStep}
          onToggleAutoplay={() => w.setAutoplay(v => !v)}
          onOpenInject={openInjectFor}
          onCloseInject={() => setShowInject(false)}
          onOpenForecast={openForecastModal}
          onCloseForecast={() => setShowForecast(false)}
          onInjectObservation={w.injectObservation}
          onInjectForecast={w.injectForecast}
          onAdvance={w.advanceMinutes}
          onReset={w.resetScenario}
          onDispatch={w.submitDispatch}
          onReceipt={w.submitReceipt}
          onControlCheck={w.createControlCheck}
        />
      ) : (
        <RecordsView
          run={w.run}
          dispatches={w.dispatches}
          busy={w.busy}
          onReceipt={w.submitReceipt}
          onExport={w.exportDataset}
          onJumpRoad={jumpToRoad}
        />
      )}

      <CommandPalette
        open={paletteOpen}
        run={w.run}
        scenarios={w.scenarios}
        hasNextStep={Boolean(w.nextStepInfo.step)}
        nextStepSkipped={w.nextStepInfo.skipped}
        onClose={() => setPaletteOpen(false)}
        onSelectRoad={jumpToRoad}
        onSelectScenario={w.startScenario}
        onCanvasMode={mode => {
          w.setTab('workspace');
          if (mode === 'workflow') w.setSelectedRoadId(null);
          w.setCanvasMode(mode);
        }}
        onNextStep={w.nextStep}
        onOpenInject={() => openInjectFor()}
        onOpenForecast={openForecastModal}
        onAdvance35={() => w.advanceMinutes(35)}
        onReset={w.resetScenario}
        onTab={w.setTab}
        onExport={w.exportDataset}
      />

      <HonestyFooter run={w.run} health={w.health} />
      <Toast item={w.toast} onClose={w.dismissToast} />
    </div>
  );
}

export default App;
