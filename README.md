# Experiment Console

面向实验脚本的轻量任务控制台。使用 Python 标准库，运行于 Linux，通过 Bash 进程组
控制任务。默认网页端口为 7862。GPU 监控需要主机提供 nvidia-smi。

控制台提供串行实验队列、并行下载槽、暂停与取消、保存延期、日志回查、人工审阅、
5 秒资源曲线、阶段耗时与性能归档，以及 Windows 通知和夜间邮件兜底。

## 启动

需要 Python 3.10 或更高版本。

```bash
git clone git@github.com:louhc-tql/experiment_console.git
cd experiment_console
python3 task_console.py --cwd /absolute/project/path
```

浏览器打开 http://127.0.0.1:7862。服务绑定回环地址。远程使用时配置 SSH 本地转发，
将本机可用端口转发到实验机的 127.0.0.1:7862，浏览器使用该本机端口访问 localhost、127.0.0.1 或 [::1]。本机端口无需与服务端口一致；非回环 Host 仍被拒绝，请求令牌校验保持启用。控制台有权执行任意 Shell 命令，
仅向获授权的操作者开放该转发。

## 可自定义项目

将 config.example.json 复制为 console.local.json，填写配置后启动：

```bash
python3 task_console.py --config console.local.json
```

控制台启动配置如下。修改后重启对应副本。

| 项目 | JSON 配置键 | 命令行参数 | 默认值与作用 |
| --- | --- | --- | --- |
| 网页标题 | `title` | `--title` | `任务控制台`，用于浏览器标签、主页面及性能页 |
| 性能页标题 | `performance_title` | `--performance-title` | 默认 `性能监控 · {title}`，可独立设置性能页标题 |
| 监听端口 | `port` | `--port` | `7862`，监听本机回环地址 |
| 默认工作目录 | `cwd` | `--cwd` | 启动服务时的工作目录，可在提交单个任务时覆盖 |
| 数据目录 | `state_dir` | `--state-dir` | `~/.local/share/experiment-console`，保存队列、历史、设置和任务产物 |
| 兜底邮件收件人 | `email_to` | `--email-to` | 空，配置后可接收通知失败时的夜间结果邮件 |
| SMTP 配置路径 | `smtp_config` | — | `~/.config/experiment-console/smtp.json`，保存发件账户与授权码 |
| 通知接收地址 | `notify_url` | — | `http://127.0.0.1:48765/notify`，向 Windows 接收端发送通知 |
| 关机命令 | `shutdown_command` | `--shutdown-command` | 空，配置后可用于满足条件时的自动关机 |

命令行参数优先于配置文件。下列环境变量也可用于部署：

| 环境变量 | 用途与优先级 |
| --- | --- |
| `EXPERIMENT_CONSOLE_CONFIG` | 指定配置文件路径，显式 `--config` 优先 |
| `EXPERIMENT_EMAIL_TO` | 设置兜底收件人，优先于 JSON 的 `email_to`，低于 `--email-to` |
| `EXPERIMENT_SMTP_CONFIG` | 设置 SMTP 配置路径，优先于 JSON 的 `smtp_config` |
| `EXPERIMENT_NOTIFY_URL` | 设置通知接收地址，优先于 JSON 的 `notify_url` |
| `EXPERIMENT_NOTIFY_TOKEN` | 设置通知鉴权令牌，发送端与 Windows 接收端需配置同值，默认不启用令牌校验 |

SMTP 配置文件包含 `sender` 和 `authorization_code`，格式见 smtp.example.json。
通知工具单独运行时可用 `--url` 覆盖接收地址。控制台调用通知工具时使用上述配置。

网页右上角的「设置」可编辑控制台标题、远程通知名称、自动关机开关及命令，以及 Agent ACK 后清除 Windows 通知的开关。点「保存」后立即生效，并写入启动时指定的 JSON 配置文件。未指定配置文件时，写入状态目录下的 `settings.json`，下次启动自动加载。自动关机默认关闭，ACK 清除默认开启。关闭清除期间会保留待清除状态，重新启用后可继续尝试。
`shutdown_command` 为空时不执行关机，可设置为 `sh /absolute/path/stop.sh`。
命令按 Shell 引号规则拆成参数直接执行，管道或重定向写入部署脚本。
关机触发条件见「通知与邮件」。

