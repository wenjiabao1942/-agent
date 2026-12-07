# 路见 Agent 工具设计（基于现有程序）

版本：1.0 设计稿｜检查日期：2026-12-07

本目录交付工具定义、实际数据候选映射和接入规格，不是已部署的Agent服务。现有前端、预测程序和SQL数据库没有在本次修改。`tools.definitions.json`是准备注册给DeepSeek Chat Completions的函数定义；必须实现本文所述网关后才能完整执行，不能直接覆盖原数据库的tools.json。

## 1. 实际检查结果

| 部件 | 当前代码及数据 | 与工具设计有关的结论 |
|---|---|---|
| 前端 | `前端/src/services/agent.ts`、`traffic.ts`、`types.ts` | 问答仍是本地关键词模板；地图和图表使用模拟数据，时距为0/15/30/60。界面已完成，但真实数据尚未联通。 |
| SQL服务 | `SQL数据库/traffic_db.py`、`api_server.py`、`tools.json`、`tool_dispatch.py` | 有五个只读工具及道路详情接口；已有参数化查询和单区段预测事务替换能力。 |
| 数据文件 | `SQL数据库/traffic.sqlite3` | 209区段、147038条观测、最新预测0条；最后采集时间2026-12-03 15:00:08.524117北京时间。 |
| 独立预测运行包 | `后端/交通预测程序/交通预测程序` | 建议作为服务发布基线；预测API默认端口8000，模型目录models。 |
| 训练及日志项目 | `后端/模型运行日志` | 包含训练、评估及预测接口；模型目录artifacts，与运行包使用相同批次。不要同时在同一端口启动两份服务。 |
| 当前模型批次 | `20261204T184626304904Z` | 196个名称方向身份，103有模型、93样本不足。103个模型中72是极少样本试验模型、16有留出评估、13有限验证、2未验证。ready不代表准确性已得到保证。 |

数据库没有流量、占有率、事故、施工或信号数据。原始查询时间不等于传感器测量时间，原始状态码不能直接套用前端模拟等级。坐标系仍未核验。

## 2. 工具层放在哪里

```mermaid
flowchart TB
    F[前端：提问、道路选择、地图和图表] --> G[Agent后端网关：会话与数据适配]
    I[Markdown指令] --> G
    G <--> D[DeepSeek：理解问题、申请工具、组织回答]
    G --> T[六个只读工具：参数和结果校验]
    T --> S[SQL查询服务或本地仓库]
    S --> DB[(SQLite：观测与最新预测)]
    C[每五分钟采集入库] --> DB
    DB --> A[可信预测发布适配器]
    A --> P[预测程序：运行固定模型]
    P --> A
    A --> DB
    G --> E[同一份证据：回答、指标卡、图表]
    E --> F
```

DeepSeek不提交观测数组、不提供R值、不执行SQL、不选择模型文件、不拿写库令牌、不触发训练或调度。模型产生的请求只是工具调用建议，由网关校验后执行。预测发布程序独立运行，按新观测入库触发，避免多用户问答重复预测。

## 3. 第一版采用六个工具

前五个保留现有名称及参数键，第六个是新增的组合查询。给模型的分页上限比原数据库更小，降低上下文和调用量。所有ID均指数据库区段ID，模型内部ID不对模型开放。

| 工具 | 适合的问题 | 参数 | 返回data主要内容 | 实现依据 |
|---|---|---|---|---|
| `resolve_road` | “查一下剑川路” | query，limit默认10上限30，offset默认0 | candidates、total、has_more；区段ID、名称、方向、区段摘要、模型映射及可用性 | 既有list_roads；网关补充候选身份和能力 |
| `get_current_traffic` | “这段路现在怎么样” | road_id | road、observation、模型参考口径（如可验证） | current；网关补充质量门控 |
| `get_traffic_history` | “过去一小时变慢了吗” | road_id、start、end、limit默认500上限500 | 时间升序items、truncated、missing_count、原始数值趋势 | history；不补零、不做因果诊断 |
| `get_traffic_forecast` | “接下来半小时呢” | road_id | forecast：六步、起点、数据截止、R、派生速度、模型等级与补全信息 | SQL已发布结果＋同版本发布元信息；不现场调用模型 |
| `get_traffic_overview` | “现在有哪些路需要关注” | query默认空，limit默认20上限50，offset默认0 | items、total、has_more、各项质量及时间；分页不能当全区统计 | overview；没有可靠等级口径时只展示速度及原始码 |
| `get_road_analysis` | “为什么变慢”“什么时候走合适”“详细分析这段路” | road_id、history_minutes默认60，可选30/60/120 | 同一快照的current、history、forecast及确定性变化量、证据缺口 | 新增组合工具，在单个SQLite读事务读取；不是生成原因的第二个大模型 |

