// Extract a handful of named OSM-derived centerlines; never invent coordinates.
import { mkdir, writeFile } from 'node:fs/promises';
import { VectorTile } from '@mapbox/vector-tile';
import { PbfReader } from 'pbf';
const roads = [
  ['qixin', '七莘路', 31.133, 121.359], ['wuzhong', '吴中路', 31.173, 121.375],
  ['caobao', '漕宝路', 31.156, 121.37], ['humin', '沪闵路', 31.104, 121.393],
  ['hongmei', '虹梅南路', 31.075, 121.44],
];
const metadataUrl = 'https://tiles.openfreemap.org/planet';
const metadata = await (await fetch(metadataUrl, { signal: AbortSignal.timeout(20000) })).json();
const features = [], sources = [], cache = new Map();
for (const [roadId, name, lat, lon] of roads) {
  const z = 14, x = Math.floor((lon + 180) / 360 * 2 ** z), y = Math.floor((1 - Math.asinh(Math.tan(lat * Math.PI / 180)) / Math.PI) / 2 * 2 ** z);
  const url = metadata.tiles[0].replace('{z}', z).replace('{x}', x).replace('{y}', y);
  let tile = cache.get(url);
  if (!tile) {
    const response = await fetch(url, { headers: { 'User-Agent': 'MinhangTravelDemo/1.0 (local educational road geometry extraction)' }, signal: AbortSignal.timeout(20000) });
    if (!response.ok) throw new Error(`HTTP ${response.status}: ${url}`);
    tile = new VectorTile(new PbfReader(new Uint8Array(await response.arrayBuffer())));
    cache.set(url, tile); sources.push(url);
  }
  const layer = tile.layers.transportation_name;
  let count = 0;
  for (let i = 0; i < layer.length; i++) {
    const feature = layer.feature(i);
    if (feature.properties.name !== name || feature.type !== 2) continue;
    const geo = feature.toGeoJSON(x, y, z);
    const lines = geo.geometry.type === 'LineString' ? [geo.geometry.coordinates] : geo.geometry.coordinates;
    for (const coordinates of lines) {
      if (coordinates.length < 2) continue;
      features.push({ type: 'Feature', properties: { roadId, name, sourceFeatureId: feature.id, sourceTile: `${z}/${x}/${y}` }, geometry: { type: 'LineString', coordinates } }); count++;
    }
  }
  console.log(JSON.stringify({ roadId, name, lines: count, nearbyNames: count ? undefined : [...new Set(Array.from({length:layer.length}, (_,i)=>layer.feature(i).properties.name))] }));
  if (!count) throw new Error(`No genuine geometry found for ${name}`);
}
await mkdir('public/data', { recursive: true });
await writeFile('public/data/roads.geojson', JSON.stringify({ type: 'FeatureCollection', features }));
await writeFile('public/data/roads.source.json', JSON.stringify({
  source: 'OpenStreetMap via OpenFreeMap / OpenMapTiles', copyright: '© OpenStreetMap contributors, © OpenMapTiles', license: 'ODbL 1.0',
  attributionUrl: 'https://www.openstreetmap.org/copyright', provider: 'https://openfreemap.org/', terms: 'https://openfreemap.org/tos/',
  coordinateSystem: 'WGS84 / EPSG:4326', retrievedAt: new Date().toISOString(), metadataUrl, sourceTiles: sources,
  note: 'Named line geometries from transportation_name at zoom 14; simplified/clipped demonstration corridors. Source feature IDs are vector-tile IDs, NOT verified OSM way IDs. Direction and traffic are simulated; not suitable for navigation.',
  features: features.map(f=>f.properties),
}, null, 2));
console.log(`Saved ${features.length} genuine road lines.`);
