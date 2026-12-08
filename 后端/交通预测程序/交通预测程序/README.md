# 交通预测程序（独立运行版）

仅封装预测运行需要的代码和已训练模型。每个方向返回未来连续六步R和拥堵等级，每步五分钟。模型覆盖与可用数量以当前 `models/active.json` 对应的 registry 和接口查询为准；可运行不代表预测已验证可靠。

整套前端和问答使用项目根目录下 `驱动程序/启动系统.cmd` 的 8780 入口，本目录的 8000 服务用于独立预测集成。

## 使用

**如果使用 ZIP，请先右键选择“全部解压”。不要在压缩包预览窗口中直接双击 CMD：Windows 可能只临时解压所点文件，其他代码、模型和依赖清单会缺失。**

1. 电脑安装 Python 3.12。
2. 第一次运行时，双击 `安装依赖.cmd`，联网安装运行依赖。
3. 双击 `启动预测接口.cmd`。
4. 打开 `http://127.0.0.1:8000/docs` 查看和调用接口。

本目录可以独立移动。未复制旧项目的 `.venv`，因为它包含本机绝对路径，不适合直接搬动；安装脚本会在新目录创建运行环境。

启动脚本也会检查运行依赖；如果环境不存在或依赖不完整，会尝试联网安装后再启动。请等待终端显示 `Uvicorn running on http://127.0.0.1:8000`。不要把其他文件夹的 `.venv` 复制过来。

## 内容

- `traffic_predictor/`：预测、缺失补全、CSV/SQL读取、前端API及命令行。
- `models/`：模型文件、模型状态及所需参数，以 active.json 指向的批次为准。
- `requirements.txt`：固定运行依赖。
- 两个 CMD 文件：安装和启动。

训练数据、训练代码、评估代码、测试、日志、报告、预测结果样例均留在训练工作区。需要重新训练时，使用 `后端/模型运行日志`。公共预测源码也以该工作区为准，通过其中的 `publish_runtime.py --sync` 发布；该命令会写入运行包，平时不带 `--sync` 只检查一致性。

## 前端／后端接口

- `GET /health`：加载状态及模型数。
- `GET /api/v1/roads`：方向编号、中文方向描述、模型可用情况。
- `POST /api/v1/predict`：直接提供观测记录，返回六步结果。
- `GET /api/v1/roads/{road_id}/forecast`：从外部CSV或SQL读取历史并预测。

POST 示例结构如下。观测数组需要按该方向的窗口提供足够历史，时间戳带时区；模型窗口可由 roads 接口查看。

```json
{
  "road_id": "从道路列表获取的编号",
  "as_of": "2026-12-03T15:00:08+08:00",
  "observations": [
    {"timestamp": "2026-12-03T14:00:08+08:00", "speed_kmh": 35}
  ]
}
```

可以直接由前端/采集程序提交数据；POST 方式不需要本地CSV或SQL。无模型、历史不足或连续缺失超过两步时返回明确错误。

## 外部数据源

CSV默认从本目录开始逐级向父目录寻找 `traffic_training_data/traffic_observations.csv`，没有把此文件打入运行包。整套项目内会找到根目录的训练数据；独立移动且未附带数据时，需要指定自己的文件：

```powershell
$env:TRAFFIC_CSV_PATH = 'D:\data\traffic_observations.csv'
.\.venv\Scripts\python.exe -m traffic_predictor serve
```

SQL连接通过环境变量设置，例如 PostgreSQL（需另安装 psycopg[binary] 驱动）：

```powershell
$env:TRAFFIC_DATABASE_URL = 'postgresql+psycopg://user:password@localhost/traffic'
.\.venv\Scripts\python.exe -m traffic_predictor serve
```

SQLRepository读取 `traffic_observations` 标准表：`road_name,direction,timestamp,speed_kmh`。时间以UTC存储。已有其他表结构时，实现 `ObservationRepository.history()` 即可。运行服务不会自动建表、改表或删除历史。

前端允许来源默认是 `http://127.0.0.1:5173`、`http://localhost:5173`；其他地址通过 `TRAFFIC_CORS_ORIGINS` 设置，逗号分隔。

## Python命令

```powershell
# 列出方向编号
.\.venv\Scripts\python.exe -m traffic_predictor roads
# 请求文件由调用方提供，结果存入指定位置
.\.venv\Scripts\python.exe -m traffic_predictor predict --input request.json --output result.json
```

时间对齐到五分钟；只使用截止时刻之前的观测，历史缺失最多前向补两步。R可大于1。少样本模型在 `model_quality` 和 `model_warnings` 中标为试验/未验证；保留这些标记，不将能输出数值等同于预测准确。历史回放通过 `is_historical` 标明。
