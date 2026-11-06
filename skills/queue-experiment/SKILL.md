---
name: queue-experiment
description: 用户显式调用时，将实验启动块通过工具脚本提交到网页任务控制台，拿到入队回执后结束。
---

仅在用户显式调用 `$queue-experiment` 时提交正式实验。确认本次任务的真实入口、参数和工作目录可用，按项目约定完成必要的小样本检查与结果留档。

解析本技能目录的真实路径，使用相对该目录的 `../../enqueue_experiment.py` 提交启动块一次。工具支持 `--port` 指定控制台端口，默认 7862。将下面工具路径、任务名、工作目录和命令替换成实际值。元数据放在命令前，只有已接入下载交接的任务才添加 `# phase: download`。

```bash
python3 /absolute/console/repository/enqueue_experiment.py <<'EXPERIMENT'
# task: 实验名称
# cwd: /absolute/project/path
bash scripts/run_experiment.sh
EXPERIMENT
```

返回成功回执后报告任务名称和任务 ID（如有），结束交接。不要直接运行正式实验或轮询队列、进程、日志、GPU。控制台不可达、拒绝提交或结果未知时，报告工具结果。结果未知时不要自动重试，以免重复入队。
