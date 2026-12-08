# 道路六步 R 预测程序

Python 3.12 项目。每个“道路名 + 方向/起终点描述”独立训练一个 XGBoost 联合多输出模型，一次返回未来连续六步 R。每步为五分钟。模型已经训练并保存在 `artifacts/`；平时只预测，无需重复训练。

整套系统请从项目根目录的 `驱动程序/启动系统.cmd` 启动，使用 8780 页面。此目录为训练与验证工作区，不必为正常使用另行启动 8000 服务。公共预测源码以此目录为准，使用 `publish_runtime.py` 校验运行包；只有显式加 `--sync` 才会发布公共源码、模型注册信息及模型指针，不重新训练。当前模型覆盖数量以 active.json 对应 registry 为准。

## 最快使用

在此文件夹打开 PowerShell：

```powershell
# 已配置好本目录 .venv，直接运行
.\.venv\Scripts\python.exe -m traffic_predictor predict --input examples\request.json

# 启动 HTTP 服务，也可以双击“启动预测接口.cmd”
.\.venv\Scripts\python.exe -m traffic_predictor serve
```

服务地址 `http://127.0.0.1:8000`，交互接口文档 `http://127.0.0.1:8000/docs`。

`examples/request.json` 是从已有历史观测生成的可运行样例，不是当前实时数据。对应结果在 `examples/response.json`。返回 `is_historical: true` 时不得将其显示为实时预测。

迁移到其他电脑时：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 文件结构

| 文件/目录 | 作用 |
|---|---|
| `traffic_predictor/data.py` | 时间网格、因果补全、R、特征、标签、拥堵规则 |
| `traffic_predictor/training.py` | 全道路训练、时间划分、选窗口、模型发布 |
| `traffic_predictor/flexible_training.py` | 放宽门槛后的逐方向训练、短窗口和无验证回退 |
| `traffic_predictor/prediction.py` | 独立预测核心，供 HTTP/SQL/其他 Python 后端调用 |
| `traffic_predictor/repositories.py` | 数据源协议、CSV 和 SQL 适配器 |
| `traffic_predictor/api.py` | FastAPI 接口和输入校验 |
| `artifacts/active.json` | 当前使用的模型批次 |
| `artifacts/runs/<批次>/` | 道路模型 UBJ 文件及 registry.json |
| `examples/frontend-client.ts` | 可供现有 React 前端使用的接口调用示例 |
| `tests/` | 关键预测与接口检查 |

## 训练

```powershell
.\.venv\Scripts\python.exe -m traffic_predictor train

# 使用其他同格式观测文件
.\.venv\Scripts\python.exe -m traffic_predictor train --csv "D:\data\traffic_observations.csv" --threads 2

# 查看全部道路方向状态及 road_id
.\.venv\Scripts\python.exe -m traffic_predictor roads

# 按指定历史时刻批量回放全部道路，输出 JSON；失败项也会保留状态
.\.venv\Scripts\python.exe -m traffic_predictor predict-all --as-of "2026-12-03T15:00:08.524117+08:00" --output examples\batch_response.json
```

默认读取 `道路交通agent/traffic_training_data/traffic_observations.csv`。不使用旧的 `xgboost_training_dataset.csv`：该表的目标是三个未来速度列，与本程序的六步 R 目标不同。原始文件不会被修改。

必需列：`road_name,direction,timestamp,speed_kmh`。速度单位 km/h；时间戳必须带时区。方向文字是序列身份标识，不输入语义向量。使用原始 CSV 作为监督学习输入即可，无需手工编码中文。

训练流程：

1. 逐道路名和方向分别处理；保留不同方向，不混合不同道路。
2. 速度为空、非数值、非有限值或超出 0–180 km/h，作为缺失处理。零速度保留。该范围沿用现有数据初稿的规则。
3. 快照时间向下对齐五分钟网格，同一格多次采集取最后一次。缺失格仍占时间位置，绝不将缺失前后的记录压缩成相邻步。
4. 优先在每个方向自己的网格时间范围内按 70%/15%/15% 划分。长缺口计入时间范围。若训练期完全没有可训练样本，但全时段能组成样本，则回退到全量试验拟合，并明确标记没有独立验证/测试。
5. 正常时间划分模式仅用训练期有效原始速度计算 P85。全量试验模式中所有数据均是训练数据，P85 从这些训练原始速度计算，独立验证和测试指标均为 null。固定 `R = speed_kmh / P85`，从不使用补全值计算 P85。
6. 前向填充最多连续两步，保留补全标记；超过两步仍为缺失。完整输入窗口内存在未补全缺失时，该样本不可用。
7. 构造六列真实未来 R；未来标签不补全。训练样本的六步答案全部位于训练期内；验证样本答案全部位于验证期内。验证/测试输入可以使用其起点之前已知的历史。
8. 优先尝试 6、12、20 步；都无法训练时尝试 3、1 步。仅在实际可训练且有验证样本的候选窗口间取共同验证时刻，按六步等权平均 MAE 选择，不再要求所有方向都具有20步完整验证历史。没有验证样本时固定使用最短可训练窗口，不能声称该窗口已验证为最优。
9. 每个方向保存一个六步联合多输出 UBJ 模型，内部策略为 `multi_output_tree`。正常划分模式不会在测试后重新拟合。训练样本不足32用深度1的小模型，32–127用深度2，更多样本才比较原来的两组参数。

