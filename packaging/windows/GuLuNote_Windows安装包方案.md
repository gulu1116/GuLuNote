# GuLuNote Windows 原生安装包与打包脚本方案 V1

> 方案状态：当前安装包为 0.4.1，构建方式沿用本方案。局域网已按后续需求改为 HTTP 开关和自动 IP 地址，无需配置证书；文中早期 HTTPS 设计保留供追溯。当前使用步骤见 [Windows 安装与构建](README.md)，本轮实测结果见 [实施与验证记录](实施与验证记录.md)。
> 适用范围：GuLuNote 的 Windows 打包目录、构建脚本、原生运行适配、安装维护和功能验收
> 核心结论：新增 `packaging/windows/` 打包目录，以 PowerShell 编排 Windows 构建，使用 PyInstaller onedir 收集应用及 Python 运行时，使用 Inno Setup 生成单个 `.exe` 离线安装包；随包交付独立 MySQL、PDF 渲染组件及 Windows Codex，自动完成初始化、迁移、启动与停止。复用现有 React 网页和 MySQL 数据模型，保留 Ubuntu 原生部署及 Compose 部署。Windows 适配和完整功能验收属于本需求交付内容，不能仅以生成 `.exe` 判断完成。

## 一、需求背景

当前 GuLuNote 已具备笔记组织、Markdown 编辑、附件、检索、待办、历史版本、离线缓存、导入导出、完整备份恢复及 AI 辅助等能力，但部署入口主要面向 Ubuntu 和 Docker Compose。

普通 Windows 用户目前需要自行处理 Python、数据库、依赖、环境变量和启动命令，部分实现还直接依赖 Linux 系统接口。将启动脚本改成 `.bat`，或者仅把前端包进桌面窗口，不能解决这些问题。

本次需求明确为：

1. 在项目内增加可维护、可重复执行的 Windows 打包目录和脚本；
2. 生成单个 `GuLuNote-<version>-windows-x64-setup.exe` 安装包；
3. 在支持的干净 Windows 系统上安装后即可创建和使用真实知识库；
4. 用户无需预装 Python、Node.js、MySQL、Docker、WSL，也无需编辑 `.env`；
5. 现有功能在 Windows 交付中有对应实现和验证证据；
6. 安装、升级、卸载和异常恢复均保护已有笔记及未同步草稿；
7. Ubuntu 原生部署和 Compose 部署继续可用。

“开箱即用”指运行环境和应用配置由安装包负责。AI 服务的账号登录、API 凭据和模型选择，以及其他设备的证书信任，仍属于用户自己的授权与选择；它们必须有可操作的界面，不能转化为用户手工安装依赖或修改配置文件的任务。

## 二、现有实现结论

本方案于 2026-11-20 对照当前工作区检查，代码基线为 `ef4c93f`。以当前代码、`README.md`、依赖锁文件和实际测试为准；`docs/archive/`、早期 P0～P8 方案及界面原型仅用于了解历史，不直接作为现状。

现有运行链路为：

```text
scripts/start.sh
  → scripts/common.sh：读取 .env，定位 .venv/bin/python
  → app.supervisor.main：实例锁、维护恢复、进程管理
      → uvicorn app.main:admin：本机管理入口和前端静态文件
      → app.worker.main：缩略图、PDF、导出、AI 等后台任务
      → 按需启动 HTTPS 局域网入口
  → MySQL 8.4.6：业务数据、任务和迁移状态
  → 可选 Codex Docker 服务：Unix socket → Codex app-server
```

已核实的主要事实如下：

| 检查位置 | 当前实现 | Windows 打包影响 |
|---|---|---|
| `front/package.json` | React、TypeScript、Vite；前端可构建为静态资源 | 复用前端，终端用户无需安装 Node.js |
| `pyproject.toml` | Python `>=3.12,<3.13`、FastAPI、SQLAlchemy、PyMySQL、Playwright | 必须收集 Windows 对应运行时、扩展模块及动态导入 |
| `deploy/compose.yaml` | MySQL 固定为 `8.4.6`，设置 ngram 和停用词参数 | Windows 保留同一数据库及检索配置 |
| `backend/app/core/config.py` | 仅接受 `mysql+pymysql://`；资源路径部分依赖工作目录 | 不能直接切换 SQLite；安装版必须使用确定的绝对路径 |
| `backend/app/infrastructure/schema.py` | 使用 MySQL 专用类型、字符集及排序规则 | 数据层保持现有语义 |
| `runtime_gate.py`、`supervisor/backup.py`、`assets/service.py` 等 | 使用 `fcntl.flock`、`os.O_DIRECTORY`、目录 `fsync` | 需要共享锁、独占锁和持久化文件操作的跨平台适配 |
| `assets/thumbnail.py`、`ai/pdf_extract.py` | 使用 `resource.setrlimit` 限制隔离子进程 | Windows 必须补充资源限制，不能直接删除限制代码 |
| `supervisor/main.py`、`assets/service.py`、`ai/documents.py`、`supervisor/backup.py` | 使用 `sys.executable -m ...` 创建子进程 | 冻结后需改为明确的运行角色分派 |
| `transfer/service.py` | PDF 导出使用 Playwright；渲染地址默认 `127.0.0.1:8000` | 浏览器、驱动、字体和实际监听地址必须一同配置 |
| `transfer/service.py`、`transfer/importer.py` | 导出链接使用 `os.path.relpath`，导入按 POSIX 路径解析 | Windows 不能把反斜杠写入便携包链接；须统一包内路径语义 |
| `codex_bridge/`、`modules/ai/codex.py` | Unix socket、Linux 绝对路径、专用 Docker 容器 | 需要 Windows IPC、原生可执行程序、目录和进程隔离 |
| `front/src/data/server.ts`、`front/scripts/generate-sw.mjs` | IndexedDB 草稿及 Service Worker 与网页 origin 关联 | 不能每次启动随意更换前端端口或清理浏览器缓存 |
| `supervisor/backup.py` | 停止应用后进行逻辑备份；恢复到新库后切换代际 | Windows 维护入口必须遵守同样的互斥和恢复协议 |
| `modules/sync/routes.py`、`ServerSettings.tsx` | 已有局域网开关；证书及允许地址依赖启动环境 | 安装版需提供本机配置入口及权限处理 |

完整备份不是直接复制 MySQL 数据目录。现有备份不包含浏览器未同步草稿、API 密钥和 Codex 授权；迁移到 Windows 时仍须遵守这一边界。

目前未发现 Windows 打包工程。也没有证据表明当前源码在 Windows 上已经具备完整兼容性。

## 三、需求变化与原方案的区别

此前讨论的是可行性与桌面外壳选项，尚未形成已实施的 Windows 方案。本节将现有交付方式与本次选定方式比较，不把此前的建议当作已经存在的代码。

| 维度 | 当前 Ubuntu / Compose 交付 | 本次 Windows 安装包 |
|---|---|---|
| 交付物 | 源码、镜像和运行脚本 | 单个离线 `.exe` 安装包及可追溯构建清单 |
| 终端环境 | 用户准备原生依赖或 Docker | 安装包交付全部应用运行依赖 |
| 界面 | 浏览器访问 React 应用 | 桌面快捷方式启动本地服务，再打开同一网页界面 |
| 数据库 | 外部 MySQL 或 Compose 卷 | 应用专用 MySQL 进程和独立数据目录 |
| 数据模型 | MySQL | 保持 MySQL，复用迁移与逻辑备份 |
| 初始化 | 脚本、SQL、环境变量 | 启动器自动配置、校验并记录恢复状态 |
| 后台任务 | Linux supervisor 和 worker | 同一业务 worker，补充 Windows 进程管理 |
| Codex | Docker 配套服务 | 随包原生程序、专用授权目录和 Windows 隔离 |
| 维护 | Bash / Python 命令 | 本机维护窗口和配套 CLI，普通用户无需输入命令 |
| 局域网 | 手工准备证书、地址和来源 | 本机配置向导生成或导入证书，自动维护应用配置 |
| 验收 | 现有 Linux 测试与部分人工验证 | 增加干净 Windows、冻结产物和完整安装生命周期验收 |

本轮优先解决完整部署，不同时引入 Tauri、Electron 或 SQLite。现有网页交互已经覆盖产品功能；先保留它，可以减少新的浏览器内核、Cookie、离线存储和登录跳转差异。

## 四、已确认的设计约束

### 4.1 必须满足

1. **功能以当前真实实现为基线。**
   - 笔记、目录、标签、待办、搜索、历史、附件、内部引用、离线与同步全部保留；
   - Markdown、便携包和 PDF 导出、PDF 文字读取、完整备份恢复全部保留；
   - API 与 Codex 两种 AI 接入，以及现有归类、问答、资料发现、合集、复习卡和选段编辑流程全部纳入验收；
   - 不能通过隐藏按钮、关闭 worker、改用演示数据或跳过失败用例交付。

2. **运行依赖随包交付。**
   - 不依赖目标机的系统 Python、npm、数据库服务或 Docker；
   - 安装和首次本地使用允许断网；
   - 安装后的基础笔记、检索、附件、PDF 和备份恢复无需访问软件下载站点。

3. **保留 MySQL 与现有数据契约。**
   - 首版数据库基线为项目当前的 MySQL `8.4.6`；
   - 不共享、不修改、不停止用户原有的 MySQL；
   - Linux 与 Windows 通过现有逻辑备份格式交换数据。

