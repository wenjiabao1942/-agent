"""Use from another Python backend. Execute from project root."""
from pathlib import Path
from traffic_predictor.prediction import Predictor
from traffic_predictor.repositories import SQLRepository


def forecast_from_sql(database_url: str, road_id: str, as_of=None):
    predictor = Predictor(Path(__file__).resolve().parents[1] / "artifacts")
    source = SQLRepository(database_url)
    try:
        return predictor.predict_from_repository(road_id, source, as_of)
    finally:
        source.close()

# A production service should reuse Predictor and SQLRepository instances.
# SQLRepository queries the standard table; adapt history() for your existing schema.
