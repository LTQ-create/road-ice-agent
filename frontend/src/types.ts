/* 与后端 backend/app 返回结构一一对应的类型。所有业务数据均为模拟（simulated: true）。 */

export type RiskLevel = 'high' | 'watch' | 'low' | 'unknown';
export type EvidenceState = 'valid' | 'missing' | 'stale' | 'conflict';
export type SourceKind = 'fixed' | 'mobile' | 'manual';
export type TaskKind =
  | 'verify_surface'
  | 'collect_evidence'
  | 'check_before_freezing'
  | 'monitor_trend'
  | 'control_check';
export type Finding = 'ice_present' | 'no_ice_found' | 'inconclusive';

export interface RoadProps {
  road_id: string;
  name: string;
  road_type: string;
  priority_site?: boolean;
  description?: string;
}

export interface RoadFeature {
  type: 'Feature';
  properties: RoadProps;
  geometry: { type: 'LineString'; coordinates: [number, number][] };
}

export interface RoadNetwork {
  type: 'FeatureCollection';
  name: string;
  simulated: boolean;
  features: RoadFeature[];
  fixed_points: { id: string; road_id: string; name: string; coordinates: [number, number] }[];
  mobile_route: [number, number][];
}

export interface Weather {
  air_temperature_c: number;
  precipitation_mm_h: number;
  simulated?: boolean;
}

export interface ObservationInput {
  road_id: string;
  observed_at: string;
  received_at?: string;
  surface_temperature_c?: number | null;
  surface_wet?: boolean | null;
  source_kind: SourceKind;
  source_label: string;
}

export interface Observation extends ObservationInput {
  id: string;
  observed_at_s: number;
  received_at_s?: number;
  simulated: true;
}

export interface ForecastInput {
  road_id: string;
  issued_at: string;
  target_at: string;
  surface_temperature_c: number;
  model_id: string;
}

export interface Forecast extends ForecastInput {
  issued_at_s: number;
  target_at_s: number;
  simulated: true;
}

export interface EvidenceSource {
  observation_id: string;
  source_kind: SourceKind;
  source_label: string;
  observed_at: string;
  received_at?: string;
  age_seconds: number;
  simulated: boolean;
  value: number | boolean;
}

export interface Evidence {
  state: EvidenceState;
  value: number | boolean | null;
  sources: EvidenceSource[];
}

export interface Risk {
  road_id: string;
  risk_level: RiskLevel;
  evidence_status: 'complete' | 'insufficient';
  evidence: { surface_temperature_c: Evidence; surface_wet: Evidence };
  data_issues: { field: string; kind: EvidenceState }[];
  reasons: string[];
  suggestion: string;
  surface_forecast: Forecast | null;
  advance_check: boolean;
  as_of: string;
  rule_version: string;
  simulated: true;
}

export interface QueueTask {
  road_id: string;
  kind: TaskKind;
  priority: number;
  priority_site: boolean;
  risk_level: RiskLevel;
  suggestion: string;
}

export interface Metrics {
  road_count: number;
  covered_count: number;
  coverage: number;
  complete_field_count: number;
  required_field_count: number;
  completeness: number;
  counts: Record<RiskLevel, number>;
}

export interface Assessment {
  rule_version: string;
  as_of: string;
  simulated: true;
  risks: Risk[];
  inspection_queue: QueueTask[];
  metrics: Metrics;
}

export interface Execution {
  mode: 'local_rules' | 'agentarts';
  status: string;
  message: string;
  called_at: string;
  workflow_version: string | null;
  model_id: string | null;
  request_id: string | null;
}

/* ───────── 后端真实驱动的 Agent 执行编排轨迹 ───────── */
export interface WorkflowEdge {
  from: string;
  to: string;
  label: string;
}

export interface WorkflowNodeTrace {
  id: 'start' | 'risk_node' | 'explanation' | 'reconcile' | 'end_node' | string;
  title: string;
  kind: 'input' | 'code' | 'llm' | 'policy' | 'output' | string;
  status: 'ok' | 'fallback' | 'error' | string;
  engine: string;
  authoritative: boolean;
  duration_ms: number;
  summary: string;
  details: string[];
  io: {
    in: Record<string, unknown>;
    out: Record<string, unknown>;
  };
}

export interface WorkflowTrace {
  evaluation_id: string;
  as_of: string;
  trigger: string;
  workflow_version: string;
  deployment_status: string;
  execution_mode: 'local_rules' | 'agentarts' | string;
  total_duration_ms: number;
  edges: WorkflowEdge[];
  nodes: WorkflowNodeTrace[];
}

export interface WorkflowMeta {
  workflow_version: string;
  rule_version: string;
  deployment_status: string;
  cloud_configured: boolean;
  notice: string;
  blueprint_nodes: { id: string; type: string; [key: string]: unknown }[];
  runtime_edges: WorkflowEdge[];
  simulated: boolean;
}

