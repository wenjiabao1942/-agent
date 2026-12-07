"""Human-readable per-direction model lists; no synthetic availability claims."""
from pathlib import Path
import csv

QUALITY = {"experimental_minimal_samples": "试验模型：完整训练样本少于32个",
           "unvalidated": "缺少独立验证或测试",
           "limited_validation": "验证或测试样本较少",
           "held_out_evaluated": "有留出验证及测试"}


def export_lists(registry: dict, output: Path, previous: dict | None = None):
    output.mkdir(parents=True, exist_ok=True)
    old = {r["road_id"] for r in (previous or {}).get("roads", []) if r["status"] == "ready"}
    headers = ["道路名称（定位用）", "方向或区段", "有可用模型", "是否本次新增", "有效速度记录数",
               "完整训练样本数", "验证样本数", "测试样本数", "输入窗口步数", "模型情况", "训练方式",
               "未训练原因", "最长连续有效记录步数", "模型标识", "模型提醒"]
    rows, missing, added = [], [], []
    for r in registry["roads"]:
        ready = r["status"] == "ready"
        row = [r["road_name"], r["direction"], "有" if ready else "无",
               "是" if ready and r["road_id"] not in old else "否",
               r.get("valid_speed_records", ""), r.get("train_samples", ""),
               r.get("validation_samples", ""), r.get("test_samples", ""), r.get("window", ""),
               QUALITY.get(r.get("model_quality"), "未训练"),
               "全部可用数据试验拟合" if r.get("training_mode") == "all_available_fit_only" else
               "按时间划分" if ready else "", r.get("reason", ""),
               r.get("longest_observed_run_steps", ""), r["road_id"], "；".join(r.get("warnings", []))]
        rows.append(row)
        if not ready:
            missing.append(row)
        elif r["road_id"] not in old:
            added.append(row)
    for filename, data in (("全部方向模型清单.csv", rows), ("仍无法训练的方向.csv", missing),
                           ("本次新增可训练方向.csv", added)):
        with (output / filename).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(headers)
            w.writerows(data)
    return {"total": len(rows), "unable": len(missing), "new": len(added)}