4. **持久数据独立于程序文件。**
   - 安装目录只保存程序和随包资源；
   - 数据库、附件、草稿所在的浏览器配置、授权和维护记录均不得写入安装目录；
   - 卸载默认保留用户数据；升级不得重新初始化已有知识库。

5. **运行时使用普通用户权限。**
   - 安装 VC++ 运行库等系统依赖允许一次安装授权；
   - 安装完成后的笔记、AI、导出和备份操作不要求管理员权限；
   - 安装器不能以提升后的管理员身份初始化另一个人的知识库。

6. **确定支持矩阵。**
   - 首版正式验收目标为 Windows 11 x64、受测的 Home 和 Pro 系统版本、本地 NTFS 数据目录；
   - Windows 10 x64 列入兼容性验证，只有目标版本及全部依赖实测通过才进入支持清单；
   - 安装器读取明确的 OS/build/架构白名单，拒绝未支持的平台；不把“Windows”写成所有历史版本均可运行。

7. **外部授权有明确边界。**
   - AI 账号、API 密钥、服务可用性和额度无法由安装包预置；
   - 用户登录或填写自己的 API 信息后，功能必须可用；
   - 其他设备首次信任 HTTPS 证书需在该设备确认，安装器不能代替用户完成。

8. **正式交付以实际验证为准。**
   - 依赖存在、静态检查通过和安装器编译成功均不等于功能验收通过；
   - 已有账号的 Codex 真实授权读取和工作流已实测；新账号人工登录及手机实机仍需证据，不能沿用为“已验证”；
   - 验收缺项的候选包不得标记为“功能完整、开箱即用”。

### 4.2 明确不做

1. 不重写 React 界面或业务后端；
2. 不迁移为 SQLite，不改变笔记、AI、同步或备份的数据协议；
3. 不把 Docker Desktop、WSL、虚拟机或手动下载依赖作为终端安装前提；
4. 不复制开发机的 `.env`、数据库、日志、API 密钥、浏览器缓存或账号授权；
5. 不将本机管理入口、数据库或 Codex IPC 默认暴露到局域网；
6. 不加入多用户协作、云端托管、自动同步到公网等额外需求；
7. 不将未同步草稿静默丢弃，也不因端口冲突自动创建新知识库；
8. 不在第一版增加联网自动更新服务，升级通过新安装包完成；
9. 不承诺未测试的 Windows ARM64、32 位或 Server 平台；
10. 不执行远程发布；生成可发布安装包与实际上传发布分开。

## 五、最终方案：原生运行环境随安装包交付

### 5.1 整体架构

选择 **PowerShell + PyInstaller onedir + Inno Setup + 应用专用 MySQL**。

```text
构建端：Windows x64 构建机 / 隔离 Runner
  packaging/windows/build.ps1
    → 校验源码版本、依赖锁、下载校验值和构建工具
    → npm ci + React 正式构建
    → 安装 Windows Python 依赖并执行验证
    → PyInstaller onedir：GuLuNote.exe、GuLuNote.Cli.exe、Python 依赖
    → 收集 MySQL、Chromium、字体、Codex、运行库及许可证
    → Inno Setup：生成单个候选安装包
    → 干净 Windows 安装与全功能验收
    → release.ps1：校验同一候选包的证据，生成正式本地交付目录

用户端：GuLuNote-<version>-windows-x64-setup.exe
  → 安装程序文件与运行库、创建快捷方式
  → 用户点击 GuLuNote.exe
    → Windows 启动器：状态窗口、托盘、配置和生命周期
      → 专用 mysqld.exe
      → 数据恢复检查与 Alembic 迁移
      → 本机 API + worker
      → Codex bridge + 受限 Codex 子进程
      → 默认浏览器打开固定本机地址
      → 可选 HTTPS 局域网入口
```