配套工具还支持以下选项：

| 工具 | 自定义选项 |
| --- | --- |
| `enqueue_experiment.py` | `--port` 指定目标副本，默认 7862；`--pause-on-failure` 为新任务开启失败后暂停 |
| `windows_notification_listener.py` | `--port` 指定接收端口，默认 48765；`--console-only` 仅打印通知以便测试 |

同时运行两个副本时，分别配置标题、端口和独立数据目录：

```bash
python3 task_console.py --title "训练控制台" --port 7862 --state-dir /absolute/data/training
python3 task_console.py --title "评估控制台" --port 7863 --state-dir /absolute/data/evaluation
```

## tmux 与 VS Code 终端

安装脚本会在缺少 tmux 时通过 apt-get 安装，并将远程 VS Code 的默认终端
设为指定标题的 tmux 配置。需要 Python 3；安装软件时需要 root 或 sudo。
其他发行版可预先安装 tmux 后运行脚本。

```bash
bash setup_tmux_vscode.sh --title "训练终端" --session training
```

`--title` 同时设置配置名称和终端标签标题，默认 tmux。
`--session` 指定持久化会话名，省略时从标题生成，不同标题使用不同会话。
新终端会创建或接入该会话。tmux 中启动交互式登录 Bash，
脚本检查登录初始化文件，确保加载 ~/.bashrc。

默认修改 ~/.vscode-server/data/Machine/settings.json；
设置 VSCODE_AGENT_FOLDER 时使用其 data/Machine/settings.json。
可通过 `--settings /path/to/settings.json` 指定其他文件，例如本地 Linux VS Code 设置。
脚本保留其他设置项，在首次变更前备份原文件；JSONC 注释会随重新序列化移除。
已有同名终端配置会被更新。打开新的 VS Code 终端后生效。

## 提交任务

在网页读取剪贴板或粘贴以下启动块，读取剪贴板只填表。Ctrl+Enter 提交，Enter 换行。

```bash
# task: 实验名称
# cwd: /absolute/project/path
bash scripts/run_experiment.sh
```

脚本内部重定向 stderr 时，可在命令前增加 `# stderr: /absolute/path/stderr.log`。
普通 stderr 由控制台捕获。网页查看及复制最多读取末尾 4 KiB，过滤 tqdm 进度条，
服务终端和原始日志保留完整输出。

直接入队可将同样的启动块通过标准输入交给
`python3 enqueue_experiment.py`，支持 --port 和 --pause-on-failure。
工具返回成功回执与任务 ID 后退出。普通任务默认订阅成功时，回执附带可直接执行的 `wait_command`，首轮等待 30 秒，可修改 `--wait` 延长或缩短。维护任务成功后可能自动清理，因此其回执不提供等待命令。提交结果未知时先人工核对，避免重复入队。

主队列按顺序执行。暂停后续执行时当前任务继续，下载槽继续处理下载。
运行中任务可暂停、恢复或终止。进程组终止宽限期为 5 秒。
历史状态包括失败、已保存·待恢复、已完成、已审阅和已取消。
已完成任务保存人工审阅意见后标记已审阅。失败和取消可复制入队，
保存延期任务恢复时沿用任务 ID，并从历史移回队列。

## 实验脚本接入

脚本可以直接执行本仓库的 task_console_hook.py，或者使用其环境变量文件协议。
保持脚本与控制台启动的原进程组一致，下载交接调用需同步执行。

### 下载阶段

启动块元数据之后加入独立注释行 `# phase: download`，原命令进入下载槽。
下载完成后，脚本调用以下命令：

```bash
python3 /absolute/console/repository/task_console_hook.py download-ready
```

