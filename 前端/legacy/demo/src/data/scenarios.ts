import type { Advice, Evidence, Road, Scenario } from '../types';

export const SCENARIOS = {
  peak: { name: '早高峰拥堵', time: '08:30', date: '2026-11-16', description: '通勤高峰 · 部分道路持续拥堵' },
  recovery: { name: '逐步恢复', time: '09:15', date: '2026-11-16', description: '高峰渐退 · 路况正在改善' },
  missing: { name: '数据缺失', time: '08:30', date: '2026-11-16', description: '数据核验 · 七莘路暂停预测' },
} satisfies Record<Scenario, { name: string; time: string; date: string; description: string }>;

export const ROADS: Road[] = [
  { id: 'qixin', name: '七莘路', section: '北纬 31.128° → 31.144° 试点段', direction: '北向', freeSpeed: 45, center: [31.136, 121.359] },
  { id: 'wuzhong', name: '吴中路', section: '东经 121.354° → 121.378° 试点段', direction: '东向', freeSpeed: 50, center: [31.173, 121.367] },
  { id: 'caobao', name: '漕宝路', section: '东经 121.354° → 121.378° 试点段', direction: '东向', freeSpeed: 50, center: [31.160, 121.367] },
  { id: 'humin', name: '沪闵路', section: '北纬 31.090° → 31.108° 试点段', direction: '东北向', freeSpeed: 60, center: [31.100, 121.382] },
  { id: 'hongmei', name: '虹梅南路', section: '北纬 31.071° → 31.091° 试点段', direction: '北向', freeSpeed: 50, center: [31.081, 121.436] },
];

export interface ScenarioData { speed: number; duration: number; forecasts: [number, number, number]; history: number[]; causes: string[]; evidence: Evidence[]; advice: Advice[] }
const standardAdvice: Advice[] = [
  { title: '出发前再看一次路况', detail: '未来预测存在不确定性，建议出发前重新查询所关注道路。', evidence: '基于当前路况与未来 15–60 分钟的演示预测。', condition: '适用于出发时间可灵活安排的行程。' },
  { title: '为行程预留弹性时间', detail: '当前拥堵可能增加途中耗时；本演示不计算到达时间或具体绕行路线。', evidence: '当前速度低于自由流参考速度。', condition: '若所选道路位于你的行程沿途，可将此作为出发准备提示。' },
];
function fixture(speed: number, duration: number, forecasts: [number, number, number], history: number[], causes: string[]): ScenarioData {
  return { speed, duration, forecasts, history, causes,
    evidence: [
      { label: '速度变化', value: `近 30 分钟从 ${history[0]} ${speed >= history[0] ? '升至' : '降至'} ${speed} km/h（模拟观测）`, kind: 'observation' },
      { label: '持续时间', value: duration ? `连续缓行或拥堵 ${duration} 分钟（模拟观测）` : '当前无持续缓行或拥堵记录（模拟观测）。', kind: 'observation' },
      { label: '可能原因', value: causes[0], kind: 'inference' },
    ],
    advice: standardAdvice,
  };
}
export const PEAK: Record<string, ScenarioData> = {
  qixin: fixture(16, 25, [18, 24, 35], [32, 29, 25, 23, 20, 18, 16], ['通勤需求集中，可能形成阶段性通行压力。', '相邻区段减速可能带来排队传播；尚无事件核实数据。']),
  wuzhong: fixture(28, 15, [30, 35, 42], [37, 35, 33, 31, 30, 29, 28], ['早高峰通行需求可能导致阶段性缓行。']),
  caobao: fixture(21, 20, [24, 29, 39], [36, 33, 29, 27, 24, 22, 21], ['路口集散交通可能使速度下降，具体原因需进一步核验。']),
  humin: fixture(15, 35, [17, 23, 38], [34, 29, 25, 20, 18, 16, 15], ['走廊通勤压力较高，可能伴随上下游排队传播。']),
  hongmei: fixture(41, 0, [42, 43, 45], [44, 43, 43, 42, 41, 42, 41], ['模拟观测中路段保持畅通，暂无持续拥堵证据。']),
};
export const RECOVERY: Record<string, ScenarioData> = {
  qixin: fixture(30, 10, [33, 37, 40], [19, 20, 22, 24, 26, 28, 30], ['模拟观测速度回升，通勤需求可能正在回落。']),
  wuzhong: fixture(40, 0, [42, 44, 45], [29, 30, 33, 35, 37, 39, 40], ['模拟观测显示路段已恢复畅通。']),
  caobao: fixture(34, 10, [37, 40, 43], [24, 25, 27, 28, 30, 32, 34], ['模拟观测显示通行压力正在减轻。']),
  humin: fixture(32, 15, [36, 41, 47], [17, 20, 22, 24, 27, 30, 32], ['路段速度逐步回升，残余排队可能仍需时间消散。']),
  hongmei: fixture(44, 0, [45, 45, 46], [40, 41, 42, 42, 43, 44, 44], ['模拟观测中路段保持畅通。']),
};
