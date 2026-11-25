# GuLuNote Windows 安装与构建

本目录是 Windows 原生部署工程。完整设计见 [安装包方案](GuLuNote_Windows安装包方案.md)，实际进度见 [实施与验证记录](实施与验证记录.md)。设计中的要求不等于已经验收通过。

当前版本为 `0.2.0`，约 529 MiB，未签名，用于 Windows 11 Pro 24H2 x64 使用测试。旧版 Codex AppContainer 初始化阻断已按授权方案修复，真实账号 AI 和完整工作流已有实测。具体结果、尚未具备的测试条件及安装包哈希见 [实施与验证记录](实施与验证记录.md)。

## 安装和使用

1. 使用本地 NTFS 数据目录的 Windows 11 x64，双击 `GuLuNote-<version>-windows-x64-setup.exe`。
2. 安装完成后，通过桌面或开始菜单中的 GuLuNote 启动。服务就绪后自动打开本机网页。
3. 本机控制窗口/托盘提供备份、恢复、连接配置、诊断和退出；关闭浏览器不会停止后台服务。

程序固定安装到系统 Program Files 下的 GuLuNote 目录；安装需要管理员授权，日常使用支持普通用户。安装器同时配置仅服务本应用 AI 隔离的 SYSTEM 启动任务，卸载会清理。

无需手工安装 Python、Node.js、MySQL、Docker 或 WSL，无需编辑 `.env`。基础笔记、附件、检索和 PDF 在本机运行；AI 需要用户在设置中完成自己的账号授权或 API 配置。

数据位于 `%LOCALAPPDATA%\GuLuNote`，支持标准用户和中文用户名。为兼容 MySQL 的 Windows 路径处理，必要时自动使用受当前用户 ACL 保护的 NTFS 短路径或目录联接，数据仍保留在原用户目录。卸载默认保留数据。不要直接移动 MySQL 数据文件；在应用中完成完整备份及恢复。完整备份不包含浏览器未同步草稿、API 密钥或 Codex 授权。

局域网默认关闭。在本机网页“设置与数据 → 连接与访问”开启后，会自动使用部署电脑的局域网 IP 和实际 HTTP 端口。首次开启需要确认 Windows 系统授权，规则仅适用于本程序、实际端口及 LocalSubnet；已有有效授权会复用。其他设备连接同一局域网，直接打开显示的 `http://IP:端口`，无需证书或私钥配置。关闭开关会停止对外监听，本机入口继续可用；账号和备份管理仍仅限本机。换机安装后自动生成新机器地址，不沿用旧机器 IP。

## 构建

构建在隔离 Windows x64 环境中执行。依赖版本和下载校验值固定于 `dependencies.lock.json`；Python 业务依赖复用根目录 `requirements.lock`，新增 Windows 依赖与打包工具分别在本目录的两个 requirements 文件中。

可以使用已有 Git 检出，也可以在 Linux 主机导出指定提交，交给未安装 Git 的 Windows 构建机：

```bash
python3 packaging/windows/export-source.py --commit HEAD --output build/windows-source.zip
```

解压后的 `source-manifest.json` 包含提交号和逐文件校验值。`--working-tree` 只适合内部开发候选，会明确标记 dirty，不能晋级正式版本。

```powershell
.\packaging\windows\fetch-deps.ps1 -CachePath C:\GuLuBuildCache
.\packaging\windows\bootstrap-build.ps1 -CachePath C:\GuLuBuildCache
.\packaging\windows\build.ps1 -Version 0.2.0 -CachePath C:\GuLuBuildCache -Offline
```

首次缓存准备还需将前端 npm 的安装缓存放入 `<CachePath>\npm`。联网构建可省略 `-Offline`，由 npm 依照前端锁文件填充缓存。离线构建不允许缺项时退回联网下载。

构建产物：`dist/windows/<version>/candidate/`。候选包含安装文件、签名状态、源提交、依赖和文件清单；未签名文件会如实标记。核心组件不在目标机首次启动时下载。

## 验证和交付

```powershell
.\packaging\windows\acceptance.ps1 -InstallerPath <setup.exe> -Profile CleanOffline -EvidencePath C:\GuLuAcceptance
.\packaging\windows\release.ps1 -CandidatePath <candidate-directory> -AcceptanceReport <report.json>
```

自动验收脚本覆盖安装与启动冒烟，其报告明确保留完整矩阵中的未验证项。真实 AI 可用 `tests/live_ai.py` 验证，浏览器流程可用 `tests/browser_smoke.py` 验证，两者只操作独立测试知识库。手机、完整故障恢复及其他未具备条件仍需实际证据补齐。`release.ps1` 要求 21 项验收全部通过，并核对同一安装包、源码及依赖清单；不能把一个包的结果用于另一份重建产物。

交付使用测试的候选包应附实际验证记录。用户本次另要求将最终 `.exe` 复制一份到 `/home/gulu/study/`。

## 维护命令

```powershell
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" status --json
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" doctor --json
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" doctor --output D:\备份\diagnostics.zip
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" backup --output D:\备份\gulunote.zip
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" restore --input D:\备份\gulunote.zip
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" restore --input D:\备份\gulunote.zip --replace-existing
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" stop
```

恢复命令第一次不带确认参数时只预检。确认恢复前会生成当前知识库保护备份，维护期间自动停止业务服务并协调重启。遇到失败时保留 `%LOCALAPPDATA%\GuLuNote\runtime` 和日志，避免手工删除恢复标记。
