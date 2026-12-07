"""Prediction-only entry point. No training, evaluation or report dependencies."""
from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path
import pandas as pd

from .data import PredictionError, parse_time
from .prediction import Predictor

BASE = Path(__file__).resolve().parents[1]
DEFAULT_CSV = BASE.parent / "traffic_training_data" / "traffic_observations.csv"


def save_result(path: Path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def main():
    p = argparse.ArgumentParser(description="道路方向六步 R 预测运行程序")
    sub = p.add_subparsers(dest="command", required=True)
    roads = sub.add_parser("roads", help="查询方向和模型可用状态")
    roads.add_argument("--models", type=Path, default=BASE/"models")
    predict = sub.add_parser("predict", help="输入 JSON 观测记录，输出未来六步")
    predict.add_argument("--input", type=Path, required=True)
    predict.add_argument("--output", type=Path)
    predict.add_argument("--models", type=Path, default=BASE/"models")
    batch = sub.add_parser("predict-all", help="从外部 CSV/SQL 读取并批量预测")
    batch.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    batch.add_argument("--as-of", default=None)
    batch.add_argument("--output", type=Path, required=True)
    batch.add_argument("--models", type=Path, default=BASE/"models")
    serve = sub.add_parser("serve", help="启动前端 HTTP 接口")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--models", type=Path, default=BASE/"models")
    args = p.parse_args()
    try:
        if args.command == "serve":
            import uvicorn
            os.environ["TRAFFIC_ARTIFACTS"] = str(args.models.resolve())
            uvicorn.run("traffic_predictor.api:create_app", factory=True, host=args.host, port=args.port)
            return 0
        predictor = Predictor(args.models)
        if args.command == "roads":
            result = {"roads": predictor.list_roads()}
        elif args.command == "predict":
            from .api import PredictRequest
            body = PredictRequest.model_validate_json(args.input.read_text(encoding="utf-8-sig"))
            result = predictor.predict_records(body.road_id,
                [r.model_dump() for r in body.observations], body.as_of)
            if args.output:
                save_result(args.output, result)
        else:
            from .repositories import CSVRepository, SQLRepository
            cutoff = parse_time(args.as_of) if args.as_of else pd.Timestamp.now(tz="Asia/Shanghai")
            url = os.getenv("TRAFFIC_DATABASE_URL")
            repo = SQLRepository(url) if url else CSVRepository(args.csv)
            results = []
            try:
                for road in predictor.list_roads():
                    try:
                        results.append({"road_id": road["road_id"], "status": "ok",
                            "forecast": predictor.predict_from_repository(road["road_id"], repo, cutoff)})
                    except PredictionError as e:
                        results.append({"road_id": road["road_id"], "status": "unavailable",
                            "error": {"code": e.code, "message": str(e)}})
            finally:
                if hasattr(repo, "close"):
                    repo.close()
            result = {"success_count": sum(r["status"] == "ok" for r in results), "results": results}
            save_result(args.output, result)
            print(json.dumps({"output": str(args.output), "success_count": result["success_count"]}, ensure_ascii=False))
            return 0 if result["success_count"] else 2
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except PredictionError as e:
        print(json.dumps({"error": {"code": e.code, "message": str(e)}}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