该调用通知控制台后暂停原进程组。控制台确认暂停，将原任务插到主队列首位。
轮到该任务时恢复同一进程组，调用返回，脚本继续实验。下载失败以非零码退出。

需要跨控制台重启续跑时，使用 `download-ready --resume-command '下载后入口命令'`。
恢复入口必须独立加载磁盘状态；旧脚本在等待进程丢失后保留为“已保存·待恢复”，需显式重启原入口。
详见[下载交接与重启](docs/download-handoff.md)。

### 保存并延期

实验脚本运行时注册保存能力，随后控制台显示「保存并延期」按钮：

```bash
python3 /absolute/console/repository/task_console_hook.py save-capability "优化器更新完成后保存"
```

脚本在安全点检查 TASK_CONSOLE_SAVE_REQUEST 指向的文件。请求出现后保存 checkpoint，
回报续跑命令，并以 0 退出：

```bash
python3 /absolute/console/repository/task_console_hook.py saved 'bash train.sh --resume /path/checkpoint'
exit 0
```

保存失败可调用 `save-failed "原因"` 并退出。成功后任务进入已保存·待恢复状态，
等待人工恢复入队。TASK_CONSOLE_TASK_ID 在恢复后保持不变。

## 通知与邮件

send_notification.py 使用 EXPERIMENT_NOTIFY_URL，默认向
http://127.0.0.1:48765/notify POST title、message 和 status。
EXPERIMENT_NOTIFY_TOKEN 可设置 X-Notify-Token 头。

Windows 端运行 windows_notification_listener.py，使用系统 PowerShell，
它只监听 Windows 回环地址。使用 SSH 反向转发将实验机 48765 连接至 Windows 接收端。
接收端支持 /health、提醒式 Toast 和点击聚焦 VS Code。

send_email.py 使用 QQ SMTP SSL 465。将 smtp.example.json 复制到
~/.config/experiment-console/smtp.json，填写 QQ 发件账户与授权码并设置权限为 600。
也可通过 EXPERIMENT_SMTP_CONFIG 或控制台配置的 smtp_config 指定其路径。
使用 `python3 send_email.py recipient@example.com '主题' '正文'` 发信。
正文为 - 时读取标准输入。

实验完成、失败和取消均尝试推送通知。机器本地时间在 09:20–18:30 之外且通知失败时，
向 email_to 发送结果与剩余任务数。此时若自动关机已开启、已配置关机命令、
下载槽无活动，且主队列为空或因本次失败暂停，则在邮件投递尝试后执行关机。
本机 SMTP 配置、令牌和平台关机密钥由部署侧维护。

## 数据与监控

state.json 原子保存队列、历史、设置、审阅意见和阶段统计。
runs/<run_id>/ 保存 stdout、stderr、网页过滤日志、性能采样和脚本交互文件。
原始采样为 performance.jsonl，阶段统计包含样本数、均值与峰值。
资源统计反映整机和整卡负载。短阶段可能没有样本。

/performance 每 5 秒更新，后端内存保留约 60 分钟采样。
两张图悬浮时选取同一采样点。服务重启后采样窗口清空。
历史中的阶段耗时和性能摘要随状态保存。
单个数据目录仅允许运行一个服务。异常重启后，旧活动任务标记取消并提示核实，
主队列需手动继续。

## 空闲时运行的可让出任务

网页勾选“空闲时运行”，或用`enqueue_experiment.py --background`提交实现保存/续跑协议的任务。普通主槽任务到来时自动请求保存，待资源释放后执行普通任务，队列清空后自动续跑。手动保存则保持停止；保存失败不会自动重试。调度仅分普通/空闲两类，不依赖具体服务，下载槽独立。详细契约、状态持久化、升级说明及CPU测试见[空闲任务说明](docs/background-tasks.md)。

### 等待队列顺序

