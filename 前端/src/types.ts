export type Scenario = 'peak' | 'recovery' | 'missing';
export type Horizon = 0 | 15 | 30 | 60;
export type RoadStatus = 'free' | 'slow' | 'congested' | 'severe' | 'missing';
export type Intent = 'overview' | 'current' | 'forecast' | 'diagnosis' | 'advice' | 'unsupported' | 'clarify';
export interface Road {
  id: string; name: string; section: string; direction: string; freeSpeed: number;
  center: [number, number];
}
export interface ForecastPoint { minutes: 15 | 30 | 60; speed: number; low: number; high: number }
export interface Evidence { label: string; value: string; kind: 'observation' | 'inference' }
export interface Advice { title: string; detail: string; evidence: string; condition: string }
export interface RoadDetail extends Road {
  scenario: Scenario; observedAt: string; speed: number | null; status: RoadStatus;
  ratio: number | null; tti: number | null; duration: number | null;
  quality: 'complete' | 'missing'; qualityNote: string;
  history: (number | null)[]; forecast: ForecastPoint[];
  evidence: Evidence[]; causes: string[]; advice: Advice[];
}
export interface AgentRequest { text: string; roadId: string | null; scenario: Scenario; horizon: Horizon }
export interface AgentResponse {
  id: string; role: 'assistant'; text: string; intent: Intent;
  roadIds: string[]; horizon: Horizon; scenario: Scenario;
}
export interface UserMessage { id: string; role: 'user'; text: string }
export type Message = AgentResponse | UserMessage;
