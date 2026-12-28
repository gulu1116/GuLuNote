# GuLuNote Windows 安装与构建

下列文件名为 0.8.2 候选构建示例。已发布的 0.4.1 不含 GuLuNote Maintenance 入口。

**`GuLuNote-0.8.2-windows-x64-setup.exe`**

安装器包含应用、Python 运行环境、MySQL、PDF 渲染组件及 Codex。安装后由桌面快捷方式启动服务并打开浏览器，终端电脑无需 Python、Node.js、Docker 或 WSL。

## 安装和使用

1. 在 Windows 11 x64 电脑上双击安装包，按提示确认安装。
2. 全新安装时从安装向导或开始菜单打开 **GuLuNote Maintenance**，选 1，输入 `NEW` 明确新建空库。退出维护后再启动 GuLuNote。若新建在保存配置时中断，选 5 查记录。只有 initialized 可再次选 1 输入 NEW，系统核验原实例、目录和完整初始库后补记配置。creating 或未知资料请保留现场，勿删目录强行新建。
3. 浏览器打开后即可创建笔记；需要 AI 时，在“设置与数据 → AI 服务”登录自己的账号或添加 API 服务。

程序位于 `C:\Program Files\GuLuNote`，数据位于 `%LOCALAPPDATA%\GuLuNote`，使用本地 NTFS 磁盘。安装需要一次管理员授权，日常使用支持普通用户及中文用户名。关闭浏览器后服务继续运行，在托盘菜单选择“退出”即可停止。

