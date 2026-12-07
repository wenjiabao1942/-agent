"""Train each road-direction independently; chronological splits, six real labels."""
from __future__ import annotations

import json
import os
import hashlib
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb

from .data import (HORIZON, WINDOWS, MAX_FILL, normalize, make_grid, features,
                   labels, road_id, STEP_MINUTES)


@dataclass
class TrainConfig:
    windows: tuple = WINDOWS
    min_train: int = 1
    min_validation: int = 1
    min_test: int = 1
    allow_fit_only: bool = True
    threads: int = 2
    seed: int = 42


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(temp, path)


def metrics(y, p) -> dict:
    error = np.asarray(p) - np.asarray(y)
    mae = np.abs(error).mean(axis=0)
    rmse = np.sqrt((error ** 2).mean(axis=0))
    return {"mean_mae": float(mae.mean()), "mae_by_step": mae.tolist(),
            "rmse_by_step": rmse.tolist(), "sample_count": len(y)}


def train_all(csv_path: Path, artifacts: Path, cfg: TrainConfig | None = None) -> dict:
    from .flexible_training import fit_one
    from .exports import export_lists
    cfg = cfg or TrainConfig()
    previous = None
    if (artifacts / "active.json").exists():
        pointer = json.loads((artifacts / "active.json").read_text(encoding="utf-8"))
        previous = json.loads((artifacts / "runs" / pointer["run_id"] / "registry.json").read_text(encoding="utf-8"))
    frame = normalize(pd.read_csv(csv_path, encoding="utf-8-sig"))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_dir = artifacts / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    groups = list(frame.groupby(["road_name", "direction"], sort=True))
    registry = {"schema_version": 2, "run_id": run_id, "xgboost_version": xgb.__version__,
                "created_at": datetime.now(timezone.utc).isoformat(), "source": str(csv_path.resolve()),
                "source_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
                "config": asdict(cfg), "step_minutes": STEP_MINUTES,
                "horizon": HORIZON, "max_fill_steps": MAX_FILL,
                "multi_strategy": "multi_output_tree", "roads": []}
    for number, ((name, direction), group) in enumerate(groups, 1):
        try:
            item = fit_one(group, run_dir, cfg)
        except Exception as e:
            # Continue other roads, but explicitly record the failure.
            item = {"road_id": road_id(name, direction), "road_name": name, "direction": direction,
                    "status": "training_error", "reason": f"{type(e).__name__}: {e}"}
        registry["roads"].append(item)
        text = f"window={item.get('window')}" if item["status"] == "ready" else item.get("reason", "")
        print(f"[{number}/{len(groups)}] {name} | {direction}: {item['status']} {text}", flush=True)
    registry["counts"] = {s: sum(r["status"] == s for r in registry["roads"])
                          for s in ("ready", "insufficient_data", "training_error")}
    registry["previous_run_id"] = previous["run_id"] if previous else None
    registry["list_counts"] = export_lists(registry, run_dir / "lists", previous)
    export_lists(registry, artifacts.parent / "训练结果", previous)
    write_json(run_dir / "registry.json", registry)
    if registry["counts"]["ready"]:
        # Publish only complete runs; older runs remain available for rollback.
        write_json(artifacts / "active.json", {"run_id": run_id})
    print(json.dumps(registry["counts"], ensure_ascii=False), flush=True)
    return registry
