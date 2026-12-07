import { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import type { FeatureCollection, LineString } from 'geojson';
import { Minus, Plus, LocateFixed, Layers3, RotateCw, CloudOff, Navigation2, ChevronRight, X, Clock3, MoveUpRight, Info } from 'lucide-react';
import type { Horizon, RoadDetail, Scenario } from '../types';
import { getStatus, speedAt, STATUS } from '../services/traffic';
import { SCENARIOS } from '../data/scenarios';
import ForecastChart from './ForecastChart';

interface Props { roads: RoadDetail[]; selectedId: string | null; horizon: Horizon; scenario: Scenario; onSelect: (id: string | null) => void; onHorizon: (h: Horizon) => void; onAsk: (text: string) => void; visible: boolean }
const INITIAL_CENTER: L.LatLngTuple = [31.123, 121.386];
const mapBounds: L.LatLngBoundsExpression = [[31.045, 121.325], [31.19, 121.46]];
export default function TrafficMap(props: Props) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const lineLayer = useRef<L.LayerGroup | null>(null);
  const tileLayer = useRef<L.MaplibreGL | null>(null);
  const callbackRef = useRef(props.onSelect);
  callbackRef.current = props.onSelect;
  const [geometry, setGeometry] = useState<FeatureCollection<LineString> | null>(null);
  const [geometryError, setGeometryError] = useState(false);
  const [tileError, setTileError] = useState(false);
  const [tileLoading, setTileLoading] = useState(true);
  const [showRoads, setShowRoads] = useState(true);
  const [retry, setRetry] = useState(0);
  const [showInfo, setShowInfo] = useState(false);
  const selected = props.roads.find(r => r.id === props.selectedId);
  const slowRoads = props.roads.filter(r => ['congested', 'severe'].includes(getStatus(speedAt(r, props.horizon), r.freeSpeed)));
  useEffect(() => {
    const controller = new AbortController();
    setGeometryError(false);
    fetch('/data/roads.geojson', { signal: controller.signal }).then(r => { if (!r.ok) throw new Error('road data'); return r.json(); }).then(setGeometry).catch(e => { if (e.name !== 'AbortError') setGeometryError(true); });
    return () => controller.abort();
  }, [retry]);
  useEffect(() => {
    if (!container.current) return;
    const instance = L.map(container.current, { center: INITIAL_CENTER, zoom: 12, zoomControl: false, attributionControl: false, minZoom: 10, maxZoom: 18, preferCanvas: true });
    L.control.attribution({ position: 'bottomright', prefix: false }).addAttribution('<a href="https://openfreemap.org/" target="_blank" rel="noreferrer">OpenFreeMap</a> © <a href="https://openmaptiles.org/" target="_blank" rel="noreferrer">OpenMapTiles</a> · Data © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap</a> contributors').addTo(instance);
    map.current = instance;
    instance.fitBounds(mapBounds, { padding: [30, 30], animate: false });
    let disposed = false;
    let loaded = false;
    // Keep Leaflet interactions and overlays; MapLibre only renders the OSM vector basemap.
    Promise.all([import('@maplibre/maplibre-gl-leaflet'), import('maplibre-gl')]).then(([{ maplibreGL }, { setWorkerUrl }]) => {
      if (disposed) return;
      setWorkerUrl(workerUrl);
      const tiles = maplibreGL({ style: 'https://tiles.openfreemap.org/styles/positron', attributionControl: false, interactive: false });
      tiles.addTo(instance);
      tileLayer.current = tiles;
      const gl = tiles.getMaplibreMap();
      gl.on('error', () => { if (!disposed) { setTileError(true); setTileLoading(false); } });
      gl.on('idle', () => { if (!disposed) { loaded = true; setTileError(false); setTileLoading(false); } });
    }).catch(() => { if (!disposed) { setTileError(true); setTileLoading(false); } });
    const timeout = window.setTimeout(() => { if (!loaded && !disposed) { setTileLoading(false); setTileError(true); } }, 15000);
    const resize = new ResizeObserver(() => instance.invalidateSize());
    resize.observe(container.current);
    return () => { disposed = true; clearTimeout(timeout); resize.disconnect(); instance.remove(); map.current = null; tileLayer.current = null; };
  }, []);
  useEffect(() => {
    if (!map.current || !geometry) return;
    lineLayer.current?.remove();
    const group = L.layerGroup();
    const allBounds: L.LatLngTuple[] = [];
    if (showRoads) {
      for (const feature of geometry.features) {
        const road = props.roads.find(r => r.id === feature.properties?.roadId);
        if (!road) continue;
        const coords = feature.geometry.coordinates.map(p => [p[1], p[0]] as L.LatLngTuple);
        const active = road.id === props.selectedId;
        const status = getStatus(speedAt(road, props.horizon), road.freeSpeed);
        if (active) {
          allBounds.push(...coords);
          L.polyline(coords, { color: '#fff', weight: 12, opacity: .95, interactive: false, lineCap: 'round' }).addTo(group);
          L.polyline(coords, { color: '#316cde', weight: 9, opacity: .65, interactive: false, lineCap: 'round' }).addTo(group);
        }
        const line = L.polyline(coords, { color: STATUS[status].color, weight: active ? 5 : 4.5, opacity: active ? 1 : .88, dashArray: status === 'missing' ? '5 6' : undefined, lineCap: 'round' });
        line.bindTooltip(`${road.name} · ${road.direction} · ${STATUS[status].label}`, { sticky: true, direction: 'top', className: 'road-tooltip' });
        line.on('click', () => callbackRef.current(road.id));
        line.addTo(group);
        // A generous transparent click target keeps narrow road geometry usable.
        L.polyline(coords, { weight: 18, opacity: 0 }).on('click', () => callbackRef.current(road.id)).addTo(group);
      }
      props.roads.forEach(road => {
        const roadFeatures = geometry.features.filter(f => f.properties?.roadId === road.id);
        const coordinates = roadFeatures.flatMap(f => f.geometry.coordinates);
        if (!coordinates.length) return;
        const closest = coordinates.reduce((best, p) => Math.abs(p[0] - road.center[1]) + Math.abs(p[1] - road.center[0]) < Math.abs(best[0] - road.center[1]) + Math.abs(best[1] - road.center[0]) ? p : best);
        const status = getStatus(speedAt(road, props.horizon), road.freeSpeed);
        const marker = L.marker([closest[1], closest[0]], { icon: L.divIcon({ className: 'road-marker-wrapper', html: `<button class="road-map-label ${road.id === props.selectedId ? 'active' : ''}" aria-label="选择${road.name}${road.direction}"><span style="background:${STATUS[status].color}"></span>${road.name}<small>${road.direction}</small></button>`, iconSize: [110, 30], iconAnchor: [55, 15] }), keyboard: true, title: `${road.name}${road.direction}` });
        marker.on('click', () => callbackRef.current(road.id));
        marker.addTo(group);
      });
    }
    group.addTo(map.current);
    lineLayer.current = group;
  }, [geometry, props.roads, props.selectedId, props.horizon, showRoads]);
  useEffect(() => {
    if (!map.current || !props.visible) return;
    map.current.invalidateSize();
    if (selected) {
      const coordinates = geometry?.features.filter(f => f.properties?.roadId === selected.id).flatMap(f => f.geometry.coordinates) ?? [];
      const closest = coordinates.length ? coordinates.reduce((best, p) => Math.abs(p[0] - selected.center[1]) + Math.abs(p[1] - selected.center[0]) < Math.abs(best[0] - selected.center[1]) + Math.abs(best[1] - selected.center[0]) ? p : best) : [selected.center[1], selected.center[0]];
      const offset: L.PointTuple = map.current.getSize().x < 500 ? [0, 110] : [120, 0];
      const target = map.current.project([closest[1], closest[0]], 13).add(offset);
      map.current.setView(map.current.unproject(target, 13), 13, { animate: false });
    }
  }, [props.selectedId, props.visible, geometry, selected]);
  const reloadTiles = () => {
    setTileError(false); setTileLoading(true);
    tileLayer.current?.getMaplibreMap().setStyle('https://tiles.openfreemap.org/styles/positron', { diff: false });
    setRetry(r => r + 1);
    window.setTimeout(() => { setTileLoading(false); if (!tileLayer.current?.getMaplibreMap().isStyleLoaded()) setTileError(true); }, 15000);
  };
  const displaySpeed = selected ? speedAt(selected, props.horizon) : null;
  const displayStatus = selected ? getStatus(displaySpeed, selected.freeSpeed) : 'missing';
  return <section className="map-panel" aria-label="道路地图与详情">
    <div ref={container} className="leaflet-map" aria-label="闵行区道路地图" />
    <div className="map-topline"><div className="map-location"><span className="location-dot" /><strong>上海 · 闵行</strong><span className="map-location-divider" /><span>{props.horizon === 0 ? '当前路况' : `${props.horizon} 分钟后预测`}</span></div><button className="map-info-button" title="地图与数据说明" aria-label="地图与数据说明" onClick={() => setShowInfo(!showInfo)}><Info size={17} /></button></div>
    {showInfo && <div className="map-info-popover"><strong>真实底图 · 模拟路况</strong><p>道路几何来源于 OpenStreetMap。彩色中心线展示试点道路的模拟状态，所选方向以标签为准，并非实测车道。</p><p>地图需联网；不提供导航和自动绕行。</p></div>}
    <div className="map-summary"><span className="summary-pulse" /><span>{slowRoads.length ? <><b>{slowRoads.length} 条</b>试点道路{props.horizon ? '预测拥堵' : '正在拥堵'}</> : '试点道路通行压力较小'}</span><span className="summary-demo">模拟</span></div>
    {(tileLoading && !tileError) && <div className="tile-notice loading"><RotateCw size={13} className="spin" /> 正在加载在线底图…</div>}
    {(tileError || geometryError) && <div className="tile-notice" role="status"><CloudOff size={16} /><span>{geometryError ? '道路图层加载失败' : '在线底图暂不可用，问答与道路信息仍可使用'}</span><button onClick={reloadTiles}>重试</button></div>}
    <div className="map-controls"><button aria-label="放大地图" onClick={() => map.current?.zoomIn()}><Plus size={19} /></button><button aria-label="缩小地图" onClick={() => map.current?.zoomOut()}><Minus size={19} /></button><span /><button aria-label="查看全部道路" title="查看全部道路" onClick={() => { props.onSelect(null); map.current?.fitBounds(mapBounds, { padding: [30, 30] }); }}><LocateFixed size={18} /></button><button aria-label="切换路况图层" title="切换路况图层" aria-pressed={showRoads} className={showRoads ? 'is-on' : ''} onClick={() => setShowRoads(v => !v)}><Layers3 size={18} /></button></div>
    {selected && <div className="map-detail" key={selected.id + props.scenario}>
      <div className="detail-eyebrow"><span><Navigation2 size={11} /> 已选路段</span><button aria-label="关闭路段详情" onClick={() => props.onSelect(null)}><X size={15} /></button></div>
      <div className="detail-heading"><h3>{selected.name}<span>{selected.direction} <MoveUpRight size={13} /></span></h3><span className={`status-badge ${displayStatus}`}>{STATUS[displayStatus].label}</span></div>
      <p className="road-section">{selected.section} · 方向为模拟设定</p>
      <div className="detail-metrics"><div><span>{props.horizon ? `${props.horizon} 分钟后速度` : '当前平均速度'}</span><strong>{displaySpeed ?? '—'}<small>km/h</small></strong></div><div><span>当前拥堵持续</span><strong>{selected.duration ?? '—'}<small>分钟</small></strong></div><div><span>当前 TTI <Info size={10} /></span><strong>{selected.tti?.toFixed(1) ?? '—'}<small>倍</small></strong></div></div>
      {selected.quality === 'missing' ? <div className="missing-data"><CloudOff size={21} /><strong>数据不足，预测已暂停</strong><span>{selected.qualityNote}</span></div> : <><div className="chart-heading"><strong>通行趋势</strong><span><i />历史<i className="predicted" />预测</span></div><ForecastChart road={selected} horizon={props.horizon} compact /><div className="chart-footnote">阴影为模拟预测区间，非统计校准置信区间</div></>}
      <div className="detail-quality"><span className={selected.quality === 'missing' ? 'quality-missing' : ''}><i />{selected.quality === 'missing' ? '数据缺失' : '模拟字段完整'}</span><span><Clock3 size={11} />{SCENARIOS[props.scenario].time} 场景时间</span></div>
      <button className="detail-ask" onClick={() => props.onAsk(`分析一下${selected.name}的未来走势`)}>让 Agent 分析这条路 <ChevronRight size={15} /></button>
    </div>}
    <div className="map-bottom"><div className="horizon-control"><span><Clock3 size={13} />查看时刻</span>{([0, 15, 30, 60] as Horizon[]).map(h => <button key={h} className={props.horizon === h ? 'active' : ''} onClick={() => props.onHorizon(h)}>{h === 0 ? '当前' : `+${h} 分钟`}</button>)}</div><div className="map-legend">{Object.entries(STATUS).map(([key, s]) => <span key={key}><i style={{ background: s.color }} />{s.label}</span>)}</div></div>
  </section>;
}
