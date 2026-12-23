import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from traffic_predictor.data import normalize, make_grid, features, labels, congestion, PredictionError
from traffic_predictor.training import train_all, TrainConfig
from traffic_predictor.prediction import Predictor
from traffic_predictor.repositories import SQLRepository, CSVRepository
from traffic_predictor.api import create_app


def observations(n=400, name="测试路", direction="东向", scale=1):
    times = pd.date_range("2026-11-01T00:00:08+08:00", periods=n, freq="5min")
    speeds = scale * (30 + 8 * np.sin(np.arange(n) / 10))
    return pd.DataFrame({"road_name": name, "direction": direction,
                         "timestamp": [t.isoformat() for t in times], "speed_kmh": speeds})


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    root = tmp_path_factory.mktemp("models")
    f = pd.concat([observations(), observations(name="另一条路", scale=2)], ignore_index=True)
    source = root / "observations.csv"
    f.to_csv(source, index=False)
    registry = train_all(source, root / "artifacts", TrainConfig(min_train=32, min_validation=8, min_test=8))
    assert registry["counts"]["ready"] == 2
    return root, f, registry


def test_causal_fill_limit_and_unfilled_targets():
    f = normalize(observations(30))
    f.loc[10:12, "speed_kmh"] = np.nan
    grid = make_grid(f)
    assert grid.filled_speed_kmh.iloc[10] == grid.speed_kmh.iloc[9]
    assert grid.filled_speed_kmh.iloc[11] == grid.speed_kmh.iloc[9]
    assert pd.isna(grid.filled_speed_kmh.iloc[12])
    assert pd.isna(labels(grid, 40).iloc[9, 0])
    # Later values never alter previous filled features.
    prefix = make_grid(f.iloc[:12])
    pd.testing.assert_frame_equal(features(prefix, 40, 6), features(grid, 40, 6).iloc[:12])


def test_thresholds_and_r_over_one():
    assert [congestion(r)["code"] for r in [.75, .5, .3, .299, 1.5]] == [
        "free", "slow", "congested", "severe", "free"]


def test_p85_is_per_road_training_only(trained):
    root, f, registry = trained
    for r in registry["roads"]:
        raw = normalize(f[f.road_name == r["road_name"]])
        grid = make_grid(raw)
        cut = int(len(grid) * .7)
        assert r["v_free_kmh"] == pytest.approx(grid.speed_kmh.iloc[:cut].quantile(.85))
        assert r["validation_start"] == grid.index[cut].isoformat()
        assert r["test_start"] == grid.index[int(len(grid)*.85)].isoformat()
        assert r["window"] in (6, 12, 20)
        assert len(r["test"]["mae_by_step"]) == 6
        assert len({c["validation"]["sample_count"] for c in r["candidates"]}) == 1


def test_roundtrip_six_joint_outputs_and_no_future_input(trained):
    root, f, registry = trained
    predictor = Predictor(root / "artifacts")
    meta = registry["roads"][0]
    history = f[f.road_name == meta["road_name"]].iloc[:100]
    cutoff = history.timestamp.iloc[-1]
    a = predictor.predict_records(meta["road_id"], history, cutoff)
    future = f[f.road_name == meta["road_name"]].iloc[:110].copy()
    future.loc[future.index[-10:], "speed_kmh"] = 179
    b = predictor.predict_records(meta["road_id"], future, cutoff)
    assert a["predictions"] == b["predictions"]
    assert [p["step"] for p in a["predictions"]] == list(range(1, 7))
    assert a["model_strategy"] == "multi_output_tree"
    model = predictor._model(meta["road_id"])
    # Training configuration resets on load; inspect actual serialized vector leaves.
    saved = json.loads(model.save_raw(raw_format="json"))
    assert int(saved["learner"]["gradient_booster"]["model"]["trees"][0]["tree_param"]["size_leaf_vector"]) == 6


def test_prediction_missing_two_allowed_three_rejected(trained):
    root, f, registry = trained
    p = Predictor(root / "artifacts")
    meta = registry["roads"][0]
    history = f[f.road_name == meta["road_name"]].iloc[-30:].copy()
    cutoff = history.timestamp.iloc[-1]
    history.loc[history.index[-2:], "speed_kmh"] = np.nan
    assert p.predict_records(meta["road_id"], history, cutoff)["quality"]["imputed_steps"] == 2
    history.loc[history.index[-3:], "speed_kmh"] = np.nan
    with pytest.raises(PredictionError, match="连续超过两步"):
        p.predict_records(meta["road_id"], history, cutoff)


