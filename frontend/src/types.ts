export type RiskLevel = 'low' | 'watch' | 'high' | 'unknown';
export type SourceKind = 'fixed' | 'mobile' | 'manual';
export interface ObservationInput {
  road_id: string;
  observed_at: string;
  surface_temperature_c?: number | null;
  surface_wet?: boolean | null;
  source_kind: SourceKind;
  source_label: string;
  simulated?: true;
}
export interface Weather { air_temperature_c: number; precipitation_mm_h: number; simulated?: true }
export interface Step {
  title: string;
  description: string;
  as_of: string;
  weather: Weather;
  observations: ObservationInput[];
  mobile_position_index: number;
}
export interface Scenario {
  id: string;
  title: string;
  subtitle: string;
  description: string;
  target_road_id: string;
  steps: Step[];
}
export interface EvidenceSource {
  observation_id: string;
  source_kind: SourceKind;
  source_label: string;
  observed_at: string;
  age_seconds: number;
  simulated: boolean;
  value: number | boolean;
}
export interface Evidence {
  state: 'valid' | 'missing' | 'stale' | 'conflict';
  value: number | boolean | null;
  sources: EvidenceSource[];
}
export interface Risk {
  road_id: string;
  risk_level: RiskLevel;
  evidence_status: 'complete' | 'insufficient';
  evidence: { surface_temperature_c: Evidence; surface_wet: Evidence };
  data_issues: { field: string; kind: string }[];
  reasons: string[];
  suggestion: string;
  as_of: string;
  rule_version: string;
  simulated: boolean;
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
export interface RoadFeature {
  type: 'Feature';
  properties: { road_id: string; name: string; road_type: string; description: string };
  geometry: { type: 'LineString'; coordinates: [number, number][] };
}
export interface RoadNetwork {
  type: 'FeatureCollection';
  name: string;
  features: RoadFeature[];
  fixed_points: { id: string; name: string; road_id: string; coordinates: [number, number] }[];
  mobile_route: [number, number][];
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
export interface RiskEvent {
  event_id: string;
  evaluation_id: string;
  road_id: string;
  generated_at: string;
  as_of: string;
  event_type: string;
  title: string;
  previous_level: RiskLevel | null;
  risk_level: RiskLevel;
  reasons: string[];
  evidence: Risk['evidence'];
  suggestion: string;
  rule_version: string;
  execution_mode: string;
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
  observations: ObservationInput[];
  assessment: { rule_version: string; as_of: string; risks: Risk[]; metrics: Metrics };
  evaluation: { evaluation_id: string; generated_at: string; explanation: string; execution: Execution };
  history: { evaluation_id: string; as_of: string; risk_levels: Record<string, RiskLevel>; metrics: Metrics; execution_mode: string }[];
  events: RiskEvent[];
}
export interface EvaluateInput {
  as_of: string;
  observations?: ObservationInput[];
  weather?: Weather;
  step_index?: number;
  mobile_position_index?: number;
}
