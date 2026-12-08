import { useEffect, useRef } from 'react';
import * as echarts from 'echarts/core';
import { LineChart, CustomChart } from 'echarts/charts';
import type { CustomSeriesRenderItem } from 'echarts';
import { GridComponent, TooltipComponent, MarkLineComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { Horizon, RoadDetail } from '../types';
echarts.use([LineChart, CustomChart, GridComponent, TooltipComponent, MarkLineComponent, CanvasRenderer]);

export default function ForecastPlot({ road, horizon, compact = false }: { road: RoadDetail; horizon: Horizon; compact?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current) return;
    const chart = echarts.init(ref.current, undefined, { renderer: 'canvas' });
    const date = new Date(road.observedAt);
    const minutes = [-30, -25, -20, -15, -10, -5, 0, 15, 30, 60];
    const formatTime = (offset: number) => new Date(date.getTime() + offset * 60000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Shanghai', hour12: false });
    const times = minutes.map(formatTime);
    const points = (values: (number | null)[]) => minutes.map((m, i) => [m, values[i]]);
    const future = [null, null, null, null, null, null, road.speed, ...road.forecast.map(p => p.speed)];
    const renderBand: CustomSeriesRenderItem = (_params, api) => {
      if (road.speed === null || !road.forecast.length) return;
      const upper = [[0, road.speed], ...road.forecast.map(p => [p.minutes, p.high])];
      const lower = road.forecast.map(p => [p.minutes, p.low]).reverse();
      return { type: 'polygon', shape: { points: [...upper, ...lower].map(p => api.coord(p)) }, style: { fill: 'rgba(52,120,238,0.10)' } };
    };
    chart.setOption({
      animationDuration: 400, color: ['#8492a8', '#3478ee'],
      grid: { left: 30, right: 22, top: 15, bottom: 22 },
      tooltip: { trigger: 'axis', backgroundColor: '#fff', borderColor: '#edf0f5', textStyle: { color: '#334155', fontSize: 12 },
        formatter: (params: unknown) => {
          const list = params as { dataIndex: number }[];
          const i = list[0]?.dataIndex ?? 0;
          const speed = i <= 6 ? road.history[i] : road.forecast[i - 7]?.speed;
          return `${times[i]} · ${i <= 6 ? '模拟观测' : '模拟预测'}<br/>${speed == null ? '暂无数据' : `${speed} km/h`}${i > 6 && road.forecast[i - 7] ? `<br/>区间 ${road.forecast[i - 7].low}–${road.forecast[i - 7].high} km/h` : ''}`;
        } },
      xAxis: { type: 'value', min: -30, max: 60, interval: 30, axisLine: { lineStyle: { color: '#e9edf3' } }, axisTick: { show: false }, splitLine: { show: false }, axisLabel: { color: '#738198', fontSize: 11, formatter: formatTime } },
      yAxis: { type: 'value', min: 0, max: road.freeSpeed, splitNumber: 3, axisLabel: { color: '#738198', fontSize: 11 }, splitLine: { lineStyle: { color: '#f0f3f7', type: 'dashed' } } },
      series: [
        { name: '不确定区间', type: 'custom', renderItem: renderBand, data: [0], silent: true, tooltip: { show: false }, z: 0 },
        { name: '历史观测', type: 'line', data: points([...road.history, null, null, null]), symbol: 'none', connectNulls: false, lineStyle: { width: 2.2, color: '#9aa8b9' } },
        { name: '未来预测', type: 'line', data: points(future), connectNulls: false, symbolSize: 5, itemStyle: { color: '#3478ee' }, lineStyle: { width: 2.5, type: 'dashed', color: '#3478ee' },
          markLine: { symbol: 'none', silent: true, label: { show: false }, lineStyle: { color: '#bdccea', type: 'dashed', width: 1 }, data: [{ xAxis: horizon }] } },
      ],
    });
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(ref.current);
    return () => { observer.disconnect(); chart.dispose(); };
  }, [road, horizon]);
  return <div ref={ref} className={`forecast-chart${compact ? ' compact' : ''}`} role="img" aria-label={`${road.name}${road.direction}历史及未来速度趋势，单位公里每小时；阴影为模拟预测区间`} />;
}