`resolve_road.query`沿用已有字面子串匹配：道路名或方向描述。若用户说“沪闵路北向”，优先查询名称再依据候选里的方向、区段澄清，不把整句话直接当精确名称，更不擅自把模糊“北向”映射到任意方向原文。即使候选有模型，也不能因此代用户选定。

无事故信息时不新增“事故诊断工具”；没有经过审核的知识库前不提供虚构的“专业知识检索工具”。以后可增加独立知识检索，返回来源和适用条件，不能用一般机理代替本次事件证据。

### 3.1 当前路况

observation保留`queried_at/speed_kmh/source_status/quality/snapshot_id/source_row`，并返回`stale/future_timestamp/present_in_latest_successful_snapshot`。`quality=present`只表示值通过解析，不能称为观测准确度认证。

若明确核验模型参考值，可另给`derived_r=speed_kmh/v_reference_kmh`和`derived_status`，同时标注`status_basis=model_training_p85_ratio`。未核验时这两个字段为空。来源原码和派生等级必须分别保存，不用派生等级改写来源码。

### 3.2 历史变化

时间必须带时区，范围保持[start,end)，上限31天。默认只给模型最近500条，返回截断状态；完整图表可由业务API单独分页取数。

原始缺失保留null；不把不连续记录压缩为等间距。趋势摘要只能描述首末有效速度差、有效点数、真实时间间隔、最大相邻有效点时间缺口；数值差不能单独证明持续变化或具体原因。历史数据不因“不是现在”被拒绝，但要明确历史时间。

### 3.3 六步预测

全部返回5/10/15/20/25/30分钟六步，不让模型指定任意时距、历史预测批次或生成数据。现有latest_forecasts只保留最新批次，不提供历史预测回查。

每步返回step、horizon_minutes、target_at、r、speed_kmh、status、target_expired和interval。interval固定null，除非以后后端真正提供并验证区间含义。

当前程序预测的是`R=速度/训练期P85`。派生速度`speed_kmh=r*v_reference_kmh`由可信后端计算；R允许大于1。P85是训练参考，不冒充道路限速或实测自由流速度。按现有模型规则R>=0.75畅通、>=0.50缓行、>=0.30拥堵，否则严重拥堵；注明这是模型的速度比例口径。

保留model_version、model_quality、model_warnings、training_mode、输入补全信息及实际最后观测时间。极少样本/未验证结果只能用于带明确限制的展示，不作为具体延后出发的行动依据；有留出评估也不自动等于通过业务准确率验收。

“半小时后”是用户时间目标，六步是相对预测起点：必须展示绝对target_at。起点比当前时间早时不能将第六步称为“从现在起精确30分钟”。严格目标不在六个已有时点内时说明实际覆盖范围，不外推或伪装成精确匹配。60分钟明确不支持。

### 3.4 组合分析

以网关本轮固定的服务器时间为end、end-history_minutes为start，在一个读事务取得道路、当前观测、历史及最新预测；关闭事务后再调用DeepSeek，不能在等待模型期间持有数据库事务。

输出`reason_assessment=not_determined`、`evidence_gaps`及`advice_constraints`。可计算同批有效预测相对有效当前速度的变化，标明两者时间。无可信当前基准、过期、模型质量不足或身份映射未核验时，不生成“应该等几分钟出发”的确定性建议。

不是每次都要先调用当前、再调用历史、再调用预测；建议类问题直接用此工具减少来回调用和数据批次不一致。

## 4. 返回结构与证据编号

所有工具使用统一外壳（新增网关约定，不是现有SQL接口原样响应）：

```json
{
  "schema_version": "1.0",
  "request_id": "由后端生成",
  "evidence_id": "由后端生成的本次工具结果编号",
  "read_snapshot_id": "由后端固定的本轮证据快照编号",
  "retrieved_at": "带时区的服务器查询时间",
  "status": "ok",
  "data": {},
  "warnings": [],
  "error": null
}
```

`status`只表示执行层：ok、partial、error。data内部另保留业务可用性；例如执行成功但没有预测时，status=ok且data.forecast.availability=no_forecast。不得用空数组表示“道路畅通”。errors格式为`{code,message,retryable}`，不得返回SQL、密钥或内部绝对路径。

