import { describe, expect, it } from 'vitest';
import { agentService, parseHorizon } from './agent';
import { getStatus, speedAt, trafficService } from './traffic';
import type { AgentRequest, Scenario } from '../types';
import geometrySource from '../../public/data/roads.geojson?raw';
const ask = (text: string, changes: Partial<AgentRequest> = {}) => agentService.ask({ text, roadId: null, scenario: 'peak', horizon: 0, ...changes });
describe('traffic scenarios', () => {
  it('ships genuine local geometry for every supported road', () => {
    const geo = JSON.parse(geometrySource) as { type: string; features: { properties: { roadId: string; sourceFeatureId: number }; geometry: { type: string; coordinates: number[][] } }[] };
    expect(geo.type).toBe('FeatureCollection');
    expect(new Set(geo.features.map(f => f.properties.roadId))).toEqual(new Set(trafficService.listRoads().map(r => r.id)));
    geo.features.forEach(f => {
      expect(f.properties.sourceFeatureId).toBeGreaterThan(0);
      expect(f.geometry.type).toBe('LineString');
      expect(f.geometry.coordinates.length).toBeGreaterThan(1);
      f.geometry.coordinates.forEach(([lon, lat]) => {
        expect(lon).toBeGreaterThan(121.3); expect(lon).toBeLessThan(121.5);
        expect(lat).toBeGreaterThan(31.02); expect(lat).toBeLessThan(31.2);
      });
    });
  });
  it('keeps evidence and advice consistent with improving and free-flow conditions', () => {
    const improved = trafficService.getRoad('qixin', 'recovery')!;
    expect(improved.evidence[0].value).toContain('升至');
    const free = trafficService.getRoad('hongmei', 'peak')!;
    expect(free.evidence[1].value).toContain('无持续');
    expect(free.advice[1].evidence).not.toContain('低于');
  });
  it('classifies ratio boundaries and missing values', () => {
    expect(getStatus(37.5, 50)).toBe('free');
    expect(getStatus(25, 50)).toBe('slow');
    expect(getStatus(15, 50)).toBe('congested');
    expect(getStatus(14.9, 50)).toBe('severe');
    expect(getStatus(null, 50)).toBe('missing');
    expect(getStatus(NaN, 50)).toBe('missing');
  });
  it.each(['peak', 'recovery', 'missing'] as Scenario[])('%s exposes five consistent directional segments', scenario => {
    const roads = trafficService.getOverview(scenario);
    expect(roads).toHaveLength(5);
    expect(new Set(roads.map(r => r.id)).size).toBe(5);
    roads.forEach(r => {
      expect(r.direction).toBeTruthy();
      expect(r.status).toBe(getStatus(r.speed, r.freeSpeed));
      expect(r.history).toHaveLength(7);
      if (r.quality === 'complete') {
        expect(r.forecast.map(p => p.minutes)).toEqual([15, 30, 60]);
        r.forecast.forEach(p => { expect(p.low).toBeLessThanOrEqual(p.speed); expect(p.high).toBeGreaterThanOrEqual(p.speed); });
      }
    });
  });
  it('never fabricates forecasts or TTI when observations are missing', () => {
    const road = trafficService.getRoad('qixin', 'missing')!;
    expect(road.speed).toBeNull(); expect(road.tti).toBeNull(); expect(road.ratio).toBeNull();
    expect(road.forecast).toEqual([]);
    [0, 15, 30, 60].forEach(h => expect(speedAt(road, h as 0 | 15 | 30 | 60)).toBeNull());
  });
  it('recovery improves speed without mutating the peak scenario', () => {
    expect(trafficService.getRoad('qixin', 'recovery')!.speed).toBeGreaterThan(trafficService.getRoad('qixin', 'peak')!.speed!);
    const first = trafficService.getRoad('qixin', 'peak')!;
    first.forecast[0].speed = -1;
    expect(trafficService.getRoad('qixin', 'peak')!.forecast[0].speed).toBe(18);
  });
});
describe('controlled agent and context', () => {
  it('identifies the requested road, direction, forecast horizon and scenario', () => {
    const response = ask('七莘路半小时后会好一些吗？');
    expect(response.intent).toBe('forecast'); expect(response.roadIds).toEqual(['qixin']); expect(response.horizon).toBe(30);
    expect(response.text).toContain('北向'); expect(response.text).toContain('24 km/h');
  });
  it('uses the currently selected road for follow-up questions', () => {
    expect(ask('那半小时后呢', { roadId: 'wuzhong' }).roadIds).toEqual(['wuzhong']);
    expect(ask('那半小时后呢', { roadId: 'caobao' }).roadIds).toEqual(['caobao']);
    expect(ask('沪闵路半小时后呢', { roadId: 'qixin' }).roadIds).toEqual(['humin']);
  });
  it('asks for a road rather than assuming one', () => {
    const response = ask('解释一下这段路拥堵的原因');
    expect(response.intent).toBe('clarify'); expect(response.roadIds).toHaveLength(5);
  });
  it('returns all roads for an overview even with an existing context', () => {
    const response = ask('现在有哪些道路比较堵？', { roadId: 'qixin' });
    expect(response.intent).toBe('overview'); expect(response.roadIds).toHaveLength(5); expect(response.horizon).toBe(0);
  });
  it.each(['七莘路未来15分钟如何', '为什么堵', '出行建议'])('explains missing data for %s', text => {
    const response = ask(text, { scenario: 'missing', roadId: 'qixin' });
    expect(response.text).toContain('暂停'); expect(response.text).not.toContain('24 km/h');
  });
  it.each(['帮我导航去机场', '七莘路绕行路线', '今天吃什么', '天气如何'])('states limitations for %s', text => {
    const response = ask(text); expect(response.intent).toBe('unsupported'); expect(response.roadIds).toEqual([]);
  });
  it('parses Chinese and numeric horizons without losing context', () => {
    expect(parseHorizon('一小时后', 0)).toBe(60); expect(parseHorizon('十五分钟后', 30)).toBe(15);
    expect(parseHorizon('现在怎么样', 60)).toBe(0); expect(parseHorizon('为什么堵', 30)).toBe(30);
  });
});
