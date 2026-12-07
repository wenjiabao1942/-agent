import { lazy, Suspense } from 'react';
import type { Horizon, RoadDetail } from '../types';
const ForecastPlot = lazy(() => import('./ForecastPlot'));
export default function ForecastChart(props: { road: RoadDetail; horizon: Horizon; compact?: boolean }) {
  return <Suspense fallback={<div className={`forecast-chart chart-loading${props.compact ? ' compact' : ''}`} role="status">正在加载趋势图…</div>}><ForecastPlot {...props} /></Suspense>;
}
