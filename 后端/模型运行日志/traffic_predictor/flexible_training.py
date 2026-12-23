"""Sparse-direction training without fabricating labels or requiring a holdout."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import numpy as np
import xgboost as xgb

from .data import HORIZON, make_grid, features, labels, road_id, trend_features, calibrate


def _score(y, pred):
    error = np.asarray(pred) - np.asarray(y)
    mae = np.abs(error).mean(axis=0)
    return {"mean_mae": float(mae.mean()), "mae_by_step": mae.tolist(),
            "rmse_by_step": np.sqrt((error ** 2).mean(axis=0)).tolist(), "sample_count": len(y)}


def fit_one(group, model_dir: Path, cfg):
    name, direction = group.iloc[0][["road_name", "direction"]]
    grid = make_grid(group)
    n = len(grid)
    raw = grid.speed_kmh.notna().to_numpy()
    run = longest = 0
    for present in raw:
        run = run + 1 if present else 0
        longest = max(longest, run)
    meta = {"road_id": road_id(name, direction), "road_name": name, "direction": direction,
            "identity_basis": "source_road_name_and_direction", "raw_records": len(group),
            "valid_speed_records": int(raw.sum()), "grid_slots": n,
            "missing_slots": int((~raw).sum()), "longest_observed_run_steps": longest,
            "data_start": grid.index[0].isoformat(), "data_end": grid.index[-1].isoformat()}

    def skip(code, reason):
        return {**meta, "status": "insufficient_data", "reason_code": code, "reason": reason}

    if not raw.any():
        return skip("NO_SPEED", f"{len(group)} 条原始记录的速度全部为空，无法计算 R")
    # Count chronological pairs before fitting; the ratio's scale does not affect availability.
    target_ok = labels(grid, 1).notna().all(axis=1).to_numpy()
    primary = tuple(sorted(cfg.windows))
    fallback = tuple(w for w in (3, 1) if w not in primary)
    all_windows = primary + fallback
    frames = {w: features(grid, 1, w) for w in all_windows}
    valid = {w: xf.notna().all(axis=1).to_numpy() & target_ok for w, xf in frames.items()}
    meta["supervised_samples_by_window"] = {str(w): int(mask.sum()) for w, mask in valid.items()}
    if not any(mask.any() for mask in valid.values()):
        return skip("NO_SIX_STEP_SAMPLES", f"有 {int(raw.sum())} 条有效速度，但没有一组“历史输入＋未来连续六步真实速度”；"
                    f"最长连续有效记录 {longest} 步。即使用 1 步历史并允许补两步，也无法组成样本")

    pos = np.arange(n)
    cut1, cut2 = int(n * .70), int(n * .85)
    train_region = pos + HORIZON < cut1
    val_region = (pos >= cut1) & (pos + HORIZON < cut2)
    test_region = (pos >= cut2) & (pos + HORIZON < n)
    eligible = [w for w in primary if int((valid[w] & train_region).sum()) >= cfg.min_train]
    if not eligible:
        eligible = [w for w in fallback if int((valid[w] & train_region).sum()) >= cfg.min_train]
    mode = "chronological_split"
    if not eligible:
        if not cfg.allow_fit_only:
            return skip("NO_TRAIN_PERIOD_SAMPLES", "训练期没有足够完整样本，且当前配置禁止全量试验拟合")
        # An explicit fit-only fallback: NO held-out metrics are claimed in this mode.
        eligible = [w for w in primary if int(valid[w].sum()) >= cfg.min_train]
        if not eligible:
            eligible = [w for w in fallback if int(valid[w].sum()) >= cfg.min_train]
        if not eligible:
            return skip("BELOW_CONFIGURED_MINIMUM", f"可以组成样本，但未达到指定最低训练样本数 {cfg.min_train}")
        mode = "all_available_fit_only"
        train_region = np.ones(n, dtype=bool)
        val_region = test_region = np.zeros(n, dtype=bool)

    training_speeds = grid.speed_kmh.iloc[:cut1].dropna() if mode == "chronological_split" else grid.speed_kmh.dropna()
    v_free = float(training_speeds.quantile(.85))
    if not np.isfinite(v_free) or v_free <= 0:
        return skip("NONPOSITIVE_P85", "用于训练的有效原始速度 P85 不大于零，无法计算 R")
    meta.update({"v_free_kmh": v_free, "training_mode": mode,
                 "p85_original_samples": len(training_speeds),
                 "p85_scope": "train_period" if mode == "chronological_split" else "all_fit_data_no_holdout",
                 "validation_start": grid.index[cut1].isoformat() if mode == "chronological_split" else None,
                 "test_start": grid.index[cut2].isoformat() if mode == "chronological_split" else None})

    # Compare only feasible windows with validation data. Their masks are nested,
    # so their intersection gives common evaluation times without requiring 20 steps.
    has_val = [w for w in eligible if (valid[w] & val_region).sum() >= max(1, cfg.min_validation)]
    if has_val:
        choices = has_val
        val_mask = val_region & np.logical_and.reduce([valid[w] for w in choices])
        selection_method = "validation_equal_horizon_mae"
    else:
        choices = [min(eligible)]
        val_mask = np.zeros(n, dtype=bool)
        selection_method = "shortest_feasible_window_no_validation"

    y = labels(grid, v_free).to_numpy(dtype=np.float32)
    best = None
    candidates = []
    for w in choices:
        xf = features(grid, v_free, w)
        x = xf.to_numpy(dtype=np.float32)
        mask = valid[w] & train_region
        count = int(mask.sum())
        # Smaller samples use shallower trees. These tiers limit model complexity,
        # not whether a direction is allowed to train.
        if count < 32:
            settings = ((1, 40, .05),)
        elif count < 128:
            settings = ((2, 60, .05),)
        else:
            settings = ((3, 120, .05), (5, 180, .05)) if val_mask.any() else ((3, 120, .05),)
        dt = xgb.DMatrix(x[mask], label=y[mask], feature_names=list(xf.columns))
        dv = xgb.DMatrix(x[val_mask], feature_names=list(xf.columns)) if val_mask.any() else None
        for depth, rounds, rate in settings:
            params = {"objective": "reg:squarederror", "tree_method": "hist",
                      "multi_strategy": "multi_output_tree", "num_target": HORIZON,
                      "max_depth": depth, "eta": rate, "seed": cfg.seed, "nthread": cfg.threads,
                      "lambda": 10.0 if count < 32 else 2.0, "max_bin": 128,
                      "subsample": 1.0, "colsample_bytree": 1.0}
            model = xgb.train(params, dt, num_boost_round=rounds)
            val_score = _score(y[val_mask], np.maximum(model.predict(dv), 0)) if dv is not None else None
            candidate = {"window": w, "max_depth": depth, "rounds": rounds,
                         "train_samples": count, "validation": val_score}
            candidates.append(candidate)
            if best is None or (val_score is not None and val_score["mean_mae"] < best[0]):
                best = (val_score["mean_mae"] if val_score else float("inf"), model, candidate, xf, params)

    _, model, chosen, xf, best_params = best
    # Keep the original window and training rows. Compare trend-aware and
    # change-weighted trees on exactly the same validation origins as the winner.
    strength = 0.0
    if int(val_mask.sum()) >= 64 and chosen["train_samples"] >= 128:
        w = chosen["window"]
        mask = valid[w] & train_region
        enriched = trend_features(xf, w)
        now = xf[["r_lag_0"]].to_numpy()
        change = np.abs(y - now) * v_free >= 4.999
        discrete = (training_speeds.mod(5) == 0).mean() >= .95
        best_score = float("inf")
        original = model
        # Limit calibration so nearby horizons retain their continuous variation.
        for kind, frame, boost in (("original", xf, 0), ("trend", enriched, 0),
                                   ("trend_weighted", enriched, 1.0)):
            candidate_model = original
            if kind != "original":
                weights = 1 + boost * change[mask].mean(axis=1)
                train = xgb.DMatrix(frame.loc[mask], label=y[mask], weight=weights)
                candidate_model = xgb.train(best_params, train, num_boost_round=chosen["rounds"])
            raw = candidate_model.predict(xgb.DMatrix(frame.loc[val_mask]))
            for amount in ((0.0, .2, .35) if discrete else (0.0,)):
                pred = calibrate(raw, v_free, amount)
                err = np.abs(pred - y[val_mask])
                changing = err[change[val_mask]]
                score = err.mean() + .5 * np.sqrt((err ** 2).mean())
                if changing.size >= 32:
                    score += .5 * changing.mean()
                if score < best_score:
                    best_score = score
                    model, xf, strength = candidate_model, frame, amount
                    meta["refinement"] = {"variant": kind, "bin_strength": amount}
                    chosen = {**chosen, "validation": _score(y[val_mask], pred)}
        model.set_attr(bin_strength=str(strength))
    # Test data do not participate in any window/parameter selection.
    test_mask = valid[chosen["window"]] & test_region
    test_count = int(test_mask.sum())
    test_score = None
    if test_count >= max(1, cfg.min_test):
        dt = xgb.DMatrix(xf.to_numpy(dtype=np.float32)[test_mask], feature_names=list(xf.columns))
        test_score = _score(y[test_mask], calibrate(model.predict(dt), v_free, strength))
    val_count = int(val_mask.sum())
    warnings = []
    if chosen["train_samples"] < 32:
        warnings.append("完整训练样本少于32，模型仅供试验")
    if mode == "all_available_fit_only":
        warnings.append("样本不足以按时间划分，使用全部可用样本拟合，没有独立验证或测试")
    elif not val_count:
        warnings.append("没有验证样本，采用最短可训练窗口，未声称该窗口最优")
    if not test_count:
        warnings.append("没有独立测试样本，预测准确性尚未验证")
    elif test_count < 32:
        warnings.append("独立测试样本少于32，效果评估有限")
    quality = ("experimental_minimal_samples" if chosen["train_samples"] < 32 else
               "unvalidated" if not val_count or not test_count else
               "limited_validation" if val_count < 32 or test_count < 32 else "held_out_evaluated")

    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / f"{meta['road_id']}.ubj"
    tmp = model_dir / f"{meta['road_id']}.tmp.ubj"
    model.save_model(tmp)
    os.replace(tmp, model_path)
    return {**meta, "status": "ready", "window": chosen["window"],
            "short_window_fallback": chosen["window"] not in primary,
            "selection_method": selection_method, "model_quality": quality, "warnings": warnings,
            "train_samples": chosen["train_samples"], "validation_samples": val_count,
            "test_samples": test_count, "feature_names": list(xf.columns),
            "selected_parameters": {k: chosen[k] for k in ("max_depth", "rounds")},
            "validation": chosen["validation"], "test": test_score,
            "candidates": candidates, "model_file": model_path.name,
            "model_sha256": hashlib.sha256(model_path.read_bytes()).hexdigest()}
