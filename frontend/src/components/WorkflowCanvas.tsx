import { useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { motion } from 'motion/react';
import { Check, Copy, Lock } from 'lucide-react';
import type { Run, WorkflowTrace } from '../types';
import { clock, shortId } from '../lib/format';

interface Props {
  run: Run;
  pulseSeq: number;
}

const CANVAS_W = 1060;
const CANVAS_H = 280;
const POS: Record<string, { x: number; y: number }> = {
  start: { x: 12, y: 96 },
  risk_node: { x: 294, y: 96 },
  explanation: { x: 598, y: 18 },
  reconcile: { x: 598, y: 174 },
  end_node: { x: 880, y: 96 },
};

/* 拓扑顺序阶段：start(0) → risk_node(1) → explanation ∥ reconcile(2) → end_node(3) */
const TOPO_STAGE: Record<string, number> = {
  start: 0,
  risk_node: 1,
  explanation: 2,
  reconcile: 2,
  end_node: 3,
};

const NODE_W = 168;
const NODE_H = 86;

function bezierGeometry(fromId: string, toId: string) {
  const a = POS[fromId];
  const b = POS[toId];
  if (!a || !b) return { d: '', mx: 0, my: 0 };
  const x1 = a.x + NODE_W;
  const y1 = a.y + NODE_H / 2;
  const x2 = b.x;
  const y2 = b.y + NODE_H / 2;
  const cx = (x1 + x2) / 2;
  return {
    d: `M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`,
    mx: (x1 + x2) / 2,
    my: (y1 + y2) / 2,
  };
}

/** 纯前端轻量 JSON 语法高亮渲染（零第三方依赖） */
function JsonSyntax({ data }: { data: unknown }) {
  const text = useMemo(() => JSON.stringify(data, null, 2), [data]);
  const tokens = useMemo(() => {
    const out: ReactNode[] = [];
    const regex = /("(?:\\u[a-fA-F0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g;
    let last = 0;
    let match: RegExpExecArray | null;
    let k = 0;
    while ((match = regex.exec(text)) !== null) {
      if (match.index > last) out.push(text.slice(last, match.index));
      const raw = match[0];
      let cls = 'jn-num';
      if (raw.startsWith('"')) {
        cls = raw.endsWith(':') ? 'jn-key' : 'jn-str';
      } else if (raw === 'true' || raw === 'false') {
        cls = 'jn-bool';
      } else if (raw === 'null') {
        cls = 'jn-null';
      }
      out.push(
        <span key={k++} className={cls}>
          {raw}
        </span>,
      );
      last = match.index + raw.length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }, [text]);

  return <pre className="wfi-json mono">{tokens}</pre>;
}

function CopyBtn({ data, label }: { data: unknown; label: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    const text = JSON.stringify(data, null, 2);
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      /* ignore */
    }
  };

  return (
    <button
      type="button"
      className={`copy-btn ${copied ? 'is-copied' : ''}`}
      onClick={handleCopy}
      title={`复制 ${label} JSON`}
    >
      {copied ? <Check size={11} /> : <Copy size={11} />}
      {copied ? '已复制' : '复制'}
    </button>
  );
}

export function WorkflowCanvas({ run, pulseSeq }: Props) {
  const runs: WorkflowTrace[] = useMemo(() => {
    const list = run.workflow_runs?.length ? run.workflow_runs : run.evaluation.workflow_trace ? [run.evaluation.workflow_trace] : [];
    return list.toReversed();
  }, [run.evaluation.workflow_trace, run.workflow_runs]);

  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const activeTrace = runs.find(r => r.evaluation_id === selectedRunId) ?? runs[0];
  const [selectedNodeId, setSelectedNodeId] = useState<string>('risk_node');

  useEffect(() => {
    setSelectedRunId(null);
  }, [run.evaluation.evaluation_id]);

  if (!activeTrace) {
    return (
      <div className="wf-empty">
        <p>当前评估未包含后端编排轨迹，请重启后端服务或触发一次新评估。</p>
      </div>
    );
  }

  const activeNode = activeTrace.nodes.find(n => n.id === selectedNodeId) ?? activeTrace.nodes[0];
  const sumDuration = Math.max(
    activeTrace.total_duration_ms,
    activeTrace.nodes.reduce((acc, n) => acc + n.duration_ms, 0),
    0.01,
  );
  const animKey = `${activeTrace.evaluation_id}-${pulseSeq}`;

  return (
    <section className="wf-stage" aria-label="Agent 后端执行编排画布">
      {/* 顶部精简信息条 */}
      <div className="wf-topbar">
        <div className="wf-meta">
          <span className="wf-badge mono">{activeTrace.workflow_version}</span>
          <span className={`wf-status ${activeTrace.execution_mode === 'agentarts' ? 'cloud' : 'local'}`}>
            <i aria-hidden="true" />
            {activeTrace.execution_mode === 'agentarts'
              ? 'AgentArts 云端执行'
              : `本地同源执行 · AgentArts ${activeTrace.deployment_status}`}
          </span>
          <span className="wf-dur mono">后端实测 {activeTrace.total_duration_ms.toFixed(2)} ms</span>
        </div>

        <div className="wf-run-picker">
          <span>执行记录</span>
          <select
            value={activeTrace.evaluation_id}
            onChange={e => setSelectedRunId(e.target.value)}
            aria-label="选择历史执行轮次"
          >
            {runs.map((r, i) => (
              <option key={r.evaluation_id} value={r.evaluation_id}>
                #{runs.length - i} · {clock(r.as_of)} · {r.trigger} ({r.total_duration_ms.toFixed(1)}ms)
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* 中央可视化 DAG 画布：每次触发按拓扑顺序流光点亮 */}
      <div className="wf-canvas-box" key={animKey}>
        <div className="wf-graph-inner">
          <svg
            className="wf-edges"
            viewBox={`0 0 ${CANVAS_W} ${CANVAS_H}`}
            preserveAspectRatio="xMidYMid meet"
            aria-hidden="true"
          >
            {activeTrace.edges.map(edge => {
              const { d, mx, my } = bezierGeometry(edge.from, edge.to);
              const lit = edge.from === selectedNodeId || edge.to === selectedNodeId;
              const pillW = Math.max(54, edge.label.length * 5.8 + 14);
              const stage = TOPO_STAGE[edge.from] ?? 0;
              return (
                <g key={`${edge.from}-${edge.to}`}>
                  <path d={d} className={`wf-edge-line ${lit ? 'is-lit' : ''}`} />
                  <motion.path
                    d={d}
                    className={`wf-edge-glow ${lit ? 'is-lit' : ''}`}
                    initial={{ pathLength: 0, opacity: 0.9 }}
                    animate={{ pathLength: 1, opacity: lit ? 0.95 : 0.48 }}
                    transition={{ delay: stage * 0.1 + 0.05, duration: 0.35, ease: [0.22, 1, 0.36, 1] }}
                  />
                  <g transform={`translate(${mx}, ${my})`} className={`edge-pill-g ${lit ? 'is-lit' : ''}`}>
                    <rect x={-pillW / 2} y="-9" width={pillW} height="18" rx="9" className="edge-pill-bg" />
                    <text y="3" textAnchor="middle" className="edge-pill-txt mono">
                      {edge.label}
                    </text>
                  </g>
                </g>
              );
            })}
          </svg>

          <div className="wf-nodes-layer">
            {activeTrace.nodes.map(node => {
              const pos = POS[node.id] ?? { x: 0, y: 0 };
              const selected = node.id === activeNode.id;
              const share = Math.max(6, Math.min(100, (node.duration_ms / sumDuration) * 100));
              const stage = TOPO_STAGE[node.id] ?? 0;
              return (
                <motion.button
                  key={node.id}
                  type="button"
                  initial={{ opacity: 0.45, scale: 0.96 }}
                  animate={{ opacity: 1, scale: 1 }}
                  transition={{ delay: stage * 0.09, duration: 0.24, ease: [0.22, 1, 0.36, 1] }}
                  className={`dag-node status-${node.status} ${node.authoritative ? 'is-auth' : ''} ${
                    selected ? 'is-selected' : ''
                  }`}
                  style={{
                    left: `${(pos.x / CANVAS_W) * 100}%`,
                    top: `${(pos.y / CANVAS_H) * 100}%`,
                    width: `${(NODE_W / CANVAS_W) * 100}%`,
                    height: `${(NODE_H / CANVAS_H) * 100}%`,
                  }}
                  onClick={() => setSelectedNodeId(node.id)}
                >
                  <div className="dag-top">
                    <span className={`dag-dot status-${node.status}`} />
                    <span className="dag-id mono">{node.id}</span>
                    {node.authoritative && (
                      <span className="dag-lock" title="确定性事实源：LLM 不可改判">
                        <Lock size={10} />
                      </span>
                    )}
                    <span className="dag-ms mono">{node.duration_ms.toFixed(2)}ms</span>
                  </div>
                  <div className="dag-title">{node.title}</div>
                  <div className="dag-sum">{node.summary}</div>
                  <div className="dag-bar" title={`占本轮节点总耗时约 ${share.toFixed(0)}%`}>
                    <i style={{ width: `${share}%` }} />
                  </div>
                </motion.button>
              );
            })}
          </div>
        </div>
      </div>

      {/* 底部节点真实输入/输出检查器 */}
      <div className="wf-inspector">
        <div className="wfi-head">
          <div className="wfi-title-group">
            <span className={`wfi-pill status-${activeNode.status}`}>
              {activeNode.status === 'fallback' ? '本地回退' : '已执行'}
            </span>
            <h3>{activeNode.title}</h3>
            <span className="wfi-engine">{activeNode.engine}</span>
          </div>
          <div className="wfi-meta mono">
            {activeNode.authoritative && <span className="wfi-auth">确定性锁权</span>}
            <span>实测 {activeNode.duration_ms.toFixed(2)} ms</span>
            <span>eval {shortId(activeTrace.evaluation_id)}</span>
          </div>
        </div>

        <div className="wfi-grid">
          <div className="wfi-col">
            <div className="wfi-k-row">
              <span className="wfi-k">执行结论</span>
            </div>
            <ul className="wfi-list">
              {activeNode.details.map((line, i) => (
                <li key={i}>{line}</li>
              ))}
            </ul>
          </div>
          <div className="wfi-col">
            <div className="wfi-k-row">
              <span className="wfi-k mono">INPUT</span>
              <CopyBtn data={activeNode.io.in} label="INPUT" />
            </div>
            <JsonSyntax data={activeNode.io.in} />
          </div>
          <div className="wfi-col">
            <div className="wfi-k-row">
              <span className="wfi-k mono">OUTPUT</span>
              <CopyBtn data={activeNode.io.out} label="OUTPUT" />
            </div>
            <JsonSyntax data={activeNode.io.out} />
          </div>
        </div>
      </div>
    </section>
  );
}
