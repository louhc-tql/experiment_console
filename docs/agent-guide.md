# Agent 操作指南

在控制台仓库根目录执行以下命令。先按 [README 的启动说明](../README.md#启动)确认服务可访问。领号、入队、队列控制与任务事件命令通常省略 `--port`，无需先查询控制台端口。已有领号凭证或入队回执时沿用其中记录的端口。其余场景读取 `--config FILE` 或 `EXPERIMENT_CONSOLE_CONFIG` 指定的 JSON 配置的 `port`，缺省为 `7862`。仅在主动选择其他实例或 SSH 转发端口时传 `--port`。显式端口与凭证或回执冲突时，工具会在请求前报错。若 Codex 运行在另一台主机，在 Codex 主机保留一份仓库检出并配置转发。

## 从场景选择操作

| 场景 | 优先使用 |
| --- | --- |
| 外部进程占用 GPU，已获授权的实验暂时无法启动 | [等待外部 GPU 进程释放](#等待外部-gpu-进程释放)。先查主队列状态，有权限时再设置 GPU 条件恢复。 |
| 今晚才允许启动一个实验 | 入队加 `--resume-at`，见[入队选项](#入队选项)。整条主队列都需延后时，才用[全局定时恢复](queue-resume.md#agent-工具)。 |
| 先下载数据、模型，或执行 CPU／I/O 预处理 | 用[下载槽和阶段交接](download-handoff.md)，准备阶段可与主槽并行。 |
| 现在下载，训练等通知或到指定时间再开始 | 下载启动块加 `--paused` 或 `--resume-at` 入队。约束只作用于[交接后的第二阶段](download-handoff.md)。 |
| 实验已入队，目标仍依赖结果 | 用 `task_events.py --experiment-dir DIR --wait 30`，见[等待与确认](#等待与确认)。 |
| 继续跟进先前会话提交的实验 | 用原任务 ID 和订阅会话补读持久化事件。可登记到当前会话，核验结果后再 ACK。见[等待与确认](#等待与确认)。 |
| 多个 Agent 同时准备带编号的实验 | [先在同一控制台领号再建目录](#领号与入队)，保留凭证用于提交。 |
| 利用普通实验之间的空档运行长期任务 | 使用 `--background`，先接入[保存与让出协议](background-tasks.md#保存协议)。 |
| 临时维护操作成功后无需保留控制台记录 | 使用 `--maintenance`，见[清理边界](maintenance-tasks.md#清理边界)和[结果核验](#等待与确认)。 |
| 入队请求超时或编排过程中断 | [先核对等待队列、执行中及历史](#排障)，再决定是否重试。 |
| 挂起、调整顺序或撤销已入队的实验 | 用[单任务队列操作](queue-order.md)，保留其他任务的调度。 |
| 当前实验需要释放槽位，稍后继续 | 用[保存并延期](background-tasks.md#保存协议)，由脚本在安全点保存并登记续跑入口。 |
| 首次访问、安装技能或配置事件补读 | 见[安装与配置](#安装与配置)。 |

## 等待外部 GPU 进程释放

先运行 `status` 查看是否已暂停、是否已有恢复条件。只有获准调整整个主队列的策略时，才在现有设置允许的情况下配置条件。若已有用户或其他 Agent 的暂停及恢复计划，应保留；需要改变时先与其确认。只需推迟一个实验时，可用 `--paused` 单独入队，资源合适后手动恢复该任务。GPU 条件目前只作用于全局主队列。

```bash
python3 queue_control.py status
python3 queue_control.py pause --mode gpu_idle --gpu 0 --duration 15
```

最先考虑 `gpu_idle`，它等待目标 GPU 持续没有可检测到的计算进程。外部进程当前用显存较少，后续仍可能申请更多。仅在适合共享 GPU 且明确接受这种条件时选 `gpu_memory`。端口、GPU 编号和持续时间按实际环境替换。

全局设置影响所有等待主槽的任务。条件满足后控制台只解除本次全局暂停，GPU 仍可能被其他进程使用。详见[队列条件恢复](queue-resume.md)。

### 设置后的工作流

1. **交给控制台等待资源。** 恢复条件设置成功后，由控制台采样、判断持续时间并自动恢复主队列。获准启动的实验可当即入队，无需先等 GPU 释放。
2. **用任务事件跟进结果。** 入队后，若当前目标仍依赖结果，直接按[等待与确认](#等待与确认)使用入队回执等待任务事件。一次等待超时只表示本轮未收到目标事件，应继续等待同一任务。不要把超时当作重新检查 GPU 的理由，也不要并行启动探针任务，或周期性调用 `nvidia-smi`、其他独立 GPU 查询或控制台状态接口来等待资源释放。
3. **有具体异常时再诊断。** 比如控制台报告采样不可用，或已知恢复条件满足但主队列仍未恢复，优先用 `python3 queue_control.py status` 读取控制台正在评估的条件、样本是否可用及满足时长。这是按需诊断入口。正常的资源预检、实验显存需求估算，以及为定位具体异常所需的独立检查仍可使用 `nvidia-smi`。

## 安装与配置

```bash
python3 install_skills.py
python3 configure_codex_notifications.py --port 7862
```

技能和通知钩子均可按需启用。安装脚本默认在 `~/.agents/skills/` 创建链接，可用 `--target` 修改位置。遇到同名但来源不同的技能时，安装会停止。保持仓库检出目录可用。通知脚本幂等地配置会话恢复和新消息钩子，保留其他钩子。若 Codex 提示需信任，在 `/hooks` 检查并信任对应条目，再重启 CLI 或恢复会话。更新已有控制台时，待活动任务结束后使用原配置重启，保留端口和状态目录。

## 领号与入队

先读目标项目的 `AGENTS.md`，核对实际端口、编号下界、入口和实验档案规则。以下示例在控制台仓库根目录运行，使用本机的 7862 和报告根目录。领号后使用返回的 `experiment_dir` 及 `number`。

```bash
python3 reserve_experiment.py --minimum 42 --root /home/wqh/report
```

控制台在多会话间统一分配编号。假设这次返回 `v42`，在实际返回的目录写入以下 `launch.sh`。

```bash
# task: v42 · 实验目的或关键对照
# cwd: /absolute/project/path
bash scripts/run_experiment.sh
```

获准执行后，用同一端口入队。

```bash
python3 enqueue_experiment.py --experiment-dir /home/wqh/report/v42
```

领号工具以实际预留编号新建目录，并写入仅当前用户可读写的 `reservation.json`。入队工具读该凭证和 `launch.sh`，核对标题开头的编号，将回执原子写入 `console-receipt.json`。控制台令牌和领号令牌均不会打印。固定后缀可用 `--number v42a`。已有目录可以用领号工具的 `--directory DIR`，或用 `--output FILE` 指定凭证。非标准布局使用入队工具的 `--file LAUNCH --reservation-file PROOF --receipt RECEIPT`。无需领号的任务可省略 `--reservation-file`，也可用 `python3 enqueue_experiment.py < launch-block.txt` 走原标准输入入口。

若编号与旧目录冲突，旧档保留，已领凭证的位置会随错误返回。若领号结果未知，工具保留本次请求标记，缺少凭证时控制台无法查明这次领号的归属。再次运行 `--root` 会发起新的领号请求。入队结果未知时，按原参数执行同一个文件入队命令，工具先核对已绑定任务并尝试补回执。绑定尚未确认时，工具保留待确认标记。已有匹配回执会直接返回。

`# cwd:` 写实验项目的实际目录。脚本自行重定向 stderr 时，可在命令之前加 `# stderr: /absolute/path/stderr.log`。按 [experiment-console-handoff](../skills/experiment-console-handoff/SKILL.md) 准备启动块和实验档案。用户显式调用 [queue-experiment](../skills/queue-experiment/SKILL.md) 时按该技能提交。

### 入队选项

| 入队选项 | 用法 |
| --- | --- |
| `--paused` | 暂停入队，等人工恢复。 |
| `--resume-at '2027-01-01T12:00:00+08:00'` | 暂停入队，到指定时刻恢复调度资格。省略偏移时使用执行 CLI 的系统时区。网页采用浏览器本地时区。 |
| `--background` | 仅用于已实现[保存与让出协议](background-tasks.md)的主槽任务。 |
| `--maintenance` | 仅显式标记[维护任务](maintenance-tasks.md)。成功后清理控制台运行记录。 |
| `--pause-on-failure` | 仅用户明确要求时传入，默认关闭。 |

到点仍须等待槽位及主队列放行。下载任务的上述单任务暂停只约束第二阶段，下载期间也可在网页修改第二阶段计划。使用下载槽前读[下载交接协议](download-handoff.md)。

## 等待与确认

以下命令从保存的回执读取控制台端口、任务 ID 和订阅会话。

```bash
python3 task_events.py --experiment-dir /home/wqh/report/v42 --wait 30 --expect-status completed
python3 task_events.py --experiment-dir /home/wqh/report/v42 --status
python3 task_events.py --experiment-dir /home/wqh/report/v42 --ack-saved
```

收到对应任务的终态后，等待命令把控制台事件写入 `console-event.json`。指定 `--expect-status completed` 时，退出码 0 表示完成，2 表示收到其他终态，3 表示本次没有收到终态。超时后继续等待同一回执。核验产物或失败原因并记录后，再运行确认命令。自定义路径用 `--receipt FILE --save FILE` 或 `--receipt FILE --ack-event FILE`。旧回执可直接作为 `--receipt` 的输入，CLI 只从以往的 `wait_command` 识别端口和订阅会话等元数据。

### 按需查询单任务

`--status` 已返回排队所需的调度上下文，无需拉取完整控制台状态。正常排队、槽位占用和等待恢复条件都是预期状态。已设置全局自动恢复条件时，由控制台负责等待资源。需要继续跟进结果时使用事件等待，单次超时后继续等待同一任务。按需检查和异常诊断才使用状态查询，避免周期性查询任务、全局队列或 GPU。

返回中 `location` 标识执行中、主队列、下载队列、历史或未找到，`slot` 为对应槽位。有排队记录时，`scheduling` 包含以下字段。

| 字段 | 含义 |
| --- | --- |
| `queue`、`position` | 普通、空闲或下载组，及从 1 起算的组内位置，包含组内单独暂停的任务。 |
| `tasks_ahead` | 普通任务统计在先且未单独暂停的普通任务。空闲任务另计所有未单独暂停的普通任务。下载任务统计前面所有下载任务，交接后按主队列规则计。全局暂停不改变此数。 |
| `slot_occupied` | 对应槽位是否占用。正在执行的任务单独通过此字段体现。 |
| `queue_held`、`queue_resume_at`、`hold_applies_to` | 单任务暂停、计划恢复时间（Unix 秒，未设置为 null）及适用阶段。下载队列的暂停在交接后生效。 |
| `main_paused`、`main_resume_condition` | 全局主队列暂停状态与生效条件。条件影响主槽，查询下载任务时也会返回供参考。 |
| `blockers` | 当前阻塞原因列表，例如 `task_held`、`main_paused`、`slot_occupied`、`tasks_ahead`。可同时出现多项。 |

入队默认登记通知订阅，可用 `--no-subscribe` 跳过。一旦入队，订阅失败可单独补登记。已有按任务 ID 操作的命令仍可直接使用。

```bash
python3 task_events.py --subscribe TASK_ID
python3 task_events.py --wait 30 TASK_ID
python3 task_events.py --ack EVENT_ID TASK_ID
```

完成、失败和取消事件持久化。控制台重启或 Windows 通知投递失败后可以补读，可用 `--after CURSOR` 显式读取对应位置之后的事件。维护任务成功后会自动清理控制台记录，需核对任务产物或约定的完成标记。

入队工具自动选择 Codex 网页及桌面跳转目标。子代理入队时，环境提供外层会话 ID 就链接到外层会话，事件订阅仍由提交线程独立维护。

CLI 默认用 `CODEX_THREAD_ID` 隔离订阅。若环境未提供该变量且需要会话级补读，从调用方取得实际会话 ID，提交、等待和确认时均附加 `--session-id SESSION_ID`。无法取得 ID 时可使用默认的共享手动订阅。启用钩子后，恢复同一会话或收到新消息时会补读未确认事件，每条附有 `ack_command`。钩子未补读时检查端口、会话 ID 和信任状态。接口返回 404 时检查目标控制台是否已重启并加载对应版本。

## 排障

- 无法连接时先确认目标端口、转发和控制台状态。提交结果未知时，在网页的等待队列、执行中及历史中按任务名和工作目录核实。持有领号凭证时也可用下方 verify 接口核对绑定的任务 ID。
- 有具体异常迹象时，先用[单任务状态](#按需查询单任务)核对排队和交接状态，再按需查日志。空事件仅表示本次等待超时。
- 事件查询可用但钩子未补读时，核对会话 ID、端口及钩子信任状态。使用 [Windows 通知说明](../README.md#codex-来源会话与桌面通知)排查桌面投递或跳转。

## API 速查

除单任务状态和历史搜索查询外，获取 `GET /api/client` 返回的令牌，作为下列请求的 `X-Console-Token`。常规操作优先使用上面的 CLI。

| 操作 | 接口 |
| --- | --- |
| 实验领号 | `POST /api/experiment-numbers/reserve`。传可选整数 `minimum`，或传 `number` 预留指定后缀编号。返回 `number` 和 `reservation_token`。 |
| 核对领号或提交 | `POST /api/experiment-numbers/verify`。传 `number` 和 `reservation_token`，返回已绑定的 `task_id`，未提交时为 `null`。 |
| 提交 | `POST /api/action`。使用预留编号时，任务标题以该编号开头，提交体附上 `reservation_token`。每项预留只能绑定一次。 |
| 单任务状态 | `GET /api/task-status?task_id=TASK_ID`。返回单个任务及其排队上下文，未找到时返回 `location: not_found`。 |
| 查找历史任务与人工评注 | `GET /api/history/search?q=ROI%20显存&scope=all&status=reviewed`。按空白分词、跨字段 AND 匹配已保存的历史；`scope` 可为 `all`、`name`、`note`，可省略状态筛选。返回任务 ID、命中字段和短摘要，无需拉取全部历史详情。 |
| 读取事件 | `GET /api/task-events`。接受重复的 `task_id` 参数、`after` 游标和 0–30 秒的 `wait`。客户端可通过接续请求实现更长等待。 |
| 主队列控制 | 见[队列条件恢复 API](queue-resume.md#http-接口与持久化)。 |
