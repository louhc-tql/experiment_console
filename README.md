# Experiment Console

面向实验脚本的轻量任务控制台。使用 Python 标准库，运行于 Linux，通过 Bash 进程组
控制任务。默认网页端口为 7862。GPU 监控需要主机提供 nvidia-smi。

控制台提供串行实验队列、并行下载槽、暂停与取消、保存延期、日志回查、人工审阅、
5 秒资源曲线、阶段耗时与性能归档，以及 Windows 通知和夜间邮件兜底。

日常 Agent 操作从 [Agent 操作指南](docs/agent-guide.md) 开始。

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
| `reserve_experiment.py` | `--root DIR` 领号并创建同名目录，保存领号凭证 |
| `enqueue_experiment.py` | `--experiment-dir DIR` 从文件入队并保存回执，也支持原标准输入入口 |
| `task_events.py` | `--experiment-dir DIR` 按回执查任务状态、等待并保存终态、显式确认 |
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

编号实验可用以下命令在本机领号和建档。假设返回目录为 `/home/wqh/report/v42`，写入标题从该编号开始的 `launch.sh` 后，再执行入队和等待命令。

```bash
python3 reserve_experiment.py --minimum 42 --root /home/wqh/report
python3 enqueue_experiment.py --experiment-dir /home/wqh/report/v42
python3 task_events.py --experiment-dir /home/wqh/report/v42 --wait 30 --expect-status completed
python3 task_events.py --experiment-dir /home/wqh/report/v42 --ack-saved
```

先核验已收到的终态及产物，再运行最后一条确认命令。自定义文件名、无编号任务和原标准输入入口见 [Agent 操作指南](docs/agent-guide.md#领号与入队)。

主队列按顺序执行。暂停后续执行时当前任务继续，下载槽继续处理下载。
运行中任务可暂停、恢复或终止。进程组终止宽限期为 5 秒。
历史状态包括失败、已保存·待恢复、已完成、已审阅和已取消。
已完成任务保存人工审阅意见后标记已审阅。失败和取消可复制入队，
保存延期任务恢复时沿用任务 ID，并从历史移回队列。

## 实验脚本接入

- [下载阶段与主槽交接](docs/download-handoff.md)
- [保存并延期和空闲任务让出](docs/background-tasks.md#保存协议)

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
主机图显示 CPU 利用率和 CPU、I/O、内存三条 PSI 压力曲线。PSI 使用相邻采样间 `some total` 的增量除以实际采样时长，表示至少一个任务因该资源停顿的时间比例。缺少内核指标或连续样本时留空。各曲线均为整机指标。
首页顶部的 PSI 组显示三项最近采样读数，颜色与性能图对应，缺失值用「—」标记。
空闲任务的运行区间和事件标记使用更浅的着色，事件列表标注「空闲任务」。
两张图悬浮时选取同一采样点，并高亮右侧对应的任务事件。右侧按时间倒序显示最近一小时的开始和终态事件，同一次运行的事件用虚线连接。服务重启后资源采样窗口清空。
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

### 搜索已退出任务

在主页面「已退出任务」标题行使用搜索框，支持任务名称、人工评注、执行命令、工作目录、任务 ID、Codex 会话 ID 和可用的会话名称，以及已保存的退出详情。关键词以空白分隔，每个词都须匹配，允许分布在不同字段。英文忽略大小写，结果沿用历史顺序。可缩小到名称或人工评注，也可按实际任务状态筛选。

搜索时「全选当前结果」只选择可见的匹配任务。删除仍须确认，并按明确的任务 ID 提交。旧服务需在安全重启加载新版后使用搜索。

### 取消等待任务

等待队列每项右侧的 × 可将普通、空闲和待下载任务移至“已取消”历史。下载完成后仍在等待调度的暂停进程会先终止，下载产物保留。空闲等待任务可单独暂停或设置恢复时间。接口为 `POST /api/action` 的 `queue_cancel`，参数为任务 `id`。后端更新后需重启以启用。

## 主队列条件恢复

暂停主队列后，可在队列顶端选择手动恢复、定时恢复、GPU 空闲或可用显存条件。网页与 Agent 工具共用同一套暂停实例和调度机制。详见[主队列条件恢复](docs/queue-resume.md)。

## Agent 集成

部署 Codex 技能和可选通知钩子、提交实验、等待结果及操作队列，请从 [Agent 操作指南](docs/agent-guide.md) 开始。

## Codex 来源会话与桌面通知

通过入队工具关联 Codex 会话 ID 后，任务标题下显示当前会话名称及桌面应用链接。队列、执行中和历史任务均支持，重试和续跑保留来源。控制台按任务携带的 ID 批量查询本机 Codex 状态数据库中的名称，只读访问，缓存 15 秒。数据库按 `CODEX_HOME` 定位，默认使用 `~/.codex`。当前实现依赖 Codex 本地数据库的会话名称字段。数据库不可用、会话不在本机或未命名时，页面仍提供「打开 Codex 会话」。浏览器需能调用本机 Codex Desktop 的 `codex://` 链接。

### Windows 通知操作

新版 Windows 接收端在通知中提供「切到 VS Code」。任务携带 Codex 会话 ID 时，还会显示「打开 Codex」。入队工具优先从 `CODEX_SESSION_ID` 获取外层会话作为网页和通知的跳转目标，缺失或无效时使用 `CODEX_THREAD_ID`。也可用 `--codex-thread-id THREAD_ID` 显式覆盖目标。此参数独立于 Agent 订阅使用的 `--session-id`。

更新控制台及 Windows 接收端后，分别重启两者。可在 Windows 接收端所在网络环境用 `send_notification.py --codex-thread-id THREAD_ID "操作验证" "请分别检查通知按钮"` 发送测试通知。Codex 按钮调用固定的 `codex://threads/<thread-id>` 链接。通过 SSH 打开的远端会话应在目标 Windows 客户端验证匹配。

Agent 确认事件后，控制台尝试通过同一 Windows 接收器清除关联的 Toast。首次确认即可安排清除，Windows 接收器从展示成功起至少保留通知 10 秒，提前收到的清除请求会由接收器立即确认并在本机延时执行，各会话的读取游标独立。清除失败会有限重试，最多六次。升级时需同时更新并重启控制台和 Windows 接收器，旧通知没有可清除的关联 ID。