普通任务、空闲任务和待下载任务各自支持置顶、上移、下移、置底。只调整等待顺序，不打断当前任务或改变普通任务优先规则。后端使用原`/api/action`的`queue_move`操作，并持久化结果；旧服务进程需在任务完成/保存后重启加载新接口。排队任务也可单独暂停、入队即暂停或定时恢复。详见[队列排序与暂停](docs/queue-order.md)。

### 维护任务保留策略

通过网页勾选或CLI的`--maintenance`显式标记维护任务。最终正常完成后不保留控制台历史、运行日志及性能文件；异常、取消或保存待续跑时保留。只清理控制台自身记录，不删除实验结果或服务数据。标记随续跑和下载交接传递；旧服务需安全重启加载。详见[维护任务说明](docs/maintenance-tasks.md)。

### 多台远端与多个 VS Code 窗口

为每个远端的控制台配置不同的 `notify_source`，例如 `gpu-a`、`gpu-b`。未配置时使用主机名和控制台端口。Windows 端可用 `--routes` 指定 JSON 文件，把远端身份映射到实际 VS Code 窗口标题中唯一的文字片段：

```json
{
  "gpu-a": "workspace-a [SSH: gpu-a]",
  "gpu-b": "workspace-b [SSH: gpu-b]"
}
```

```powershell
python windows_notification_listener.py --routes notification-routes.json
```

也可在远端配置 `notify_workspace`，直接发送可匹配的标题片段。Windows 本地映射优先；点击通知时仅聚焦唯一匹配的已打开窗口。未指定目标时，仅在有一个 VS Code 窗口时聚焦。部署 Windows 接收端时保留同目录的 `notification_routing.py`，并重启接收器以重新注册点击协议。两个远端可以各用自己的 SSH 反向转发，共用 Windows 监听端口。环境变量 `EXPERIMENT_NOTIFY_SOURCE` 和 `EXPERIMENT_NOTIFY_WORKSPACE` 可覆盖远端配置。

### 取消等待任务

等待队列每项右侧的 × 可将普通、空闲和待下载任务移至“已取消”历史。下载完成后仍在等待调度的暂停进程会先终止，下载产物保留。空闲任务原有“保持停止”操作仍用于保存后手动续跑。接口为 `POST /api/action` 的 `queue_cancel`，参数为任务 `id`。后端更新后需重启以启用。

## 主队列条件恢复

暂停主队列后，可在队列顶端选择手动恢复、定时恢复、GPU 空闲或可用显存条件。网页与 Agent 工具共用同一套暂停实例和调度机制。详见[主队列条件恢复](docs/queue-resume.md)。

## Agent 集成

| 功能 | 启用方式 |
| --- | --- |
| Codex 技能（可选） | 运行 `install_skills.py`，提供实验交接和入队流程 |
| 任务通知订阅（可选） | 入队工具默认登记订阅，可用 `--no-subscribe` 关闭。配置 Codex 钩子后可自动补读，也可用客户端手动等待 |

### 实验编号预留 API

多个会话可在准备目录之前向同一个控制台领号。接口使用与入队相同的 `X-Console-Token`。

- `POST /api/experiment-numbers/reserve` 接收可选的整数 `minimum`，返回 `number` 和 `reservation_token`。首次使用时，调用方可以用 `minimum` 避开控制台之外已有的报告编号。也可传入 `number` 显式预留带小写字母后缀的变体，例如 `v365a`。变体与基础编号分别占用，自动领号会跳过变体的数字部分。
- `POST /api/experiment-numbers/verify` 接收 `number` 和 `reservation_token`，返回对应的 `number` 和已绑定的 `task_id`。尚未提交时 `task_id` 为 `null`。
- 通过 `/api/action` 提交预留编号时，任务名以该编号开头（例如 `v42 · 实验目的`），并在提交体中附上 `reservation_token`。每项预留只能绑定一次。未经预留的旧提交方式仍可使用。

控制台依据现有任务标题和已预留编号分配下一个编号。预留保存在控制台状态中，重启后有效，废弃编号不回收。编号服务与控制台共进程，需要重启以加载。随仓库安装的 Agent 技能提供领号流程。入队客户端通过 `--reservation-token` 传递领号凭证，并在旧版控制台上拒绝提交带凭证的任务。