升级前同步或导出所有设备的草稿，记录未联系上的设备。退出 GuLuNote，再运行新安装包。卸载保留个人知识库。网页设置可进入本机窗口创建完整备份或查看恢复预览，正式操作需退出后进入离线维护。换机后重新连接 AI 账号。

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
.\packaging\windows\build.ps1 -Version 0.8.2 -CachePath $BuildCache
```

升级构建使用 `-TrialBuilds` 指定逐一独立核准的旧版完整冻结目录，可传路径数组。只使用已核对来源和发布摘要的副本。构建把软件版本、源码提交、迁移头、CLI 与完整目录摘要写入新清单。未提供匹配项时不能切换其他构建的旧库。安装目录按版本加 CLI 和清单摘要区分，同版安装也保留先前不同构建。不可手动移动旧目录或用其他程序改名代替。

已有完整 Python 和 npm 缓存时，加上 `-Offline` 即可离线构建。每次构建使用独立输出目录；重做同一版本时，先清理该版本上次生成的构建目录。

脚本依次完成源码与依赖校验、前端构建、运行组件收集、冻结程序测试和安装器编译。产物位于：

```text
dist/windows/0.8.2/candidate/
├── GuLuNote-0.8.2-windows-x64-setup.exe
├── candidate.json
└── payload-manifest.json
```

`candidate.json` 记录安装包哈希、签名状态与源码提交；`payload-manifest.json` 记录随包组件和文件校验值。需要代码签名时，构建命令可增加 `-SigningProfile`。

## 安装验证

在独立 Windows 测试机上安装同一份安装包，检查首次启动、笔记、附件、PDF、AI、局域网、备份恢复及升级保留数据。基础安装与维护检查可运行：

```powershell
.\packaging\windows\acceptance.ps1 -InstallerPath 'D:\GuLuNote-0.8.2-windows-x64-setup.exe' -EvidencePath 'D:\GuLuAcceptance'
```

默认的 `CleanOffline` 会执行断网试恢复。云端流水线用 `-Profile Connected` 验证安装、读写、随包浏览器、备份和恢复预览，核对预览中的备份哈希。断网测试机可使用 `-Profile Full` 继续验证离线试恢复。后两种模式都需通过 `-TestPython` 指定已安装锁定依赖的 Python。

`tests/` 中还提供服务、浏览器、真实 AI 和安装生命周期检查。测试记录与安装包 SHA-256 对应保存。完整发布矩阵通过后，使用 `release.ps1` 汇总同一份安装文件与报告。日常使用的安装文件本身不需要这些测试工具。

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
| 进入键盘菜单 | `maintenance` |
| 全新安装 | `maintenance initialize --confirm NEW` |
| 升级或回退预览 | `maintenance upgrade` 或 `maintenance rollback` |
| 整库恢复预览 | `maintenance restore --input D:\备份\gulunote.zip` |
| 确认预览 | `maintenance prepare --preview-id <预览号> --confirm <预览摘要>` |
| 查记录与检查点 | `maintenance records` |
| 中断后核验 | `maintenance recover` |
| 续作 | `maintenance resume --preview-id <预览号> --confirm <预览摘要>` |
| 回退二次确认 | `maintenance confirm-rollback --preview-id <预览号> --confirm <保全摘要>` |
| 验真后核对放写范围 | `maintenance release --preview-id <预览号>` |
| 确认放写 | `maintenance release --preview-id <预览号> --confirm <本次放写确认摘要>` |
| 停止 | `stop` |

例如查看当前状态：

```powershell
& "$env:ProgramFiles\GuLuNote\GuLuNote.Cli.exe" status --json
```

### 离线处理顺序

1. 退出应用，等待服务停止并断开外部网络，仅保留本机回环。菜单选 2 升级、3 恢复或 4 回退。维护仅按需启动本机私库。程序版本相同也要检查库结构。旧版替换开关和直接启动上一版的开关均已关闭。
2. 核对版本、库、世代、水位、空间、对象和文件差异、授权和作业失效范围。浏览器未同步草稿不在包中。键入界面给出的确认码才执行，留空返回。脚本应在人工核对后填入本次 `preview_id` 和完整 `confirmation`。原库变化或原路径换包须重新预览。
3. 菜单选 5 查看记录。原套保全包位于个人数据目录 `library\backups\<预览号>\before.zip`，同目录 `trial-originals` 为试恢复原件。回退还会生成 `delta.json`，记录与新套基线相比的变化。保留新旧套件、保全包和记录，新增内容可从新套保全包单独找回。切勿运行包内 SQL。
4. 退出后再次打开菜单，选 9 可按原号重新打开尚未执行的预览。复制中断时先选 6 核验，选 5 查看失败记录和检查点。`can_resume` 为真时可选 7，系统仍会复核全部绑定值。结构变换中断请保留半成品并重新预览，使用全新候选。证据不明时保持维护，不手动改指针或日志。
5. 回退在 `preserved` 停下，核对新套保全包、试恢复、增量和旧版无法表达的内容后选 8。脚本需另填 `preservation_confirmation`。其间有新写入必须重新预览和保全。切换到 `verified` 表示完成验真，保持停写，不自动启动服务。

### 验真后的写入许可

仅在已获准的隔离验收副本执行。真实旧库保持停写。先用菜单 5 核对 `restore-journal` 的 `id`、目标槽、水位和 `verified` 状态。此时运行日志为 verified、保全目录日志为 switching，不能直接预览回退。可先选 10 取回资料。用完成切换的同一安装槽，在应用已退出且外网断开的条件下操作。

1. 选 11，或执行上表不带 `--confirm` 的 release。核对原套和目标构建、库、世代、原件位置、基线及保全包。来源、试恢复、活动指针、零首写或水位不符均停止。留空取消。
2. 明确同意后输入界面给出的码，或在同一命令追加 `--confirm` 和**此次放写**返回的完整 `confirmation`。升级、恢复、回退或取回的确认值均不可代用。若结果不明，先查 5。若有维护意图先选 6 恢复核验。同号同确认重试只取已生效回执。其他情况保留现场，不修改记录。
3. 仅当已核对 `released` 且无维护意图时退出维护，启动 GuLuNote 或使用 `start`。许可本身不创建业务内容。后台也可能成为首写，首次提交时自动记录水位。核对启动的库和版本，再从正常页面新建笔记或附件并重启核读。
4. 需要回退时先同步、导出草稿并停服。按上节选 4、确认保全、核对增量、选 8。若保全后又写入，旧确认失效，重新预览和保全。回退产生新的验真套件，仍须按本节重新核对和确认许可。退回前的新写内容请从其独立保全包取回。

### 旧程序隔离试恢复

控制器先核构建和实际数据库结构，确认后再核断网状态。只在新分配的空试恢复库内，匹配程序执行建表，当前程序按原结构装回数据及原件，匹配程序换用只读账号导出并由当前程序逐项比对。0016 使用原版迁移角色，0017 要求匹配构建支持独立建表角色。仅向试恢复账号授权该库，结束后回收账号。不启动旧业务、后台或整库替换命令。

旧构建缺失、存在多个未区分的构建、未核准、角色不兼容或回读不符时停止。保留所有套件，返回菜单查记录。中断后先核验，再按原确认续作或生成新预览。已有旧版本指针时，只有离线控制器可按已核实的对应构建读取来源，普通启动仍要求活动套件匹配。

### 验真后取回资料

切换已到 `verified` 时，普通启动保持停写。请退出后选 10。控制器独占核对原套、候选零新写、双日志、试恢复库与保全包，显示两套正文及原件摘要。留空回到菜单，不切换指针。输入确认码后在本次备份下的全新私有目录另存原套 Markdown、原件和完整保全包。命令行使用 `maintenance retrieve --preview-id <预览号>`，确认时追加 `--confirm <此次核验摘要>`。输出含正文，请勿转发。证据缺失或不一致请保留现场，不手改指针。

另存时先写入 `library\backups\<预览号>\incomplete-retrieval-<编号>`。只有正文、原件和 `before.zip` 都写齐且逐件核对后，才改名为 `retrieved-<编号>`。空间不足或中断后，可按提示路径定位未完成目录。请保留原保全包，确认空间足够后重新取回。重试使用新目录，已有副本保持不变。

安装冒烟在全新测试目录中验证至 `verified`。待单独授权放写后，在原一次性测试环境运行 `tests/verify_restored.ps1 -EvidencePath <原证据目录>` 复核正文、附件摘要和缩略图。使用 Python 验收脚本的环境另以原参数加 `--verify-restored` 复核。

### 从 Windows 验收流程取回候选包

在 Windows 安装验收工作流中手动运行所需分支，会额外执行前端单元测试和独立 MySQL 回归。默认不上传安装包。需要在其他系统取回时，填写 `recipient`，内容为接收方临时 X.509 加密证书的 Base64 编码 DER 公钥证书。私钥仅留在接收端。自动推送触发的运行不产生下载文件。

实装、重启及回归成功后，工作流核对提交和安装器哈希，保留加密的 `candidate.cms` 一天。在接收端用 `openssl cms -decrypt -inform DER -binary -in candidate.cms -recip cert.pem -inkey key.pem -out candidate.zip` 解密。在运行前，将解压得到的 EXE 的 SHA-256 与工作流日志、`candidate.json`、`report.json` 三处对照。该文件仍为未签名候选，正式发布前须按上面的验收矩阵逐项核验。