已取消原来128/32/32的硬门槛。默认只要能组成至少一个真实六步训练样本就允许试验拟合；没有验证/测试数据也不再阻止保存模型，但不会编造评估成绩。`model_quality` 明确区分：`experimental_minimal_samples`（少于32个完整训练样本）、`unvalidated`（无验证或无测试）、`limited_validation`（少量验证/测试）、`held_out_evaluated`（具有相应留出评估，不代表保证准确）。只有一个样本的模型基本只能记住这一种情况，不应当作已验证的可靠预测。

每次训练自动在 `训练结果/` 和模型批次的 `lists/` 下生成三份 CSV：`全部方向模型清单.csv`、`仍无法训练的方向.csv`、`本次新增可训练方向.csv`。每行分别列出有效速度数、实际完整训练样本数、窗口、验证状态及无法训练的具体原因。

`examples/latest_available_predictions.json` 及 `训练结果/各方向六步预测示例.csv` 是本次重新训练后生成的逐方向样例。每个方向使用各自最近的可预测时刻，时刻不一致；它们不代表同一时刻的实时路况，也不是独立测试成绩。后续重训以新 registry 和 lists 为准，示例需要重新生成。

仍无法组成任何真实六步样本、速度全空或P85非正的方向记录为 `insufficient_data`，给出原始有效条数、最长连续记录数及具体原因。未来六步标签始终使用原始观测，不延长补全上限、不把不相邻记录拼成连续步。其他程序错误记为 `training_error`。

如需提高样本门槛可使用 `train --min-train 32`；如需禁止全量试验拟合可加 `--no-fit-only`。

新训练批次完成且有可用模型后才切换 `active.json`；旧批次保留。API 启动时加载当前批次，重新训练后需重启 API 才使用新模型。

## 预测接口

### POST /api/v1/predict

适用于前端已有观测数据、其他后端/采集器主动提交记录的情况。一次只包含同一道路方向。

```json
{
  "road_id": "从 GET /api/v1/roads 获取",
  "as_of": "2026-12-03T15:00:08+08:00",
  "observations": [
    {"timestamp": "2026-12-03T13:15:08+08:00", "speed_kmh": 35.0}
  ]
}
```

上面只展示一行字段形式，完整请求需要覆盖该模型的历史窗口；可直接使用 `examples/request.json`。每行速度允许 null。建议调用方提供所选窗口再加两步的历史，以便窗口起点缺失时找到前向补全依据。

`as_of` 是“本次已经知道数据的截止时刻”，晚于它的观测不使用。省略时，以提交记录的最后采集时间作为截止；响应会明确指出历史回放状态。实时调用应提供当前时间，以检测末尾漏采。默认只在五分钟槽内预测；`forecast_origin` 是最后槽起点，`last_snapshot_at` 是实际采集时间。第 h 步目标为槽起点加 h×5 分钟。

输出包含：`road_id`、名称、方向、模型版本、输入步数、P85、数据时间与补全数量，以及 `predictions` 数组（固定六个元素）。每个元素包含 `step,target_time,r,status`。R 保留大于1的值；负预测截为0，此规则在选模型和推理时一致。

响应还包含 `model_quality`、`model_warnings`、`training_mode`，前端应展示未验证/极少样本模型的状态，不能把“能够返回六个数”理解为已经验证准确。

等级：R≥0.75 畅通；0.50≤R<0.75 缓行；0.30≤R<0.50 拥堵；R<0.30 严重拥堵。返回绿色、黄色、红色、深红色及严重拥堵纹理标记。不生成 TTI 或未经校准的预测区间。

### GET /api/v1/roads/{road_id}/forecast

适用于后端自动从 CSV 或 SQL 查询历史再预测。默认以当前时间查询；用 `?as_of=带时区的ISO时间` 可以回放历史。URL 中的 `+08:00` 必须正确编码；前端示例已处理。

当前文件只有历史数据，因此不传 `as_of` 时返回缺失/无历史是正确行为；不能为了演示把旧观测当成今天实时观测。

### 其他接口

