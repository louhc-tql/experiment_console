---
name: queue-experiment
description: 用户显式调用时，将实验启动块通过工具脚本提交到网页任务控制台，返回入队回执。用户同时要求跟进时，按实验交接技能等待结果。
---

仅在用户显式调用 `$queue-experiment` 时提交正式实验。确认本次任务的真实入口、参数和工作目录可用，按项目约定完成必要的小样本检查与结果留档。


默认不启用“失败时暂停后续任务”：使用入队工具时不添加 `--pause-on-failure`，直接调用API时显式使用 `pause_on_failure: false`。仅用户明确要求时开启，不因任务是恢复、诊断或正式实验而自行开启。

视频滑窗任务提交前，按[视频滑窗实验交接](../experiment-console-handoff/SKILL.md#视频滑窗实验交接)核对入口和依赖。

## 创建目录前先领号

项目使用 `vNN` 时，**先向同一控制台领取编号，再建立实验配置目录和报告目录**。并行会话不得自行用历史最大编号加一。以项目文档及已有报告编号确定首次启用时的下界，将下一个可用数字作为 `minimum`。领 `vNNa` 等变体时显式传 `number`。

对实际控制台端口调用 `POST /api/experiment-numbers/reserve`，发送 `{"minimum": 下界}` 或 `{"number":"v365a"}`，鉴权令牌从 `GET /api/client` 获取。也可从控制台仓库目录调用：

```bash
python3 -c 'import json,sys; from task_events import console_event_request; print(json.dumps(console_event_request(int(sys.argv[1]), "/api/experiment-numbers/reserve", 5, json.dumps({"minimum": int(sys.argv[2])}).encode())))' PORT MINIMUM
```

使用返回的 `number` 命名目录和标题，保存 `reservation_token` 供入队时通过 `--reservation-token` 传入。同一预留只能绑定一次。领号响应丢失、接口不可用或变体已被占用时，先核实控制台与已有目录，再继续准备。已创建的历史实验保留既有编号。

## 控制台任务标题

提交的任务标题必须让人不打开配置即可理解目的，不能只写实验编号、文件名或“测试/恢复”。有项目短编号时采用“编号 · 简短目的或关键对照”，例如 `v25 · Intern-Decision视觉与语言前向耗时分析`、`v24-recovery01 · 物品异常提示与前移正常参考（入口修复）`；无短编号时使用清楚的任务描述。标题写实验意图，不把预期结果写成既成结论，也不堆砌完整参数。

短编号仍是稳定实验标识：配置目录和结果目录按项目的编号约定保留（例如 `experiments/v25/`、`~/report/v25/`），控制台 `# task:` 使用含说明的完整标题。在配置/历史记录或提交留档中明确记录“短编号—完整标题—结果目录—控制台任务ID”的对应关系；恢复任务同时记录原实验标识。若项目另有目录命名约定，遵循该约定并明确对应关系，不因增加显示标题移动或重命名已有产物。提交前检查标题及此对应关系；提交后向用户报告完整标题与任务ID。

解析本技能目录的真实路径，使用相对该目录的 `../../enqueue_experiment.py` 提交启动块一次。工具支持 `--port` 指定控制台端口，默认 7862。以项目 AGENTS.md 和实际部署为准，在入队及后续查询中使用同一端口。将下面工具路径、端口、任务名、工作目录和命令替换成实际值。使用预留编号时，把领号凭证赋给 `reservation_token`。没有采用编号的项目可省略 `--reservation-token`。元数据放在命令前。需要使用下载槽并行准备数据或执行 CPU／I/O 预处理时，先阅读[下载槽与交接协议](../../docs/download-handoff.md)。

```bash
python3 /absolute/console/repository/enqueue_experiment.py --port PORT --reservation-token "$reservation_token" <<'EXPERIMENT'
# task: vNN · 实验目的或关键对照
# cwd: /absolute/project/path
bash scripts/run_experiment.sh
EXPERIMENT
```

## 入队时暂停或定时恢复

默认正常入队。用户要求先排队、之后手动恢复时，在提交命令中加 `--paused`。用户给出计划恢复时间时，加 `--resume-at "2026-11-30T12:00:00+08:00"`，将示例替换为用户指定的日期和时间。省略时区时使用入队命令所在机器的系统时区，用户指定其他时区时传入对应偏移。该选项已包含入队暂停。

到点后任务恢复调度资格，按队列顺序等待槽位。主槽仍受全局暂停约束。已入队任务的暂停与恢复可在网页中调整。入队工具遇到不支持单任务暂停的控制台会拒绝提交。详见[队列暂停说明](../../docs/queue-order.md#单任务暂停与计划恢复)。

## 回执与后续

返回成功回执后报告任务名称和任务 ID。入队工具默认登记通知订阅，可用 `--no-subscribe` 关闭。仅要求入队时，到此结束交接。若用户同时要求等待或核验结果，优先使用回执中的 `wait_command`，并按 [实验交接技能的订阅和等待规则](../experiment-console-handoff/SKILL.md#订阅和等待) 继续。正式实验只通过控制台运行。

控制台不可达、拒绝提交或结果未知时，报告工具结果。结果未知时先核实控制台状态，避免重复入队。
