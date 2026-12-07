# 当前修订版：Anthropic 指南与可移植部署

本目录是v2设计交付，不是已运行的网关，不要求改用Claude，DeepSeek仍可使用。

- [设计修订与可移植路径.md](设计修订与可移植路径.md)：官方依据、可配置根目录、运行时绝对路径、四工具设计及边界。
- [settings.example.json](settings.example.json)：移机部署示例配置；相对资源位置在启动时解析，不包含开发者电脑目录。
- [tools.definitions.json](tools.definitions.json)：DeepSeek函数定义。
- [tools.anthropic.json](tools.anthropic.json)：相同业务契约的Claude定义。
- [tool_catalog.json](tool_catalog.json)：中立工具契约，生成两套协议文件。
- [routes.json](routes.json)：可配置的绝对URL模板，明确现有上游和未实现网关。
- [Agent工具使用指令.md](Agent工具使用指令.md)：对应四工具的指令补充。
- [input_examples.json](input_examples.json)：七个合法输入示例。
- [evaluation_cases.json](evaluation_cases.json)：十二项待执行的业务评估案例。

v1中的实际数据检查和适配问题仍有参考价值；模型可见名称、参数和注册以本目录为准，不同时注册两套重叠工具。
