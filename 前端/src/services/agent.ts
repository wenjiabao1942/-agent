import { trafficService, STATUS, getStatus } from './traffic';
import type { AgentRequest, AgentResponse, Horizon, Intent } from '../types';

export interface AgentService { ask(request: AgentRequest): AgentResponse }
export function parseHorizon(text: string, current: Horizon): Horizon {
  if (/60|六十|一小时|一个小时/.test(text)) return 60;
  if (/30|三十|半小时|半个小时/.test(text)) return 30;
  if (/15|十五|一刻钟/.test(text)) return 15;
  if (/现在|当前|此刻/.test(text) && !/未来|预测|后/.test(text)) return 0;
  return current;
}
export const agentService: AgentService = {
  ask({ text, roadId, scenario, horizon: currentHorizon }) {
    const road = trafficService.listRoads().find(r => text.includes(r.name));
    const horizon = parseHorizon(text, currentHorizon);
    let intent: Intent = /为什么|原因|解释|诊断|怎么.*堵/.test(text) ? 'diagnosis'
      : /建议|怎么办|出发|出行|何时|什么时候走/.test(text) ? 'advice'
      : /预测|走势|趋势|未来|分钟|小时|一刻钟|会.*好|之后|以后/.test(text) ? 'forecast'
      : /哪些|哪里|总览|看看.*路况|所有道路/.test(text) ? 'overview'
      : /路况|拥堵|堵|畅通|速度/.test(text) || road ? 'current' : 'unsupported';
    if (/导航|路线规划|怎么走|怎么去|绕行路线|到达时间|天气|气温|吃什么/.test(text)) intent = 'unsupported';
    const id = road?.id ?? roadId;
    const response: AgentResponse = { id: crypto.randomUUID(), role: 'assistant', text: '', intent, roadIds: [], horizon, scenario };
    if (intent === 'unsupported') return { ...response, text: '目前我可以查询五条试点道路的模拟路况、15 / 30 / 60 分钟趋势，并解释诊断依据和出行建议。暂不支持导航、路线规划或实时到达时间。你可以试试「七莘路半小时后会好一些吗？」' };
    if (intent === 'overview' || (!id && intent === 'current')) {
      const roads = trafficService.getOverview(scenario);
      const congested = roads.filter(r => r.status === 'congested' || r.status === 'severe');
      const missing = roads.filter(r => r.status === 'missing');
      return { ...response, intent: 'overview', roadIds: roads.map(r => r.id), horizon: 0, text: `当前演示场景中，${congested.length ? `${congested.map(r => r.name).join('、')}存在拥堵` : '试点道路暂无拥堵或严重拥堵'}。${missing.length ? `${missing.map(r => r.name).join('、')}数据缺失，暂不判断路况。` : ''}点击下方道路卡片，可以在地图上定位并继续查看。` };
    }
    if (!id) return { ...response, intent: 'clarify', roadIds: trafficService.listRoads().map(r => r.id), text: '你想了解哪条道路？请点击下面的道路，或在问题中写明道路名称，我会结合该路段和方向继续回答。' };
    const detail = trafficService.getRoad(id, scenario)!;
    const label = `${detail.name}${detail.direction}`;
    response.roadIds = [id];
    if (detail.quality === 'missing') return { ...response, text: `${label}连续 15 分钟缺少观测数据，当前状态和未来预测均已暂停。暂时无法可靠判断拥堵原因或最佳出发时间，建议核实最新路况。` };
    if (intent === 'forecast') {
      const target = horizon === 0 ? 30 : horizon;
      const point = detail.forecast.find(p => p.minutes === target)!;
      const direction = point.speed > detail.speed! ? '有望改善' : point.speed < detail.speed! ? '可能加重' : '预计基本持平';
      return { ...response, horizon: target, text: `${label}目前${STATUS[detail.status].label}，速度约 ${detail.speed} km/h。${target} 分钟后${direction}，模拟预测约 ${point.speed} km/h，对应${STATUS[getStatus(point.speed, detail.freeSpeed)].label}。预测区间为 ${point.low}–${point.high} km/h，越远期越不确定。` };
    }
    if (intent === 'diagnosis') return { ...response, text: `${label}${detail.status === 'free' ? '当前保持畅通' : `当前${STATUS[detail.status].label}，已持续 ${detail.duration} 分钟`}。${detail.causes[0]}以下将观测证据与原因推测分开列出；目前没有核实的事故或信号配时数据。` };
    if (intent === 'advice') return { ...response, text: `${label}当前${STATUS[detail.status].label}。${detail.forecast[1].speed > detail.speed! ? '未来 30 分钟模拟速度呈回升趋势；若行程灵活，可关注稍晚出发的条件。' : '可按自己的行程安排出发，并留意后续变化。'}这些建议仅针对当前路段，不构成导航路线或到达时间承诺。` };
    return { ...response, text: `${label}当前${STATUS[detail.status].label}，模拟速度 ${detail.speed} km/h${detail.duration ? `，已持续 ${detail.duration} 分钟` : ''}。我已在地图上定位该路段，你可以继续问未来趋势或拥堵原因。` };
  },
};
