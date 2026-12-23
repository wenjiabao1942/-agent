"""Model registry and six-horizon prediction, shared by CLI, HTTP and SQL callers."""
from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
import numpy as np
import pandas as pd
import xgboost as xgb

from .data import (PredictionError, TIMEZONE, HORIZON, MAX_FILL, normalize,
                   make_grid, model_features, calibrate, parse_time, congestion)


class Predictor:
    def __init__(self, artifacts: Path):
        self.artifacts = Path(artifacts)
        try:
            active = json.loads((self.artifacts / "active.json").read_text(encoding="utf-8"))
            self.run_dir = self.artifacts / "runs" / active["run_id"]
            self.registry = json.loads((self.run_dir / "registry.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, KeyError) as e:
            raise PredictionError("MODEL_NOT_READY", "还没有可用模型，请先运行 train") from e
        self.roads = {r["road_id"]: r for r in self.registry["roads"]}
        self._models = {}
        self._lock = Lock()

    def list_roads(self) -> list[dict]:
        fields = ("road_id", "road_name", "direction", "status", "reason", "window", "v_free_kmh",
                  "model_quality", "warnings", "training_mode", "train_samples")
        return [{k: r[k] for k in fields if k in r} for r in self.roads.values()]

    def road(self, rid: str) -> dict:
        if rid not in self.roads:
            raise PredictionError("ROAD_NOT_FOUND", "未知 road_id，请先查询道路列表")
        meta = self.roads[rid]
        if meta["status"] != "ready":
            raise PredictionError("MODEL_UNAVAILABLE", meta.get("reason", "该道路没有可用模型"))
        return meta

    def _model(self, rid):
        with self._lock:
            if rid not in self._models:
                m = xgb.Booster(params={"nthread": 2})
                m.load_model(self.run_dir / self.road(rid)["model_file"])
                self._models[rid] = m
        return self._models[rid]

    def predict_matrix(self, rid, frame):
        meta = self.road(rid)
        model = self._model(rid)
        raw = model.predict(xgb.DMatrix(frame, feature_names=list(frame.columns)))
        return calibrate(raw, meta["v_free_kmh"], float(model.attr("bin_strength") or 0))

    def predict_records(self, rid: str, records: list[dict] | pd.DataFrame, as_of=None) -> dict:
        meta = self.road(rid)
        f = records.copy() if isinstance(records, pd.DataFrame) else pd.DataFrame(records)
        if f.empty:
            raise PredictionError("NO_HISTORY", "没有该道路方向的历史观测")
        # The road ID supplies identity; raw records may omit road_name and direction.
        if "road_name" not in f:
            f["road_name"] = meta["road_name"]
        if "direction" not in f:
            f["direction"] = meta["direction"]
        f = normalize(f)
        if ((f.road_name != meta["road_name"]) | (f.direction != meta["direction"])).any():
            raise PredictionError("ROAD_MISMATCH", "观测记录与指定道路方向不一致")
        cutoff = parse_time(as_of) if as_of is not None else f.timestamp.max()
        f = f[f.timestamp <= cutoff]
        if f.empty:
            raise PredictionError("NO_HISTORY", "指定时刻以前没有观测")
        # Bound online work and fetch extra points to seed causal filling.
        start = cutoff.floor("5min") - pd.Timedelta(minutes=5 * (meta["window"] + MAX_FILL))
        f = f[f.timestamp >= start]
        if f.empty:
            raise PredictionError("DATA_GAP", "历史数据过旧，已超过可补全范围")
        grid = make_grid(f, end=cutoff)
        if len(grid) < meta["window"]:
            raise PredictionError("INSUFFICIENT_HISTORY", f"至少需要覆盖 {meta['window']} 个时间步")
        x = model_features(grid, meta).iloc[[-1]]
        if x.isna().any(axis=None):
            raise PredictionError("DATA_GAP", "输入窗口中有连续超过两步的缺失或缺少补全起点")
        pred = self.predict_matrix(rid, x)[0]
        if len(pred) != HORIZON or not np.isfinite(pred).all():
            raise PredictionError("INVALID_PREDICTION", "模型未返回六个有限预测值")
        # R can exceed 1. Only negative physically impossible ratios are bounded to zero.
        pred = np.maximum(pred, 0)
        base = grid.index[-1]
        now = pd.Timestamp.now(tz=TIMEZONE)
        measured = grid["snapshot_at"].dropna()
        last_snapshot = measured.iloc[-1]
        valid = grid.loc[grid.speed_kmh.notna(), "snapshot_at"].dropna()
        last_valid = valid.iloc[-1] if len(valid) else None
        age = max(0.0, (now - cutoff).total_seconds())
        history = grid.iloc[-meta["window"]:]
        return {
            "road_id": rid, "road_name": meta["road_name"], "direction": meta["direction"],
            "model_version": self.registry["run_id"], "model_strategy": "multi_output_tree",
            "window_steps": meta["window"], "step_minutes": 5, "horizon_steps": HORIZON,
            "model_quality": meta.get("model_quality", "legacy_evaluated"),
            "model_warnings": meta.get("warnings", []),
            "training_mode": meta.get("training_mode", "chronological_split"),
            "v_free_kmh": meta["v_free_kmh"], "forecast_origin": base.isoformat(),
            "as_of": cutoff.isoformat(), "generated_at": now.isoformat(),
            "last_snapshot_at": last_snapshot.isoformat(),
            "last_valid_observation_at": last_valid.isoformat() if last_valid is not None else None,
            "age_seconds": round(age, 1), "is_historical": age > 900,
            "quality": {"status": "imputed" if history.is_imputed.any() else "complete",
                        "imputed_steps": int(history.is_imputed.sum()), "max_fill_steps": MAX_FILL},
            "predictions": [{"step": h, "target_time": (base + pd.Timedelta(minutes=5*h)).isoformat(),
                             "r": float(v), "status": congestion(float(v))}
                            for h, v in enumerate(pred, 1)],
        }

    def predict_from_repository(self, rid: str, repository, as_of=None) -> dict:
        meta = self.road(rid)
        cutoff = parse_time(as_of) if as_of is not None else pd.Timestamp.now(tz=TIMEZONE)
        start = cutoff.floor("5min") - pd.Timedelta(minutes=5 * (meta["window"] + MAX_FILL))
        frame = repository.history(meta["road_name"], meta["direction"], start, cutoff)
        return self.predict_records(rid, frame, cutoff)
