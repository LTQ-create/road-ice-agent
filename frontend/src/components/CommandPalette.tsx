import { useEffect, useMemo, useRef, useState } from 'react';
import { Search } from 'lucide-react';
import type { Run, Scenario } from '../types';
import { RISK_LABEL } from '../lib/format';

export interface CommandItem {
  id: string;
  group: string;
  title: string;
  subtitle?: string;
  badge?: string;
  badgeTone?: string;
  shortcut?: string;
  keywords: string;
  run: () => void;
}

interface Props {
  open: boolean;
  run: Run | null;
  scenarios: Scenario[];
  hasNextStep: boolean;
  nextStepSkipped: boolean;
  onClose: () => void;
  onSelectRoad: (roadId: string) => void;
  onSelectScenario: (scenarioId: string) => void;
  onCanvasMode: (mode: 'map' | 'workflow') => void;
  onNextStep: () => void;
  onOpenInject: () => void;
  onOpenForecast: () => void;
  onAdvance35: () => void;
  onReset: () => void;
  onTab: (tab: 'workspace' | 'records' | 'system') => void;
  onExport: () => void;
}

export function CommandPalette(props: Props) {
  const { open, run, scenarios, onClose } = props;
  const [query, setQuery] = useState('');
  const [activeIdx, setActiveIdx] = useState(0);
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;
    if (open) {
      setQuery('');
      setActiveIdx(0);
      if (!el.open) el.showModal();
      window.requestAnimationFrame(() => inputRef.current?.focus());
    } else if (el.open) {
      el.close();
    }
  }, [open]);

  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;
    const handleClose = () => {
      el.returnValue = '';
      onClose();
    };
    el.addEventListener('close', handleClose);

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

  const items = useMemo<CommandItem[]>(() => {
    const list: CommandItem[] = [];

    if (run) {
      if (props.hasNextStep && !props.nextStepSkipped) {
        list.push({
          id: 'act-next',
          group: '工作台动作',
          title: '推进下一步剧本',
          subtitle: run.scenario.steps[run.step_index + 1]?.title,
          shortcut: '→',
          keywords: 'next step 下一步 推进',
          run: props.onNextStep,
        });
      }
      list.push(
        {
          id: 'act-map',
          group: '工作台动作',
          title: '切换至路网态势画布',
          shortcut: '1',
          keywords: 'map 路网 地图 态势',
          run: () => props.onCanvasMode('map'),
        },
        {
          id: 'act-wf',
          group: '工作台动作',
          title: '切换至 Agent 编排画布（后端 DAG）',
          shortcut: '2',
          keywords: 'workflow agent dag 编排 节点',
          run: () => props.onCanvasMode('workflow'),
        },
        {
          id: 'act-inject',
          group: '工作台动作',
          title: '注入模拟路面观测（补测）',
          keywords: 'inject observation 注入 观测 补测',
          run: props.onOpenInject,
        },
        {
          id: 'act-forecast',
          group: '工作台动作',
          title: '导入 30 分钟模拟路温预测',
          keywords: 'forecast 预测 冰点',
          run: props.onOpenForecast,
        },
        {
          id: 'act-expire',
          group: '工作台动作',
          title: '时钟推进 +35 分钟（检验 30 分钟时效过期）',
          keywords: 'expire advance 35 过期 时钟 推进',
          run: props.onAdvance35,
        },
        {
          id: 'act-export',
          group: '工作台动作',
          title: '导出核查样本数据集（JSON）',
          keywords: 'export dataset json 导出 样本 台账',
          run: props.onExport,
        },
        {
          id: 'act-reset',
          group: '工作台动作',
          title: '重置当前场景',
          keywords: 'reset 重置',
          run: props.onReset,
        },
      );

      const risksById = Object.fromEntries(run.assessment.risks.map(r => [r.road_id, r]));
      run.roads.features.forEach(f => {
        const p = f.properties;
        const r = risksById[p.road_id];
        list.push({
          id: `road-${p.road_id}`,
          group: '查看路段详情',
          title: `${p.road_id} · ${p.name}`,
          subtitle: p.road_type + (p.priority_site ? ' · 重点路段' : ''),
          badge: r ? RISK_LABEL[r.risk_level] : undefined,
          badgeTone: r?.risk_level,
          keywords: `${p.road_id} ${p.name} ${p.road_type} 路段`,
          run: () => props.onSelectRoad(p.road_id),
        });
      });
    }

    scenarios.forEach(s => {
      list.push({
        id: `sc-${s.id}`,
        group: '切换模拟场景',
        title: `场景 ${s.id} · ${s.title}`,
        subtitle: s.subtitle,
        keywords: `scenario ${s.id} ${s.title} ${s.subtitle} 场景`,
        run: () => props.onSelectScenario(s.id),
      });
    });

    list.push(
      ...(run
        ? [
            {
              id: 'nav-records',
              group: '导航',
              title: '前往「台账与监管」视图',
              keywords: 'ledger oversight 台账 监管 泳道',
              run: () => props.onTab('records'),
            },
          ]
        : []),
      {
        id: 'nav-system',
        group: '导航',
        title: '前往「回放验证」视图',
        keywords: 'system replay agentarts 回放 系统 密歇根 江苏 印第安纳',
        run: () => props.onTab('system'),
      },
    );

    return list;
  }, [props, run, scenarios]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      item =>
        item.title.toLowerCase().includes(q) ||
        (item.subtitle?.toLowerCase().includes(q) ?? false) ||
        item.keywords.toLowerCase().includes(q),
    );
  }, [items, query]);

  useEffect(() => {
    setActiveIdx(0);
  }, [query]);

  const exec = (item: CommandItem | undefined) => {
    if (!item) return;
    onClose();
    item.run();
  };

  return (
    <dialog
      ref={dialogRef}
      className="native-dialog cmd-box"
      aria-label="快捷命令面板"
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      <div className="cmd-input-row">
        <Search size={15} className="muted" aria-hidden="true" />
        <input
          ref={inputRef}
          type="text"
          value={query}
          onChange={e => setQuery(e.target.value)}
          placeholder="搜索路段（R01–R06）、切换场景（A–E）或执行操作…"
          aria-label="搜索命令或路段"
          onKeyDown={e => {
            if (e.key === 'ArrowDown') {
              e.preventDefault();
              setActiveIdx(i => (filtered.length ? (i + 1) % filtered.length : 0));
            } else if (e.key === 'ArrowUp') {
              e.preventDefault();
              setActiveIdx(i => (filtered.length ? (i - 1 + filtered.length) % filtered.length : 0));
            } else if (e.key === 'Enter') {
              e.preventDefault();
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              exec(filtered[activeIdx]);
            }
          }}
        />
        <kbd className="kbd mono">Esc</kbd>
      </div>

      <div className="cmd-list" role="listbox">
        {filtered.length === 0 ? (
          <div className="cmd-empty">没有匹配的命令或路段。</div>
        ) : (
          filtered.map((item, idx) => {
            const showGroup = idx === 0 || filtered[idx - 1].group !== item.group;
            return (
              <div key={item.id}>
                {showGroup && <div className="cmd-group">{item.group}</div>}
                <button
                  type="button"
                  role="option"
                  aria-selected={idx === activeIdx}
                  className={`cmd-item ${idx === activeIdx ? 'is-active' : ''}`}
                  onMouseEnter={() => setActiveIdx(idx)}
                  onClick={() => exec(item)}
                >
                  <div className="cmd-item-main">
                    <span className="cmd-item-title">{item.title}</span>
                    {item.subtitle && <span className="cmd-item-sub">{item.subtitle}</span>}
                  </div>
                  {item.badge && <span className={`pill level-${item.badgeTone ?? 'unknown'}`}>{item.badge}</span>}
                  {item.shortcut && <kbd className="kbd mono">{item.shortcut}</kbd>}
                </button>
              </div>
            );
          })
        )}
      </div>

      <div className="cmd-foot mono">
        <span>↑↓ 选择</span>
        <span>↵ 执行</span>
        <span>1/2 切画布</span>
        <span>→ 下一步</span>
        <span>Esc 关闭</span>
      </div>
    </dialog>
  );
}
