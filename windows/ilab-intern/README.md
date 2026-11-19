# ilab / intern Windows 通知接收器

在 Windows 解压后，确认已安装 Python 3.10+ 和 winotify（`py -3 -m pip install winotify`），关闭占用 48765 端口的旧接收器，然后双击 `start-notification-listener.cmd`。

在两个远端分别设置 `notify_source` 为 `ilab` 和 `intern`。两端沿用各自的 SSH 反向转发，指向 Windows 的 127.0.0.1:48765。如果启用了通知令牌，Windows 和两端发送器须沿用相同配置。

点击通知会聚焦已打开的同名 VS Code 工作区。使用 VS Code 默认窗口标题，或确保标题最后一段工作区名仍为 ilab / intern。支持默认的 [SSH: 主机] 后缀。找不到唯一目标时不会切换窗口。
