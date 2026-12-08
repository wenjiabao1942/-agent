// Integration adapter. Demo IDs must never be guessed from road names.
export interface RoadIdentity {
  status: 'resolved' | 'unmapped';
  namespace: string;
  external_id: string;
  road_id: string | null;
}

export async function resolveRoadIdentity(
  apiBase: string, namespace: string, externalId: string,
): Promise<string> {
  const query = new URLSearchParams({ namespace, external_id: externalId });
  const response = await fetch(`${apiBase.replace(/\/$/, '')}/api/identities/resolve?${query}`);
  if (!response.ok) throw new Error(`道路映射查询失败：${response.status}`);
  const data: RoadIdentity = await response.json();
  if (data.namespace !== namespace || data.external_id !== externalId ||
      data.status !== 'resolved' || typeof data.road_id !== 'string' || !data.road_id) {
    throw new Error('道路编号未核验映射，请先确认区段；禁止自动按名称匹配');
  }
  return data.road_id;
}
