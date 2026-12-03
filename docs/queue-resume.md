# 主队列条件恢复

点击「暂停后续执行」后，当前执行任务下方会出现恢复条件条目。点击条目展开配置。默认仅手动恢复，也可指定以下任一条件：

- **到达指定时间**。网页用浏览设备所在时区输入和显示。只能设置未来时间。
- **GPU 空闲**。目标 GPU 没有可检测到的计算进程，并连续满足指定时长。
- **GPU 可用显存**。目标 GPU 的可用显存达到阈值，并连续满足指定时长。即使仍有其他计算进程也可能恢复。

GPU 条件默认持续 15 秒。设为 0 时由第一份满足要求的有效采样触发。恢复只解除主队列的全局暂停。运行任务、下载槽、队列顺序和单任务暂停继续按原有规则处理。自动恢复是单次动作，条件随后失效时队列继续调度。「继续队列」会立即解除暂停并清除旧条件。任务失败导致的暂停始终从手动模式开始。

## Agent 工具

```bash
python3 queue_control.py --port 7862 status
python3 queue_control.py --port 7862 pause --mode gpu_idle --gpu 0 --duration 15
python3 queue_control.py --port 7862 update --mode gpu_memory --gpu 0 --minimum-mib 20480 --duration 15
python3 queue_control.py --port 7862 update --mode time --at '2027-01-01T08:00:00+08:00'
python3 queue_control.py --port 7862 update --mode manual
python3 queue_control.py --port 7862 resume
```

端口以实际部署为准。定时时间支持 ISO 8601，将示例时间替换为实际的未来时间。省略时区时使用执行命令的机器的系统时区。Agent 可在一次请求中暂停并指定条件，编辑现有暂停使用 `update`。设置成功后的入队、事件等待和按需诊断见 [Agent 操作指南](agent-guide.md#设置后的工作流)。

## HTTP 接口与持久化

以下请求需要 `X-Console-Token`，从 `GET /api/client` 获取。新版能力标记为 `queue_resume_supported`。

| 操作 | 请求 |
| --- | --- |
| 查询 | `GET /api/queue-resume` |
| 暂停并设条件 | `POST /api/action`，发送 `{"action":"queue_pause","value":true,"condition":{"mode":"gpu_idle","gpu":0,"duration":15}}` |
| 修改条件 | `POST /api/action`，发送 `{"action":"set_queue_resume","pause_id":"…","version":0,"condition":{"mode":"manual"}}` |
| 立即继续 | `POST /api/action`，发送 `{"action":"queue_pause","value":false}` |

查询返回 `paused`、`pause`、`progress` 和 `sample_available`。暂停记录含 `id`、`version`、`reason` 及 `condition`。条件模式为 `manual`、`time`（`at` 为 Unix 秒）、`gpu_idle` 或 `gpu_memory`（另需整数 `minimum_mib`）。GPU 模式共用 `gpu` 和 `duration`。已恢复的暂停实例及过期版本无法编辑。

暂停实例和条件与队列状态原子保存。重启后继续处理已到期的定时条件，GPU 累计从第一份有效采样重新开始。旧版暂停状态按手动模式处理，无效配置保守地保持暂停。通知通过现有 Windows 渠道及夜间邮件兜底发送，投递失败时队列保持已恢复状态。旧独立 GPU 监测记录保留在状态文件中，已停止评估。

## GPU 采样边界

判断和页面读数均来自约五秒一次的共用性能采样。恢复条件单独记录持续满足的时间。仅在活动条件为 GPU 空闲时额外查询计算进程，并用 GPU UUID 关联进程。无效查询、缺失设备、样本过期及采样间隔超过十秒会中断累计。计算进程查询的覆盖范围取决于 NVIDIA 驱动及进程可见性。该检查基于离散采样，其他用户可能在检查后立即启动新任务，控制台不提供独占锁。显存阈值模式下，其他进程可能在稍后申请更多显存。
