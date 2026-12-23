import { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import type { Detail, RoadEntry } from './connected';

type Props = { searchFocus: RoadEntry | null; roads: RoadEntry[]; allRoads: RoadEntry[]; onShowAll: () => void; selectedId: string | null; onSelect: (id: string) => void; detail: Detail | null; color: string };
export default function ConnectedMap({ searchFocus, roads, allRoads, onShowAll, selectedId, onSelect, detail, color }: Props) {
  const element = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const layers = useRef<L.LayerGroup | null>(null);
  const callback = useRef(onSelect); callback.current = onSelect;

  const fitted = useRef(false);
  const tiles = useRef<L.MaplibreGL | null>(null);
  const [error, setError] = useState(false);
  const visibleRoads = roads.filter(r => r.geometry);
  useEffect(() => {
    if (!element.current) return;
    const m = L.map(element.current, { center: [31.10, 121.42], zoom: 12, zoomControl: false });
    map.current = m;
    L.control.zoom({ position: 'bottomleft' }).addTo(m);
    m.attributionControl.setPrefix(false).addAttribution('OpenFreeMap · OpenMapTiles · © OpenStreetMap contributors');
    let disposed = false;
    Promise.all([import('@maplibre/maplibre-gl-leaflet'), import('maplibre-gl')]).then(([{ maplibreGL }, { setWorkerUrl }]) => {
      if (disposed) return;
      setWorkerUrl(workerUrl);
      const base = maplibreGL({ style: 'https://tiles.openfreemap.org/styles/liberty', attributionControl: false, interactive: false });
      base.addTo(m); tiles.current = base;
      base.getMaplibreMap().on('error', () => { if (!disposed) setError(true); });
      base.getMaplibreMap().on('idle', () => { if (!disposed) setError(false); });
    }).catch(() => { if (!disposed) setError(true); });
    const observer = new ResizeObserver(() => m.invalidateSize()); observer.observe(element.current);
    return () => { disposed = true; observer.disconnect(); m.remove(); map.current = null; fitted.current = false; tiles.current = null; };
  }, []);
  useEffect(() => {
    const m = map.current; if (!m) return;
    layers.current?.remove();
    const group = L.layerGroup().addTo(m); layers.current = group;
    const all: L.LatLngTuple[] = [];
    const targets: { road: RoadEntry; line: L.Polyline }[] = [];
    // Wide transparent paths ease touch selection but can overlap. Resolve the
    // actual nearest centerline, cycling coincident sections in stable ID order.
    const selectAt = (event: L.LeafletMouseEvent) => {
      const nearby = targets.map(({ road, line }) => ({
        road, distance: line.closestLayerPoint(event.layerPoint)?.distanceTo(event.layerPoint) ?? Infinity
      })).filter(item => item.distance <= 10);
      const minimum = Math.min(...nearby.map(item => item.distance));
      const tied = nearby.filter(item => item.distance <= minimum + 1)
        .sort((a, b) => a.road.id.localeCompare(b.road.id));
      if (!tied.length) return;
      const current = tied.findIndex(item => item.road.id === selectedId);
      callback.current(tied[(current + 1) % tied.length].road.id);
    };
    const ordered = [...roads].sort((a, b) => Number(a.id === selectedId) - Number(b.id === selectedId));
    for (const road of ordered) {
      const geometry = road.id === selectedId && detail?.id === selectedId ? detail.geometry || road.geometry : road.geometry;
      if (!geometry) continue;
      const points = geometry.coordinates.map(p => [p[1], p[0]] as L.LatLngTuple);
      all.push(...points);
      const active = road.id === selectedId;
      const stroke = active ? (detail?.id === selectedId && color !== '#98a3b5' ? color : '#245fdd') : '#427fd8';
      L.polyline(points, { color: '#fff', weight: active ? 11 : 7, opacity: .9, interactive: false }).addTo(group);
      L.polyline(points, { color: stroke, weight: active ? 6 : 4, opacity: active ? 1 : .75, interactive: false }).addTo(group);
      const hit = L.polyline(points, { color: '#fff', weight: 18, opacity: 0, className: 'traffic-road-hit' }).addTo(group);
      const label = `${road.name} · ${road.direction} · 区段 ${road.section}`;
      const tooltip = document.createElement('span'); tooltip.textContent = label + '（点击查看）';
      hit.bindTooltip(tooltip, { sticky: true });
      targets.push({road, line: hit});
      hit.on('click', selectAt);
      const path = hit.getElement();
      if (path) {
        path.setAttribute('role', 'button'); path.setAttribute('tabindex', '0');
        path.setAttribute('aria-label', `地图选择${label}`);
        path.setAttribute('aria-pressed', String(active));
        path.addEventListener('keydown', e => { if (e instanceof KeyboardEvent && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); callback.current(road.id); } });
      }
    }
    if (!fitted.current && all.length) { m.fitBounds(L.latLngBounds(all), { padding: [35, 35], maxZoom: 13 }); fitted.current = true; }
  }, [roads, selectedId, detail, color]);
  useEffect(() => {
    const m = map.current;
    const container = element.current;
    const coordinates = searchFocus?.geometry?.coordinates;
    if (!m || !container || !coordinates?.length) return;
    const bounds = L.latLngBounds(coordinates.map(([lng, lat]) => [lat, lng] as L.LatLngTuple));
    const focus = () => {
      if (!container.clientWidth || !container.clientHeight) return;
      observer.disconnect();
      m.invalidateSize({ pan: false });
      m.fitBounds(bounds, { padding: [42, 60], maxZoom: 16, animate: false });
    };
    // On narrow screens the map may be hidden until the map tab is opened.
    const observer = new ResizeObserver(focus);
    observer.observe(container);
    focus();
    return () => observer.disconnect();
  }, [searchFocus]);

  const showAll = () => {
    onShowAll();
    const points = allRoads.flatMap(r => r.geometry?.coordinates.map(p => [p[1], p[0]] as L.LatLngTuple) || []);
    if (points.length) map.current?.fitBounds(L.latLngBounds(points), { padding: [35, 35], maxZoom: 13 });
  };
  return <div className="connected-map-wrap">
    <div ref={element} className="connected-map" aria-label="闵行道路底图" />
    <div className="connected-map-label">上海 · 闵行 <small>{visibleRoads.length} 个可选区段</small></div>
    <button className="connected-map-all" onClick={showAll}>查看全部区段</button>
    <div className="connected-map-note" role="status">{visibleRoads.length ? '点击道路即可切换区段，重复点击重叠位置可轮换方向。蓝色表示可选。' : '暂无可绘制的区段，请检查筛选条件和坐标配置。'}<small>底图定位为近似显示；采集坐标按来源配置适配，原始数据保持不变。</small></div>
    {error && <div className="connected-map-offline">在线底图加载异常，道路图层仍可点击。<button onClick={() => { setError(false); tiles.current?.getMaplibreMap().setStyle('https://tiles.openfreemap.org/styles/liberty', { diff: false }); }}>重试底图</button></div>}
  </div>;
}
