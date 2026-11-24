import type { EvaluateInput, ReceiptInput, Run, Scenario } from './types';

async function request<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, body === undefined ? undefined : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    const detail = typeof error?.detail === 'string' ? error.detail : '输入校验未通过，请检查数值与时间。';
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}
export const api = {
  scenarios: () => request<{ scenarios: Scenario[] }>('/api/scenarios'),
  create: (id: string) => request<Run>(`/api/scenarios/${encodeURIComponent(id)}/runs`, {}),
  evaluate: (id: string, input: EvaluateInput) => request<Run>(`/api/runs/${encodeURIComponent(id)}/evaluate`, input),
  recordReceipt: (id: string, caseId: string, input: ReceiptInput) =>
    request<Run>(`/api/runs/${encodeURIComponent(id)}/inspections/${encodeURIComponent(caseId)}/receipt`, input),
  createControlInspection: (id: string, roadId: string, evaluationId: string) =>
    request<Run>(`/api/runs/${encodeURIComponent(id)}/inspections/control`, {
      road_id: roadId, evaluation_id: evaluationId,
    }),
};
