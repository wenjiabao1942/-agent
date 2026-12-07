"""Read-only model evaluation. Never retrains, selects windows, or changes active models."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
import numpy as np
import pandas as pd
import xgboost as xgb

from .data import normalize, make_grid, features, labels, HORIZON
from .prediction import Predictor
from .training import write_json


def classes(r):
    return np.where(r >= .75, 0, np.where(r >= .5, 1, np.where(r >= .3, 2, 3)))


def divide(a, b):
    return float(a / b) if b else None


def scores(y, p, baseline):
    actual, predicted = classes(y), classes(p)
    err, base_err = np.abs(p - y), np.abs(baseline - y)
    cm = np.zeros((4, 4), dtype=int)
    np.add.at(cm, (actual.ravel(), predicted.ravel()), 1)
    support = cm.sum(axis=1)
    recalls = [divide(cm[i, i], support[i]) for i in range(4)]
    congestion = actual >= 2
    forecast_congestion = predicted >= 2
    changes = np.abs(y - baseline) >= .1
    mae, base_mae = float(err.mean()), float(base_err.mean())
    return {
        "origins": len(y), "forecast_points": int(y.size),
        "mean_mae_r": mae, "mae_r_by_step": err.mean(axis=0).tolist(),
        "rmse_r_by_step": np.sqrt(((p-y)**2).mean(axis=0)).tolist(),
        "baseline_mae_r": base_mae, "baseline_mae_r_by_step": base_err.mean(axis=0).tolist(),
        "relative_mae_improvement": divide(base_mae-mae, base_mae),
        "class_accuracy": float((actual == predicted).mean()),
        "class_accuracy_by_step": (actual == predicted).mean(axis=0).tolist(),
        "baseline_class_accuracy": float((actual == classes(baseline)).mean()),
        "class_support": support.tolist(), "class_recall": recalls,
        "balanced_accuracy_present_classes": float(np.mean([r for r in recalls if r is not None])),
        "confusion_matrix": cm.tolist(),
        "congested_points": int(congestion.sum()),
        "congestion_recall": divide((congestion & forecast_congestion).sum(), congestion.sum()),
        "congestion_precision": divide((congestion & forecast_congestion).sum(), forecast_congestion.sum()),
        "change_points_r_ge_0_1": int(changes.sum()),
        "change_mae_r": float(err[changes].mean()) if changes.any() else None,
        "change_baseline_mae_r": float(base_err[changes].mean()) if changes.any() else None,
    }


def write_csv(path, rows):
    if not rows:
        return
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def evaluate(artifacts: Path, csv_path: Path, output: Path):
    output.mkdir(parents=True, exist_ok=True)
    predictor = Predictor(artifacts)
    registry = predictor.registry
    source_sha = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    if source_sha != registry["source_sha256"]:
        raise ValueError("数据文件已与模型训练时不同；请提供原始训练数据，以免混淆划分")
    frame = normalize(pd.read_csv(csv_path, encoding="utf-8-sig"))
    groups = dict(tuple(frame.groupby(["road_name", "direction"])))
    results = []
    predictions = []
    replay = []
    pooled = []
    ready = [r for r in registry["roads"] if r["status"] == "ready"]
    for number, meta in enumerate(ready, 1):
        rid = meta["road_id"]
        path = predictor.run_dir / meta["model_file"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != meta["model_sha256"]:
            raise ValueError("模型文件校验失败: " + rid)
        group = groups[(meta["road_name"], meta["direction"])]
        grid = make_grid(group)
        xf = features(grid, meta["v_free_kmh"], meta["window"])
        y = labels(grid, meta["v_free_kmh"])
        # Run EVERY saved model at its latest available valid input, including those
        # without held-out answers. This run checks usability, not accuracy.
        good = xf.notna().all(axis=1) & grid.speed_kmh.notna()
        idx = np.flatnonzero(good.to_numpy())[-1]
        origin = grid.index[idx]
        asof = grid.snapshot_at.iloc[idx]
        recent = group[(group.timestamp <= asof) &
                       (group.timestamp >= origin-pd.Timedelta(minutes=5*(meta["window"]+2)))]
        smoke = predictor.predict_records(rid, recent, asof)
        if len(smoke["predictions"]) != HORIZON:
            raise ValueError("模型不是六步输出: " + rid)
        replay.append(smoke)
        item = {"road_id": rid, "road_name": meta["road_name"], "direction": meta["direction"],
                "window": meta["window"], "training_samples": meta["train_samples"],
                "model_quality": meta["model_quality"], "model_loaded_and_ran": True,
                "training_mode": meta["training_mode"], "evaluation_status": "not_evaluable",
                "reason": "", "metrics": None}
        if meta["training_mode"] != "chronological_split":
            item["reason"] = "全部可用数据均用于拟合，没有未见过的独立测试数据"
        else:
            p = np.arange(len(grid))
            cut2 = int(len(grid)*.85)
            mask = (xf.notna().all(axis=1).to_numpy() & y.notna().all(axis=1).to_numpy()
                    & (p >= cut2) & (p+HORIZON < len(grid)))
            if not mask.any():
                item["reason"] = "最后15%测试时段没有完整输入和真实六步答案"
            else:
                test_x = xf.to_numpy(dtype=np.float32)[mask]
                test_y = y.to_numpy(dtype=np.float32)[mask]
                pred = np.maximum(predictor._model(rid).predict(
                    xgb.DMatrix(test_x, feature_names=list(xf.columns))), 0)
                if pred.shape != test_y.shape or not np.isfinite(pred).all():
                    raise ValueError("预测形状或数值异常: " + rid)
                baseline = np.repeat(test_x[:, [0]], HORIZON, axis=1)
                m = scores(test_y, pred, baseline)
                m["mean_speed_mae_kmh"] = m["mean_mae_r"] * meta["v_free_kmh"]
                item.update({"evaluation_status": "held_out" if len(test_y) >= 32 else "few_test_samples",
                             "metrics": m, "test_origin_start": grid.index[mask][0].isoformat(),
                             "test_origin_end": grid.index[mask][-1].isoformat()})
                stored = meta.get("test")
                if stored is not None and abs(m["mean_mae_r"]-stored["mean_mae"]) > 1e-6:
                    raise ValueError("重算误差与训练登记不一致: " + rid)
                pooled.append((test_y, pred, baseline, len(test_y), meta["v_free_kmh"]))
                for t, actual, forecast, base in zip(grid.index[mask], test_y, pred, baseline):
                    for h in range(HORIZON):
                        predictions.append({"道路": meta["road_name"], "方向": meta["direction"],
                            "预测起点": t.isoformat(), "未来步数": h+1,
                            "目标时间": (t+pd.Timedelta(minutes=5*(h+1))).isoformat(),
                            "实际R": float(actual[h]), "预测R": float(forecast[h]),
                            "绝对误差R": float(abs(actual[h]-forecast[h])), "保持当前R的误差": float(abs(actual[h]-base[h])),
                            "实际等级": ["畅通", "缓行", "拥堵", "严重拥堵"][int(classes(actual[h]))],
                            "预测等级": ["畅通", "缓行", "拥堵", "严重拥堵"][int(classes(forecast[h]))]})
        results.append(item)
        print(f"[{number}/{len(ready)}] {meta['road_name']} | {meta['direction']}: {item['evaluation_status']}", flush=True)
    evaluated = [r for r in results if r["metrics"] is not None]
    summary = {"model_version": registry["run_id"], "models_run": len(results),
               "independently_testable": len(evaluated), "not_evaluable": len(results)-len(evaluated),
               "models_with_at_least_32_test_origins": sum(r["metrics"]["origins"]>=32 for r in evaluated),
               "models_with_fewer_than_32_test_origins": sum(r["metrics"]["origins"]<32 for r in evaluated),
               "unevaluable_reasons": dict(Counter(r["reason"] for r in results if not r["metrics"])),
               "definition": "R速度比，非车辆流量；误差以R绝对差计，不称为百分比误差；不填补未来答案",
               "warning": "测试窗口相互重叠、方向测试日期不同，数据并非独立样本；这些是历史回测而非未来实地保证"}
    if pooled:
        yy, pp, bb = [np.concatenate([a[i] for a in pooled]) for i in range(3)]
        summary["pooled_test_metrics"] = scores(yy, pp, bb)
        summary["direction_equal_weight_mae_r"] = float(np.mean([r["metrics"]["mean_mae_r"] for r in evaluated]))
        summary["better_than_current_r_directions"] = sum(r["metrics"]["mean_mae_r"] < r["metrics"]["baseline_mae_r"] for r in evaluated)
        summary["worse_than_current_r_directions"] = sum(r["metrics"]["mean_mae_r"] > r["metrics"]["baseline_mae_r"] for r in evaluated)
        substantial = [r for r in evaluated if r["metrics"]["origins"]>=32]
        summary["at_least_32_origin_direction_equal_mae_r"] = float(np.mean([r["metrics"]["mean_mae_r"] for r in substantial])) if substantial else None
    write_json(output / "回测结果.json", {"summary": summary, "directions": results})
    write_json(output / "全部模型运行样例.json", {"note": "各方向各自最后可用时刻，仅检查运行，不是精度评价", "results": replay})
    table = []
    for r in results:
        m = r["metrics"] or {}
        row = {"道路": r["road_name"], "方向": r["direction"], "模型已运行": "是",
               "窗口步数": r["window"], "训练样本数": r["training_samples"],
               "模型情况": r["model_quality"], "独立测试样本数": m.get("origins", 0),
               "六步平均R绝对误差": m.get("mean_mae_r", ""),
               "平均速度误差kmh": m.get("mean_speed_mae_kmh", ""),
               "拥堵等级正确率": m.get("class_accuracy", ""),
               "保持当前R的误差": m.get("baseline_mae_r", ""),
               "相对保持当前R的改善比例": m.get("relative_mae_improvement", ""),
               "实际拥堵预测点数": m.get("congested_points", ""),
               "拥堵召回率": m.get("congestion_recall", ""),
               "变化时刻预测点数": m.get("change_points_r_ge_0_1", ""),
               "变化时刻R误差": m.get("change_mae_r", ""),
               "无法评价原因": r["reason"]}
        row.update({f"未来{h+1}步R误差": m["mae_r_by_step"][h] if m else "" for h in range(6)})
        table.append(row)
    write_csv(output / "各方向预测效果.csv", table)
    write_csv(output / "逐条预测与真实值.csv", predictions)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return summary


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    base = Path(__file__).resolve().parents[1]
    p = argparse.ArgumentParser(description="冻结现有模型，重新计算独立测试精度")
    p.add_argument("--artifacts", type=Path, default=base/"artifacts")
    p.add_argument("--csv", type=Path, default=base.parents[1]/"traffic_training_data"/"traffic_observations.csv")
    p.add_argument("--output", type=Path, default=base/"评估结果")
    args = p.parse_args()
    evaluate(args.artifacts, args.csv, args.output)
