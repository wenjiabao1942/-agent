export type Step = 0 | 5 | 10 | 15 | 20 | 25 | 30;
export interface RoadEntry {
  id: string; name: string; direction: string; section: string;
  model_state: string; model_quality: string | null; window_steps: number | null; last_seen_at: string | null;
  geometry?: { type: 'LineString'; coordinates: [number, number][] } | null;
}
export interface Bootstrap {
  road_count: number; observation_count: number; data_start: string | null; data_end: string | null;
  replay_at: string | null; model_version: string; agent_ready: boolean; agent_notice: string; coordinate_system: string;
}
export interface Detail {
  id: string; name: string; direction: string; mode: 'live' | 'replay'; reference_at: string;
  observed_at: string | null; speed: number | null; latest_observed_speed?: number | null; r: number | null; reference_speed: number | null;
  historical_at?: string | null;
  status: string; data_state: string; model_state: string; model_quality: string | null;
  window_steps: number | null; forecast_state: string; warnings: string[]; reason_notice: string;
  history: { at: string; speed: number | null; source_at: string | null }[];
  forecast: { minutes: Step; speed: number; r: number; status: string; target_at: string; low: null; high: null }[];
  coordinate_system: string;
  geometry: { type: 'LineString'; coordinates: [number, number][] } | null;
}
export const STEPS: Step[] = [0, 5, 10, 15, 20, 25, 30];
export const LABELS: Record<string, string> = {
  free: '畅通', slow: '缓行', congested: '拥堵', severe: '严重拥堵', missing: '暂无判断',
  future_timestamp: '数据时间异常，已暂停', available: '预测可用', no_forecast: '暂无已发布预测', data_unreliable: '数据不可靠，已暂停',
  ambiguous_identity: '区段与模型对应关系待确认', no_matching_model: '暂无匹配模型', model_unavailable: '该区段暂无模型',
  different_reference: '预测时间与查看时刻不一致', invalid_batch: '预测批次异常', different_model_version: '预测模型版本不一致',
};
export const QUALITY: Record<string, string> = {
  experimental_minimal_samples: '少样本试验模型', unvalidated: '未独立验证',
  limited_validation: '有限验证', held_out_evaluated: '有留出评估',
};
export function displayTime(value: string | null): string {
  return value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '暂无记录';
}
export class RequestError extends Error {
  constructor(message: string, public readonly code?: string) { super(message); this.name = 'RequestError'; }
}
export async function request<T>(url: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, { signal });
  const body = await response.json();
  if (!response.ok) throw new RequestError(body.error || '驱动请求失败', body.code);
  return body as T;
}

export interface ChatReply {
  session_id: string; text: string; segment_ids: string[]; evidence_ids: string[];
  tool_calls: string[]; cards: Detail[]; candidates: {id: string; name: string; direction: string}[]; data_mode: 'live' | 'replay'; reference_at: string; guarded: boolean;
}
export async function chatRequest(body: object, signal: AbortSignal): Promise<ChatReply> {
  const response = await fetch('/api/agent/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal });
  const data = await response.json();
  if (!response.ok) throw new RequestError(data.error || '问答服务暂不可用', data.code);
  return data as ChatReply;
}
