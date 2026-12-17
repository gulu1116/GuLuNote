# GuLuNote

GuLuNote 是一个部署在自己电脑上、通过浏览器使用的个人笔记系统。它把笔记、资料整理、计划待办和 AI 问答放在一起，正文和附件保存在自己的电脑中。

本分支为 **0.5.0 隔离候选**，尚未发布。Windows 安装包和 Linux 部署需按构建来源分别核验。AI 按需开启，日常记笔记、搜索和导出可以独立使用。

## 选择部署方式

| 使用场景 | 方式 | 需要准备 |
| --- | --- | --- |
| 在 Windows 电脑上直接使用 | [Windows 安装包](#windows-安装) | Windows 11 x64 |
| 在 Linux 电脑或服务器上长期运行 | [Docker Compose](#linuxdocker-compose-部署) | Docker Engine、Compose 插件、Python 3 |
| 已有 Python、Node.js 和 MySQL，准备开发或调试 | [手动部署](deploy/README.md#手动部署) | Python 3.12、Node.js 22、MySQL 8.4.6 |

## Windows 安装

1. 取得并核验对应介质后，双击 **`GuLuNote-0.5.0-windows-x64-setup.exe`**，按安装向导完成安装。
2. 使用包含离线维护入口的候选安装包时，全新安装请从开始菜单打开 **GuLuNote Maintenance**，选 1 并输入 `NEW`。已有资料请勿新建。退出维护后从桌面打开 **GuLuNote**。
3. 进入笔记页面即可使用。需要 AI 时，再到“设置与数据 → AI 服务”登录账号或添加 API 服务。

安装包包含 Python 运行环境、专用 MySQL、PDF 渲染组件和 Codex。安装及基础功能可离线使用，无需另装开发工具或编辑配置文件。

程序安装在 `C:\Program Files\GuLuNote`，个人数据保存在 `%LOCALAPPDATA%\GuLuNote`。安装时确认系统授权，日常从自己的 Windows 账号启动即可。关闭浏览器后服务继续运行；需要停止时，在托盘菜单中选择“退出”。

升级前先同步或导出各浏览器草稿，退出 GuLuNote 后运行新版安装包。按[离线维护步骤](packaging/windows/README.md#命令行维护)预览升级和核对保全位置。候选阶段切换验真后保持停写。卸载默认保留个人数据。

安装环境、构建方法和验证结果见 [Windows 安装与构建说明](packaging/windows/README.md)。

## Linux：Docker Compose 部署

以下操作在完整源码的项目根目录执行。以下仅适用于全新空库和空数据根。已有数据先看[离线维护](deploy/README.md#更新版本)。构建会下载镜像和依赖。若迁移入口找不到 backend/migrations，保持停机并核对镜像安装路径。

### 1. 准备 Docker

安装 Docker Engine 和 Compose 插件，确认 `docker info` 和 `docker compose version` 能正常执行。

### 2. 创建配置

第一次部署时，复制配置模板：

```bash
cp deploy/compose.env.example .env
```

用编辑器打开 `.env`，填写以下三项；其他配置保留模板值。

| 配置 | 填写内容 |
| --- | --- |
| `MYSQL_PASSWORD` | 应用使用的数据库密码 |
| `MYSQL_ROOT_PASSWORD` | 另一个数据库管理密码 |
| `GULUNOTE_DATA_ROOT` | 保存附件和备份的绝对路径，例如 `/home/你的用户名/.local/share/gulunote` |

两个密码分别使用一段随机值。可以运行两次 `openssl rand -hex 24`，各取一个结果。已有部署继续使用原来的 `.env`。

创建上面填写的数据目录，并将 `.env` 权限设为 `600`。应用容器使用 UID/GID `1000:1000`，数据目录应允许该身份读写。

### 3. 构建应用

```bash
bash scripts/bootstrap.sh --mode compose
```

### 4. 启动并打开网页

```bash
bash scripts/start.sh --mode compose
```

在部署电脑的浏览器打开 **http://127.0.0.1:8000/**。首次 bootstrap 显式初始化空库。启动时 migrate 先校验现有库，结构不匹配时停止。

需要查看启动状态时，执行 `bash scripts/doctor.sh --mode compose`。`app` 和 `mysql` 正常运行后即可使用；`migrate` 是一次性核验任务，完成后显示 `Exited (0)`。

### 日常维护

| 操作 | 命令 |
| --- | --- |
| 启动 | `bash scripts/start.sh --mode compose` |
| 查看状态 | `bash scripts/doctor.sh --mode compose` |
| 查看最近日志 | `python3 deploy/run.py logs --tail=100 app` |
| 停止并保留数据 | `bash scripts/stop.sh --mode compose` |

升级前先取出浏览器草稿，停止写入，用原程序保全并独立试恢复。核准升级预览前不要在旧库运行新版初始化或启动。详细步骤见 [Linux 部署与维护](deploy/README.md)。

## 用另一台电脑或手机访问

1. 在部署电脑打开“设置与数据 → 连接与访问”。
2. 点击“启用局域网访问”。Windows 首次开启时，按系统提示确认授权。
3. 复制页面显示的地址，在同一局域网的另一台设备上打开，例如 `http://192.168.1.20:8000/`。

地址根据部署电脑的 IP 自动生成，换机后会显示新地址，无需配置证书或私钥。关闭局域网访问后，其他设备无法继续访问，本机仍可使用。每次重新启动应用，局域网访问默认关闭。

局域网内的设备可以读取和编辑笔记；AI 服务配置、完整备份恢复和访问开关由部署电脑本机管理。Linux Compose 更换网络或 IP 后，重新运行启动命令即可刷新地址。

## 打开后怎样使用

| 功能 | 常用入口与操作 |
| --- | --- |
| 写笔记 | 点击“新建笔记”，选择富文本或 Markdown 编辑；停止输入约 3 秒后自动保存。点击“创建历史版本”保存一个可恢复的版本。 |
| 整理资料 | 使用工作、学习、生活和待整理分区管理目录、标签与笔记；标题旁可收藏，分区内的收藏夹集中查看。 |
| 导入和导出 | 在目标目录或子目录菜单中导入笔记、批量导入或导出目录；单篇笔记在“导出与更多”中导出 Markdown、附件包或 PDF。 |
| 搜索和引用 | 搜索标题与正文，在笔记中插入内部引用，点击引用回到原文。 |
| 计划与待办 | 在“计划与待办”查看清单和周视图；按天新增、拖动调整计划日期、标记完成。 |
| AI 助手 | 选择服务和资料范围后提问；左侧保存对话，可查找、重命名和继续话题，也可拖动调整宽度。 |
| 知识与回顾 | 保存智能合集，生成项目接续卡和学习回顾卡，查看资料更新后的复核提醒。 |
| 删除和恢复 | 删除的笔记先进入回收站，可恢复到原目录。 |

连接短暂中断时，已保存的浏览器草稿会保留，恢复连接后自动同步。“同步与草稿”中可以查看和取出尚未同步的内容。

## 连接 AI 服务

在本机“设置与数据 → AI 服务”点击“添加服务”，选择一种方式：

- **Codex 账号**：登录自己的账号，选择模型并完成连接与知识库能力测试。Windows 已随包准备运行组件；Compose 会一同启动配套服务。
- **API 服务**：填写服务名称、兼容 Chat Completions 的 API 地址、密钥和模型，再测试连接。

多个服务分别保存，提问前可以选择本次使用的账号。笔记中的“AI 归类”和“整理选段”会先生成建议，确认后再应用；问答中的来源可以点击查看原文，也可以把回答另存为笔记。

需要查阅 PDF 时，先上传附件，在 AI 助手中读取 PDF 文字并选择附件。文字提取在本机进行，提问时才把选定资料交给对应 AI 服务。AI 使用自己的账号或 API 额度。

## 备份与换机

**单篇或目录导出**用于分享、整理资料；**完整备份**用于恢复整个知识库和换机。

Windows 在“设置与数据 → 备份与恢复”点击“创建完整备份”，选择保存位置。换机后先明确新建空库，再从 **GuLuNote Maintenance** 选择恢复预览。核对差异和保全位置后才能确认。

Linux 的完整备份与恢复通过维护命令完成，操作步骤见 [备份与恢复](deploy/README.md#备份与恢复)。跨平台使用前须单独验证来源、结构和原件。

完整备份包含笔记、目录、标签、待办、历史和附件。备份前等待当前编辑保存，并同步浏览器草稿；换机后重新登录 AI 账号或填写 API 密钥。

| 部署方式 | 数据位置 |
| --- | --- |
| Windows 安装版 | `%LOCALAPPDATA%\GuLuNote` |
| Linux Compose | 数据库位于 Docker 的 `mysql-data` 卷，附件与备份位于 `.env` 的 `GULUNOTE_DATA_ROOT` |
| Linux 手动部署 | 指定的 MySQL 数据库及 `GULUNOTE_DATA_ROOT` |

## 系统结构

```mermaid
flowchart TD
    Browser[浏览器：笔记、待办和 AI 问答] --> App[应用服务：处理请求和保存内容]
    App --> DB[MySQL：正文、目录、待办和历史]
    App --> Files[数据目录：附件和备份]
    Worker[后台任务：缩略图、导出和 AI] --> DB
    Worker --> Files
    Worker --> AI[可选：API 服务或 Codex]
```

前端使用 React、TypeScript 和 Vite，后端使用 Python 3.12 与 FastAPI，数据库为 MySQL 8.4.6。后台任务处理导出和 AI 等耗时操作。

Windows 启动器负责本机数据库、应用和 Codex 的启停。Compose 将这些部分作为独立服务运行，并由 `lan-network` 配合局域网开关维护应用端口。

```text
GuLuNote/
├── front/              浏览器界面和静态资源
├── backend/            业务服务、后台任务和数据库迁移
├── packaging/windows/  Windows 安装包与验收脚本
├── deploy/             Linux 部署配置和维护说明
├── scripts/            启停、初始化及功能验收脚本
├── tests/              回归测试与样本
├── contracts/          接口定义
└── docs/               本机设计资料与历史验收记录
```

`docs/` 不随 Git 分发；使用和构建应用所需的说明位于本 README、`deploy/` 与 `packaging/windows/`。

## 遇到问题时

| 现象 | 处理方法 |
| --- | --- |
| 本机网页打不开 | Windows 查看 GuLuNote 控制窗口的状态；Compose 执行上面的状态和日志命令。 |
| 局域网设备打不开 | 确认两台设备在同一局域网、访问开关已开启，并使用页面当前显示的 IP 地址。 |
| 浏览器显示连接中断 | 等待部署电脑恢复服务；草稿会自动同步，也可在“同步与草稿”中取出。 |
| AI 无法回答 | 在 AI 服务详情中检查登录、模型及连接测试结果。 |
| 需要提供诊断信息 | Windows 从本机控制窗口导出诊断；Linux 查看数据目录下的 `logs/`。 |

0.4.1 更新了富文本编辑、收藏、周视图、对话侧栏、目录导入导出，并修复局域网开启与断线恢复流程。Windows 安装版同时修复连续问答中的本机通信中断、初始化较慢时窗口提前关闭的问题，并完善首次生成图片预览的恢复处理。Windows 安装验证记录见 [实施与验证记录](packaging/windows/实施与验证记录.md)。
