# Experiment Console

此仓库维护实验任务控制台、客户端和 Codex 集成。实验编号、产物、评估及授权规则以目标实验项目的 AGENTS.md 为准。

- 常规操作从 [Agent 操作指南](docs/agent-guide.md)开始，优先使用已有客户端。需要协议或特殊操作时，按指南索引打开对应专项文档。
- 服务安装和配置见 [README](README.md)，实验行为规则见 [skills](skills/)。
- 文档足够时可直接操作。遇到异常、核对接口差异或修改实现时再检查相应源码。
- 修改功能时同步维护对应指南或协议。部署参数留在 README，常用命令留在操作指南，专项语义留在相应文档。
- 验证控制台可运行 `python3 -m unittest discover -s tests -q`，使用测试状态而非当前运行队列。