PyInstaller 可随应用收集解释器和依赖，但产物与操作系统相关，Windows 产物需要在 Windows 环境构建。[PyInstaller 官方说明](https://pyinstaller.org/en/stable/operating-mode.html)

采用 onedir 作为安装内容，外层仍是一个 `.exe` 安装文件。大体积的 MySQL 和浏览器无需每次启动解压到临时目录，程序资源也有稳定路径。

### 5.2 第一次启动

```text
校验程序与依赖清单
  → 确定当前用户 SID、安装标识和数据目录
  → 获取启动器互斥锁
  → 检查可写权限、可用空间和已存在的数据
  → 仅对全新目录初始化专用 MySQL
  → 创建随机凭据、业务库和恢复权限
  → 校验数据库参数、执行迁移和幂等初始化
  → 启动 API、worker、Codex bridge
  → 验证健康状态和静态资源
  → 打开应用页面
```

首次初始化使用带阶段记录的状态机：

```text
new → database_initialized → credentials_ready → schema_ready → ready
```

每个阶段只有在校验成功后才能写入完成状态。进程被中断时，下次先检查已有状态和实际数据；不因缺少某个标记而删除或重建数据库。

依赖损坏或参数校验失败时显示具体失败项及“重试 / 导出诊断 / 修复程序”的入口。没有通过就绪检查时不得显示“启动成功”。

### 5.3 日常启动与访问

正常启动复用原知识库、原凭据和已保存的本机端口，不重复初始化。API 和 worker 就绪后打开默认浏览器。若系统没有可用默认浏览器，使用随包完整 Chromium 作为备用入口，并使用独立、固定的用户配置目录。

备用浏览器与 PDF 导出浏览器共享程序文件，分别使用独立配置目录；PDF 导出不得清理交互浏览器的 Cookie、IndexedDB 或缓存。

重复点击快捷方式只打开已有实例，不启动第二套数据库。托盘提供“打开 GuLuNote”“备份与恢复”“连接与访问”“诊断”“退出”。关闭浏览器标签页不停止后台任务。

首版采用每 Windows 用户一个默认知识库。不同用户拥有不同数据目录、凭据及实例标识；不将同一数据库目录交给两个 Windows 用户同时使用。

### 5.4 停止、备份和恢复

正常退出顺序为：阻止新任务进入维护流程，停止局域网入口，通知 API 与 worker 退出，等待受管任务收尾，关闭 Codex，最后通过数据库管理接口正常关闭 MySQL。

为每个阶段设置超时并输出真实状态。强制终止只作用于本实例拥有的进程树，不能按进程名批量结束 `python.exe`、`mysqld.exe` 或浏览器。

本机维护窗口负责文件选择、预检、确认和结果展示。完整备份与恢复复用 `app.supervisor.backup`，操作期间保留数据库运行、停止 API/worker，并正确释放原 supervisor 的实例锁，再由维护进程取得该锁。启动器使用独立的 `launcher.lock` 防止此时被第二次启动。

恢复前自动创建当前库的保护备份，展示恢复来源和影响，要求用户确认；恢复失败按既有 journal 协议处理，不删除维护记录。完成后重新启动服务，并依赖既有 epoch 机制隔离旧草稿。

### 5.5 升级和卸载

同一应用使用固定安装标识和稳定快捷方式。程序按版本保存，启动器记录每个用户当前激活的版本；安装新文件和迁移用户数据是两个独立阶段。

升级流程：

1. 验证新版本、剩余空间和依赖兼容信息；
2. 用户关闭或确认停止当前实例，保留未同步草稿；
3. 在旧版本、旧数据库仍可用时创建保护备份；
4. 需要变更 schema 时，在新的候选数据库和附件代际上执行迁移及验证；
5. 通过后原子切换应用版本和活动库指针，再启动新版本；
6. 失败时保留旧版本和旧库，通过 journal 恢复，不能让旧二进制直接连接新 schema；
7. 新版本首次成功使用后仍保留保护备份，清理旧数据由单独、可确认的维护动作完成。

复用现有备份预检、导入校验和代际切换能力，但新增的升级流程不得直接套用“用户恢复备份”中重置 AI 自动规则与凭据的行为。普通升级应保留这些设置、ID 和关联；跨 schema 导致草稿需要重新核对时，要保留草稿并提示，不能静默丢弃。

升级快照由旧版本在停止业务写入后生成，包含完整的本机业务状态和原迁移版本；新版本先恢复到候选库，再执行迁移。它属于只供本机升级使用的受保护内部格式，独立于可移植备份的脱敏和恢复重置规则。快照绑定当前安装标识、旧版本、旧库及文件哈希，不接受网页上传的任意 SQL；附件原件通过校验后的候选代际保留，API 密钥与授权仍由当前用户受保护目录持有。

首版固定 MySQL 主次及补丁版本；数据库引擎升级不通过替换 `mysqld.exe` 顺带完成。后续改变数据库版本需有独立的版本兼容和回滚验证。

卸载只删除属于本安装的程序、快捷方式和规则，默认保留所有用户数据。清空知识库属于另一个明确确认的操作，不能由安装器使用通配符递归删除用户目录。

## 六、打包脚本与运行时分别解决什么问题

### 6.1 打包脚本负责形成可验证的完整产物

打包脚本在开发端执行，负责：

- 校验源码版本、工具链、Windows wheel、依赖校验值；
- 构建真实 API 模式的前端，收集动态导入、迁移文件和静态资源；
- 收集数据库、浏览器、Codex 和本机运行库；
- 编译安装器、签名、生成文件清单和测试证据；
- 阻止缺少组件、混入秘密或未通过必要检查的产物进入正式目录。

它不能替用户提前创建数据库账号、写入固定密码，或者把构建机上已经运行过的数据目录打进安装包。

### 6.2 运行时负责目标机器上的初始化与维护

运行时在安装后的机器上执行，负责：

- 根据真实 Windows 用户、路径和端口生成配置；
- 创建并保护凭据、初始化数据库、管理进程；
- 保留跨启动的状态，恢复中断的初始化、升级和维护；
- 为备份恢复、AI 授权和局域网访问提供操作入口。

因此，“项目里有打包目录”只是交付组织方式。`fcntl`、`resource`、Unix socket、冻结进程入口和文件落盘语义等适配，必须修改相应运行代码。不能把这些工作留给安装后的用户。

## 七、业务方如何使用

### 7.1 获取完整安装包

普通用户拿到：

```text
GuLuNote-<version>-windows-x64-setup.exe
```

用户无需获取源码、下载数据库压缩包或配置开发环境。正式交付目录另含校验值、版本说明和验收摘要，安装运行只需上述安装包。

### 7.2 开发者构建

以下均为待实现的目标接口，不表示当前已有脚本或已经执行成功。

```powershell
# 在 Windows 构建环境中准备经过校验的依赖缓存。
.\packaging\windows\fetch-deps.ps1 -CachePath D:\GuLuNoteBuildCache

# 缓存准备完成后可断网构建。版本号仅为接口示例。
.\packaging\windows\build.ps1 `
  -Version 0.2.0 `
  -Configuration Candidate `
  -CachePath D:\GuLuNoteBuildCache `
  -Offline
```

Windows 构建机的工具准备由 `bootstrap-build.ps1` 负责，准确版本来自锁文件。构建器优先使用自己的缓存和虚拟环境，不修改开发者的全局 Python、Node.js 或数据库。

### 7.3 普通用户安装和启动

```text
双击安装包
  → 选择程序安装位置
  → 安装所需运行库
  → 完成安装
  → 点击桌面上的 GuLuNote
  → 自动完成首次初始化
  → 打开笔记界面
```

首次启动不出现数据库地址、数据库密码、Python 路径等开发配置表单。用户可直接新建笔记、上传附件、搜索和导出 PDF。

### 7.4 从 Ubuntu 迁移已有知识库

1. 在原系统确认笔记已保存，未同步草稿已同步或单独取出；
2. 使用原系统的完整备份功能生成逻辑备份包；
3. 在 Windows 的“备份与恢复”窗口选择该包；
4. 完成结构、版本、附件校验和保护备份后确认恢复；
5. 重新连接 AI 服务，并核对笔记、附件、版本、任务与引用。

不能复制 Linux 的 MySQL 数据目录充当 Windows 迁移，也不能把浏览器演示备份当作完整服务端备份。

### 7.5 使用 AI

保留现有两种入口：在设置中添加 API 接入，或登录自己的 Codex 官方账号。登录、取消、退出、模型选择、基础问答和分步检索均走现有业务流程。

Codex 程序和桥接服务已经随包准备，无需用户再启动容器。未登录、未选模型、额度不足和网络失败分别显示原因；不把外部授权失败提示为“需要安装 Python / Docker”。

### 7.6 使用局域网访问

在本机“连接与访问”中选择网卡和访问地址，生成本机专用证书或导入已有证书。向导校验 SAN、有效期和私钥匹配，自动设置 hosts、origins、监听端口及证书路径。

启用时只针对用户选定的专用网络创建本应用 HTTPS 入站规则，必要时明确触发系统授权；拒绝授权后保留本机使用，显示局域网未启用。不得自动关闭防火墙或允许全部端口。

手机连接时提供访问地址、证书指纹和证书信任说明。自动生成证书不能使其他设备自动信任；该确认步骤应显示为首次连接步骤。关闭局域网时停止监听并禁用对应规则。

### 7.7 命令行维护

为运维和自动验收提供同一套能力的 CLI：

```powershell
& "C:\Program Files\GuLuNote\GuLuNote.Cli.exe" status --json
& "C:\Program Files\GuLuNote\GuLuNote.Cli.exe" doctor --json
& "C:\Program Files\GuLuNote\GuLuNote.Cli.exe" backup --output "D:\备份\gulunote.zip"
& "C:\Program Files\GuLuNote\GuLuNote.Cli.exe" restore --input "D:\备份\gulunote.zip" --replace-existing
& "C:\Program Files\GuLuNote\GuLuNote.Cli.exe" stop
```

命令中的路径是安装默认值示例；实现必须从实际安装位置和当前用户配置解析资源。CLI 自动处理维护协调，不要求用户先找到并结束后台进程。`restore` 无明确替换确认参数时只做预检，不修改知识库。

## 八、接口和字段设计

### 8.1 打包目录与职责

建议目录如下；本轮仅创建方案文件，其余文件在实现阶段增加：

```text
packaging/windows/
  GuLuNote_Windows安装包方案.md
  README.md                         构建、安装、维护及故障定位说明
  bootstrap-build.ps1               准备锁定版本的构建工具
  fetch-deps.ps1                    获取并验证依赖缓存
  build.ps1                        主构建入口，失败立即退出
  verify-payload.ps1               检查安装内容、版本、文件和依赖完整性
  acceptance.ps1                   安装后验收入口
  release.ps1                      依据验收证据晋级同一候选包
  dependencies.lock.json           外部依赖 URL、版本、架构、SHA-256
  requirements-build.lock          打包工具及构建依赖
  requirements-windows.lock        Windows 运行适配依赖，不复制业务依赖表
  gulunote.spec                     PyInstaller 入口、数据和动态导入
  installer.iss                    Inno Setup 安装、升级和卸载规则
  hooks/                           仅存实际需要的 PyInstaller hook
  resources/                       图标、版本信息和安装器文案
  tests/                           安装生命周期与冻结产物验收

backend/app/platform/              共享锁、持久化写入和进程限制适配
backend/app/desktop/               Windows 启动、维护、配置和原生窗口

build/windows/                    临时构建目录，不提交
dist/windows/<version>/candidate/  候选包与清单，不提交
dist/windows/<version>/release/    已通过门禁的交付物，不提交
```

Windows 业务运行逻辑放在 `backend/app/desktop/`，不把大量 Python 业务代码塞进 `.ps1`。跨平台能力放在 `app/platform/`，现有模块通过小接口调用，避免到处散落平台判断。

安装位置与用户数据分开：

```text
C:\Program Files\GuLuNote\
  GuLuNote.exe                     稳定图形启动入口
  GuLuNote.Cli.exe                 稳定控制台入口
  _internal\                      稳定入口自身所需运行时和 UI 资源
  versions\<version>\
    app\                          冻结应用及 Python 依赖
    front\dist\                   正式前端资源
    migrations\                   Alembic 环境和迁移脚本
    mysql\                        MySQL Windows ZIP 中所需运行文件
    playwright\                   驱动、完整 Chromium 和配套资源
    codex\                        官方 Windows 程序及所需辅助文件
    fonts\                        PDF 必需字体及许可证
    licenses\                     各组件许可证和再分发说明
    payload-manifest.json

%LOCALAPPDATA%\GuLuNote\
  installation.json               当前用户实例标识及激活版本
  config\runtime.json             非秘密配置
  secrets\                        凭据及 Windows 保护材料
  mysql\                          专用数据库数据、配置和受限日志
  library\                        原 GULUNOTE_DATA_ROOT 及其子目录
  codex\                          本应用授权、工作和临时目录
  browser-profile\                备用浏览器的固定用户配置
  runtime\                        启动器锁、状态与升级 journal
  logs\                           启动、维护和诊断日志
```

图形入口仅承担稳定分派及控制窗口；版本内的可执行文件承担 API、worker、维护等运行角色。入口本身同样随 Python 运行时收集，不能依赖目标机 Python。启动、维护和错误窗口使用 Tkinter，托盘使用 pystray；所需 Tcl/Tk、Pillow 及 Windows API 绑定统一收集。Windows 专用运行依赖写入 `requirements-windows.lock`，构建工具写入 `requirements-build.lock`，不能因它们只在打包流程安装就漏出最终运行内容。

### 8.2 依赖锁与产物清单

现有业务依赖以 `requirements.lock` 和 `front/package-lock.json` 为基础，新增锁文件只补充打包专用依赖和 Windows 制品信息，不维护第二套会漂移的业务版本表。

| 组件 | 基线或选择规则 | 必须收集的内容 |
|---|---|---|
| Python | 项目 3.12 系列；首轮候选与现有 Docker 的 3.12.8 对齐后验证 | Windows x64 解释器、标准库、扩展模块 |
| Python 业务包 | 当前 `requirements.lock` | 对应 Windows wheel、传递依赖和包数据 |
| 前端 | 当前 npm lock；Node 22 的准确补丁版本写入构建锁 | `front/dist`、Service Worker、字体、图标、渲染资源 |
| MySQL | 当前 `8.4.6` | Windows ZIP、必要插件、字符集及工具 |
| Playwright | 当前 `1.49.1`，需要升级时另做影响验证 | 与该版本匹配的 Windows driver 和 Chromium revision |
| Codex | 当前协议固定 `0.163.0` | 官方 Windows x64 程序与经验证所需辅助文件 |
| Windows 运行库 | 根据 MySQL、Python 扩展等实际 DLL 依赖锁定 | 对应 x64 离线安装组件 |
| 原生管理 UI | Tkinter 与所选 Python 对齐；pystray、pywin32 锁定准确版本 | Tcl/Tk、托盘资源、Windows API 扩展和 DLL |
| 构建工具 | PyInstaller、Inno Setup 等准确版本在 P0 写入锁文件 | 校验后的构建器，不下发完整开发工具链 |

Codex `0.163.0` 的官方发行资料提供 Windows 构建，但这只能证明有可用制品，不证明本项目的登录、沙箱和协议已在 Windows 验证通过。[官方发行记录](https://github.com/openai/codex/releases/tag/rust-v0.163.0)

锁记录字段：

```text
id、version、platform、arch、url、sha256、size_bytes
archive_format、extract_subdir、license_files
```

规则：

1. 不使用 `latest`、版本范围或只有下载地址没有校验值的依赖记录；
2. 校验值必须来自已核验的实际制品，方案中不编造 SHA-256；
3. Windows wheel 不存在时先验证同版本源码构建，不能静默升级或删除依赖；
4. npm 下载缓存、Python wheelhouse、浏览器和工具链也属于离线构建缓存；
5. 构建端下载失败可重试，终端安装不联网补齐核心组件；
6. 产物清单记录源码提交、全部依赖、迁移 head、前端哈希、文件哈希、目标系统和构建工具版本；
7. 记录构建可追溯性，不承诺签名时间戳等因素下安装文件逐字节可复现。

### 8.3 构建脚本接口

```powershell
build.ps1 `
  -Version <semver> `
  -Configuration Candidate `
  -CachePath <absolute-path> `
  [-Offline] `
  [-SigningProfile <profile-name>]
```

`build.ps1` 按以下固定顺序运行：

```text
preflight → resolve-dependencies → build-frontend → build-runtime
  → collect-resources → verify-payload → frozen-smoke
  → sign-payload → compile-installer → sign-installer → manifest
```

PowerShell 使用严格模式、参数数组和明确的 `$LASTEXITCODE` 检查，不拼接含用户路径的 shell 命令。所有缓存和产物写入任务专用目录。

正式候选使用确定提交的干净检出，不能把当前工作区的未提交删除或本机资料悄悄打入产物。开发测试包可以标记 dirty，但 `release.ps1` 必须拒绝该标记。

`-Offline` 下缺少任一缓存立即失败并列出缺项，禁止退回在线下载。构建不设置永久 ExecutionPolicy，不改系统 PATH，也不连接用户正在运行的知识库。

晋级接口：

```powershell
release.ps1 `
  -CandidatePath <candidate-directory> `
  -AcceptanceReport <report-json>
```

晋级仅验证并复制同一候选制品，不重新构建。验收报告绑定最终安装包的 SHA-256、payload 哈希、源码提交和依赖锁哈希；任何字节改变都需重新验证。签名支持为可配置构建能力：配置发布证书时必须成功签名并验证；没有证书时可生成和验收明确标记 `unsigned` 的安装包，不以购买证书作为本需求开发前提。后续加签改变制品后必须重验，不能承诺任何包都完全不出现 Windows 信誉提示。

### 8.4 运行配置与状态

非秘密配置概念如下：

```json
{
  "config_version": 1,
  "installation_id": "<首次创建的 UUID>",
  "active_version": "<安装版本>",
  "data_root": "<当前用户目录>/GuLuNote/library",
  "http_host": "127.0.0.1",
  "http_port": 18080,
  "mysql_host": "127.0.0.1",
  "mysql_port": 13306,
  "mysql_schema": "gulunote",
  "mysql_credential_ref": "<受保护凭据引用>",
  "codex_transport": "named_pipe",
  "lan_enabled": false
}
```

端口数值为首选值示例；首次启动检查后选择可用值并持久化。检查与实际 bind 之间仍可能竞争，首次初始化阶段需处理绑定失败后重选的情况。

后续启动应维持前端 origin。已有前端端口被其他进程占用时，显示占用信息并提供重试，不结束其他程序、不静默换地址。确需迁移地址时，必须通过保留/导出未同步草稿的显式流程；该异常不能用“自动换一个端口”掩盖。

MySQL 端口不影响浏览器 origin，可在确认不是本应用旧进程后重新选择，并同步所有后端配置。

已有配置由启动器转换为 `GULUNOTE_DB_URL`、`GULUNOTE_DATA_ROOT`、`GULUNOTE_FRONT_DIST`、`GULUNOTE_HOSTS`、`GULUNOTE_ORIGINS`、`GULUNOTE_RENDER_ORIGIN` 等后端环境。PDF 地址、前端地址与健康检查使用同一配置源。

秘密不写入上述 JSON。数据库管理凭据使用 Windows DPAPI 当前用户保护并配置 DACL；现有 API 密钥和 session key 的存储语义保留，Windows 使用真实 ACL 保护，不能把 `chmod(0600)` 视为等价实现。

配置、journal 和 IPC 中包含文字的 JSON 统一 UTF-8 显式读写，避免 Windows 默认编码导致中文路径、错误信息和笔记内容损坏。禁止读取其他用户的配置或继承开发者的 AI 授权目录。

状态结构至少包括：

```text
state：starting / running / maintenance / stopping / stopped / failed
phase、operation_id、version、installation_id、local_url
components：mysql / api / worker / codex / renderer 的独立检查结果
error：code、message、retryable、diagnostic_id
```

运行状态不得返回数据库密码、令牌、设备码或完整笔记正文。

当前 `/health/ready` 只验证数据库、迁移和知识库身份，不能证明 worker 或 Codex 已可用。Windows 启动器需额外检查 worker 的实例标识、已注册处理器和心跳，以及 renderer 文件版本、Codex bridge 握手和程序版本。检查 Codex 服务就绪不要求账号已登录，也不自动调用付费模型；运行环境缺组件与用户尚未授权是不同状态。

### 8.5 文件锁、持久化和资源限制

新增窄接口，由 Linux 和 Windows 分别实现：

```python
file_lock(path, *, shared=False, blocking=True, timeout=None)
durable_replace(source, destination)
durable_write(path, content)
restrict_private_path(path)
spawn_limited(role, args, *, memory_bytes, cpu_seconds, wall_seconds)
```

**锁语义。** Linux 保留 `flock`；Windows 使用 `LockFileEx` 锁定同一文件约定字节范围，实现共享、独占、非阻塞和退出释放。所有调用方统一协议，不混用只支持独占的锁替代维护共享锁。Windows API 原生支持共享和独占锁。[LockFileEx 说明](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-lockfileex)

**持久化。** 临时文件与目标位于同一卷，写入后 flush，再执行替换；Windows 采用经验证的 `FlushFileBuffers`、替换/重命名及 journal 协议。对被占用文件做有界重试，失败必须返回明确错误。不得简单捕获 `O_DIRECTORY` 错误后把所有目录持久化操作当作成功，也不声称单个 Windows API 与 Linux 目录 `fsync` 具有完全相同的断电保证。恢复以记录和文件校验为依据，崩溃及虚拟机强制断电测试纳入验收。

**资源限制。** Windows 为缩略图及 PDF 提取子进程设置 Job Object 内存和 CPU 限制、墙钟超时和进程树回收；先挂起创建、加入 Job，再恢复运行，避免限制生效前执行。保留现有图片像素数、PDF 大小、页数和文本长度上限。Windows 没有可直接等价替代 `RLIMIT_NOFILE` 的简单开关，需要限制继承句柄、子进程和业务可打开资源；不得只包一层 `if os.name != 'nt'` 关闭保护。[Job Objects 说明](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)

支持范围限定本地 NTFS。网络共享、同步盘占用、超长路径和磁盘空间不足需在使用前检查；不默默截断路径或把失败附件标成成功。

### 8.6 MySQL 初始化与维护权限

使用独立 Windows ZIP 发行包，以用户进程启动，不注册全局 MySQL 服务。安装器收集其实际 DLL 依赖，检查 VC++ 运行库并随包提供离线安装组件。MySQL 官方提供 ZIP 方式及对应初始化流程。[Windows 安装说明](https://dev.mysql.com/doc/refman/8.4/en/windows-install-archive.html)

生成的专用配置至少包含：

```ini
[mysqld]
bind-address=127.0.0.1
port=<保存的专用端口>
basedir=<随包 MySQL 目录>
datadir=<当前用户 MySQL 数据目录>
character-set-server=utf8mb4
collation-server=utf8mb4_0900_bin
ngram_token_size=2
innodb_ft_enable_stopword=OFF
lower_case_table_names=1
```

使用 `--defaults-file` 指定本应用配置，避免读取系统其他 MySQL 配置；关闭本应用不使用的 X Plugin 监听等入口，实际参数名称通过锁定版本验证。

`lower_case_table_names` 在初始化前确定。Windows 的默认值及文件系统行为与 Linux 不同，该参数不能在已有数据目录上随意切换；全部现有表名及恢复库命名需纳入大小写测试。[MySQL 系统变量说明](https://dev.mysql.com/doc/refman/8.4/en/server-system-variables.html)

安全初始化采用 `mysqld --initialize` 生成临时管理员凭据，初始化日志仅当前用户可读。随后仅监听本机，使用随包客户端的过期密码连接能力完成随机凭据轮换及业务账号创建。新凭据先写入受保护的待提交记录，再变更数据库并确认，避免中断后失去可恢复的密码。完成后销毁临时凭据文件并清理或保护含临时密码的初始化日志。不得开放空密码数据库或把密码放在进程命令行。[数据目录初始化说明](https://dev.mysql.com/doc/refman/8.4/en/data-directory-initialization.html)

应用账号仅有当前业务库及约定 `gulunote_restore_` 命名空间所需权限；管理凭据只供本机初始化和明确维护使用，不提供给网页、AI 子进程或普通 worker。恢复时验证创建候选库和必要授权确实可用。

初始化和健康检查应验证 MySQL 实际版本、字符集、排序规则、ngram、停用词、schema head、业务账号权限及活动库身份，不以“端口能连接”替代数据库就绪。

### 8.7 冻结入口与进程生命周期

冻结后的 `sys.executable` 指向打包程序，不再是通用 Python 解释器；当前 `sys.executable -m ...` 必须适配。[PyInstaller 运行时说明](https://pyinstaller.org/en/stable/runtime-information.html)

统一内部角色：

```text
api-admin、api-lan、worker、migrate、codex-bridge
thumbnail、pdf-extract、backup、restore、doctor
```

未冻结时，公共 `runtime_command(role, args)` 映射到现有 Python 模块；冻结后映射到版本内的控制台程序及显式角色分派。角色白名单在代码中固定，不能把任意模块名或 Python 代码作为管理 API 参数。

窗口版入口不承担需要标准输出的子任务。PDF 提取和机器可读 CLI 由控制台入口执行，stdout 保持纯协议，日志写 stderr/文件，不能混入启动提示。

资源位置从安装根和 manifest 解析，不依赖当前工作目录。Alembic 通过显式 `script_location` 加载随包迁移，迁移入口复用当前恢复和初始化顺序。收集 worker 注册器、模块 schema、SQLAlchemy 驱动、Pillow 插件、Playwright driver、证书包和动态导入。

启动器与 supervisor 分工：启动器拥有数据库、桌面入口和维护协调；现有 supervisor 继续管理 API、worker 和 LAN。两者使用不同锁，维护时先停 supervisor，等待其释放锁，再执行备份或迁移。

停止优先使用本实例控制消息和 worker 协作停止，不把 Windows `TerminateProcess` 当成可捕获的 Unix `SIGTERM`。超时后再由 Job Object 回收受管树；数据库最后正常 shutdown。异常退出时记录未完成阶段，下一次启动先恢复，再允许写入。

多进程日志采用单独角色文件或集中日志接收，避免 Windows 多进程同时轮转同一个 `app.log` 时因文件占用失败。

### 8.8 Codex 原生服务、IPC 和隔离

保留当前 `library_id + library_epoch + provider_id` 隔离、授权 revision、取消请求、模型发现和文本调用语义。版本固定为项目当前 `0.163.0`，不绕过 `--strict-config` 校验。

Linux 继续使用 Unix socket；Windows 改用仅本机 Named Pipe：

```text
\\.\pipe\GuLuNote-<SID摘要>-<installation_id>-codex
```

管道 DACL 只允许当前用户及必要系统身份，禁止远程客户端。协议使用长度前缀 UTF-8 JSON，保持现有 256 KB 请求上限、超时、错误码和并发取消语义；接口结构相同，传输实现不同。平台专用 server 类必须延迟导入，不能在 Windows 模块导入时创建 `UnixStreamServer` 子类。

Codex 只获得本应用专用的授权、工作和临时目录。构建 `env` 时保留 Windows 所需的 `SystemRoot`、临时目录等准确项，不继承操作者的账号配置、API 密钥或工作目录；本应用自己的 Codex home 由专用配置传入，不改用户全局设置。

Docker 原来提供了文件系统隔离。Windows 以传统 Win32 AppContainer API 为候选落地机制，给 Codex 子进程明确的程序只读目录、专属授权目录及必要网络能力；不依赖预览版 Win32 打包隔离工具，不把“换一个 cwd”或“禁止工具调用”当作操作系统隔离。AppContainer 的文件和网络访问需要显式授权。[AppContainer 说明](https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-isolation)

浏览器 OAuth 回调涉及固定本机 `1455` 端口、AppContainer 回环策略和当前桥接逻辑，列为 P0 必须验证的接口。原生环境不能照搬容器的 `1455 → 1456` 转发。预研需验证官方浏览器登录、取消、超时、设备授权、退出与重新登录；端口占用时展示原因并允许用户选择设备授权，不悄悄改变官方回调地址。

如果需要宿主回调代理，只允许固定回调路径和本次授权请求，并验证不会获得数据库或主应用控制权限。不能为了登录方便设置全系统回环豁免、开放任意代理或取消文件隔离。

必须保留禁用工具配置和对未授权 RPC 的拒绝。AppContainer、句柄传递、网络、回调和该版本程序之间的组合尚未验证；预研失败时返回方案修订，不能删去 Codex 或退回要求终端用户装 Docker 后仍宣称完成本需求。

#### 8.8.1 P0 实测冲突与已授权修订（2026-11-24）

Windows 11 Pro 24H2（26100）、Python 3.12.10 和固定 Codex 0.163.0 下，AppContainer 已能运行程序，专属目录中的文件可读，知识库私有文件访问被拒绝；但 Codex 初始化失败。隔离进程内逐层检查确认，文件读写成功而 `GetFinalPathNameByHandleW(VOLUME_NAME_DOS)` 返回访问拒绝。这与 [Codex 上游问题 #45871](https://github.com/openai/codex/issues/45871)、[Microsoft MXC 问题 #694](https://github.com/microsoft/mxc/issues/694) 一致。继续增加文件目录权限不能解决系统 DOS 设备名称查询权限的问题。

用户已明确要求“先按照方案修复”，并授权在本机隔离环境中开展充分的真实测试。修订按以下边界实施：

1. 保留固定官方 Codex 制品、AppContainer、禁用工具、专属授权目录、Job Object 和命名管道边界；不取消隔离，也不要求终端安装开发工具。
2. 在安装阶段仅为 GuLuNote 专用隔离标识授予 DOS 设备名称及卷挂载管理器的必要查询权限；不授予磁盘内容读取、写入、管理或所有权权限，不修改其他应用的授权。四个对象和准确权限以预研记录列明，安装失败则阻止启用相关组件。
3. 验证仅针对 GuLuNote 隔离标识的入站本机回调辅助机制。官方回调仍使用 1455，不添加全系统或所有应用的回环豁免；Codex 到本机 API、MySQL 和管理管道的主动访问继续被拒绝。辅助进程只能处理固定标识，不能由网页传入任意 SID、命令或目标地址。
4. 如需持久辅助任务，由安装器显式创建并在卸载时清理，只承担上述固定权限；普通笔记操作及授权不要求再次提升权限。
5. 必须补齐正向文件访问、私有文件拒绝、路径规范化、官方协议初始化、浏览器回调、取消、端口冲突及主动访问管理端口拒绝测试。任何一项失败，仍不得把候选包标记为功能完整。

实现使用固定能力 `GuLuNote.Codex.PathQuery.v1`，仅向 `\GLOBAL??` 授予 `0x20003`、向固定盘符链接及 `\GLOBAL??\MountPointManager` 授予 `0x20001`、向 `\\.\MountPointManager` 授予 `0x120089`。卸载只移除准确匹配的本能力 ACE。启动任务每次开机恢复这些易失的查询权限。

程序固定安装到系统 Program Files 下的 GuLuNote 目录，拒绝 `/DIR` 覆盖和目录联接，避免普通可写路径成为 SYSTEM 任务的执行来源。回调辅助程序只识别受保护安装目录内、带本能力的 Codex AppContainer 进程。实测 Windows 的 `CheckNetIsolation -is` 使用单个全局 WFP provider，多实例会返回 `0x80320009`；因此只为实际占用官方端口 1455 的受信进程启动一个辅助实例，监听结束后解除。普通状态读取和模型调用不占用回调辅助实例。命名管道校验同用户、非 AppContainer 的服务端身份，首次实例独占管道名；中文上下文限制按 UTF-8 字节执行。

Windows 原生路径规范化、初始化、普通用户私有文件拒绝、主动回环拒绝、浏览器回调与取消已通过；多配置并存和回调切换新增回归已通过。真实模型调用、30 项 AI 流程、6 项浏览器流程，以及最终冻结安装包的安装、旧库保留、强制重启、卸载重装和跨系统恢复已实测。证据、签名状态和未具备的完整矩阵条件统一见《实施与验证记录》。

### 8.9 浏览器、资源与现有功能入口

PDF 渲染所需的 Playwright driver、Chromium revision 和字体随包交付。使用构建锁中的准确浏览器制品，不能假设目标机已安装 Chrome，也不能用开发机的浏览器缓存补全。[Playwright 打包说明](https://playwright.dev/python/docs/library#pyinstaller)

默认沿用系统浏览器访问应用，完整 Chromium 作为备用入口；必须验证中文输入法、附件下载、Markdown 渲染、Mermaid、KaTeX、内部引用和离线缓存。用户主动切换浏览器时，应说明未同步草稿属于原浏览器，不能把新浏览器的空缓存解释成数据丢失或自动覆盖。

PDF 渲染继续限制资源来源，等待字体、图片和图表就绪。Windows 不照搬 Linux 的 `--no-sandbox`；如确有兼容问题，先验证原因，不能以关闭保护作为默认解决方案。资源检查包含中文 PDF、图片、公式、图表和分页，不仅验证文件存在。

便携 ZIP 的路径和 Markdown 链接始终使用 POSIX `/`，只在实际访问本机文件时转换为 Windows 路径。将当前导出中的 `os.path.relpath` 改为包内专用的 POSIX 相对路径计算，避免生成 `%5C` 链接而使重新导入丢失附件或引用。导出文件名还需处理 Windows 保留设备名、尾随空格/点和大小写碰撞；通过确定的安全名称及清单映射保留原笔记标题、原附件名和目录信息，不修改业务名称。测试覆盖从 Windows 导出后在两种系统上解包及重新导入。

新增 Windows 维护能力通过本机启动器提供原生文件选择与恢复确认。现有设置页面根据 bootstrap 的可选 `desktop_management` 能力显示 Windows 操作说明及入口；Linux 缺省为关闭，保持现有流程。

网页如需请求打开维护窗口，新增的本机接口只能表达固定动作，例如：

```text
POST /api/v1/runtime/desktop-action
action = open_backup | open_restore | open_connection | open_diagnostics
```

该接口仅注册于管理入口，沿用 Origin、CSRF 和 operation_id 校验。不得接受命令、可执行文件路径或任意 URL；文件选择和最终确认在本机窗口完成，LAN 客户端不可调用。

局域网向导保存证书与网络配置后，协调重启 LAN 入口；更新 hosts/origins 时同步相关进程。监听状态要反映真实证书和防火墙结果。签发私有证书所用的根私钥留在本机受限目录，只导出供信任的公开证书；不自动给所有系统安装根证书。

### 8.10 安装器、升级状态和交付门禁

Inno Setup 使用固定 `AppId`、明确架构和系统版本要求，默认安装到程序目录；确需安装系统运行库时请求管理员权限，普通运行入口必须降回原始用户。该安装权限行为可由 Inno Setup 的 `PrivilegesRequired` 明确控制。[Inno Setup 说明](https://jrsoftware.org/inno-setup/documentation/topic_setup_privilegesrequired.htm)

安装器包含：程序文件、全部随包运行组件、快捷方式、卸载登记、安装日志和运行库检测。使用准确组件检测和安装返回码处理，已有更高版本的兼容运行库不得被降级覆盖；需要重启的返回码应显示并完成后续流程，不能伪报安装成功。

程序与数据升级分离：安装器不以管理员身份遍历各用户知识库；新版本的用户数据迁移由该用户首次启动时执行。其他 Windows 用户仍在运行旧版本时，旧版本目录不能被强制删除，版本清理必须检查仍在使用的进程。稳定入口及其共享运行时如仍被其他用户占用，本次安装停止替换并提示先正常退出，不强制结束其他会话或混用新旧入口文件。

升级 journal 至少保存旧/新程序版本、旧/新 schema、附件代际、保护备份位置、阶段和校验结果。程序版本与活动库指针的变更需要统一恢复决策，不能只写一个 `active_version` 后便启动。

发布前检查分为：

```text
源码与依赖一致性
  + 静态资源和原生依赖完整性
  + 冻结产物冒烟
  + 干净 Windows 安装验收
  + 真实 AI、局域网与跨平台备份证据
  + 升级、卸载、异常恢复验证
  + 签名状态、校验值和随包许可证
```

上述任一必需项失败或缺少证据，`release.ps1` 返回非零，不创建正式交付目录。内部候选和正式交付的标识必须明确区分。

## 九、输出效果示例

| 场景 | 预期表现 |
|---|---|
| 无开发环境的干净 Windows 首次安装 | 安装成功；启动时自动建库、迁移并打开真实笔记页面 |
| 目标机断网 | 基础笔记、附件、检索、PDF、备份恢复可用；AI 显示需连接外部服务 |
| 双击快捷方式两次 | 复用同一实例和数据库，只打开应用 |
| 系统已有 MySQL 占用 3306 | 应用使用自己的端口及数据目录，不影响原服务 |
| 后续启动时前端固定端口被占用 | 明确报告占用，保留原 origin 和草稿，提供重试 |
| 上传图片 | 原图保存，后台缩略图生成正常，重启后仍可访问 |
| 读取 PDF / 导出 PDF | 提取与渲染子进程正常运行，中文、图表及图片可见 |
| 首次登录 Codex | 原生桥接服务已就绪，用户只需完成自己的官方授权 |
| 选择完整备份 | 自动进入维护状态，完成后恢复服务并显示文件位置 |
| 从 Ubuntu 恢复 | 预检通过后恢复真实笔记及附件；提示重新连接 AI |
| 新版本迁移失败 | 保留旧版本和旧知识库，显示恢复结果及诊断编号 |
| 卸载后重新安装 | 默认找到原用户数据；不得重建空库覆盖原库 |

候选构建日志示例：

```text
[通过] 依赖与源码版本校验
[通过] 前端及离线资源完整性
[通过] 冻结 API、worker、缩略图、PDF 及迁移冒烟
[完成] 候选安装包已生成
[待验收] 干净 Windows、真实 AI、局域网和升级回归
```

最后一行未完成时，只能称为候选包，不能输出“功能完整验收通过”。

## 十、兼容性与影响评估

### 10.1 对现有业务功能的影响

保留业务 API、数据库字段、笔记 revision、operation_id、任务幂等与来源校验规则。平台适配应位于文件、进程、IPC 和部署层。新增桌面管理能力不赋予普通 AI 或 LAN 请求额外权限。

### 10.2 对当前工作区和已有分支的影响

任务开始时为 `main...origin/main [ahead 59]`，存在以下已有删除：

```text
.dockerignore
.env.example
frontend-patches/README.md
frontend-patches/integration.patch
```

这些变化不属于本需求，不恢复、不提交、不删除对应历史。方案编写已新建 `feature/windows-installer`，已有修改原样保留。

### 10.3 对现有配置的影响

Ubuntu 和 Compose 继续接受现有环境变量。Windows 新增的配置转换仅在安装版启用，不要求 Linux 用户迁移为 JSON 配置或更改数据库。

自动生成的 origin、渲染地址、证书路径和数据目录保持单一来源，不在多个脚本里分别维护默认端口。

### 10.4 对数据库和备份的影响

业务表结构不因打包而改变。MySQL Windows 的表名大小写设置与 Linux 不同，但业务字符串继续采用既有排序规则，逻辑备份须双向验证。

恢复仍建立新库并切换代际。Windows 对恢复权限、文件替换和异常中断进行适配，不能降低现有校验或直接执行备份包内任意 SQL。

### 10.5 对前端、离线缓存和浏览器的影响

界面继续同源访问后端，保留现有 CSRF、Service Worker 和 IndexedDB 流程。桌面安装不等于改变离线承诺：已缓存内容可离线访问，未缓存正文不会因有安装包就自动获得。

地址、浏览器配置和缓存清理策略必须稳定；恢复、升级和更换浏览器不得无提示丢弃未同步内容。前端调整仅限维护入口、Windows 指引及必要的能力识别。

### 10.6 对 Codex 和局域网的影响

Codex 取消 Docker 作为终端依赖后，必须补齐 IPC、文件隔离、授权目录和登录回调。工具禁用、来源范围与写入确认保持原语义。

局域网功能继续默认关闭。Windows 增加配置向导及特定防火墙规则；仍是个人可信局域网使用，不新增公网账号系统。

### 10.7 对安装体积和运行性能的影响

MySQL、Chromium、Python 和 Codex 会使安装包达到较大体积；本方案不在未构建前承诺具体 MB 数。构建清单应记录各组件压缩前后大小、冷启动耗时、空闲内存和 PDF 导出耗时。

仅运行必要组件，Codex 会话按需创建；关闭网页不意外终止后台任务。压缩优化不能删除 PDF、中文字体、数据库插件或 Codex 所需文件。

### 10.8 对构建和运行环境的影响

Linux 构建容器继续承担现有后端、前端及 Compose 回归；Windows 制品在隔离 Windows 构建环境中产生，GUI、安装器和真实系统行为在 Windows VM 或实机验证。

项目开发规范要求在容器内验证，但 Linux 容器无法代替 Windows 原生系统验收。终稿应明确：容器回归继续执行，Windows 目标环境作为本需求的必要补充；不能仅因容器测试通过便认定 Windows 通过。方案阶段没有启动系统服务或安装新的打包工具。

## 十一、主要风险与控制措施

| 风险 | 影响 | 控制措施 |
|---|---|---|
| Linux API 在 Windows 导入失败 | 启动或特定功能报错 | 全量检查平台依赖；共享抽象；冻结产物逐角色运行 |
| 冻结后误用 `sys.executable -m` | 递归启动或子任务缺失 | 角色白名单和统一命令构造；验证标准输出与退出码 |
| 动态模块、字体或浏览器漏打包 | 页面能打开但 AI、缩略图、PDF 失败 | 资源清单和真实功能测试，不以首页健康检查代替 |
| 文件锁语义缩水 | 维护与写入并发，损坏数据 | 验证共享/独占、非阻塞、跨进程与进程崩溃释放 |
| 删除持久化操作以兼容 Windows | 断电后 journal 或附件不一致 | NTFS 持久化适配、校验、故障注入和恢复检查 |
| 端口自动变化 | 浏览器草稿像是消失 | 首次选址后固定 origin；冲突显式处理 |
| MySQL 首次配置中断 | 凭据不一致或重复建库 | 分阶段 journal、凭据轮换恢复、幂等校验 |
| 附件或备份落在不同卷 | 替换失败、半成品误认为完成 | 同卷暂存后提交；跨卷操作单独复制校验再发布 |
| Windows 文件占用及杀毒扫描 | 升级、轮转或导出失败 | 关闭拥有者、有界重试、保留原文件和恢复入口 |
| Codex 原生隔离及 OAuth 不兼容 | 账号接入缺失或隔离退化 | P0 真实验证；失败阻止完整版本发布，不能关功能交付 |
| 升级直接修改旧数据库 | 新版失败后旧版也无法运行 | 保护备份、候选代际迁移、程序与库指针共同恢复 |
| 管理员安装初始化了错误用户数据 | 正常用户启动后找不到原库 | 用户数据只在该用户普通权限启动时初始化 |
| 缺少运行库或出现重启要求 | 干净系统安装失败 | 随包离线依赖、准确探测和返回码处理 |
| 外部 AI 账号、网络或手机未具备 | 无法完成真实功能验收 | 区分模拟测试与真实证据；缺项保留候选状态 |
| 依赖版本或再分发材料不完整 | 制品不可追溯或无法正式交付 | 精确锁定、哈希、LICENSE/NOTICE 与所需对应源码信息 |
| 实现规模超出脚本任务预期 | 后端改造被遗漏或随意简化 | 一个需求内分阶段交付，完整验收后才作为安装版发布 |

## 十二、测试与验收方案

### 12.1 单元测试

针对新增或改变的行为编写测试，重点覆盖真实风险，不为静态配置和简单转发重复堆叠测试。

1. **跨平台锁及持久化**：共享写入、维护独占、超时、崩溃释放、临时文件清理、替换失败、恢复记录校验。
2. **冻结角色分派**：API、worker、迁移、缩略图、PDF、备份、恢复的参数、资源定位、stdout 和非零退出；拒绝未知角色。
3. **初始化恢复**：每个初始化阶段中断，重启后不覆盖数据、不产生固定密码、不遗留空密码服务。
4. **配置和 origin**：首次端口选择、绑定竞争、后续冲突、中文路径、错误编码、配置损坏和旧格式升级。
5. **数据库与维护**：账号权限、恢复新库、大小写、迁移 head、活动指针和保护备份失败时的停止行为。
6. **进程限制**：超大图片、恶意/损坏 PDF、CPU 和内存超限、超时、关闭应用后的子进程回收。
7. **IPC 与授权边界**：跨用户 Named Pipe 访问拒绝、超大/无效请求、取消、版本不匹配、凭据不入日志、未授权 RPC 拒绝。
8. **安装升级状态**：新旧程序与库不匹配、切换中断、磁盘不足、文件占用、其他用户仍运行旧版本。
9. **发布门禁**：缺资源、锁文件不完整、哈希错误、dirty 标记、签名状态与配置不一致、报告缺项或不匹配均拒绝晋级。

原有 `tests/` 和前端测试仍需执行；受影响测试补充 Windows 语义，不能因失败统一添加 skip。仅纯 Linux 部署脚本测试可在 Linux 环境执行，并保留明确归属。

### 12.2 构建与测试命令

以下为计划接口，实施完成后需在交付说明中写入实际执行记录。

```powershell
# Windows：在准备好的构建环境生成候选包。
.\packaging\windows\bootstrap-build.ps1 -CachePath D:\GuLuNoteBuildCache
.\packaging\windows\fetch-deps.ps1 -CachePath D:\GuLuNoteBuildCache
.\packaging\windows\build.ps1 -Version 0.2.0 -Configuration Candidate `
  -CachePath D:\GuLuNoteBuildCache -Offline

# 安装到与构建机分离的、可回滚的干净 Windows VM 后执行。
.\packaging\windows\acceptance.ps1 `
  -InstallerPath .\dist\windows\0.2.0\candidate\GuLuNote-0.2.0-windows-x64-setup.exe `
  -Profile CleanOffline `
  -EvidencePath D:\GuLuNoteAcceptance\offline

.\packaging\windows\acceptance.ps1 `
  -InstallerPath .\dist\windows\0.2.0\candidate\GuLuNote-0.2.0-windows-x64-setup.exe `
  -Profile Full `
  -EvidencePath D:\GuLuNoteAcceptance\full

# 完整验收后验证同一个最终制品，不重新生成另一份包。
.\packaging\windows\release.ps1 `
  -CandidatePath .\dist\windows\0.2.0\candidate `
  -AcceptanceReport D:\GuLuNoteAcceptance\full\report.json
```

Linux 回归在项目开发容器中执行，数据库和数据目录必须是独立测试资源：

```bash
python -m pytest
npm --prefix front ci
npm --prefix front run typecheck
npm --prefix front test
npm --prefix front run build
git diff --check
```

调用 pytest 前必须满足 `tests/conftest.py` 的测试库约束：`GULUNOTE_MODE=test`、测试目录包含 `test`、库名前缀为 `gulunote_test`；由验收封装创建并迁移测试库，禁止把已有知识库连接信息传入。

`CleanOffline` 在没有开发工具和下载缓存的目标 VM 中断开外网，验证安装及本地业务；`Full` 汇总 Windows 各场景、真实 AI 和手机测试的证据。自动脚本不能替用户输入账号凭据或假造人工结果；缺少真实授权时对应项目保持“未验证”。

### 12.3 验收标准

| 编号 | 验收项目 | 通过条件 |
|---|---|---|
| W01 | 干净系统安装 | 受支持 Windows Home/Pro x64，未装 Python、Node、MySQL、Docker、WSL，安装后创建真实知识库 |
| W02 | 离线完整性 | 断网完成安装、首次启动、图片缩略图、PDF 导出和备份恢复，无运行依赖下载请求 |
| W03 | 基础笔记 | 创建、重命名、编辑、保存、目录移动、标签、回收站、历史恢复与引用保持原行为 |
| W04 | 检索和待办 | 中文/英文搜索、筛选、任务建立和状态修改可用；实际数据库参数正确 |
| W05 | 附件与文档 | 上传、下载、图片缩略图、已有支持格式预览和 PDF 文字读取成功，异常文档不破坏服务 |
| W06 | 导入导出 | Markdown、便携包、PDF 可生成和重新导入；中文、图片、公式、图表和内部链接核对通过 |
| W07 | 离线与同步 | 已缓存资料离线可读、草稿保留、重连同步及冲突处理正确；未缓存内容提示准确 |
| W08 | 完整备份恢复 | Windows 内恢复和 Ubuntu ↔ Windows 双向逻辑恢复通过；数量、正文、附件 SHA-256、历史和引用一致 |
| W09 | API 接入 | 使用真实授权的测试服务完成连接、模型选择、问答和失败提示；秘密不出现在产物或日志 |
| W10 | Codex 接入 | 真实浏览器登录、设备授权、取消、退出、重新登录、模型列表及至少一次真实回答通过 |
| W11 | AI 全流程 | 分析、归类建议与确认、基础/分步问答、来源回跳、资料发现、合集、复习卡、选段编辑及自动规则按现有边界工作 |
| W12 | AI 写入保护 | 来源变化、revision 变化、取消、重试和过期结果处理正确；模型不能绕过确认写入 |
| W13 | 局域网 | Android 与 iOS 真实设备完成证书信任、访问、保存、离线/重连；LAN 无本机管理能力，关闭后停止监听 |
| W14 | 启停与隔离 | 重复启动不产生多实例；其他 MySQL/应用不受影响；正常退出与崩溃后无不可控残留进程 |
| W15 | 路径与权限 | 标准用户运行；中文用户名、空格路径、受限安装目录和 Windows 文件占用场景通过 |
| W16 | 端口与网络异常 | 首次冲突自动处理；后续 origin 冲突保留草稿并明确失败；AI 断网、超时和代理场景可诊断 |
| W17 | 升级与回退 | 旧版有真实样例数据和草稿，新版正常升级；迁移中断、验证失败可恢复旧版本与旧库 |
| W18 | 卸载重装 | 默认保留所有用户数据；重装找到旧库；不删除其他应用、证书或防火墙规则 |
| W19 | 安全与故障恢复 | 管道 ACL、Codex 文件隔离、资源限制、恢复 journal、磁盘不足和 VM 强制断电恢复验证通过 |
| W20 | Ubuntu 回归 | 原生及 Compose 启动、后台任务、AI 通信、PDF、备份恢复和测试继续通过 |
| W21 | 交付可追溯 | 最终安装包与报告哈希一致，签名状态如实记录，清单无秘密/测试数据，支持矩阵与真实证据一致 |

验收证据包含系统版本、安装包 SHA-256、源码提交、用例结果、必要截图及脱敏日志。模拟服务可以证明错误处理和协议逻辑，不能代替 W09、W10 的真实服务验收。

不能以“无已知问题”替代本表。任何必需功能失败或未验证，交付状态保持候选；在取得缺失条件前不承诺所有 Windows 环境下绝对零故障。

## 十三、预计开发计划

### 13.1 旧分支保留策略

保留现有 `main`、59 个本地领先提交和任务开始前的四项删除。方案及后续实现只在本需求分支进行，不 reset、不清理用户已有修改，不自动推送或发布。

如果构建要求干净检出，使用明确提交的临时 worktree/独立构建检出；不能为了构建成功撤销当前用户修改。

### 13.2 新开发分支

初始实现分支为 `feature/windows-installer`；本轮修复与 0.2.0 迭代分支为：

```text
feature/windows-iteration-0.2
```

本节保留最初开发计划及格式；实现以已授权方案为依据，当前完成情况以《实施与验证记录》和同一制品的证据为准。

### 13.3 Commit 数量和信息

建议实现阶段拆为 7 个职责明确的 commit，每个提交包含对应验证，不为凑数量拆分无意义改动。

#### Commit 1：跨平台运行基础

```text
feat(runtime): add Windows locking, durable storage and process adapters
```

覆盖锁、持久化、UTF-8、进程限制、角色分派及对应测试；先验证 Linux 行为不变。

#### Commit 2：Windows 启动与数据库管理

```text
feat(desktop): manage bundled MySQL and Windows application lifecycle
```

覆盖路径、ACL、凭据、初始化状态、端口、就绪检查、托盘和停止流程。

#### Commit 3：Codex 原生接入

```text
feat(codex): support isolated Windows bridge and native authentication
```

覆盖 Named Pipe、版本校验、隔离、环境和授权回调；保留 Unix transport。

#### Commit 4：维护及完整功能适配

```text
feat(desktop): integrate maintenance, LAN setup and packaged rendering
```

覆盖完整备份恢复、升级恢复协议、局域网向导、桌面操作入口、PDF 和冻结子任务。

#### Commit 5：安装包构建

```text
build(windows): add locked offline packaging and installer scripts
```

覆盖 PowerShell、锁文件、spec、安装器、签名和发布门禁。

#### Commit 6：安装生命周期验收

```text
test(windows): cover clean installation, migration and recovery lifecycle
```

覆盖独立验收工具、证据结构和异常场景；真实服务结果保留脱敏证据，不提交秘密。

#### Commit 7：使用与交付说明

```text
docs(windows): document build, deployment and validated support matrix
```

覆盖构建环境、终端使用、故障定位、支持范围和最终验证结果。不添加工具署名或无关 trailer。

### 13.4 预计文件范围

预计新增：

```text
packaging/windows/*
backend/app/platform/{__init__,locks,files,processes}.py
backend/app/desktop/{__init__,entry,config,lifecycle,database,maintenance,ui,lan,security}.py
backend/app/codex_bridge/transport.py
tests/test_platform_runtime.py
tests/test_windows_lifecycle.py
tests/test_windows_codex.py
tests/test_packaged_resources.py
```

预计修改：

```text
backend/app/core/config.py
backend/app/main.py
backend/app/infrastructure/runtime_gate.py
backend/app/supervisor/main.py
backend/app/supervisor/backup.py
backend/app/worker/main.py
backend/app/modules/assets/{service,thumbnail}.py
backend/app/modules/ai/{codex,documents,pdf_extract}.py
backend/app/modules/transfer/{archive,service}.py
backend/app/modules/sync/routes.py
backend/app/codex_bridge/{server,protocol,auth_relay}.py
scripts/{migrate,stop_native}.py
front/src/components/ServerSettings.tsx
front/src/pages/Settings.tsx
contracts/openapi.json
pyproject.toml
README.md
.gitignore
相关现有测试
```

`requirements.lock`、Playwright 版本和现有 Docker 文件仅在 Windows 依赖验证证明必须调整时修改，并记录影响。`contracts/openapi.json` 只同步实际新增的管理接口和能力字段。

预计不修改业务表结构、既有笔记和 AI 数据语义，不恢复已删除文件，不批量整理历史文档，不提交下载缓存、构建产物或用户数据。

### 13.5 预计代码规模

这是跨平台运行与交付需求，生产代码规模预计超过开发规范中的 1000 行预警值。应拆成可验证阶段，不能把必要功能删除以满足行数，也不能只增加安装脚本后宣称完成。

| 类型 | 初步规模估计 |
|---|---:|
| 平台适配及现有运行代码修改 | 约 500～900 行 |
| 启动、数据库、维护、原生 UI 与 Codex 隔离 | 约 1400～2400 行 |
| 构建、安装器、资源校验和发布脚本 | 约 600～1000 行 |
| 单元与安装验收代码 | 约 1000～1700 行 |
| 文档与依赖清单 | 约 300～600 行，方案正文另计 |

数字用于识别工作范围，P0 后按实测修正；不以自动生成文件和第三方二进制膨胀代码量。先按一个 Feature 分支分阶段实现，若 P0 发现独立职责必须分 PR，再提出具体拆分，不预先扩大为多个产品需求。

### 13.6 预计执行顺序

1. 审查本方案，确认 Windows 支持矩阵、安装权限和目标环境安排；
2. **P0 预研**：在隔离 Windows 验证固定版本 wheel/MySQL、冻结角色、NTFS 锁与持久化、Codex AppContainer + 官方登录；记录通过/失败，未通过则修订方案；
3. 建立依赖锁和干净构建环境，补齐实际 URL、SHA-256、许可证和工具版本；
4. 实现跨平台基础并运行 Linux 容器回归；
5. 实现启动器、专用 MySQL、初始化、就绪和停止；
6. 完成 Codex IPC、隔离和真实授权验证；
7. 完成 PDF、附件、维护、升级及局域网配置；
8. 编写打包脚本、资源清单和安装器，生成内部候选；
9. 完成干净 Windows 离线安装及完整功能验收；
10. 完成 Ubuntu 双向备份、Ubuntu/Compose 回归、升级失败及卸载重装；
11. 对最终候选完成签名状态记录、证据绑定与 Diff 审查，按职责提交；
12. 通过本地发布门禁后生成正式交付目录，报告支持范围及所有验证结果。

P0 的关键阻断项是 Codex 隔离与登录、平台文件语义和固定版本依赖可用性。不能把这些问题推迟到安装包完成后再决定是否删功能。

### 13.7 预计工作量

在具备 Windows 测试镜像、构建权限、真实 AI 测试账号和手机设备的前提下：

| 阶段 | 初步估计 |
|---|---:|
| P0 平台及 Codex 预研 | 2～4 个工程日 |
| 跨平台基础、启动与 MySQL | 3～5 个工程日 |
| Codex、维护、升级和局域网 | 4～7 个工程日 |
| 打包、签名和离线构建 | 2～3 个工程日 |
| Windows 全量验收、Ubuntu 回归及修复 | 4～6 个工程日 |
| 合计 | 约 15～25 个工程日 |

估计不包含等待账号、签名证书或外部环境的时间。P0 发现 AppContainer 与官方登录不兼容、缺少 Windows wheel 或升级恢复无法满足要求时，应基于实际结果重新估计，不沿用原数字承诺完成时间。

## 十四、方案取舍结论

### 14.1 为什么推荐原生完整安装包

1. 终端用户只需安装和启动，不承担开发环境准备；
2. MySQL 和现有业务模块可继续复用，减少数据和功能迁移风险；
3. 数据目录、进程生命周期和升级恢复有明确归属；
4. 离线依赖清单与干净系统测试能够验证“开箱即用”；
5. Windows 适配集中在必要模块，Ubuntu 与 Compose 路线继续受回归保护；
6. 安装包、源码、依赖与验收证据能够相互对应。

### 14.2 为什么保留网页界面和 MySQL

本需求的目标是让现有应用在 Windows 完整部署。现有浏览器界面已包含编辑、AI、导出和离线功能，继续使用可减少一套桌面 WebView 的行为差异。

MySQL 已参与表类型、排序规则、检索索引、事务和恢复流程。换用 SQLite 会增加另一项数据层迁移需求，也不消除文件锁、子进程、PDF 或 Codex 的平台适配工作。

因此，首版使用启动器改善安装和运行体验，保留真实业务架构；以后是否增加独立桌面窗口，应基于使用反馈单独评估。

### 14.3 与其他打包方式相比的最终取舍

| 方案 | 主要取舍 | 本轮选择 |
|---|---|---|
| 仅生成 `.bat` / 前端快捷方式 | 目标机仍需手工安装和配置服务 | 不满足需求 |
| 安装 Docker Desktop / WSL 再启动 Compose | 复用部署较多，但引入虚拟化、系统配置及重启前提 | 不作为终端路线 |
| Tauri / Electron 外壳 + 远端服务 | 形成桌面窗口，但本机独立部署问题仍需解决 | 本轮不引入 |
| SQLite 桌面改造 | 可减少独立数据库进程，但数据层改造和兼容范围扩大 | 本轮不引入 |
| 原生 Python + 随包 MySQL 和组件 | 包体较大，需要真实平台适配；能够保留完整业务及离线部署 | 推荐 |

推荐路线接受较大包体和跨平台适配成本，换取终端配置简单及功能一致。其可交付性仍须由 P0 和完整验收验证，不能将选型判断写成已经通过的实测结论。

## 十五、最终结论

建议按本方案推进 Windows 安装包需求。

最终交付遵循以下规则：

```text
打包目录：packaging/windows/
主构建脚本：build.ps1
安装形式：单个离线 setup.exe
应用运行：原生 Windows，终端无需 Docker / WSL / 开发环境
界面：复用 React 网页，桌面快捷方式负责启动和打开
数据库：随包专用 MySQL，保持现有数据与备份契约
完整组件：API、worker、附件、PDF、Codex 和局域网支持
数据保护：程序与数据分离，维护互斥，升级可恢复，卸载默认保留
正式完成：同一制品通过完整 Windows 验收和 Ubuntu 回归
当前状态：0.2.0 已实施并完成 Windows 11 Pro 使用测试；完整发布矩阵仍有未具备的外部条件，详见验证记录
```

本需求的完成标准是用户在受支持的干净 Windows 上安装后能够使用完整应用，并具备升级、维护和恢复能力。打包脚本、运行适配与验证证据需要共同交付。
