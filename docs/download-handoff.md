# 下载交接与控制台重启

下载槽与主执行槽可以并行。带 `# phase: download` 的命令先进入下载槽；下载完成后同步调用 `task_console_hook.py download-ready`，整个原进程组暂停，等待主队列调度。正常交接仍恢复同一进程，不会重新执行下载命令。

## 提供重启后的恢复入口

暂停进程的执行位置不能跨控制台退出保存。需要跨重启续跑的脚本，应先将下载成果、清单及必要状态写入磁盘，再提供一个可以在新进程中独立运行的下载后入口：

```bash
# phase: download
python3 /absolute/project/download.py
python3 /absolute/console/task_console_hook.py download-ready \
  --resume-command 'python3 /absolute/project/experiment.py --from-downloaded'
python3 /absolute/project/experiment.py --from-downloaded
```

控制台正常运行时，hook 返回后执行最后一行；控制台在等待主队列时退出，则将恢复命令保存在任务记录中，下次启动时以原任务 ID 在主队列等待，不再进入下载槽。恢复命令使用原工作目录，须自行从文件加载所需状态，不能依赖原进程的变量或内存。推荐使用绝对路径，并校验下载成果。

重启后保持原有队列暂停策略；发现未正常结束的进程时，队列自动暂停，用户确认后恢复。任务已经进入实验阶段后中断，仍按普通实验的保存/恢复协议处理，本功能不会自动重跑实验。

## 兼容旧脚本

不带 `--resume-command` 的调用继续支持正常交接。若控制台退出导致等待进程丢失，任务保留为“已保存·待恢复”，而非“已取消”。页面会提供“重新进入下载入口（需脚本断点/去重）”按钮；它明确重新运行原命令并进入下载槽，不假定所有旧脚本都支持安全重跑。下载文件不会由控制台删除。

无效的恢复标记也按旧脚本处理，错误详情保存在 `handoff_resume_error` 字段。用户主动取消仍然取消；不会因重启而自动复活已取消任务。本次升级不改写既有历史取消记录。

`/api/state` 的 `download_resume_supported` 表示服务器已加载这套语义。更新代码后需安全重启控制台才能生效，不应为加载此功能打断正在执行的训练。
