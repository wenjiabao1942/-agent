import { useEffect, useRef } from 'react';
import * as echarts from 'echarts/core';
import { LineChart } from 'echarts/charts';
import { GridComponent, TooltipComponent, MarkLineComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { Detail, Step } from './connected';
echarts.use([LineChart, GridComponent, TooltipComponent, MarkLineComponent, CanvasRenderer]);

export default function ConnectedPlot({ detail, step }: { detail: Detail; step: Step }) {
  const element = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!element.current) return;
    const chart = echarts.init(element.current);
    const origin = detail.forecast.length ? new Date(detail.forecast[0].target_at).getTime() - 300000 : new Date(detail.reference_at).getTime();
    const history = detail.history.map(p => [new Date(p.at).getTime(), p.speed]);
    const forecast = detail.forecast.map(p => [new Date(p.target_at).getTime(), p.speed]);
    chart.setOption({
      grid: { left: 38, right: 20, top: 20, bottom: 30 },
      tooltip: { trigger: 'axis', valueFormatter: (v: unknown) => v == null ? '缺失' : `${v} km/h` },
      xAxis: { type: 'time', min: history[0]?.[0], max: origin + 1800000,
        axisLabel: { formatter: (value: number) => new Date(value).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false }) } },
      yAxis: { type: 'value', min: 0, name: 'km/h', splitLine: { lineStyle: { color: '#edf1f6' } } },
      series: [
        { name: '历史采集', type: 'line', data: history, connectNulls: false, symbolSize: 4, lineStyle: { color: '#8d9bb0' }, itemStyle: { color: '#8d9bb0' } },
        { name: '模型预测', type: 'line', data: forecast, connectNulls: false, symbolSize: 6, lineStyle: { color: '#3478ee', type: 'dashed' }, itemStyle: { color: '#3478ee' },
          markLine: { symbol: 'none', label: { show: false }, data: [{ xAxis: origin + step * 60000 }] } },
      ],
    });
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(element.current);
    return () => { observer.disconnect(); chart.dispose(); };
  }, [detail, step]);
  return <div className="connected-plot" ref={element} role="img" aria-label="历史真实速度与未来六步模型预测，无置信区间" />;
}