`read_snapshot_id`只是网关冻结证据包的标识，不假装数据库已有跨道路统一发布批次。`observation.snapshot_id`、`source_row`仍用于原始观测追溯；预测证据引用至少保存road_id、issued_at、generated_at和model_version。结果被数据库覆盖后，用本轮保留的证据包重现答案，不能重新读latest冒充原结果。

### 必须区分的业务状态

| 状态 | 处理 |
|---|---|
| ready | 有有效数据，且通过本次用途所需检查 |
| no_observation / missing_speed / invalid_speed | 不显示当前有效速度；零不是缺失 |
| stale | 说明实际时间，不作为现在的可靠路况或出发建议依据 |
| future_timestamp | 时钟或输入异常；不管原接口stale是否false，都禁用当前结论 |
| absent_in_latest_snapshot | 最近区域快照未包含该区段；上次记录仍可带时间展示，停止声称其已被本轮刷新 |
| no_forecast | 暂无已发布预测，不能用模拟值补齐 |
| model_unavailable | 此身份无可用模型，保留原因 |
| mapping_unverified / mapping_ambiguous | 未确认区段到模型的空间对应，不调用或绑定该模型 |
| invalid_batch / metadata_missing | 六步不完整、不一致、缺关键元信息，不作为有效预测 |
| unsupported_horizon | 请求不在六步范围；解释覆盖范围，不截成30分钟冒充已满足 |

执行错误统一为INVALID_ARGUMENT、ROAD_NOT_FOUND、DATA_SOURCE_UNAVAILABLE、TIMEOUT、TOOL_NOT_ALLOWED、CALL_BUDGET_EXCEEDED。业务缺失和参数错误不要混为“服务崩溃”。

## 5. 区段ID和模型ID的适配

实际有三套ID：前端qixin/humin等模拟ID、数据库r_开头的物理区段ID、模型road_开头的名称方向ID。所有业务工具及真实前端应采用数据库ID；其余仅在后端映射。

本目录`road-model-candidates.json`由实际道路表和当前registry生成，包含209个区段的候选关系。196组名称方向可匹配；其中13组每组对应两个物理对象。**全部verified=false、enabled=false**，因为名称方向相同不证明训练数据覆盖的是这个确切区段。

候选还包含无模型身份，registry_status=insufficient_data时不能因匹配成功就标为可预测。字段model_quality来自登记信息，不代表此次在线输入也可用。

正式映射至少记录：db_road_id、predictor_road_id、model_version、mapping_version、verified、enabled、核验依据。13组歧义及其他区段都要结合lcodes、线形和原始训练来源核验；核验失败可继续查询观测，预测明确不可用，不能直接合并两个物理区段训练输入。

## 6. 把预测程序接到SQL：三个必须完成的适配

### 6.1 输入表并不相同

默认SQLRepository读取`traffic_observations(road_name,direction,timestamp,speed_kmh)`；交付库实际是roads与observations。只配置TRAFFIC_DATABASE_URL不会自动完成适配。

建议发布适配器按已核验的db_road_id查历史，转换`queried_at -> timestamp`，调用预测服务`POST /api/v1/predict`，内部传已映射predictor_road_id、as_of和观测。这个POST由程序调用，不作为DeepSeek工具，不能让模型编造observations。

按registry.window至少取window+MAX_FILL个五分钟步的真实跨度，保留空值和实际时间；让模型自己的因果补全执行，不在Agent层再补一遍。运行包CSV默认位置不能依赖当前目录猜测；发布器明确使用SQL或显式配置的数据源。

### 6.2 输出R转换为速度，且不能丢元信息

| 模型返回 | SQL发布字段 / 元信息 |
|---|---|
| db映射得到的区段ID | 路径中的road_id，不能直接用模型road_ ID |
| forecast_origin | issued_at，保持原始五分钟槽起点 |
| last_snapshot_at | data_cutoff_at：最后实际进入窗口的采集记录，保留秒和微秒；另存as_of |
| predictions[h].target_time | points[h].target_at |
| predictions[h].r × v_free_kmh | points[h].speed_kmh，后端计算 |
| model_version | 同名字段 |
| model_quality、model_warnings、training_mode、quality、R、P85、as_of等 | 发布元信息；当前SQL表没有这些完整字段，需新增兼容元信息存储 |