- `GET /health`：模型加载状态和可用模型数量，不代表数据库一定可用。
- `GET /api/v1/roads`：所有道路方向，包括没有模型的组合及原因。
- `GET /docs`、`GET /openapi.json`：在线接口文档和机器可读契约。

业务错误统一为 `{"error":{"code":"DATA_GAP","message":"..."}}`；Pydantic 请求格式错误使用 HTTP 422 的 `detail`。未知道路404，无模型503，缺少历史/超限缺失422，数据源不可用503。

允许的前端来源默认是 `http://127.0.0.1:5173` 和 `http://localhost:5173`。其他来源用环境变量 `TRAFFIC_CORS_ORIGINS` 设置（逗号分隔）。默认只绑定本机；正式发布时由业务后端负责访问控制。

## SQL 接口预留

核心只依赖 `ObservationRepository.history(road_name, direction, start, end)`，返回标准四列 DataFrame。因此接入已有数据库时，可直接实现这一方法，不用重训或改预测逻辑。

已提供 SQLAlchemy 标准表适配器 `SQLRepository`，通过环境变量选择：

```powershell
# PostgreSQL 示例：另安装对应驱动 psycopg[binary]
$env:TRAFFIC_DATABASE_URL = 'postgresql+psycopg://user:password@localhost/traffic'
.\.venv\Scripts\python.exe -m traffic_predictor serve

# SQLite 本地示例（会读取配置的数据库）
$env:TRAFFIC_DATABASE_URL = 'sqlite:///traffic.db'
.\.venv\Scripts\python.exe -m traffic_predictor init-db
.\.venv\Scripts\python.exe -m traffic_predictor serve
```

不要把真实数据库密码写入代码或提交版本库。标准表 `traffic_observations` 的字段：

| 列 | SQLAlchemy 类型 | 约定 |
|---|---|---|
| road_name | String(200) | 与模型登记名称一致 |
| direction | String(500) | 与模型登记方向一致 |
| timestamp | DateTime(timezone=True) | UTC 存储；SQLite 以无时区 UTC 存储 |
| speed_kmh | Float，可空 | 原始观测速度 |

三列 `(road_name,direction,timestamp)` 联合唯一约束可用于范围查找。适配器查询使用绑定参数。API 仅查询，不创建表、写观测或清除历史。`init-db` 是显式创建空标准表的命令。未连接或改动任何现有业务数据库。

采集程序可以调用 `SQLRepository.append_new(frame)` 演示写入；已有记录保留。并发采集应在业务层采用数据库原生 upsert。已有不同表结构时，编写自有 repository 或标准视图即可。

模型输入窗口和数据库保存周期是两件事。需要保留至少20步历史及两步填充种子；长期历史归档/删除由未来采集和数据库模块管理，此项目不自动删数据。

## 和现有前端对接

调用示例见 `examples/frontend-client.ts`。先查道路列表并使用返回的 `road_id`，再提交观测或查询预测。当前前端的 `qixin` 等演示 ID 与这里的 ID 不通用；需要按真实道路区段和方向匹配，不可按名称强行关联。本次未改动现有前端。

## 已知数据边界

现有 CSV 丢弃了原始 JSON 中的 lcodes 和几何，暂以“道路名+方向文字”作为序列身份，部分方向描述随时间变化；全量训练会记录所有组合，但不自动认定它们是同一物理区段。未来引入稳定区段 ID 时应建立明确映射。当前没有事故或施工数据，预测程序不输出拥堵原因。

P85 只从现有训练期估计，不是实地标定的自由流速度；固定模型也不代表未来永久有效。质量和误差仅写入必要模型登记信息供程序选择和核查，不单独制作分析报告。

检查命令：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

## 冻结模型回测

```powershell
.\.venv\Scripts\python.exe -m traffic_predictor.evaluate
```

该命令不重新训练或选择窗口，不修改当前模型；逐个加载并运行全部已训练方向模型，仅在未用于训练/选参的最后15%时间段计算精度。无独立测试数据的模型明确标记无法评价。结果写入 `评估结果/`：方向汇总CSV、逐条预测与真实值CSV、汇总JSON及全部模型运行样例。真实未来标签不补全。

为判断模型是否真正有预测价值，评估会同时计算“未来R保持当前R不变”的简单对照，以及各等级的样本数、召回率和变化时刻误差。不能只根据总体等级正确率判断拥堵预测是否有效；畅通样本占绝大多数时，该指标会很高。滑动窗口重叠，预测点不等于独立交通事件。

技术依据：[XGBoost 联合多输出官方说明](https://xgboost.readthedocs.io/en/stable/tutorials/multioutput.html)。该能力仍属实验性，因此交付固定依赖并检查真实模型的六维叶节点、模型重载、因果补全和 SQL/HTTP 一致性。
