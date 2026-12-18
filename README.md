# Attention Agent

Windows 本地面板，用来回顾 Codex 和 Claude Code 的会话活动：哪些会话在运行、哪轮已经结束、注意力在会话之间怎么切换。运行已结束不代表用户已读。

仓库包含 Python 采集器、实时网页面板、测试和开发中的 Tauri 桌面悬浮窗。首次发布不包含个人历史记录或真实测试数据。

## Windows 快速开始

需要 Python 3.12 或更新版本。先安装并检查命令，不会注册自启或修改 Claude Code 配置：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\attn.exe --help
.\.venv\Scripts\python.exe -m pytest
```

要启用本机采集，再运行 `dev/安装.cmd`。它会在确认后添加 Claude Code hook、导入已有历史项目、开启自启并启动后台进程。`dev/状态视图.cmd` 打开面板；`dev/卸载.cmd` 停止进程、移除 hook 和自启，但会保留历史数据。也可用 `attn pause` 暂停监测。

## 本地数据与平台

采集会读取本机 Codex 和 Claude Code 的记录；数据库可能含项目路径、会话标题和用户消息文本。默认数据目录为 `%LOCALAPPDATA%\AttentionAgent`，Web API 仅监听 `127.0.0.1`。不要上传本地数据库、会话日志或 hook 配置。此版本以 Windows 为目标；云端副本供看代码和开发，不会替你采集 Windows 桌面的状态。

`island/` 是独立开发中的 Tauri 前端。进入该目录后，`npm ci` 和 `npm run build` 可构建网页资源；启动原生窗口还需 Rust 和 Tauri 的 Windows 构建环境。

源码已公开；当前没有附加开源许可证。
