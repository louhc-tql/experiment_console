# Agent 操作指南

在控制台仓库根目录执行以下命令。先按 [README 的启动说明](../README.md#启动)确认服务可访问。示例使用默认端口 `7862`，自定义部署或 SSH 转发时，所有客户端命令使用同一个实际连接端口。若 Codex 运行在另一台主机，在 Codex 主机保留一份仓库检出并配置转发。

## 从场景选择操作

| 场景 | 优先使用 |
| --- | --- |
| 外部进程占用 GPU，已获授权的实验暂时无法启动 | [等待外部 GPU 进程释放](#等待外部-gpu-进程释放)。先查主队列状态，有权限时再设置 GPU 条件恢复。 |
| 今晚才允许启动一个实验 | 入队加 `--resume-at`，见[入队选项](#入队选项)。整条主队列都需延后时，才用[全局定时恢复](queue-resume.md#agent-工具)。 |
| 先下载数据、模型，或执行 CPU／I/O 预处理 | 用[下载槽和阶段交接](download-handoff.md)，准备阶段可与主槽并行。 |
| 现在下载，训练等通知或到指定时间再开始 | 下载启动块加 `--paused` 或 `--resume-at` 入队。约束只作用于[交接后的第二阶段](download-handoff.md)。 |
| 实验已入队，目标仍依赖结果 | 优先执行回执中的 `wait_command`，见[等待与确认](#等待与确认)。 |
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
python3 queue_control.py --port PORT status
python3 queue_control.py --port PORT pause --mode gpu_idle --gpu 0 --duration 15
```

最先考虑 `gpu_idle`，它等待目标 GPU 持续没有可检测到的计算进程。外部进程当前用显存较少，后续仍可能申请更多。仅在适合共享 GPU 且明确接受这种条件时选 `gpu_memory`。端口、GPU 编号和持续时间按实际环境替换。

获准启动的实验可以提前入队，由控制台在条件满足时解除本次全局暂停。使用现有条件恢复即可省去显存轮询脚本、占下载槽的探针任务和重复调用 `nvidia-smi`。全局设置影响所有等待主槽的任务。条件只触发一次，也无法提供 GPU 独占保证。必要的单次资源检查与异常诊断仍可进行。详见[队列条件恢复](queue-resume.md)。

## 安装与配置

```bash
python3 install_skills.py
python3 configure_codex_notifications.py --port 7862
```

技能和通知钩子均可按需启用。安装脚本默认在 `~/.agents/skills/` 创建链接，可用 `--target` 修改位置。遇到同名但来源不同的技能时，安装会停止。保持仓库检出目录可用。通知脚本幂等地配置会话恢复和新消息钩子，保留其他钩子。若 Codex 提示需信任，在 `/hooks` 检查并信任对应条目，再重启 CLI 或恢复会话。更新已有控制台时，待活动任务结束后使用原配置重启，保留端口和状态目录。

## 领号与入队

1. 先读目标项目的 `AGENTS.md`，确认实际入口、编号、结果目录和历史记录规则。
2. 用 [experiment-console-handoff](../skills/experiment-console-handoff/SKILL.md) 准备启动块。用户显式调用 [queue-experiment](../skills/queue-experiment/SKILL.md) 时，按该技能提交。项目使用集中编号时，先领号再建目录。
3. 已获授权时，通过控制台提交启动块一次，记录回执中的 `task_id`。提交结果未知时先核对队列，避免重复提交。

```bash
python3 enqueue_experiment.py --port 7862 < launch-block.txt
```

集中领号时，从仓库根目录运行以下命令，替换实际端口和项目要求的下界：

```bash
python3 -c 'import json,sys; from task_events import console_event_request; print(json.dumps(console_event_request(int(sys.argv[1]), "/api/experiment-numbers/reserve", 5, sys.argv[2].encode())))' 7862 '{"minimum":42}'
```

显式预留后缀编号时将请求体改为 `{"number":"v42a"}`。用回执中的 `number` 创建目录并命名任务，提交时在 `< launch-block.txt` 前加 `--reservation-token TOKEN`。首用下界按项目文档及已有报告确定。并行会话统一使用同一控制台领号，保留回执。领号响应完全丢失时缺少核验凭证，先检查本会话是否已保存回执，检查目标目录是否存在，再按项目规则决定是否另领。

最小启动块：

```bash
# task: v42 · 实验目的或关键对照
# cwd: /absolute/project/path
bash scripts/run_experiment.sh
```

`# cwd:` 写实验项目的实际目录；若脚本自行重定向 stderr，可在命令之前加 `# stderr: /absolute/path/stderr.log`。没有编号约定时采用描述性标题。任务名、编号、结果目录和回执 ID 按项目要求关联。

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

入队工具默认登记通知订阅，并在适用时返回 `wait_command`。可用 `--no-subscribe` 跳过订阅。任务已入队但订阅登记失败时，可单独补登记。维护任务成功后会自动清理控制台记录，且没有成功终态事件。如需确认成功，核对任务本身的产物或约定的完成标记。

```bash
python3 task_events.py --port 7862 --subscribe TASK_ID
python3 task_events.py --port 7862 --wait 30 TASK_ID
python3 task_events.py --port 7862 --ack EVENT_ID TASK_ID
```

优先使用回执中的等待命令。默认前三次各等 30 秒，任务稳定后可改为 300 秒，再延长至 900 秒。超时返回空事件列表，任务继续执行。完成、失败和取消事件持久化，可在控制台重启或 Windows 通知投递失败后补读。核验产物并记录结果后，再确认对应的 `event_id`。显式读取历史事件时可用 `--after CURSOR`。

入队工具通常从本进程的 `CODEX_THREAD_ID` 同时获取来源会话和订阅命名空间。若子代理执行环境提供其独立会话 ID，可由该会话独立等待和确认；若环境继承父会话 ID，则使用的是父会话的命名空间。来源链接可用 `--codex-thread-id` 指定，订阅命名空间由 `--session-id` 决定，两者独立。

CLI 默认用 `CODEX_THREAD_ID` 隔离订阅。若环境未提供该变量且需要会话级补读，从调用方取得实际会话 ID，提交、等待和确认时均附加 `--session-id SESSION_ID`。无法取得 ID 时可使用默认的共享手动订阅。启用钩子后，恢复同一会话或收到新消息时会补读未确认事件，每条附有 `ack_command`。钩子未补读时检查端口、会话 ID 和信任状态。接口返回 404 时检查目标控制台是否已重启并加载对应版本。

## 排障

- 无法连接时先确认目标端口、转发和控制台状态。提交结果未知时，在网页的等待队列、执行中及历史中按任务名和工作目录核实。持有领号凭证时也可用下方 verify 接口核对绑定的任务 ID。
- 入队后始终等待时，先看全局暂停、单任务暂停、槽位和下载交接状态。日志用于排查具体异常。空事件仅表示本次等待超时。
- 事件查询可用但钩子未补读时，核对会话 ID、端口及钩子信任状态。使用 [Windows 通知说明](../README.md#codex-来源会话与桌面通知)排查桌面投递或跳转。

## API 速查

获取 `GET /api/client` 返回的令牌，作为下列请求的 `X-Console-Token`。常规操作优先使用上面的 CLI。

| 操作 | 接口 |
| --- | --- |
| 实验领号 | `POST /api/experiment-numbers/reserve`。传可选整数 `minimum`，或传 `number` 预留指定后缀编号。返回 `number` 和 `reservation_token`。 |
| 核对领号或提交 | `POST /api/experiment-numbers/verify`。传 `number` 和 `reservation_token`，返回已绑定的 `task_id`，未提交时为 `null`。 |
| 提交 | `POST /api/action`。使用预留编号时，任务标题以该编号开头，提交体附上 `reservation_token`。每项预留只能绑定一次。 |
| 读取事件 | `GET /api/task-events`。接受重复的 `task_id` 参数、`after` 游标和 0–30 秒的 `wait`。客户端可通过接续请求实现更长等待。 |
| 主队列控制 | 见[队列条件恢复 API](queue-resume.md#http-接口与持久化)。 |
