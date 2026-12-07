from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path

from .data import PredictionError
from .training import train_all, write_json, TrainConfig
from .prediction import Predictor

BASE = Path(__file__).resolve().parents[1]
DEFAULT_CSV = BASE.parents[1] / "traffic_training_data" / "traffic_observations.csv"


def main():
    parser = argparse.ArgumentParser(description="各道路方向 XGBoost 六步 R 预测")
    sub = parser.add_subparsers(dest="command", required=True)
    train = sub.add_parser("train", help="训练全部道路方向")
    train.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    train.add_argument("--artifacts", type=Path, default=BASE / "artifacts")
    train.add_argument("--threads", type=int, default=2)
    train.add_argument("--min-train", type=int, default=1, help="完整训练样本下限，默认1；极少样本标记为试验模型")
    train.add_argument("--no-fit-only", action="store_true", help="禁止在无法划分时使用全部样本试验拟合")
    roads = sub.add_parser("roads", help="列出道路 ID、模型状态和窗口")
    roads.add_argument("--artifacts", type=Path, default=BASE / "artifacts")
    predict = sub.add_parser("predict", help="读取 JSON 请求文件并预测")
    predict.add_argument("--input", type=Path, required=True)
    predict.add_argument("--output", type=Path)
    predict.add_argument("--artifacts", type=Path, default=BASE / "artifacts")
    batch = sub.add_parser("predict-all", help="从 CSV/SQL 查询并预测所有已登记道路方向")
    batch.add_argument("--as-of", default=None, help="历史回放时指定带时区 ISO 时间；省略为当前时刻")
    batch.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    batch.add_argument("--output", type=Path, required=True)
    batch.add_argument("--artifacts", type=Path, default=BASE / "artifacts")
    serve = sub.add_parser("serve", help="启动前端和 SQL 预测接口")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--artifacts", type=Path, default=BASE / "artifacts")
    db = sub.add_parser("init-db", help="显式创建标准 SQL 观测表，不导入或删除记录")
    db.add_argument("--url", default=None, help="或通过 TRAFFIC_DATABASE_URL 环境变量设置")
    args = parser.parse_args()
    try:
        if args.command == "train":
            if args.threads < 1 or args.min_train < 1:
                parser.error("--threads 和 --min-train 必须大于零")
            registry = train_all(args.csv, args.artifacts, TrainConfig(threads=args.threads,
                min_train=args.min_train, allow_fit_only=not args.no_fit_only))
            return 0 if registry["counts"]["ready"] and not registry["counts"]["training_error"] else 1
        if args.command == "roads":
            result = {"roads": Predictor(args.artifacts).list_roads()}
        elif args.command == "predict":
            from .api import PredictRequest
            body = PredictRequest.model_validate_json(args.input.read_text(encoding="utf-8-sig"))
            result = Predictor(args.artifacts).predict_records(body.road_id,
                [r.model_dump() for r in body.observations], body.as_of)
            if args.output:
                write_json(args.output, result)
        elif args.command == "serve":
            import uvicorn
            os.environ["TRAFFIC_ARTIFACTS"] = str(args.artifacts.resolve())
            uvicorn.run("traffic_predictor.api:create_app", factory=True, host=args.host, port=args.port)
            return 0
        elif args.command == "predict-all":
            from .repositories import CSVRepository, SQLRepository
            from .data import parse_time
            import pandas as pd
            cutoff = parse_time(args.as_of) if args.as_of is not None else pd.Timestamp.now(tz="Asia/Shanghai")
            p = Predictor(args.artifacts)
            url = os.getenv("TRAFFIC_DATABASE_URL")
            repo = SQLRepository(url) if url else CSVRepository(args.csv)
            results = []
            try:
                for road in p.list_roads():
                    try:
                        results.append({"road_id": road["road_id"], "status": "ok",
                            "forecast": p.predict_from_repository(road["road_id"], repo, cutoff)})
                    except PredictionError as exc:
                        results.append({"road_id": road["road_id"], "status": "unavailable",
                            "error": {"code": exc.code, "message": str(exc)}})
            finally:
                if hasattr(repo, "close"):
                    repo.close()
            result = {"results": results, "success_count": sum(r["status"] == "ok" for r in results)}
            write_json(args.output, result)
            print(json.dumps({"output": str(args.output), "success_count": result["success_count"],
                              "total": len(results)}, ensure_ascii=False))
            return 0 if result["success_count"] else 2
        elif args.command == "init-db":
            from .repositories import SQLRepository
            url = args.url or os.getenv("TRAFFIC_DATABASE_URL")
            if not url:
                parser.error("请设置 TRAFFIC_DATABASE_URL 或 --url")
            repo = SQLRepository(url)
            repo.initialize_schema()
            repo.close()
            result = {"status": "schema_initialized"}
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except PredictionError as exc:
        print(json.dumps({"error": {"code": exc.code, "message": str(exc)}}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
