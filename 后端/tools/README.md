# 交通 Agent 工具运行包

本目录根部是当前可运行版本。`设计资料/`保留设计说明和早期版本供参考；运行时只注册本目录根部的四工具定义，不同时加载设计资料中的旧工具。

本包实现四个只读工具、完整输入校验、四工具返回JSON Schema，以及可执行的离线评估。它不调用DeepSeek、不运行或训练预测模型，不修改原数据库。它是可运行的Python工具执行层，不是已经部署好的HTTP聊天服务。

## 已确定的规则

- 每五分钟一步；连续缺一、两步时按原预测程序相同方式前向补全，返回补全标记；补全值不显示成当前实测速度。
- 连续缺三步或十五分钟仍无有效更新，暂停当前路况、预测和建议。missing_steps=3表示三次及以上。
- 若映射已核验，自动按该模型登记的window检查输入；历史窗口仍有无法补全的缺口，也暂停。恢复更新后必须重新通过检查。
- 停止回答的是“现在如何、未来如何、何时出发”等判断；用户明确要求查历史时仍可查询真实历史记录。
- 多候选搜索返回候选列表，不替用户随意选择。沿用前端已选对象以及根据用户新问题切换对象，由问答协调器负责；本包不假装已经实现聊天会话。
- 模型试验/未验证状态要保留，不能据此给确定出发建议。

## 文件

| 文件 | 用途 |
|---|---|
| runtime.py | 四工具执行、只读SQLite查询、参数业务校验和结果校验 |
| responses.schema.json | 四种成功返回、错误、预测六步及异常屏蔽的正式契约 |
| tool_catalog.json / tools.definitions.json / tools.anthropic.json | v2相同四工具名称和输入协议 |
| evaluate.py | 自动建立临时数据库并检查正常与失败情况 |
| protocol_bridge.py | DeepSeek/Anthropic工具请求及结果配对入口，不发送网络请求 |

## 运行

需要Python 3.10+，本次用3.12验证。在本包目录打开终端：

```powershell
python -m pip install -r requirements.txt
```

查询用户库示例：

```powershell
python -B runtime.py --app-root "D:\道路交通agent" --request "后端\tools\request.example.json"
```

本包放在`道路交通agent/后端/tools`时，上例可用。`D:\道路交通agent`是部署示例，请换为当前机器上的实际根目录，不需要修改源码。查询参数放JSON文件，示例为搜索剑川路。

--app-root必须是绝对路径；--database默认SQL数据库/traffic.sqlite3，--request、--mapping的相对值均相对app-root解析，不受当前终端目录影响。支持单独用--database指定外置数据库。缺失数据库直接报错，不创建空库。

四工具可在后端直接导入：

```python
from pathlib import Path
from runtime import TrafficTools

tools = TrafficTools(Path('D:/道路交通agent/SQL数据库/traffic.sqlite3'))
result = tools.execute('traffic_search_road_segments', {'road_name': '剑川路'})
```

应用入口应使用其部署配置产生上例的绝对路径，示例不是硬编码路径要求。

## 校验范围

输入使用jsonschema验证类型、必填、额外字段、枚举、范围和ID格式，并显式检查时间格式/时区、起止顺序、31天上限、未来时间和纯空白参数。默认值由程序补齐，不依赖JSON Schema自动填值。返回值同样经过Schema和有限JSON校验。

搜索/总览按稳定顺序分页。历史读取[start,end)内最近记录，保持时间升序和NULL，不补零。精简历史最多12点、详细最多50点；总览精简最多3个区段、详细最多10个；返回实际数量、截断和后续查询位置。UTF-8硬上限分别为24000和64000字节，超量返回RESULT_TOO_LARGE，不从JSON中间截断。字节上限不冒充精确token数。

## 模型身份映射

默认不根据名称猜模型，未核验映射时当前和历史仍可用，预测返回mapping_unverified。可通过--mapping提供经业务核验的配置，结构为：

```json
{
  "从数据库搜索得到的真实区段ID": {
    "verified": true,
    "enabled": true,
    "model": {
      "status": "ready",
      "window": 6,
      "v_free_kmh": 40,
      "model_version": "必须匹配真实发布版本",
      "model_quality": "必须复制registry真实值",
      "warnings": []
    }
  }
}
```

这个例子只说明格式，数字不能用来替代真实登记信息。正式配置必须由可信后端从已核验区段映射及对应版本registry生成，不接受模型生成。候选映射文件中的verified=false不能擅自改成true来绕过空间核验。

读取已发布六步速度后，由后端结合相同版本参考速度恢复R和模型等级，不让DeepSeek换算。当前SQL表没有保存发布当时的补全信息，publication_input_quality始终返回unknown，can_give_departure_advice保守保持false。这是明确的集成缺口：要解锁有条件出发时机建议，需预测发布端保存可核验的输入质量及相关版本元信息；本包不编造这些数据。

## 与DeepSeek接线

加载tools.definitions.json提供给API；收到模型tool_call后传给protocol_bridge.deepseek_tool_result，返回值可作为role=tool消息加入历史。调用方保留完整assistant工具调用消息，并将所有tool_call_id逐个配对。重复字段、NaN、坏JSON会得到错误结果。

没有在本次调用DeepSeek，因此离线通过不代表大模型一定选对工具。调用次数、会话归属、HTTP认证、超时、有限重试、前端渲染和提示词仍由问答服务接线。Anthropic版本使用另一种结果结构，不能把is_error原样混入DeepSeek协议。

## 当前验证的边界

临时数据测试验证的是工具处理和契约，不能证明预测模型准确。真实数据库目前仍只有旧历史且预测表为空；因此实时检查屏蔽当前判断是正确行为，不是故障。未执行真实模型推理、真实API评估或跨电脑完整安装验收。

## 后续目录整理及 instruction 编写约定

用户已确认喜欢以下结构。后续整理工具包及编写 Agent instruction 时保留这套分工，并同步更新代码中的定义文件加载位置：

```text
tools/
├─ runtime.py、protocol_bridge.py   执行代码
├─ contracts/                     工具定义和返回格式
├─ tests/                         自动测试程序，不保存测试结果
└─ docs/                          使用说明、设计资料
```

这是后续整理约定；本次仅清理结果文件，尚未移动源文件。Instruction 应说明工具名、调用时机、参数、数据可靠性和错误处理，文件目录及接口地址由后端定位和配置，不让模型自行猜测。


## 当前问答接线

问答服务已由驱动程序/agent_service.py接通。它复用本目录的输入/输出契约和校验函数，并读取driver_forecast_meta中的真实发布质量，替代基础独立CLI的未知质量回退。Agent不需要自行设置映射、上传观测或填写接口URL。基础runtime.py独立使用时仍保留原先保守行为。

密钥只在agent设置目录的原文件中读取，不放本目录的任何工具定义。问答和页面卡片采用相同区段、参考时间和已发布预测。当前状态包含后端派生R、等级及P85参考口径，不由模型从绝对速度猜测等级。
