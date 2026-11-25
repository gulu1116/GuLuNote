# GuLuNote Windows 安装与构建

本目录将 GuLuNote 0.4.1 打包为单个 Windows 安装文件：

**`GuLuNote-0.4.1-windows-x64-setup.exe`**

安装器包含应用、Python 运行环境、MySQL、PDF 渲染组件及 Codex。安装后由桌面快捷方式启动服务并打开浏览器，终端电脑无需 Python、Node.js、Docker 或 WSL。

## 安装和使用

1. 在 Windows 11 x64 电脑上双击安装包，按提示确认安装。
2. 从桌面或开始菜单启动 GuLuNote，等待首次初始化完成。
3. 浏览器打开后即可创建笔记；需要 AI 时，在“设置与数据 → AI 服务”登录自己的账号或添加 API 服务。

程序位于 `C:\Program Files\GuLuNote`，数据位于 `%LOCALAPPDATA%\GuLuNote`，使用本地 NTFS 磁盘。安装需要一次管理员授权，日常使用支持普通用户及中文用户名。关闭浏览器后服务继续运行，在托盘菜单选择“退出”即可停止。

升级前退出 GuLuNote，再运行新安装包。卸载保留个人知识库，重装后继续使用。完整备份和恢复可从网页设置进入本机窗口，换机后重新连接 AI 账号。

局域网访问在“连接与访问”中开启。地址自动使用当前电脑的 IP 和 HTTP 端口；首次按 Windows 提示确认网络授权后，其他同一局域网设备直接打开该地址。关闭开关会停止对外访问，本机仍可使用。

本轮安装环境和实际结果见 [实施与验证记录](实施与验证记录.md)。安装包的签名状态、SHA-256 和对应源码提交一并记录。

## 构建流程

构建在 Windows x64 环境中执行，使用 PowerShell、PyInstaller 和 Inno Setup。下面的命令在项目根目录执行。

### 1. 准备固定版本源码

使用一个已提交的源码版本。Linux 主机也可导出 ZIP，交给 Windows 构建机解压：

```bash
python3 packaging/windows/export-source.py --commit HEAD --output build/windows-source.zip
```

导出包中的 `source-manifest.json` 记录提交号及文件校验值，构建时会核对。

### 2. 下载依赖并准备工具

选一个缓存目录：

```powershell
$BuildCache = 'C:\GuLuBuildCache'
```

下载锁文件指定的数据库、浏览器、Codex 和工具安装文件：

```powershell
.\packaging\windows\fetch-deps.ps1 -CachePath $BuildCache
```

在缓存目录内准备 Python、Node.js 和 Inno Setup：

```powershell
.\packaging\windows\bootstrap-build.ps1 -CachePath $BuildCache
```

收集 Python 依赖，供后续构建使用：

```powershell
& "$BuildCache\tools\python\python.exe" -m pip download --dest "$BuildCache\wheelhouse" -r requirements.lock -r packaging/windows/requirements-windows.lock -r packaging/windows/requirements-build.lock
```

### 3. 生成安装包

首次构建可联网安装前端依赖：

```powershell
.\packaging\windows\build.ps1 -Version 0.4.1 -CachePath $BuildCache
```

已有完整 Python 和 npm 缓存时，加上 `-Offline` 即可离线构建。每次构建使用独立输出目录；重做同一版本时，先清理该版本上次生成的构建目录。

脚本依次完成源码与依赖校验、前端构建、运行组件收集、冻结程序测试和安装器编译。产物位于：

```text
dist/windows/0.4.1/candidate/
├── GuLuNote-0.4.1-windows-x64-setup.exe
├── candidate.json
└── payload-manifest.json
```

`candidate.json` 记录安装包哈希、签名状态与源码提交；`payload-manifest.json` 记录随包组件和文件校验值。需要代码签名时，构建命令可增加 `-SigningProfile`。

## 安装验证

在独立 Windows 测试机上安装同一份安装包，检查首次启动、笔记、附件、PDF、AI、局域网、备份恢复及升级保留数据。基础安装与维护检查可运行：

```powershell
.\packaging\windows\acceptance.ps1 -InstallerPath 'D:\GuLuNote-0.4.1-windows-x64-setup.exe' -EvidencePath 'D:\GuLuAcceptance'
```

`tests/` 中还提供服务、浏览器、真实 AI 和安装生命周期检查。测试记录与安装包 SHA-256 对应保存。完整发布矩阵通过后，使用 `release.ps1` 汇总同一份安装文件与报告；日常使用的安装文件本身不需要这些测试工具。

## 目录结构

| 文件 | 作用 |
| --- | --- |
| `dependencies.lock.json` | 数据库、浏览器、Codex 和工具的版本及校验值 |
| `requirements-*.lock` | Windows 运行依赖和打包工具 |
| `export-source.py` | 导出指定提交供 Windows 构建 |
| `fetch-deps.ps1`、`bootstrap-build.ps1` | 准备依赖缓存与构建环境 |
| `build.ps1`、`gulunote.spec` | 构建前端并收集原生运行组件 |
| `installer.iss` | 安装、升级、快捷方式和卸载 |
| `acceptance.ps1`、`tests/` | 安装后功能检查 |
| `release.ps1` | 核对安装包和完整验收记录 |

运行逻辑位于 `backend/app/desktop/`，共用的平台适配位于 `backend/app/platform/`。安装方式沿用 [Windows 原生打包方案](GuLuNote_Windows安装包方案.md)，局域网采用当前版本的 HTTP 开关流程。

## 命令行维护

日常维护可通过本机窗口完成。需要脚本操作时，使用安装目录中的 `GuLuNote.Cli.exe`：

| 操作 | 命令参数 |
| --- | --- |
| 查看状态 | `status --json` |
| 检查运行环境 | `doctor --json` |
| 导出诊断 | `doctor --output D:\备份\diagnostics.zip` |
| 创建备份 | `backup --output D:\备份\gulunote.zip` |
| 预检恢复文件 | `restore --input D:\备份\gulunote.zip` |
| 确认恢复 | `restore --input D:\备份\gulunote.zip --replace-existing` |
| 停止 | `stop` |

例如查看当前状态：

```powershell
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" status --json
```

恢复前会自动创建当前知识库的保护备份，维护结束后重新启动服务。个人资料与程序文件分开保存，升级和卸载沿用这一结构。