### Codex CLI 部署速查

在实验主机上部署控制台。在已有安装上更新代码后，等活动任务结束，再使用原配置重启控制台以加载事件接口。保留原来的端口和状态目录。以下示例使用控制台默认端口 7862。使用自定义端口或 SSH 转发时，将客户端命令中的端口统一替换为客户端实际连接的端口。

1. 按上面的启动步骤启动控制台，或确认已有控制台可访问。
2. 在 Codex CLI 所在主机、以运行 Codex 的用户安装所需功能。若 Codex 与控制台不在同一台主机，先按启动章节配置端口转发，并在 Codex 主机保留工具检出。

   ```bash
   # 可选：启用 Codex 自动补读
   python3 configure_codex_notifications.py --port 7862
   ```

   配置脚本在 Codex 的 `hooks.json` 中安装恢复和新消息钩子。重复执行会更新这两个条目，保留其他钩子。若 CLI 提示钩子尚未受信任，在 `/hooks` 中检查并信任这两个条目。重新启动 CLI 或恢复一个会话以加载配置。
3. 如启用了通知订阅，从 Codex 会话提交一个验证任务。通常入队工具自动读取 `CODEX_THREAD_ID`。如果当前执行环境没有传递该变量，显式传入和恢复钩子 `session_id` 一致的 `--session-id`。未指定会话时使用共享的手动订阅。

   ```bash
   printf '# task: Agent 通知连通检查\nprintf "ready\\n"\n' |
     python3 enqueue_experiment.py --port 7862
   python3 task_events.py --port 7862 --wait 30 TASK_ID
   ```

   将 `TASK_ID` 替换为入队回执里的 ID。确认返回完成事件后，先保留未确认状态，运行 `codex resume` 恢复同一会话，检查事件是否进入上下文。也可以在同一会话发送一条新消息，验证 UserPromptSubmit 补读。处理后用 `task_events.py --port 7862 TASK_ID --ack EVENT_ID` 确认。如入队使用了显式会话 ID，读取和确认也传相同的 `--session-id`。重复恢复时已确认的事件不会再出现。

遇到事件接口返回 404，检查对应端口的控制台是否已经加载新版。能读取事件但恢复时没有补读，检查端口、会话 ID 和钩子信任状态。钩子每次最多提供 20 条未确认事件，每条附有可直接执行的 `ack_command`。处理该事件后执行对应命令。剩余事件可以继续用客户端读取。

### Codex 技能

skills/ 中包含 experiment-console-handoff 和 queue-experiment。
前者生成网页启动块，后者仅在显式调用时通过工具脚本入队。
实验编号、history.md、评估和项目目录规则由项目自己的 AGENTS.md 指定。

```bash
python3 install_skills.py
```

默认在 ~/.agents/skills/ 创建指向本仓库完整技能目录的符号链接。
支持 --target 指定安装目录。遇到不同来源的现有技能时会停止，需先迁移原文件。
queue-experiment 的 agents/openai.yaml 保留仅手动触发策略。
保持仓库检出目录可用。技能未出现时可重启 Codex。

### 网页中的 Codex 来源会话

通过入队工具关联 Codex 会话 ID 后，任务标题下显示当前会话名称及桌面应用链接。队列、执行中和历史任务均支持，重试和续跑保留来源。控制台按任务携带的 ID 批量查询本机 Codex 状态数据库中的名称，只读访问，缓存 15 秒。数据库按 `CODEX_HOME` 定位，默认使用 `~/.codex`。当前实现依赖 Codex 本地数据库的会话名称字段。数据库不可用、会话不在本机或未命名时，页面仍提供「打开 Codex 会话」。浏览器需能调用本机 Codex Desktop 的 `codex://` 链接。

### 任务通知订阅（可选）

