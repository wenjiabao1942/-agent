"""FastAPI boundary: stable JSON contracts for frontend/DeepSeek tool callers."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import os
from datetime import datetime
import logging

from fastapi import FastAPI, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ConfigDict, field_validator

from .data import PredictionError, parse_time
from .prediction import Predictor
from .repositories import CSVRepository, SQLRepository

BASE = Path(__file__).resolve().parents[1]
DEFAULT_CSV = BASE.parents[1] / "traffic_training_data" / "traffic_observations.csv"
logger = logging.getLogger(__name__)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    timestamp: datetime
    speed_kmh: float | None = Field(default=None, ge=0, le=180)

    @field_validator("timestamp")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("timestamp 必须包含时区")
        return value


class PredictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    road_id: str = Field(min_length=1, max_length=100)
    observations: list[Observation] = Field(min_length=1, max_length=2000)
    as_of: datetime | None = None

    @field_validator("as_of")
    @classmethod
    def aware(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError("as_of 必须包含时区")
        return value


def create_app(artifacts: Path | None = None, repository=None) -> FastAPI:
    path = Path(artifacts or os.getenv("TRAFFIC_ARTIFACTS", BASE / "artifacts"))

    @asynccontextmanager
    async def lifespan(app):
        try:
            app.state.predictor = Predictor(path)
            app.state.model_error = None
        except PredictionError as e:
            app.state.predictor = None
            app.state.model_error = str(e)
        url = os.getenv("TRAFFIC_DATABASE_URL")
        app.state.repository = repository if repository is not None else (
            SQLRepository(url) if url else CSVRepository(Path(os.getenv("TRAFFIC_CSV_PATH", DEFAULT_CSV))))
        yield
        if repository is None and hasattr(app.state.repository, "close"):
            app.state.repository.close()

    app = FastAPI(title="道路六步 R 预测 API", version="1.0.0", lifespan=lifespan)
    origins = [s.strip() for s in os.getenv(
        "TRAFFIC_CORS_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173").split(",") if s.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type"])

    @app.exception_handler(PredictionError)
    async def prediction_error(request: Request, exc: PredictionError):
        status = 404 if exc.code == "ROAD_NOT_FOUND" else 503 if exc.code in (
            "MODEL_NOT_READY", "MODEL_UNAVAILABLE") else 422
        return JSONResponse(status_code=status, content={"error": {"code": exc.code, "message": str(exc)}})

    def predictor(request: Request):
        p = request.app.state.predictor
        if p is None:
            raise PredictionError("MODEL_NOT_READY", request.app.state.model_error)
        return p

    @app.get("/health")
    def health(request: Request):
        p = request.app.state.predictor
        return {"status": "ready" if p else "model_not_ready",
                "model_version": p.registry["run_id"] if p else None,
                "ready_roads": sum(r["status"] == "ready" for r in p.roads.values()) if p else 0}

    @app.get("/api/v1/roads")
    def roads(request: Request):
        return {"roads": predictor(request).list_roads()}

    @app.post("/api/v1/predict")
    def predict(body: PredictRequest, request: Request):
        return predictor(request).predict_records(body.road_id,
            [r.model_dump() for r in body.observations], body.as_of)

    @app.get("/api/v1/roads/{road_id}/forecast")
    def forecast(road_id: str, request: Request, as_of: str | None = Query(default=None)):
        try:
            if as_of is not None:
                parse_time(as_of)
            return predictor(request).predict_from_repository(road_id, request.app.state.repository, as_of)
        except PredictionError:
            raise
        except (ValueError, TypeError) as exc:
            raise PredictionError("INVALID_REQUEST", "查询时间格式无效，请使用带时区的 ISO 时间") from exc
        except Exception:
            logger.exception("Observation repository query failed")
            return JSONResponse(status_code=503, content={"error": {
                "code": "DATA_SOURCE_UNAVAILABLE", "message": "数据源暂不可用，请检查后端数据源配置"}})

    return app


app = create_app()
