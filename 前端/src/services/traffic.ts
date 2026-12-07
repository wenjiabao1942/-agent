import { PEAK, RECOVERY, ROADS, SCENARIOS } from '../data/scenarios';
import type { Horizon, Road, RoadDetail, RoadStatus, Scenario } from '../types';

export const STATUS: Record<RoadStatus, { label: string; color: string; short: string }> = {
  free: { label: '畅通', color: '#20a984', short: '通行顺畅' },
  slow: { label: '缓行', color: '#e9ae42', short: '有些缓行' },
  congested: { label: '拥堵', color: '#ed7662', short: '通行较慢' },
  severe: { label: '严重拥堵', color: '#bc4664', short: '通行压力较大' },
  missing: { label: '数据缺失', color: '#98a3b5', short: '暂无可靠数据' },
};
export function getStatus(speed: number | null, freeSpeed: number): RoadStatus {
  if (speed === null || !Number.isFinite(speed) || freeSpeed <= 0) return 'missing';
  const ratio = speed / freeSpeed;
  return ratio >= .75 ? 'free' : ratio >= .5 ? 'slow' : ratio >= .3 ? 'congested' : 'severe';
}
export function speedAt(road: RoadDetail, horizon: Horizon): number | null {
  return horizon === 0 ? road.speed : road.forecast.find(p => p.minutes === horizon)?.speed ?? null;
}
export interface TrafficService {
  listRoads(): Road[];
  getRoad(roadId: string, scenario: Scenario): RoadDetail | undefined;
  getOverview(scenario: Scenario): RoadDetail[];
}
export const trafficService: TrafficService = {
  listRoads: () => ROADS.map(r => ({ ...r })),
  getRoad(roadId, scenario) {
    const road = ROADS.find(r => r.id === roadId);
    if (!road) return undefined;
    const data = (scenario === 'recovery' ? RECOVERY : PEAK)[roadId];
    const missing = scenario === 'missing' && roadId === 'qixin';
    const speed = missing ? null : data.speed;
    const trendWord = data.history[0] > data.speed ? '降至' : '升至';
    return { ...road, scenario, observedAt: `${SCENARIOS[scenario].date}T${SCENARIOS[scenario].time}:00+08:00`,
      speed, ratio: speed === null ? null : speed / road.freeSpeed, tti: speed === null ? null : road.freeSpeed / speed,
      duration: missing ? null : data.duration, status: getStatus(speed, road.freeSpeed),
      quality: missing ? 'missing' : 'complete', qualityNote: missing ? '连续缺失 3 个采集周期（15 分钟），暂停状态判断与预测。' : '本场景所需字段完整；模拟数据，非实测。',
      history: missing ? [...data.history.slice(0, 4), null, null, null] : [...data.history],
      forecast: missing ? [] : data.forecasts.map((v, i) => ({ minutes: ([15, 30, 60] as const)[i], speed: v, low: Math.max(0, v - [4, 6, 9][i]), high: Math.min(road.freeSpeed, v + [4, 6, 9][i]) })),
      evidence: missing ? [{ label: '完整性核验', value: '最近连续 3 个时间片缺少速度数据。', kind: 'observation' }] : data.evidence.map((e, i) => i === 0 ? { ...e, value: `近 30 分钟从 ${data.history[0]} ${trendWord} ${speed} km/h（模拟观测）` } : i === 1 && data.duration === 0 ? { ...e, value: '当前无持续缓行或拥堵记录（模拟观测）。' } : { ...e }),
      causes: missing ? ['缺少当前观测数据，暂不作拥堵原因判断。'] : [...data.causes],
      advice: missing ? [{ title: '请核实最新路况', detail: '当前数据不足，请参考其他可靠交通信息或稍后重新查询。', evidence: '当前路段观测连续缺失，预测已暂停。', condition: '数据恢复并通过核验前，不宜依据旧数据判断出发时机。' }] : data.advice.map((a, i) => i === 1 && getStatus(speed, road.freeSpeed) === 'free' ? { title: '按计划出行，留意后续变化', detail: '本场景路段畅通；实际出发前仍需核实最新路况。', evidence: '当前模拟速度达到自由流参考速度的 75% 以上。', condition: '仅适用于当前所选路段，不代表整条行程。' } : { ...a }),
    };
  },
  getOverview(scenario) { return ROADS.map(r => this.getRoad(r.id, scenario)!); },
};