export interface Evaluation {
  evaluation_id: string;
  generated_at: string;
  execution: Execution;
  explanation: string;
  workflow_trace?: WorkflowTrace;
}

export interface RiskEvent {
  event_id: string;
  evaluation_id: string;
  road_id: string;
  generated_at: string;
  as_of: string;
  event_type: 'raised' | 'increased' | 'decreased' | 'cleared' | 'evidence_lost' | 'evidence_restored';
  title: string;
  previous_level: RiskLevel | null;
  risk_level: RiskLevel;
  reasons: string[];
  suggestion: string;
  rule_version: string;
  execution_mode: string;
  simulated: true;
}

export interface HistoryEntry {
  evaluation_id: string;
  as_of: string;
  risk_levels: Record<string, RiskLevel>;
  metrics: Metrics;
  execution_mode: string;
  forecast_checks: Record<string, Forecast | null>;
}

export interface Receipt {
  finding: Finding;
  notes: string;
  inspected_at: string;
  recorded_at: string;
  simulated: true;
}

export interface InspectionCase {
  case_id: string;
  evaluation_id: string;
  issued_at: string;
  rule_version: string;
  task: QueueTask;
  evidence: Risk['evidence'];
  forecast: Forecast | null;
  receipt: Receipt | null;
  simulated: true;
}

export interface ScenarioStep {
  title: string;
  description: string;
  as_of: string;
  weather: Weather;
  observations: ObservationInput[];
  mobile_position_index: number;
  surface_forecasts?: ForecastInput[];
}

export interface Scenario {
  id: string;
  title: string;
  subtitle: string;
  description: string;
  target_road_id: string;
  steps: ScenarioStep[];
}

export interface Run {
  run_id: string;
  scenario_id: string;
  scenario: Scenario;
  as_of: string;
  step_index: number;
  weather: Weather;
  roads: RoadNetwork;
  mobile_position_index: number;
  observations: Observation[];
  history: HistoryEntry[];
  events: RiskEvent[];
  assessment: Assessment;
  evaluation: Evaluation;
  workflow_runs?: WorkflowTrace[];
  surface_forecasts: Record<string, Forecast>;
  inspection_cases?: Record<string, InspectionCase>;
  active_inspections?: Record<string, string>;
  simulated: true;
}

export interface EvaluateInput {
  as_of: string;
  observations?: ObservationInput[];
  surface_forecasts?: ForecastInput[];
  weather?: Weather;
  step_index?: number;
  mobile_position_index?: number;
}

export interface Health {
  status: string;
  version: string;
  data_mode: string;
  cloud_configured: boolean;
  last_cloud_call: { status: string; message: string; [key: string]: unknown };
}

export interface InspectionDataset {
  schema_version: number;
  run_id: string;
  scenario_id: string;
  simulated: true;
  samples: unknown[];
}

/* ───────── 已上线只读回放接口 GET /api/replay/ice-warning?dataset=mi|in ───────── */
export interface ReplayPolicyMetrics {
  tasks: number;
  events_hit: number;
  false_verified_tasks: number;
  unverified_tasks: number;
  task_precision: number | null;
  detection_rate: number | null;
  tasks_per_day: number | null;
  lead_minutes: { p10: number; p50: number; p90: number; max: number } | null;
}

export interface IceWarningReplay {
  simulated: true;
  data_mode: 'offline_replay';
  dataset: 'mi' | 'in';
  source: {
    network: string;
    provider: string;
    url: string;
    window_start_utc: string;
    window_end_utc: string;
    window_days: number | null;
    issuances: number;
    stations: number;
    events: number;
  };
  ledger_sha256: string;
  baseline: {
    id: string;
    label: string;
    rule: string;
    parameters: { cutoff: number; cooldown_minutes: number };
    metrics: ReplayPolicyMetrics;
  };
  controller: {
    id: string;
    label: string;
    rule: string;
    parameters: { theta_start: number; gamma: number; target_alert_rate: number; cooldown_minutes: number };
    metrics: ReplayPolicyMetrics;
  } | null;
  matched_workload_static: {
    note: string;
    static_cutoff: number;
    tasks: number;
    events_hit: number;
    task_precision: number | null;
    detection_rate: number | null;
    tasks_per_day: number | null;
  } | null;
  disclaimer: { zh: string; must_show_in_ui: boolean };
}

/* ───────── 预留契约：GET /api/replays/summary ───────── */
export interface ReplaySummary {
  meta: {
    schema_version: string;
    disclaimer_short: string;
    disclaimer_full: string;
    cooldown_minutes: number;
  };
  [key: string]: unknown;
}

/* ───────── 预留契约：调度派单 ───────── */
export interface DispatchInput {
  crew_label: string;
  note?: string;
}
export interface DispatchRecord {
  case_id: string;
  crew_label: string;
  note?: string;
  dispatched_at: string;
  channel: 'backend' | 'local_simulated';
}