控制台把完成、失败和取消事件与任务历史一起持久化，之后仍按原流程发送 Windows 通知或兜底邮件。Agent 可以自行选择任务 ID、读取事件或等待，使用入队返回的 task_id：

```bash
python3 task_events.py --port 7862 --wait 30 TASK_ID
python3 task_events.py --port 7862 --after 123 TASK_ID
```

首次读取使用游标 0，可以补读已完成任务。客户端在处理完事件后保存返回的 cursor，恢复会话时传回该值。多个 ID 可以一起读取，但应为同一组订阅保存独立游标。等待超时返回空事件列表，不影响实验。每次最多返回 100 条。已持久化的事件在控制台重启后仍可读取，与远端通知的投递结果无关。

接口为 GET /api/task-events，接受重复的 task_id 参数、after 和 0–30 秒的 wait，要求 X-Console-Token。现有本地 CLI 可处理在线等待；Codex 恢复钩子可以调用同一客户端补读。

入队工具默认在本地按控制台端口和任务 ID 登记订阅。使用 `--no-subscribe` 可跳过登记，例如 `python3 enqueue_experiment.py --port 7862 --no-subscribe < launch-block.txt`。单任务读取默认沿用该订阅游标。处理完事件后，运行 `python3 task_events.py --port 7862 TASK_ID --ack CURSOR` 确认进度。登记失败会提示，但任务仍已入队，提交回执照常返回。

已有任务也可通过 `python3 task_events.py --port 7862 --subscribe TASK_ID` 登记到当前会话。重复登记保留已确认游标。若多个实验需要分别确认，按任务保存各自的事件 ID。

Agent 默认前三次各等 30 秒，任务稳定后改为 300 秒，后续可延至 900 秒。有必要时可自行指定较短的等待。客户端在长等待期间续接最长 30 秒的 HTTP 请求，只在收到事件、总等待超时或请求出错时返回。每个端口的令牌保存在当前用户的 `~/.cache/experiment-console/token-端口`（权限 600），供不同 CLI 和钩子进程复用。缓存缺失或控制台拒绝令牌时，通过 `/api/client` 获取新令牌。会话恢复或收到用户消息时，钩子补读尚未确认的终态事件；已停止的 agent 需等到下次恢复才会处理。核验产物、记录结果或失败原因后再确认。

入队客户端使用 `GET /api/state?view=client` 获取令牌及能力标记。新版控制台对此视图只返回固定大小的元数据。旧版控制台兼容该查询参数并返回完整状态，升级重启后即可减少传输。

通知客户端直接调用 `/api/task-events`。入队时缓存端口对应的令牌。缓存缺失或令牌被拒绝时，通知客户端通过 `/api/client` 取得令牌，全程无需读取 `/api/state`。冷缓存和令牌更新需要控制台加载新版接口。

#### Windows 通知操作

新版 Windows 接收端在通知中提供「切到 VS Code」。任务携带 Codex 会话 ID 时，还会显示「打开 Codex」。入队工具默认从 `CODEX_THREAD_ID` 获取目标，也可用 `--codex-thread-id THREAD_ID` 指定 Windows 桌面应用能打开的会话。此参数独立于 Agent 订阅使用的 `--session-id`。

更新控制台及 Windows 接收端后，分别重启两者。可在 Windows 接收端所在网络环境用 `send_notification.py --codex-thread-id THREAD_ID "操作验证" "请分别检查通知按钮"` 发送测试通知。Codex 按钮调用固定的 `codex://threads/<thread-id>` 链接。通过 SSH 打开的远端会话应在目标 Windows 客户端验证匹配。

Agent 确认事件后，控制台尝试通过同一 Windows 接收器清除关联的 Toast。首次确认即可安排清除，Windows 接收器从展示成功起至少保留通知 10 秒，提前收到的清除请求会由接收器立即确认并在本机延时执行，各会话的读取游标独立。清除失败会有限重试，最多六次。升级时需同时更新并重启控制台和 Windows 接收器，旧通知没有可清除的关联 ID。
