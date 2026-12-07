// Standalone integration example. Existing frontend files have not been modified.
export type Road = {
  road_id: string; road_name: string; direction: string;
  status: 'ready' | 'insufficient_data' | 'training_error'; window?: number;
  model_quality?: string; warnings?: string[]; training_mode?: string;
};
export type Forecast = {
  road_id: string; model_version: string; forecast_origin: string; as_of: string;
  window_steps: number; v_free_kmh: number; is_historical: boolean;
  model_quality: string; model_warnings: string[]; training_mode: string;
  quality: { status: string; imputed_steps: number };
  predictions: Array<{step: number; target_time: string; r: number;
    status: {code: string; label: string; color: string; texture: boolean}}>;
};
const API = 'http://127.0.0.1:8000';
async function read<T>(response: Response): Promise<T> {
  const body = await response.json();
  if (!response.ok) throw new Error(body.error?.message ?? JSON.stringify(body.detail ?? body));
  return body;
}
export async function listRoads(): Promise<Road[]> {
  return (await read<{roads: Road[]}>(await fetch(`${API}/api/v1/roads`))).roads;
}
// Without asOf, the server queries current live history. Historical CSV needs explicit asOf.
export async function getForecast(roadId: string, asOf?: string): Promise<Forecast> {
  const query = asOf ? `?as_of=${encodeURIComponent(asOf)}` : '';
  return read(await fetch(`${API}/api/v1/roads/${encodeURIComponent(roadId)}/forecast${query}`));
}
export async function predictRecords(roadId: string,
  observations: Array<{timestamp: string; speed_kmh: number | null}>, asOf?: string): Promise<Forecast> {
  return read(await fetch(`${API}/api/v1/predict`, {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({road_id: roadId, observations, ...(asOf ? {as_of: asOf} : {})})}));
}