推荐增加`forecast_publications`元信息表，以road_id+issued_at+model_version关联，并与六步同事务发布；保持每个区段只保存最新一批的政策，替换时同步替换元信息，不偷偷增加预测历史要求。字段包含mapping_version、predictor_road_id、reference_speed、模型质量、补全、as_of及完整结果摘要。

未扩展之前可临时由网关读取同版本registry恢复固定模型参数和警告，但补全信息不能从registry恢复；缺失就标unknown，不能写complete。正式上线不得把元信息缺失的结果标为通过完整校验。

### 6.3 秒级采集时间与槽起点有冲突

例：实际采集08:30:08，预测origin为08:30:00，第1步目标08:35:00。SQL当前replace_forecast拒绝data_cutoff_at > issued_at，因此直接正确传入08:30:08会失败。

不能把真实数据时间偷偷改成08:30:00，也不能把issued_at改成08:30:08导致六个目标全部偏移。需要调整发布校验契约：issued_at仍表示五分钟槽起点；允许同槽内已知观测时间晚于槽起点，要求floor(data_cutoff_at,5min)<=issued_at、所有输入<=as_of、as_of<=实际生成时间（允许配置的小时钟偏差），并保留精确采集时间。

同时拒绝异常未来起点或数据截止，继续保留旧任务不得覆盖新结果的保护。此处是实施前必须解决的契约问题，本交付没有修改SQL代码。

## 7. 新鲜度、质量与调用控制

- 每五分钟更新、六步预测。观测新鲜度沿用可配置初值900秒；这是业务配置，不是行业标准。预测还检查五分钟更新逾期、每步target是否过期、输入实际末次有效速度时间。
- 不能只相信原接口的status=available：未来时间必须单独拦截。预测程序age_seconds按as_of计算，不能代替实际最后有效观测的年龄。
- latest_forecasts只六行不保证元数据一致；网关核对step=1..6、目标时间、起点、版本、有限值和同批元信息。
- 极少样本和unvalidated：保留数值供带标签的试验展示，禁止作为确定的出发时机建议。limited_validation需提示限制；held_out_evaluated仍需业务验收，不输出臆造准确率。
- 发现最新速度缺失可仍展示此前带时间的预测，但设advice_allowed=false；不得把它写成以最新完整观测为依据的新预测。
- 单轮建议上限6次工具执行、最多3轮工具往返，总时限45秒；单个只读查询超时5秒，可对超时/暂时服务不可用重试一次。重试也计入预算。无效参数、未知ID、无模型、缺数据不重试。
- 预算值均是初始工程配置，可按部署测量调整。独立预测发布允许更长时限，不占用问答工具执行链。
- 不让模型提供data_mode、当前时间、写令牌、数据库路径、服务URL、observations或质量字段。服务器在会话上下文注入当前时间、Asia/Shanghai、live/replay及replay_at。回放只在业务明确选择后启用，不能因没有实时数据自动回放。
- live发现旧数据应如实报告；回放模式以replay_at比较目标时间，但同时明确其不是今天路况。现有数据库无历史预测，回放预测需由专门回放程序提供结果，不伪造已有存档。

## 8. 同一回答使用同一证据

新增网关在首次数据读取时构建本轮证据包。单区段组合工具使用同一个SQLite读事务；分步工具复用已固定的区段证据。不同道路只能保证同次读快照，不能宣称其观测和预测起点完全一致，要分别显示时间。

如果沿用多个HTTP请求，则现有接口不提供跨请求快照。需把首次结果缓存成本轮证据，或新增后端组合查询；不能仅凭request_id就声称一致。回答生成期间过期的结果应在发送前重新检查并标记，不把旧证据自动替换掉而保留旧文字。

## 9. 前端对接（拟定接口，尚未实现）

建议新增`POST /api/agent/chat`：

```json
{
  "session_id": "由后端签发并校验归属的会话编号",
  "text": "这段路半小时后会好一些吗？",
  "context": {"selected_road_id": "从数据库候选中选择的ID", "view_horizon_minutes": 30}
}
```

后端为新会话生成ID；所有前端上下文均校验，不接受任意伪造候选ID绕过身份核对。响应保留现有页面需要的text、intent、roadIds和horizon，但增加evidence_ids、read_snapshot_id、data_mode、warnings和由后端生成的cards。horizon只能是0/5/10/15/20/25/30或null；不支持60分钟不能自动降级成30分钟。

