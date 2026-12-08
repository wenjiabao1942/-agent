# 道路交通 SQL 数据库

这是系统的本地数据存储与SQL查询子程序。数据库采用SQLite，程序只使用Python标准库，建议Python 3.12。

## 目录保留文件

| 文件 | 用途 |
|---|---|
| traffic.sqlite3 | 实际数据库，包含原始观测和已发布的真实预测，不能删除 |
| traffic_db.py | 数据登记、入库、查询、身份映射及预测写入主程序 |
| api_server.py | SQL子程序的本地HTTP接口 |
| tool_dispatch.py | api_server.py依赖的只读工具分发代码 |
| tools.json | tool_dispatch.py运行时读取的工具定义，不能当测试文件删除 |
| schema.sql | 初始化与迁移所需的表结构，不能删除 |
| migrations/ | 旧版本数据库升级使用的独立 SQL 文件，不能删除 |
| 启动查询接口.cmd | 双击启动SQL子程序查询服务 |
| README.md | 使用方式及完整接口说明 |

`traffic.sqlite3-wal`和`traffic.sqlite3-shm`可能在运行时出现，是SQLite数据库配套文件，不是测试结果。运行期间不要手动删除。备份或分发数据库时使用SQLite备份接口；不要只复制主文件而遗漏尚未合并的WAL数据。

## 当前数据概况

以下是整理时读取的实际数量，后续运行会变化：

- 道路区段：209。
- 原始来源快照：7643。
- 历史观测：147038。
- 最新预测：180行；每区段一批六步，每步5分钟。
- 历史采集时间范围（UTC）：2026-11-05T06:58:09.742049+00:00 至 2026-12-03T07:00:08.524117+00:00。

基础业务表为roads、observations、latest_forecasts；source_snapshots保留来源追溯，road_identities保存固定区段与外部身份的映射。数据库还可能有驱动程序创建的driver_forecast_meta、driver_runs、driver_state，分别用于预测元信息、回测摘要及查看时刻；它们属于系统数据，不是目录里的测试垃圾。

新版驱动另有 driver_replay_forecasts 和 driver_replay_meta，用于历史回放预测及元信息，与实时 latest_forecasts / driver_forecast_meta 隔离。上面的整理数量不代表迁移后的固定行数，不要仅凭数量差异删除表或重导数据。

## 启动和查看

在本目录运行：

```powershell
python -B traffic_db.py stats
python -B api_server.py
```

也可双击启动查询接口.cmd，访问：

- http://127.0.0.1:8765/api/health
- http://127.0.0.1:8765/api/roads?limit=1000

这是SQL子程序的8765接口。整套前端和DeepSeek问答使用项目根目录下驱动程序的启动系统.cmd和8780入口，二者不要混淆。本目录不保存DeepSeek密钥。

需要重新导入项目根目录下的JSON数据时：

```powershell
python -B traffic_db.py import "..\..\Data\Data"
```

请先备份数据库。相同来源内容会跳过，坏数据不应半批写入。SQL数据库本身不会自动采集数据，自动采集/上传和预测调度由上层程序负责。

## 数据使用边界

采集查询时间不等于传感器测量时间，缺速度保留NULL，不补零。source_status保留原码；坐标系未核验时不直接作为WGS84渲染。数据库没有事故、施工、信号配时等事件证据，不据速度单独确认拥堵原因。

本目录的基础预测写入接口遵守自己的时间和完整性校验。当前驱动另有适配器处理秒级采集时间与五分钟槽起点，并同事务发布六步及补全元信息；采集或模型接入应按对应程序契约调用，不自行修改字段语义。

## 接口说明

以下内容由原接口说明.md合并，保留用于协作接入。测试程序、缓存和验收报告不属于运行依赖，已从交付目录移除。

# 接口说明：供采集程序、预测程序、前端与Agent后端接入

本机基础地址：`http://127.0.0.1:8765`。均为JSON。错误结构为 `{"error":{"code":"...","message":"..."}}`，参数错误400，未知区段404，批次冲突409，未授权写入403。

## 道路查询

`GET /api/roads?query=沪闵路&limit=100&offset=0`

返回 `items/total/limit/offset`。先从结果获取真实 `road_id`；同名多区段需选择方向和范围，不能用现有演示前端的 `humin` 等假设ID替代。

`GET /api/roads/{road_id}`：同一读快照内返回道路、最近观测及完整六步预测。

`GET /api/roads/{road_id}/current`：返回 `road`、`observation`、最新成功区域查询时间。速度单位km/h。`queried_at`是采集查询时间，`source_status`为原码，`angle`为原始角度。

`GET /api/roads/{road_id}/history?start=2026-12-03T00:00:00Z&end=2026-12-04T00:00:00Z&limit=5000`

历史范围为 `[start,end)`，最多31天，最多10000条。返回时间升序，超过limit取最近limit条并标记 `truncated=true`。URL中的 `+08:00` 加号应编码为 `%2B`，或直接使用UTC的 `Z`。

`GET /api/roads/{road_id}/forecast`：返回 `status` 和 `points`。完整数据包括六步的 `issued_at/data_cutoff_at/target_at/generated_at/model_version/speed_kmh/lower_kmh/upper_kmh`。没有结果为 `no_forecast`，不能当成0速度。

