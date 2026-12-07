import { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import type { Detail } from './connected';

export default function ConnectedMap({ detail, color }: { detail: Detail | null; color: string }) {
  const element = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const line = useRef<L.Polyline | null>(null);
  const [error, setError] = useState(false);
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
      const tiles = maplibreGL({ style: 'https://tiles.openfreemap.org/styles/positron', attributionControl: false, interactive: false });
      tiles.addTo(m); tiles.getMaplibreMap().on('error', () => { if (!disposed) setError(true); });
    }).catch(() => { if (!disposed) setError(true); });
    const observer = new ResizeObserver(() => m.invalidateSize()); observer.observe(element.current);
    return () => { disposed = true; observer.disconnect(); m.remove(); map.current = null; };
  }, []);
  useEffect(() => {
    if (!map.current) return;
    line.current?.remove(); line.current = null;
    if (detail?.geometry) {
      const points = detail.geometry.coordinates.map(p => [p[1], p[0]] as L.LatLngTuple);
      line.current = L.polyline(points, { color, weight: 6 }).addTo(map.current);
      map.current.fitBounds(line.current.getBounds(), { padding: [40, 40], maxZoom: 14 });
    }
  }, [detail, color]);
  return <div className="connected-map-wrap">
    <div ref={element} className="connected-map" aria-label="闵行道路底图" />
    <div className="connected-map-label">上海 · 闵行</div>
    {!detail?.geometry && <div className="connected-map-note" role="status">道路坐标系尚未核验，暂不叠加区段线形；道路数据与预测可在左侧查看。</div>}
    {error && <div className="connected-map-offline">在线底图加载异常，本地道路查询仍可使用。</div>}
  </div>;
}