def test_http_and_sql_adapter(trained, tmp_path):
    root, f, registry = trained
    meta = registry["roads"][0]
    history = f[f.road_name == meta["road_name"]].iloc[-30:].copy()
    cutoff = history.timestamp.iloc[-1]
    repo = SQLRepository("sqlite:///" + (tmp_path / "traffic.db").as_posix())
    repo.initialize_schema()
    assert repo.append_new(history) == 30
    assert repo.append_new(history) == 0
    app = create_app(root / "artifacts", repo)
    with TestClient(app) as client:
        assert client.get("/health").json()["ready_roads"] == 2
        assert len(client.get("/api/v1/roads").json()["roads"]) == 2
        payload = {"road_id": meta["road_id"], "as_of": cutoff,
                   "observations": history[["timestamp", "speed_kmh"]].to_dict("records")}
        direct = client.post("/api/v1/predict", json=payload)
        sql = client.get(f"/api/v1/roads/{meta['road_id']}/forecast", params={"as_of": cutoff})
        assert direct.status_code == sql.status_code == 200
        assert direct.json()["predictions"] == sql.json()["predictions"]
        assert client.get("/api/v1/roads/unknown/forecast").status_code == 404
        assert client.get(f"/api/v1/roads/{meta['road_id']}/forecast", params={"as_of":"bad"}).status_code == 422
        payload["observations"][0]["timestamp"] = "2026-12-03T00:00:00"
        assert client.post("/api/v1/predict", json=payload).status_code == 422
        stale = client.get(f"/api/v1/roads/{meta['road_id']}/forecast")
        assert stale.status_code == 422  # Historical data never masquerades as live data.
    repo.close()


def test_insufficient_series_has_no_model(tmp_path):
    f = observations(6)
    source = tmp_path / "short.csv"
    f.to_csv(source, index=False)
    r = train_all(source, tmp_path / "artifacts")
    assert r["counts"]["insufficient_data"] == 1
    assert not (tmp_path / "artifacts" / "active.json").exists()


def test_empty_sql_history(tmp_path):
    repo = SQLRepository("sqlite:///" + (tmp_path / "empty.db").as_posix())
    repo.initialize_schema()
    assert repo.history("不存在", "东向", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z").empty
    repo.close()


def test_sparse_direction_trains_without_holdout(tmp_path):
    # Seven real values are enough for a one-step-input / six-output pair.
    f = observations(7)
    source = tmp_path / "sparse.csv"
    f.to_csv(source, index=False)
    r = train_all(source, tmp_path / "artifacts")
    m = r["roads"][0]
    assert m["status"] == "ready" and m["train_samples"] == 1
    assert m["window"] == 1
    assert m["training_mode"] == "all_available_fit_only"
    assert m["validation"] is None and m["test"] is None
    assert m["p85_scope"] == "all_fit_data_no_holdout"
    assert m["model_quality"] == "experimental_minimal_samples"
    p = Predictor(tmp_path / "artifacts")
    out = p.predict_records(m["road_id"], f)
    assert len(out["predictions"]) == 6
    assert out["model_warnings"]


def test_no_speed_and_disconnected_labels_remain_untrainable(tmp_path):
    f = observations(100)
    f["speed_kmh"] = np.nan
    source = tmp_path / "none.csv"
    f.to_csv(source, index=False)
    a = train_all(source, tmp_path / "none")
    assert a["roads"][0]["reason_code"] == "NO_SPEED"
    f.loc[::4, "speed_kmh"] = 30  # no six consecutive true future answers
    f.to_csv(source, index=False)
    b = train_all(source, tmp_path / "gaps")
    assert b["roads"][0]["reason_code"] == "NO_SIX_STEP_SAMPLES"


def test_missing_test_period_does_not_block_model(tmp_path):
    f = observations(120)
    f.loc[85:, "speed_kmh"] = np.nan
    source = tmp_path / "no_test.csv"
    f.to_csv(source, index=False)
    r = train_all(source, tmp_path / "artifacts")
    m = r["roads"][0]
    assert m["status"] == "ready"
    assert m["training_mode"] == "chronological_split"
    assert m["test_samples"] == 0 and m["test"] is None
    assert m["selection_method"] == "shortest_feasible_window_no_validation"


def test_trend_features_match_online_window_and_ignore_future():
    from traffic_predictor.data import model_features
    f = normalize(observations(60))
    meta = {"window": 12, "v_free_kmh": 40, "feature_names": ["delta_3"]}
    batch = model_features(make_grid(f), meta)
    online = model_features(make_grid(f.iloc[18:30]), meta)
    pd.testing.assert_series_equal(batch.iloc[29], online.iloc[-1])
    assert batch.delta_3.iloc[29] == pytest.approx((f.speed_kmh.iloc[29] - f.speed_kmh.iloc[27]) / 40, abs=1e-6)
    assert "range_20" not in batch
    assert "delta_3" not in model_features(make_grid(f), {**meta, "feature_names": []})


def test_speed_bin_calibration_keeps_small_differences():
    from traffic_predictor.data import calibrate
    raw = np.array([.99, 1., 1.01])
    np.testing.assert_allclose(calibrate(raw, 40, 0), raw)
    np.testing.assert_allclose(calibrate(raw, 40, .35), [.9935, 1., 1.0065])