`GET /api/traffic/overview?query=&limit=100&offset=0`：分页获取区段最近记录。

`GET /api/map/features?query=&limit=1000&offset=0`：返回GeoJSON形状的FeatureCollection；属性中有区段和观测。坐标系标记为unverified，接地图前核实来源，不默认等同WGS84。默认只返回100个区段，注意分页。

## 采集程序写入

`POST /api/ingest`

请求头：`Content-Type: application/json` 与 `Authorization: Bearer <后端写入令牌>`。

请求体：

```json
{
  "snapshot": {
    "query_time": "2026-12-05T08:30:00+08:00",
    "region": "sjtu_minhang",
    "rectangle": "按真实数据填写",
    "response": {
      "status": "1",
      "info": "OK",
      "infocode": "10000",
      "trafficinfo": {"description": "来源原文", "evaluation": {}, "roads": []}
    }
  }
}
```

以上仅为结构示例，不代表真实采集内容。实际直接把原始JSON完整放入snapshot，包括roads的name/status/direction/angle/speed/lcodes/polyline。速度缺失可不提供speed。

可选 `source_key` 用于上游自定义幂等编号；不提供则自动按内容哈希去重。相同自定义编号却不同内容返回409；需明确新的来源版本编号。采集失败的响应保存在来源表，但不会生成虚假道路观测。

同进程调用：

```python
import json
from pathlib import Path
from traffic_db import TrafficDB

db = TrafficDB()
snapshot = json.loads(Path('实际采集文件.json').read_text(encoding='utf-8-sig'))
result = db.ingest_snapshot(snapshot)
```

## 预测程序写入：完整六步一次提交

`POST /api/forecasts/{road_id}`，同样需要后端写入令牌。

```json
{
  "issued_at": "2026-12-05T08:30:00+08:00",
  "data_cutoff_at": "2026-12-05T08:30:00+08:00",
  "model_version": "your-trained-model-v1",
  "points": [
    {"step": 1, "speed_kmh": 18},
    {"step": 2, "speed_kmh": 20},
    {"step": 3, "speed_kmh": 22},
    {"step": 4, "speed_kmh": 24},
    {"step": 5, "speed_kmh": 26},
    {"step": 6, "speed_kmh": 28}
  ]
}
```

这些数字仅演示格式；实际传入模型的输出。目标时间自动按预测起点加5/10/15/20/25/30分钟计算。可选传入 `horizon_minutes`、`target_at` 供校验；不匹配则拒绝，不自动修正。可选上下界 `lower_kmh/upper_kmh` 必须成对且包住预测速度。

直接Python调用（当前目录下运行，其他项目可将本目录加入Python模块路径）：

```python
from traffic_db import TrafficDB

def publish_prediction(road_id, issued_at, data_cutoff_at, predicted_speeds, model_version):
    # predicted_speeds 必须来自你的模型，长度为6。函数内部负责最终完整性验证。
    payload = {
        'issued_at': issued_at,
        'data_cutoff_at': data_cutoff_at,
        'model_version': model_version,
        'points': [{'step': i + 1, 'speed_kmh': value}
                   for i, value in enumerate(predicted_speeds)]
    }
    return TrafficDB().replace_forecast(road_id, payload)
```

`issued_at`是本次预测的逻辑起点，不应把实际执行完成时间当作起点；`generated_at`由数据库层记录。调度器应每五分钟运行，数据不足或模型失败时不要调用写入函数，从而保留旧批次。失败不会让旧数据自动变新；读取方须检查过期字段。

## Agent工具：同一查询逻辑，禁止任意SQL

注册定义见 [tools.json](tools.json)。后续DeepSeek调用时，把其中的工具定义提供给模型。模型返回工具名和参数后，由问答协调器校验并执行；**本项目没有代你调用DeepSeek或自动执行模型返回的请求**。

Python方式：

```python
from traffic_db import TrafficDB
from tool_dispatch import TOOLS, execute_tool

# TOOLS 可作为后续接入时的工具定义；请与所用DeepSeek接口格式核对。
result = execute_tool(TrafficDB(), 'get_traffic_forecast', {'road_id': '从道路列表取得的ID'})
# 将result作为工具结果回传给DeepSeek；回答和前端卡片使用同一批数据。
```

HTTP方式：`POST /api/tools/call`

```json
{"name":"resolve_road","arguments":{"query":"沪闵路","limit":30}}
```

支持：`resolve_road`、`get_current_traffic`、`get_traffic_history`、`get_traffic_forecast`、`get_traffic_overview`。严格拒绝未知工具、额外参数、超范围整数及不带时区的历史时间；历史范围不超过31天。Agent工具均只读，没有模型训练、删除、任意SQL或写入工具。

这是本机读取接口，不代表允许对外公开。工具结果中的未知、缺失、过期以及坐标系边界应同步写进Agent instruction。

## 写入令牌与服务启动

PowerShell示例（令牌由你本机生成并妥善保管，不提交代码）：

```powershell
$env:TRAFFIC_WRITE_TOKEN = '替换为足够随机的本机后端令牌'
python api_server.py --port 8765 --stale-seconds 900
```

不设置令牌时，GET和只读工具查询可用，两个HTTP写入入口返回403。前端只调用读取接口，令牌仅给采集与预测后端。Python直接写入接口适用于可信本地程序。
