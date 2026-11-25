import { useMemo } from 'react';
import { motion } from 'motion/react';
import type { Evidence, Risk, RiskLevel, Run } from '../types';
import type { RetiredForecast } from '../lib/useWatch';
import { RISK_LABEL, TASK_SHORT, temp, wetLabel } from '../lib/format';
import { makeProjector, midpoint, pathD, smoothD } from '../lib/geo';

interface Props {
  run: Run;
  selectedRoadId: string | null;
  hoveredRoadId: string | null;
  changedRoads: string[];
  retiredForecasts: RetiredForecast[];
  pulseSeq: number;
  onSelectRoad: (roadId: string | null) => void;
  onHoverRoad: (roadId: string | null) => void;
}

const STROKE_COLOR: Record<RiskLevel, string> = {
  high: '#f43f5e',
  watch: '#f59e0b',
  low: '#10b981',
  unknown: '#a78bfa',
};

const LABEL_OFFSET: Record<string, [number, number]> = {
  R01: [-18, -32],
  R02: [-30, -35],
  R03: [12, -39],
  R04: [28, 33],
  R05: [-46, 28],
  R06: [18, 32],
};

function shortFactor(ev: Evidence | undefined, kind: 'temp' | 'wet'): string {
  if (!ev) return kind === 'temp' ? '缺路温' : '缺干湿';
  if (ev.state === 'valid') {
    return kind === 'temp' ? temp(ev.value as number) : wetLabel(ev.value as boolean);
  }
  if (ev.state === 'stale') return kind === 'temp' ? '温过期' : '湿过期';
  if (ev.state === 'conflict') return kind === 'temp' ? '温冲突' : '湿冲突';
  return kind === 'temp' ? '缺路温' : '缺干湿';
}

