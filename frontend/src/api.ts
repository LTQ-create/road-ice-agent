import type {
  DispatchInput,
  DispatchRecord,
  EvaluateInput,
  Finding,
  Health,
  IceWarningReplay,
  InspectionDataset,
  ReplaySummary,
  Run,
  Scenario,
  WorkflowMeta,
} from './types';

export type EndpointStatus = 'live' | 'planned';
export interface EndpointSpec {
  key: string;
  method: 'GET' | 'POST';
  path: string;
  purpose: string;
  owner: string;
  status: EndpointStatus;
  fallback?: string;
}

export const ENDPOINTS: EndpointSpec[] = [
  { key: 'health', method: 'GET', path: '/api/health', purpose: '服务健康与华为云调用状态', owner: '本项目后端', status: 'live' },
  { key: 'workflow', method: 'GET', path: '/api/workflow', purpose: 'Agent 编排拓扑与蓝图部署状态', owner: '本项目后端', status: 'live' },
  { key: 'scenarios', method: 'GET', path: '/api/scenarios', purpose: '模拟值守场景列表', owner: '本项目后端', status: 'live' },
  { key: 'createRun', method: 'POST', path: '/api/scenarios/{id}/runs', purpose: '开启一次值守研判（返回首轮编排轨迹）', owner: '本项目后端', status: 'live' },
  { key: 'getRun', method: 'GET', path: '/api/runs/{run_id}', purpose: '恢复值守状态与历次编排轨迹', owner: '本项目后端', status: 'live' },
  { key: 'evaluate', method: 'POST', path: '/api/runs/{run_id}/evaluate', purpose: '执行一轮 Agent 编排研判（观测/预测/推进时钟）', owner: '本项目后端', status: 'live' },
  { key: 'receipt', method: 'POST', path: '/api/runs/{run_id}/inspections/{case_id}/receipt', purpose: '现场核查回执入库', owner: '本项目后端', status: 'live' },
  { key: 'control', method: 'POST', path: '/api/runs/{run_id}/inspections/control', purpose: '低风险对照核查登记', owner: '本项目后端', status: 'live' },
  { key: 'dataset', method: 'GET', path: '/api/runs/{run_id}/inspection-dataset', purpose: '导出核查样本数据集', owner: '本项目后端', status: 'live' },
  { key: 'replayIce', method: 'GET', path: '/api/replay/ice-warning?dataset=mi|in', purpose: '密歇根 / 印第安纳公开数据离线回放（只读）', owner: '实验方 / 本项目后端', status: 'live' },
  { key: 'replaysSummary', method: 'GET', path: '/api/replays/summary', purpose: '综合离线回放摘要扩展位（只读）', owner: '实验方', status: 'planned', fallback: '未接入时不展示扩展项' },
  { key: 'dispatch', method: 'POST', path: '/api/runs/{run_id}/inspections/{case_id}/dispatch', purpose: '对接养护企业调度/工单系统派单', owner: '调度系统对接方', status: 'planned', fallback: '降级为本页“本地模拟派单”，不触达真实班组' },
  { key: 'agentarts', method: 'POST', path: 'AgentArts 发布版工作流 API', purpose: '云端工作流：风险代码节点 → 大模型解释 → 输出节点', owner: '华为云 AgentArts', status: 'planned', fallback: '本地运行同源规则引擎 v0.4.1 + 本地模板解释' },
];

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
  });
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`;
    try {
      const body = await response.json();
      if (typeof body?.detail === 'string') message = body.detail;
      else if (Array.isArray(body?.detail) && body.detail[0]?.msg) message = String(body.detail[0].msg);
    } catch {
      /* non-json */
    }
    throw new ApiError(response.status, message);
  }
  return (await response.json()) as T;
}

const post = <T,>(path: string, body: unknown) => request<T>(path, { method: 'POST', body: JSON.stringify(body) });

export const api = {
  health: () => request<Health>('/api/health'),
  workflow: () => request<WorkflowMeta>('/api/workflow'),
  scenarios: async () => (await request<{ scenarios: Scenario[] }>('/api/scenarios')).scenarios,
  createRun: (scenarioId: string) => post<Run>(`/api/scenarios/${scenarioId}/runs`, {}),
  getRun: (runId: string) => request<Run>(`/api/runs/${runId}`),
  evaluate: (runId: string, body: EvaluateInput) => post<Run>(`/api/runs/${runId}/evaluate`, body),
  receipt: (runId: string, caseId: string, finding: Finding, notes: string) =>
    post<Run>(`/api/runs/${runId}/inspections/${caseId}/receipt`, { finding, notes }),
  control: (runId: string, roadId: string, evaluationId: string) =>
    post<Run>(`/api/runs/${runId}/inspections/control`, { road_id: roadId, evaluation_id: evaluationId }),
  dataset: (runId: string) => request<InspectionDataset>(`/api/runs/${runId}/inspection-dataset`),

  replayIceWarning: async (dataset: 'mi' | 'in'): Promise<IceWarningReplay | null> => {
    try {
      const response = await fetch(`/api/replay/ice-warning?dataset=${dataset}`);
      if (!response.ok) return null;
      return (await response.json()) as IceWarningReplay;
    } catch {
      return null;
    }
  },

  replaySummary: async (): Promise<ReplaySummary | null> => {
    try {
      const response = await fetch('/api/replays/summary');
      if (!response.ok) return null;
      const body = await response.json();
      return body && typeof body === 'object' && body.meta ? (body as ReplaySummary) : null;
    } catch {
      return null;
    }
  },

  dispatch: async (runId: string, caseId: string, input: DispatchInput): Promise<DispatchRecord> => {
    try {
      const response = await fetch(`/api/runs/${runId}/inspections/${caseId}/dispatch`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(input),
      });
      if (response.ok) {
        const body = await response.json();
        return { case_id: caseId, dispatched_at: new Date().toISOString(), ...input, ...body, channel: 'backend' };
      }
      if (response.status !== 404 && response.status !== 405) {
        throw new ApiError(response.status, `派单失败（HTTP ${response.status}）`);
      }
    } catch (error) {
      if (error instanceof ApiError) throw error;
    }
    return { case_id: caseId, ...input, dispatched_at: new Date().toISOString(), channel: 'local_simulated' };
  },
};