LLM只负责解释、建议和提议已有证据编号。roadIds必须在本轮已查证候选中，cards中的速度、R、时间、等级由后端工具证据生成；不把LLM生成的卡片数值直接渲染。未经核验的事实无法校验时，拒绝该生成结果或使用确定性数据摘要回复；“程序校验”不是可以保证任意自然语言绝对无幻觉的声明。

具体前端改动点：

1. `src/services/agent.ts`改为异步请求网关。密钥留在服务端。
2. `src/types.ts`的Horizon和ForecastPoint改为六步；区间允许null；质量区分缺失、过期、试验模型等。
3. `App.tsx`与地图中所有硬编码15/30/60时间按钮同步修改。历史回答固定绑定自己的证据快照，不能因切换全局时距重新调用Agent改写历史答案。
4. `AnswerText`目前在useMemo内同步重算ask；真实异步API不能直接放进这个路径。切换图表时距只改变可视选择，新的文字问题由显式发送触发。
5. `traffic.ts`真实模式使用数据库区段ID和网关卡片；无依据的TTI、拥堵持续时间、原因、区间隐藏或显示“暂无”，不补模拟数据。
6. 地图几何在确认坐标系后转换，不能将未核验线形套到WGS84底图；地图本身不是LLM工具。
7. 道路搜索与示例提问使用真实覆盖道路，不能继续固定七莘路等不在数据库中的对象。

## 10. 典型调用路径

| 用户输入 | 工具路径 | 边界 |
|---|---|---|
| “剑川路现在怎么样？” | resolve_road → 必要时澄清 → get_current_traffic | 多区段先选方向/区段 |
| 已选择区段后“那半小时后呢？” | get_traffic_forecast | 复用区段，查询本轮新证据，说明绝对目标时间 |
| “为什么堵，什么时候走？” | get_road_analysis | 数据说明变化，无事件证据就不能确认原因 |
| “过去一小时呢？” | get_traffic_history | 时区由服务器上下文提供，截断要说明 |
| “现在有哪些路拥堵？” | get_traffic_overview | 分页和未知等级不得当作全区无拥堵 |
| “一小时后会怎样？” | 不调用不支持的预测时距 | 说明最多六步到30分钟，不能外推 |
| “帮我执行SQL/重训模型” | 不执行 | 工具白名单中无此能力 |

## 11. DeepSeek调用循环

1. 后端读取Markdown指令、会话上下文和本目录工具定义，选择部署支持的模型配置。
2. 发送用户问题和必要对话历史，附tools。
3. 若返回tool_calls，后端解析arguments（必须是JSON对象），按对应JSON Schema完整校验：未知字段拒绝、bool不当整数、时间必须带时区、额外范围/时序规则再校验。
4. 只执行白名单函数，保留tool_call_id；把每个结果作为对应的role=tool消息回传。多个调用全部配对，失败也返回结构化错误。
5. 继续请求模型直至最终回答或预算耗尽。依赖工具不得并发；多次写令牌或文件系统访问等请求直接拒绝。
6. 最终输出绑定证据包，校验道路、时距和数值，再交前端。

工具定义不等于工具实现。本设计采用官方Chat Completions的`type=function/function.name/function.parameters`结构；没有启用需要另行适配的strict模式，也不硬编码模型版本或推理模式专属字段。推理模式需要的历史字段按所用API官方规范保留。

官方依据：https://api-docs.deepseek.com/guides/tool_calls/ （2026-12-07核对）。

## 12. 实施顺序和验收案例

实施顺序：核验区段映射 → 实现SQL到预测的输入适配 → 正确发布速度与元信息 → 实现六工具网关及冻结证据 → 接DeepSeek循环和指令 → 改前端真实数据模式。

待执行验收案例（本交付是设计，以下不是已通过的集成测试）：

- 道路多候选、13组一对多映射、无模型和只读工具不存在写权限。
- 六步正常、无预测、元信息缺失、试验模型、未来时钟和更新过期。
- 原始空速度、真实零速度、预测输入补全超过两步和末尾缺失。
- 采集08:30:08、槽起点08:30:00的发布应保留原始语义并通过新契约；不得悄悄改时间。
- 60分钟问题不外推；“从现在30分钟”不偷换成“预测起点后30分钟”。
- 预测轮换过程中同一回答的卡片和文字证据保持一致。
- 未核实事故原因不能生成肯定判断；无导航数据不生成具体绕行。
- DeepSeek超时可降级为确定性数据摘要，不伪造模型回复。

本次实际完成的是文件检查、只读数据统计、候选映射导出和设计文件校验；没有启动服务、修改数据库、训练模型或调用DeepSeek。