export function MapStage({
  run,
  selectedRoadId,
  hoveredRoadId,
  changedRoads,
  retiredForecasts,
  pulseSeq,
  onSelectRoad,
  onHoverRoad,
}: Props) {
  const proj = useMemo(() => makeProjector(run.roads, 1000, 96), [run.roads]);
  const risksById = useMemo(
    () => Object.fromEntries(run.assessment.risks.map(r => [r.road_id, r])) as Record<string, Risk>,
    [run.assessment.risks],
  );
  const queueIndexByRoad = useMemo(
    () => Object.fromEntries(run.assessment.inspection_queue.map((t, i) => [t.road_id, { rank: i + 1, task: t }])),
    [run.assessment.inspection_queue],
  );
  const retiredByRoad = useMemo(
    () => Object.fromEntries(retiredForecasts.map(item => [item.roadId, item])),
    [retiredForecasts],
  );
  const changedSet = useMemo(() => new Set(changedRoads), [changedRoads]);

  const routePts = useMemo(() => run.roads.mobile_route.map(c => proj.p(c)), [proj, run.roads.mobile_route]);
  const activeRoutePts = routePts.slice(0, Math.min(run.mobile_position_index + 1, routePts.length));
  const vehiclePt = routePts[Math.min(run.mobile_position_index, routePts.length - 1)] ?? routePts[0];

  const passWithoutObs = useMemo(() => {
    if (run.mobile_position_index <= 0) return false;
    const step = run.scenario.steps[run.step_index];
    const hasMobileInStep = step?.observations.some(o => o.source_kind === 'mobile');
    return !hasMobileInStep && run.mobile_position_index >= 9;
  }, [run.mobile_position_index, run.scenario.steps, run.step_index]);

  const bridgeJunction = proj.p([126.617, 45.746]);
  const riverPath = `M ${(bridgeJunction[0] - 115).toFixed(1)},${(bridgeJunction[1] - 135).toFixed(1)} Q ${(
    bridgeJunction[0] - 20
  ).toFixed(1)},${(bridgeJunction[1] - 30).toFixed(1)} ${(bridgeJunction[0] + 15).toFixed(1)},${(
    bridgeJunction[1] + 20
  ).toFixed(1)} T ${(bridgeJunction[0] + 110).toFixed(1)},${(bridgeJunction[1] + 175).toFixed(1)}`;

  return (
    <section className="map-stage" aria-label="示意路网态势画布">
      {/* 离线矢量测绘路网（画布保持纯净，仅由外层承载 2 处克制浮层） */}
      <svg
        className="road-svg"
        viewBox={`0 0 ${proj.width} ${proj.height}`}
        preserveAspectRatio="xMidYMid meet"
        role="img"
        aria-label="六路段人工构造示意路网（模拟数据）"
        onClick={e => {
          if ((e.target as Element).tagName === 'svg') onSelectRoad(null);
        }}
      >
        <defs>
          <pattern id="carto-grid" width="48" height="48" patternUnits="userSpaceOnUse">
            <path d="M 48 0 L 0 0 0 48" fill="none" stroke="rgba(255, 255, 255, 0.028)" strokeWidth="0.8" />
            <circle cx="0" cy="0" r="1" fill="rgba(255, 255, 255, 0.075)" />
          </pattern>
          <pattern id="fog-stripe" width="12" height="12" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="12" height="12" fill="rgba(167, 139, 250, 0.16)" />
            <line x1="0" y1="0" x2="0" y2="12" stroke="#c4b5fd" strokeWidth="4.5" />
          </pattern>
          <filter id="glow-high" x="-30%" y="-30%" width="160%" height="160%">
            <feGaussianBlur stdDeviation="6" result="b" />
            <feMerge>
              <feMergeNode in="b" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
        </defs>

        {/* 测绘坐标底纹与四角示意坐标系刻度 */}
        <rect width={proj.width} height={proj.height} fill="url(#carto-grid)" pointerEvents="none" />
        <g className="carto-frame" pointerEvents="none">
          <path d="M 22 36 V 22 H 36" />
          <path d={`M ${proj.width - 36} 22 H ${proj.width - 22} V 36`} />
          <path d={`M 22 ${proj.height - 36} V ${proj.height - 22} H 36`} />
          <path d={`M ${proj.width - 36} ${proj.height - 22} H ${proj.width - 22} V ${proj.height - 36}`} />
          <text x="42" y="26" className="carto-coord mono">
            示意坐标系 · 45.75°N 126.60°E
          </text>
          <text x={proj.width - 42} y={proj.height - 18} textAnchor="end" className="carto-coord mono">
            45.73°N 126.64°E · SIMULATED
          </text>
        </g>

        {/* 极淡示意河道 */}
        <g opacity="0.56" pointerEvents="none">
          <path d={riverPath} fill="none" stroke="rgba(56, 189, 248, 0.09)" strokeWidth="44" strokeLinecap="round" />
          <path d={riverPath} fill="none" stroke="rgba(148, 163, 184, 0.18)" strokeWidth="1" strokeDasharray="5 8" />
          <text x={bridgeJunction[0] + 68} y={bridgeJunction[1] + 128} className="map-water-label">
            示意河道 · 桥面辐射降温区（人工构造）
          </text>
        </g>

        {/* 巡检车轨迹 */}
        <path d={pathD(routePts)} fill="none" stroke="rgba(255, 255, 255, 0.075)" strokeWidth="1.8" strokeDasharray="4 6" />
        {activeRoutePts.length > 1 && (
          <path
            d={pathD(activeRoutePts)}
            fill="none"
            stroke="rgba(56, 189, 248, 0.65)"
            strokeWidth="2.2"
            strokeDasharray="6 5"
            className="route-flow"
          />
        )}

        {/* 六条路段 */}
        {run.roads.features.map(feat => {
          const id = feat.properties.road_id;
          const risk = risksById[id];
          const level: RiskLevel = risk?.risk_level ?? 'unknown';
          const pts = feat.geometry.coordinates.map(c => proj.p(c));
          const d = smoothD(pts);
          const mid = midpoint(pts);
          const startPt = pts[0];
          const endPt = pts[pts.length - 1];
          const isBridge = feat.properties.road_type === '桥梁';
          const isSelected = selectedRoadId === id;
          const isHovered = hoveredRoadId === id;
          const isChanged = changedSet.has(id);
          const queueEntry = queueIndexByRoad[id];
          const retired = retiredByRoad[id];
          const offset = LABEL_OFFSET[id] ?? [0, -30];
          const dimmed = Boolean(selectedRoadId && !isSelected && !isHovered);
          const tempFactor = shortFactor(risk?.evidence.surface_temperature_c, 'temp');
          const wetFactor = shortFactor(risk?.evidence.surface_wet, 'wet');
          const tMissing = risk?.evidence.surface_temperature_c.state !== 'valid';
          const wMissing = risk?.evidence.surface_wet.state !== 'valid';

          return (
            <g
              key={id}
              className={`road-group level-${level} ${isSelected ? 'is-selected' : ''} ${
                dimmed ? 'is-dimmed' : ''
              }`}
              onClick={e => {
                e.stopPropagation();
                onSelectRoad(id);
              }}
              onMouseEnter={() => onHoverRoad(id)}
              onMouseLeave={() => onHoverRoad(null)}
              role="button"
              tabIndex={0}
              aria-label={`${id} ${feat.properties.name}，当前${RISK_LABEL[level]}，${tempFactor}，${wetFactor}`}
              onKeyDown={e => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelectRoad(id);
                }
              }}
            >
              {/* 风险跃迁一次性平滑扩散波纹 */}
              {isChanged && pulseSeq > 1 && (
                <motion.circle
                  key={`ripple-${id}-${pulseSeq}`}
                  cx={mid[0]}
                  cy={mid[1]}
                  r={14}
                  fill="none"
                  stroke={STROKE_COLOR[level]}
                  strokeWidth={2.4}
                  initial={{ r: 12, opacity: 0.85 }}
                  animate={{ r: 58, opacity: 0 }}
                  transition={{ duration: 0.85, ease: [0.16, 1, 0.3, 1] }}
                  pointerEvents="none"
                />
              )}

              {/* 桥梁结构护栏与桥头墩记号 */}
              {isBridge && (
                <g className="bridge-struct">
                  <path d={d} fill="none" stroke="rgba(226, 232, 240, 0.22)" strokeWidth="25" strokeDasharray="2 6" />
                  <path d={d} fill="none" stroke="rgba(56, 189, 248, 0.24)" strokeWidth="18" strokeLinecap="butt" />
                  <circle cx={startPt[0]} cy={startPt[1]} r="4" fill="#141a26" stroke="rgba(226, 232, 240, 0.45)" strokeWidth="1.5" />
                  <circle cx={endPt[0]} cy={endPt[1]} r="4" fill="#141a26" stroke="rgba(226, 232, 240, 0.45)" strokeWidth="1.5" />
                </g>
              )}

              {level === 'high' && (
                <path
                  d={d}
                  fill="none"
                  stroke="#f43f5e"
                  strokeWidth="18"
                  strokeLinecap="round"
                  opacity="0.28"
                  filter="url(#glow-high)"
                  className="pulse-high"
                />
              )}

              {(isSelected || isHovered) && (
                <path
                  d={d}
                  fill="none"
                  stroke={isSelected ? '#ffffff' : 'rgba(255, 255, 255, 0.42)'}
                  strokeWidth={isSelected ? 18 : 15}
                  strokeLinecap="round"
                  opacity={isSelected ? 0.85 : 0.55}
                />
              )}

              <path d={d} fill="none" stroke="#080b10" strokeWidth="13.5" strokeLinecap="round" />

              {level === 'unknown' ? (
                <>
                  <path d={d} fill="none" stroke="url(#fog-stripe)" strokeWidth="9" strokeLinecap="round" />
                  <path d={d} fill="none" stroke="#a78bfa" strokeWidth="1.8" strokeDasharray="7 6" strokeLinecap="round" opacity="0.85" />
                </>
              ) : (
                <path d={d} fill="none" stroke={STROKE_COLOR[level]} strokeWidth="8" strokeLinecap="round" className="road-stroke" />
              )}

              {risk?.surface_forecast && (
                <g>
                  <path d={d} fill="none" stroke="#38bdf8" strokeWidth="3" strokeDasharray="7 5" strokeLinecap="round" transform="translate(0, -10)" />
                  <g transform={`translate(${mid[0] + offset[0]}, ${mid[1] + offset[1] - 33})`}>
                    <rect x="-66" y="-10.5" width="132" height="19" rx="5" className="ghost-pill" />
                    <text x="0" y="3" textAnchor="middle" className="ghost-text mono">
                      T+30 预测 {temp(risk.surface_forecast.surface_temperature_c)}
                    </text>
                  </g>
                </g>
              )}

              {retired && !risk?.surface_forecast && (
                <g className="forecast-retiring" key={`ret-${id}-${retired.seq}`}>
                  <path d={d} fill="none" stroke="#38bdf8" strokeWidth="2.4" strokeDasharray="3 9" strokeLinecap="round" transform="translate(0, -10)" />
                  <g transform={`translate(${mid[0] + offset[0]}, ${mid[1] + offset[1] - 33})`}>
                    <rect x="-82" y="-10.5" width="164" height="19" rx="5" className="retire-pill" />
                    <text x="0" y="3" textAnchor="middle" className="retire-text">
                      {retired.reason === 'late_observation' ? '迟到观测到达 · 旧预报退场' : '到达目标时刻 · 预报退场'}
                    </text>
                  </g>
                </g>
              )}

              <path d={d} fill="none" stroke="transparent" strokeWidth="28" strokeLinecap="round" />

              {/* 双因子直读路标 */}
              <g transform={`translate(${mid[0] + offset[0]}, ${mid[1] + offset[1]})`} className="road-tag">
                <rect x="-78" y="-16" width="156" height="32" rx="7" className={`tag-bg level-${level}`} />
                <text x="-69" y="-2" className="tag-id mono">
                  {id}
                  {feat.properties.priority_site ? '★' : ''}{' '}
                  <tspan className="tag-roadname">{feat.properties.name}</tspan>
                </text>
                <text x="69" y="-2" textAnchor="end" className={`tag-lvl level-${level}`}>
                  {RISK_LABEL[level]}
                </text>
                <text x="-69" y="11" className="tag-factors mono">
                  <tspan className={tMissing ? 'tf-miss' : 'tf-ok'}>{tempFactor}</tspan>
                  <tspan className="tf-sep"> · </tspan>
                  <tspan className={wMissing ? 'tf-miss' : 'tf-ok'}>{wetFactor}</tspan>
                </text>
                {isBridge && (
                  <text x="69" y="11" textAnchor="end" className="tag-bridge">
                    桥
                  </text>
                )}
              </g>

              {queueEntry && (
                <g transform={`translate(${mid[0]}, ${mid[1]})`} className={`queue-pin level-${level}`}>
                  <circle r="12.5" className="pin-ring" />
                  <circle r="10" className="pin-core" />
                  <text y="3.5" textAnchor="middle" className="pin-text mono">
                    {queueEntry.rank}
                  </text>
                  <title>
                    清单 #{queueEntry.rank}：{TASK_SHORT[queueEntry.task.kind]}
                  </title>
                </g>
              )}
            </g>
          );
        })}

        {/* 固定站 */}
        {run.roads.fixed_points.map(fp => {
          const [x, y] = proj.p(fp.coordinates);
          return (
            <g key={fp.id} transform={`translate(${x}, ${y})`} className="station-node">
              <circle r="16" className="station-radar" />
              <circle r="9.5" className="station-ring" />
              <rect x="-4" y="-4" width="8" height="8" rx="2" fill="#0f131b" stroke="#38bdf8" strokeWidth="1.6" />
              <text x="12" y="4" className="station-label mono">
                {fp.id}
              </text>
            </g>
          );
        })}

        {/* 巡检车 M01（弹簧物理位移 + 呼吸光环） */}
        {vehiclePt && (
          <motion.g
            className="vehicle-marker"
            initial={false}
            animate={{ x: vehiclePt[0], y: vehiclePt[1] }}
            transition={{ type: 'spring', stiffness: 120, damping: 20, mass: 0.9 }}
          >
            <circle r="15" className="vehicle-halo" />
            <circle r="7.5" fill="#0f131b" stroke="#38bdf8" strokeWidth="2" />
            <circle r="2.8" fill="#38bdf8" />
            <g transform="translate(13, -16)">
              <rect x="0" y="0" width={passWithoutObs ? 132 : 82} height="21" rx="6" className="vehicle-pill" />
              <text x="8" y="13.5" className="vehicle-text">
                {passWithoutObs ? 'M01 · 经过 ≠ 观测' : '巡检车 M01'}
              </text>
            </g>
          </motion.g>
        )}
      </svg>
    </section>
  );
}
