import type { EvidenceState, Finding, RiskLevel, SourceKind, TaskKind } from '../types';

export const RISK_LABEL: Record<RiskLevel, string> = {
  high: '高风险',
  watch: '关注',
  low: '低风险',
  unknown: '无法判断',
};

export const RISK_HINT: Record<RiskLevel, string> = {
  high: '有效路温 ≤ 0°C 且湿润',
  watch: '有效路温 0–2°C 且湿润',
  low: '干燥或路温 > 2°C（不构成安全保证）',
  unknown: '证据缺口 ≠ 安全',
};

export const EVIDENCE_LABEL: Record<EvidenceState, string> = {
  valid: '有效',
  missing: '缺失',
  stale: '已过期',
  conflict: '同刻冲突',
};

export const TASK_LABEL: Record<TaskKind, string> = {
  verify_surface: '现场核查路面',
  collect_evidence: '补测证据',
  check_before_freezing: '冰点前提前核查',
  monitor_trend: '跟踪路温趋势',
  control_check: '低风险对照核查',
};

export const TASK_SHORT: Record<TaskKind, string> = {
  verify_surface: '核查',
  collect_evidence: '补测',
  check_before_freezing: '提前查',
  monitor_trend: '跟踪',
  control_check: '对照',
};

export const SOURCE_LABEL: Record<SourceKind, string> = {
  fixed: '固定观测',
  mobile: '移动补测',
  manual: '人工记录',
};

export const FINDING_LABEL: Record<Finding, string> = {
  ice_present: '发现结冰',
  no_ice_found: '未见结冰',
  inconclusive: '无法确认',
};

export const FIELD_LABEL: Record<string, string> = {
  surface_temperature_c: '路面温度',
  surface_wet: '干湿状态',
};

export const TTL_SECONDS = 1800;

const tz = 'Asia/Shanghai';
const hm = new Intl.DateTimeFormat('zh-CN', { timeZone: tz, hour: '2-digit', minute: '2-digit', hour12: false });
const md = new Intl.DateTimeFormat('zh-CN', { timeZone: tz, month: '2-digit', day: '2-digit' });
const hms = new Intl.DateTimeFormat('zh-CN', { timeZone: tz, hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });

/** 场景时刻按北京时间（UTC+8）显示。 */
export const clock = (iso?: string | null) => (iso ? hm.format(new Date(iso)) : '--:--');
export const clockSec = (iso?: string | null) => (iso ? hms.format(new Date(iso)) : '--:--:--');
export const dateLabel = (iso?: string | null) => (iso ? md.format(new Date(iso)).replace('/', '月') + '日' : '');

export const addMinutes = (iso: string, minutes: number) =>
  new Date(new Date(iso).getTime() + minutes * 60000).toISOString().replace('.000Z', 'Z');

export const minutesBetween = (from: string, to: string) =>
  Math.round((new Date(to).getTime() - new Date(from).getTime()) / 60000);

export const ageLabel = (seconds: number) => {
  const m = Math.round(seconds / 60);
  if (m <= 0) return '刚刚';
  if (m < 60) return `${m} 分钟前`;
  return `${Math.floor(m / 60)} 小时 ${m % 60} 分前`;
};

export const temp = (value: number | null | undefined) =>
  value === null || value === undefined ? '—' : `${value > 0 ? '' : value < 0 ? '−' : ''}${Math.abs(value).toFixed(1)}°C`;

export const wetLabel = (value: boolean | null | undefined) =>
  value === null || value === undefined ? '—' : value ? '湿润' : '干燥';

export const pct = (value: number, digits = 0) => `${(value * 100).toFixed(digits)}%`;

export const shortId = (id: string) => id.slice(0, 8);
