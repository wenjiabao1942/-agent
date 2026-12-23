"""Shared, causal preprocessing used by training and online prediction."""
from __future__ import annotations

import hashlib
import numpy as np
import pandas as pd

STEP_MINUTES = 5
HORIZON = 6
WINDOWS = (6, 12, 20)
MAX_FILL = 2
TIMEZONE = "Asia/Shanghai"


class PredictionError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def road_id(name: str, direction: str) -> str:
    return "road_" + hashlib.sha256((name + "\0" + direction).encode()).hexdigest()[:16]


def parse_time(value) -> pd.Timestamp:
    t = pd.Timestamp(value)
    if pd.isna(t) or t.tzinfo is None:
        raise PredictionError("INVALID_TIME", "时间必须包含时区，例如 2026-12-03T15:00:00+08:00")
    return t.tz_convert(TIMEZONE)


def normalize(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"road_name", "direction", "timestamp", "speed_kmh"}
    if not required.issubset(frame.columns):
        raise ValueError("缺少必需列: " + ", ".join(sorted(required - set(frame.columns))))
    f = frame[list(required)].copy()
    for key in ("road_name", "direction"):
        if f[key].isna().any() or (f[key].astype(str).str.strip() == "").any():
            raise ValueError(f"{key} 不能为空")
        f[key] = f[key].astype(str).str.strip()
    # Validate timezone before conversion; never silently interpret local time as UTC.
    f["timestamp"] = pd.DatetimeIndex([parse_time(t) for t in f["timestamp"]], tz=TIMEZONE)
    f["speed_kmh"] = pd.to_numeric(f["speed_kmh"], errors="coerce")
    f.loc[~np.isfinite(f["speed_kmh"]) | ~f["speed_kmh"].between(0, 180), "speed_kmh"] = np.nan
    return f.sort_values("timestamp", kind="stable").reset_index(drop=True)


def make_grid(frame: pd.DataFrame, end=None) -> pd.DataFrame:
    """One road/direction; floor snapshot times to fixed five-minute slots.

    If several snapshots fall in a slot, use the last snapshot (including null).
    snapshot_at retains its actual collection time. end permits explicit gap detection.
    """
    if frame.empty:
        raise PredictionError("NO_HISTORY", "没有该道路方向的历史观测")
    if len(frame[["road_name", "direction"]].drop_duplicates()) != 1:
        raise PredictionError("MIXED_ROADS", "一次预测只能包含同一道路、同一方向")
    f = frame.sort_values("timestamp").copy()
    f["slot"] = f["timestamp"].dt.floor("5min")
    f = f.drop_duplicates("slot", keep="last").set_index("slot")
    finish = parse_time(end).floor("5min") if end is not None else f.index.max()
    if finish < f.index.min():
        raise PredictionError("NO_HISTORY", "指定时刻以前没有历史观测")
    if (finish - f.index.min()).days > 3660:
        raise PredictionError("INVALID_RANGE", "时间范围过大")
    idx = pd.date_range(f.index.min(), finish, freq="5min", name="slot")
    grid = f[["speed_kmh", "timestamp"]].reindex(idx).rename(columns={"timestamp": "snapshot_at"})
    grid["filled_speed_kmh"] = grid["speed_kmh"].ffill(limit=MAX_FILL)
    grid["is_imputed"] = (grid["speed_kmh"].isna() & grid["filled_speed_kmh"].notna()).astype(int)
    return grid


def feature_names(window: int) -> list[str]:
    return ([f"r_lag_{i}" for i in range(window)]
            + [f"imputed_lag_{i}" for i in range(window)]
            + ["time_sin", "time_cos", "weekday", "is_weekend"])


def features(grid: pd.DataFrame, v_free: float, window: int) -> pd.DataFrame:
    r = grid["filled_speed_kmh"] / v_free
    data = {f"r_lag_{i}": r.shift(i) for i in range(window)}
    data.update({f"imputed_lag_{i}": grid["is_imputed"].shift(i) for i in range(window)})
    minute = grid.index.hour * 60 + grid.index.minute
    data["time_sin"] = np.sin(2 * np.pi * minute / 1440)
    data["time_cos"] = np.cos(2 * np.pi * minute / 1440)
    data["weekday"] = grid.index.dayofweek
    data["is_weekend"] = (grid.index.dayofweek >= 5).astype(int)
    return pd.DataFrame(data, index=grid.index).astype(np.float32)


def trend_features(frame, window):
    """Only use lags already present in the model window, including at cold start."""
    result = frame.copy()
    for length in (3, 6, 12, 20):
        if length > window:
            break
        values = frame[[f"r_lag_{i}" for i in range(length)]].to_numpy()
        result[f"delta_{length}"] = values[:, 0] - values[:, -1]
        result[f"deviation_{length}"] = values[:, 0] - values.mean(axis=1)
        result[f"range_{length}"] = np.ptp(values, axis=1)
    return result


def model_features(grid, meta):
    frame = features(grid, meta["v_free_kmh"], meta["window"])
    if "delta_3" in meta.get("feature_names", []):
        frame = trend_features(frame, meta["window"])
    return frame


def calibrate(raw, v_free, strength):
    """Partial shrinkage towards measured 5 km/h bins, never a forced class."""
    pred = np.maximum(raw, 0)
    if not strength:
        return pred
    nearest = np.rint(pred * v_free / 5) * (5 / v_free)
    return pred + strength * (nearest - pred)


def labels(grid: pd.DataFrame, v_free: float) -> pd.DataFrame:
    # Only original measured speeds can become future answers.
    raw_r = grid["speed_kmh"] / v_free
    return pd.DataFrame({f"r_step_{h}": raw_r.shift(-h) for h in range(1, HORIZON + 1)})


def congestion(r: float) -> dict:
    if r >= .75:
        return {"code": "free", "label": "畅通", "color": "#20a984", "texture": False}
    if r >= .50:
        return {"code": "slow", "label": "缓行", "color": "#e9ae42", "texture": False}
    if r >= .30:
        return {"code": "congested", "label": "拥堵", "color": "#ed7662", "texture": False}
    return {"code": "severe", "label": "严重拥堵", "color": "#bc4664", "texture": True}
