# Agent 工具设计交付

- [Agent工具设计.md](Agent工具设计.md)：实际接口依据、六工具契约、ID映射、时间与R值适配、DeepSeek调用循环、前端改造及验收案例。
- [tools.definitions.json](tools.definitions.json)：六个工具的Chat Completions函数定义。它是设计契约，需网关实现，不能只替换原tools.json就视为完成。
- [road-model-candidates.json](road-model-candidates.json)：209个数据库区段与模型的候选关系；全部未核验、未启用，不是正式映射配置。
- [Agent工具使用指令.md](Agent工具使用指令.md)：配合六个工具的调用、证据、模型质量及建议边界规则，部署时与主instruction合并。

优先阅读主设计文档第5、6节：当前SQL区段ID、模型ID、输入表、输出R和秒级采集时间需要明确适配。前端仍使用模拟服务，三个部件放在同一目录并不代表已联通。
