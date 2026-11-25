# GuLuNote

GuLuNote 是一个自己部署、用浏览器访问的个人笔记系统。可以写 Markdown、管理目录和标签、保存图片与附件、搜索资料、安排待办，也可以配置 AI 来整理和查询笔记。

笔记和附件保存在你自己的电脑或服务器上。AI 是可选功能，不配置也能正常记笔记。

当前版本适合个人本机试用。核心流程已验证；网页完整备份恢复、真实 AI 全流程和真手机验收仍有待补齐，具体见文末的[当前限制](#当前限制)。

## 系统怎样运行

```mermaid
flowchart TD
    Browser[浏览器：编辑、搜索、查看笔记] --> App[Python 后端：处理请求和保存内容]
    App --> DB[MySQL：笔记、目录、标签、待办和历史]
    App --> Files[数据目录：附件、日志和备份文件]
    Worker[后台进程：缩略图、导出和 AI 任务] --> DB
    Worker --> Files
    Worker -. 手动或已启用的规则 .-> API[可选：外部 AI API]
    Worker -. 手动或已启用的规则 .-> Codex[可选：独立的 Codex 授权服务]
```

| 部分 | 作用 | 使用的技术 |
| --- | --- | --- |
| 前端 | 你在浏览器中看到的页面 | React、TypeScript、Vite |
| 后端 | 接收操作，检查并保存数据 | Python 3.12、FastAPI |
| 数据库 | 保存笔记正文和各类记录 | MySQL 8.4.6 |
| 后台进程 | 处理耗时操作，不挡住正常编辑 | 随后端一起启动 |
| Codex 授权服务 | 管理本应用的官方账号授权，供 AI 问答使用 | 独立 Docker 容器 |

有两种运行方式，选一种即可：

- **Docker Compose**：把应用、数据库和 Codex 配套服务一起启动。第一次使用建议走这条路线，电脑上不必另外安装 Python、Node.js 和 MySQL。
- **手动安装**：自己准备 Python、Node.js 和 MySQL，再用项目脚本启动。适合已经有这些环境的开发者。

## 开始前先检查

以下命令都在项目根目录执行。当前电脑的项目位置是：

```bash
cd /home/gulu/study/GuLuNote
```

项目放在其他位置时，改成自己的路径。

还需要完整的 `front/` 目录，至少应能看到下面这些文件：

```bash
ls front/package.json front/package-lock.json front/src/data/server.ts
```

前端源码和运行配置现已纳入 Git，完整克隆后可以按下面的步骤构建。`docs/` 用于本机需求、设计与验收记录，不随 Git 跟踪；运行系统不依赖该目录。

## 用 Docker Compose 启动

### 1. 检查 Docker

先安装并启动 Docker Engine 和 Docker Compose 插件，然后确认下面三个命令可用：

```bash
docker --version
docker compose version
docker info
```

首次构建需要联网下载镜像、依赖和 PDF 导出所用的浏览器。平时启停不需要重新安装这些内容。

### 2. 准备配置和数据目录

首次创建 `.env`，然后用文本编辑器打开它：

```bash
if [ ! -f .env ]; then
  cp deploy/compose.env.example .env
fi
chmod 600 .env
nano .env
```

没有 `nano` 时，也可以使用自己习惯的编辑器。已有 `.env` 请先核对内容，保留原有密码和数据位置。

主要填写这三项：

```dotenv
MYSQL_PASSWORD=填写数据库应用密码
MYSQL_ROOT_PASSWORD=填写另一个数据库管理密码
GULUNOTE_DATA_ROOT=/home/gulu/.local/share/gulunote
```

数据路径改成你电脑上的**绝对路径**。两个密码使用不同的随机值，可以执行下面的命令两次，各复制一个结果：

```bash
openssl rand -hex 24
```

建议直接使用生成的字母和数字，避免密码中的特殊符号影响配置读取。其余配置先保留模板默认值。`.env` 中有密码，不要提交或发给别人。

把配置加载到当前终端，并创建数据目录：

```bash
set -a
source .env
set +a
mkdir -p "$GULUNOTE_DATA_ROOT"
chmod 700 "$GULUNOTE_DATA_ROOT"
```

应用容器默认以 UID/GID `1000:1000` 运行。新建目录需要允许该身份读写；如果启动时出现权限错误，参见[常见问题](#常见问题)。

### 3. 构建并启动

```bash
bash scripts/bootstrap.sh --mode compose
bash scripts/start.sh --mode compose
bash scripts/doctor.sh --mode compose
```

第一次构建可能需要几分钟。状态列表中，数据库和应用应正常运行；`migrate` 是一次性数据库初始化任务，显示 `Exited (0)` 属于正常情况。

再检查应用是否准备好：

```bash
curl -fsS http://127.0.0.1:8000/api/v1/health/ready
```

看到返回内容中有 `"ready":true` 后，在浏览器打开：

**http://127.0.0.1:8000**

### 4. 日常启停和查看日志

```bash
# 启动
bash scripts/start.sh --mode compose

# 查看容器状态
bash scripts/doctor.sh --mode compose

# 查看最近的应用日志，按 Ctrl+C 退出日志查看
python3 deploy/run.py logs --tail=100 -f app

# 停止整套服务，保留数据
bash scripts/stop.sh --mode compose
```

数据库保存在 Docker 的 `mysql-data` 卷中，附件等文件保存在 `.env` 指定的数据目录。Codex 授权另有专用卷。**只复制数据目录不能代替完整备份**，完整备份命令见后文。不要用 `docker compose down -v` 作为日常停止命令，它会删除数据库等持久卷。

已有数据库后，修改 `.env` 中的密码不会自动修改 MySQL 内部密码。日常重启请保留原密码。

## 手动安装并启动

如果已经使用 Docker Compose，可以跳过这一节。同一个数据目录不要同时用于两种运行方式。

### 1. 准备依赖

需要 Linux、Python **3.12**、对应的 `venv` 支持、Node.js **22**、npm 和 MySQL **8.4.6**。先确认环境：

```bash
python3.12 --version
node --version
npm --version
mysql --version
```

在 MySQL 的服务器配置文件中加入以下内容，然后重启 MySQL 使其生效。配置文件位置随安装方式不同而不同：

```ini
[mysqld]
ngram_token_size=2
innodb_ft_enable_stopword=OFF
```

使用数据库管理员账号进入 MySQL：

```bash
mysql -u root -p
```

按提示输入管理员密码。如果本机 MySQL 使用系统账号认证，也可以用 `sudo mysql` 进入。然后执行下面的 SQL，把 `CHANGE_ME` 换成自己的随机密码：

```sql
CREATE DATABASE gulunote CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
CREATE USER 'gulunote'@'localhost' IDENTIFIED BY 'CHANGE_ME';
GRANT ALL PRIVILEGES ON gulunote.* TO 'gulunote'@'localhost';
GRANT ALL PRIVILEGES ON `gulunote\_restore\_%`.* TO 'gulunote'@'localhost';
exit;
```

`exit;` 会返回终端。第二条授权只用于创建本应用的恢复数据库。这里创建的是新库和新账号，已有数据库时不要重复执行，更不要删除原库来解决启动问题。

### 2. 配置项目

```bash
if [ ! -f .env ]; then
  cp deploy/native.env.example .env
fi
chmod 600 .env
nano .env
```

主要检查以下内容：

```dotenv
GULUNOTE_DB_URL='mysql+pymysql://gulunote:CHANGE_ME@127.0.0.1:3306/gulunote?charset=utf8mb4'
GULUNOTE_DATA_ROOT=/home/gulu/.local/share/gulunote
GULUNOTE_MODE=real
GULUNOTE_HOSTS=127.0.0.1,localhost
GULUNOTE_ORIGINS=http://127.0.0.1:8000,http://localhost:8000
GULUNOTE_FRONT_DIST=./front/dist
```

数据库密码必须与刚才创建的账号一致。推荐使用 `openssl rand -hex 24` 生成的密码；如果连接地址中的密码有 `@`、`:`、`/` 等特殊字符，需要先做 URL 编码。数据目录填写自己的绝对路径。

### 3. 安装项目并运行

```bash
bash scripts/bootstrap.sh --mode native

# 为 PDF 导出安装浏览器需要的系统库；可能需要管理员权限
.venv/bin/python -m playwright install-deps chromium

bash scripts/doctor.sh --mode native
bash scripts/start.sh --mode native
```

安装脚本会创建 `.venv`、安装依赖、构建前端、下载浏览器并初始化数据库。启动后当前终端会持续显示运行信息，浏览器打开 **http://127.0.0.1:8000**。

在另一个终端进入项目目录，可以检查或停止服务：

```bash
bash scripts/doctor.sh --mode native
bash scripts/stop.sh --mode native
```

以后运行只需 `bash scripts/start.sh --mode native`。MySQL 需要保持运行。原生方式如需 Codex，还要启动后文说明的配套容器。

## 打开后怎样使用

1. 点击“新建笔记”，写标题和正文。停止输入约 3 秒后自动保存。
2. 需要留下可恢复的版本时，点击“创建历史版本”。自动保存不会每次都增加历史版本。
3. 在分区中点击“新建文件夹”，输入名称后回车；文件夹菜单可重命名和移动。从全局入口新建而未选择目录的笔记进入“待整理”。
4. 使用搜索查找正文、标题或附件文件名。附件内文目前不参与搜索。
5. 在“计划与待办”中输入任务标题，回车添加；日期、逾期、未安排和已完成可分别查看，详情中可改期或关联笔记。
6. 在笔记内查看历史、管理附件，或导出 Markdown、附件包和 PDF。普通 Markdown 和应用导出包可以导入。

导航、目录、编辑分栏和侧面板的边缘均可拖动调宽；双击边缘可恢复宽度，也可聚焦边缘后用方向键调整。外观默认跟随电脑的明暗模式，也可以在侧栏明确选择浅色或深色。

列表先加载标题、目录和简短摘录，打开某篇笔记时再读取正文。打开过的笔记会缓存在当前浏览器；需要离线使用一个目录时，在该目录点击“固定离线缓存”，等待完成后再断网。离线可以阅读和编辑已缓存笔记，服务恢复后再同步；未缓存的正文会明确提示联网，不会当成空白笔记保存。固定缓存主要保存正文和历史记录，附件文件是否能离线打开还取决于是否已在浏览器中缓存。新建笔记和上传附件需要连接后端。多处同时编辑同一篇笔记时，以服务端后收到的有效提交为准，不会自动合并文字。

## 配置 AI（可选）

在电脑本机打开 **设置 → AI 服务**。API 密钥和官方账号授权都在本机入口管理。

### 使用 API

1. 点击“添加 API 服务”，填写服务名称、HTTPS API 基础地址和 API Key。通常填写到 `/v1`，完整的 `/chat/completions` 地址也会自动整理。
2. 模型可以直接填写，也可保存后点击“读取模型列表”选择。接口需要兼容 Chat Completions。
3. 保存后点击“测试连接”。如开启分步检索，再点击“测试知识库能力”；此测试只发送固定合成资料，不读取你的笔记。
4. 测试通过后点击“开始提问”，选择笔记范围再发送问题。

模型需要能按要求返回 JSON。应用会在你主动提问、分析，或明确启用自动规则后发送相关资料；规则默认关闭。“测试连接”只发送固定测试文字。

### 使用 Codex 官方账号

Compose 方式已经包含配套授权服务。手动安装方式先执行：

```bash
bash scripts/start_codex.sh
```

这个脚本需要 Docker 和 Compose，会读取同一个项目 `.env`。然后在“AI 服务”中：

1. 点击“登录 Codex 账号”。在新打开的官方页面完成登录，GuLuNote 会自动更新状态。
2. 浏览器回调使用本机 `127.0.0.1:1455`，Compose 只把该端口绑定到本机。如果该端口被其他程序占用，先完成其他登录，或选择“使用设备码登录”。远程浏览器也可使用设备码。
3. 登录完成后会读取模型并默认选择一个；可在模型列表中改选。
4. 点击“测试连接”和“测试知识库能力”，通过后点击“开始提问”。

账号密码和验证码由官方页面处理。设备码方式如提示未启用，按官方提示在账号安全设置中开启。退出时点击“退出账号”。原生方式停止主应用不会停止配套容器；需要停止时执行 `docker stop gulunote-codex-native-codex-1`，再次运行启动脚本即可恢复。

问答记录保存在本机服务。每条回答保留生成时的服务、范围和引用；切换页面或刷新后可以重新查看，失败或停止不会覆盖之前的答案。

Agent 只在你选定的范围内查资料，不会直接执行命令或改写正文。每次最多 8 轮、8 份来源（笔记、PDF 页或待办），大问题可以拆开提问。

## 用好这一版的整理功能

### 给笔记推荐一个目录

1. 打开笔记，点击“AI 归类”。列表和目录树的笔记菜单中也有同名入口。
2. 选择服务和分析方式。“基础分析”需要连接测试通过；“分步分析”还需要对应的知识库能力测试。点击“确认分析”。当前编辑会先保存，保存失败就会停下来。
3. 在“归类”页签查看完整建议路径。目标是工作、学习或生活中的目录；没有合适目录时，可以推荐最多三级新目录。
4. 想换位置，点击“修改位置”，搜索已有目录，或填写需要新建的路径。已有和将新建的目录会分别说明；相近名称会提醒核对。
5. 单独勾选需要的标签，点击“确认归类”。只有确认后才创建目录并移动笔记；正文、附件和原有引用保留。可以打开当前目录，也可以在整理记录中撤销。
6. 选择会保存，刷新后可以继续确认。原文或目标发生变化时，需要重新核对。归类后还可明确保存关键词偏好；到“设置 → 分类偏好”修改、暂停或删除。

摘要、行动建议放在笔记助手中；“相关”页签使用本地匹配，不要求登录 AI。长文会显示实际读取范围，部分分析不会冒充全文分析。待办建议需要另外确认，重复确认不会重复添加。

### 一次整理多篇

- 在待整理或任一分区勾选笔记，Shift 可连续选择，再点“整理选中笔记”。每批最多 20 篇，达到上限会提示。
- 查看每篇建议，再确认目录和标签。失败项单独保留，可以调整后重试；刷新后批次和选择仍在。
- 自动规则在设置中管理，默认关闭。升级时，原有已启用规则会先暂停；请核对来源、关键词、服务和处理方式后再决定是否启用。
- 通常使用“只生成建议，由我确认”。明确设置固定关键词、已有目标并启用自动移动的规则，才会按规则处理；人工确定的位置受保护。规则有每日篇数限制，可随时暂停。

### 把答案变成自己的资料

到“AI 助手”选择范围，输入问题再发送。可在“用途”中选择比较资料、梳理决策或回顾本周，先得到可编辑的问题草稿。选择“基础问答”或“增强检索”只影响这次请求，不会偷偷更换服务。

- 有来源的回答可以复制，也可展开“保存为新笔记”，调整标题、正文和位置后保存。新笔记标明 AI 整理并附上实际引用的资料，原始笔记保持不变。
- 点击来源可查看原句、版本和记录时间，并打开原笔记、PDF 页或待办。没有来源的回答不能作为带来源的总结保存。
- 在“最近对话”中重命名、查找和继续之前的话题。最近记录最多展示 50 个话题；调整范围、服务或包含的附件时会开始新话题。
- 回顾可以包含所选范围的待办，优先提供未完成事项。资料较多时会说明实际读取数量，不代表读完了全库。
- 笔记助手中的“相关资料与重复检查”会列出少量匹配结果和原因。可插入引用、比较两篇或梳理决策；共同词语本身不能证明两篇结论相同或互相冲突。

### 让 AI 查阅 PDF

1. 把 PDF 作为附件上传到一篇笔记。问答范围要包含这篇笔记。
2. 在 AI 助手中展开“选择 PDF 附件”，先点“在本机读取 PDF 文字”。这一步不会调用外部模型。
3. 读取完成后，勾选附件，再发送问题。每次最多选 4 份 PDF、合计选取 4 个相关页片段，回答保留页码。
4. 本机最多处理前 100 页、12 万字符，单文件上限 20 MB；上传还受当前附件大小设置限制。未读完整、空白页、扫描件或加密文件会提示，扫描图片暂不识别。

PDF 的文字提取可能带来空格或排版差异，重要结论请点击页码回到原文核对。

### 让已有资料继续有用

从侧栏进入“知识与回顾”，在同一处查看以下内容：

- **智能合集**：按分区、目录、标签、最近修改时间和未完成待办筛选。先预览，再保存；也可用一句话让 AI 解释成筛选条件。合集不复制或移动笔记，删除合集也保留原资料。保存后可以向合集提问。
- **项目接续卡**：在目录中点击“接续这个目录”，或从合集创建。先生成草稿，再确认保存。卡片提供上次结论、待确认问题和下一步，关联待办取自真实任务。重复打开不会再次调用 AI；更新会保留个人备注和最近 10 次接续版本。
- **来源变化提醒**：保存的总结和卡片保留原始来源。内容变化后可在“待复核”查看原摘录与当前内容；仅改标题或位置不会误报为结论变化。重新生成仍需确认，不能自动覆盖正文。
- **学习回顾卡**：在笔记助手的“行动”页签生成并确认加入回顾。显示答案后选择“记住了”或“还要看”，按设置时区安排日期；可以编辑、暂停或删除。来源变化后先复核，离线可阅读当前浏览器缓存过的卡片。

在 Markdown 编辑区选中文字，点击“整理选段”，填写要求。默认只发送选段；勾选后才附带前后各最多 500 字上下文。核对原文与建议稿后，可以替换、追加或复制。应用会保留历史版本；之后有其他编辑时，直接撤销会提示冲突，避免覆盖新内容。

目前，含 PDF 或待办来源的总结可以查看来源变化；原位生成并替换总结只支持笔记来源。其他情况可在 AI 助手按原范围重新提问，另存新笔记。

### 删除和恢复

日常整理统一使用“归类到目录”，不再提供把笔记隐藏到“已归档”的操作。升级会让旧归档笔记重新出现在原目录，保留原文、位置和引用；旧的归档链接仍提供兼容说明。

“删除”先进入回收站。恢复后回到原目录，永久删除才清理内容、历史和附件。回收站默认一直保留；可以选择 30、90 或 365 天自动清理，启用前会再次说明并请你确认。关闭后不再发起清理；已经开始的永久删除会完成。恢复完整备份后，自动规则和自动清理都保持关闭。

## 完整备份和恢复

“设置 → 导入、导出与备份”中提供了完整备份和恢复的本机操作步骤及可复制命令，目前通过命令行执行。备份前先等待网页保存完成，把尚未同步的草稿同步好。完整备份包含数据库记录和正式附件，**不包含浏览器未同步草稿、API 密钥或 Codex 授权**。恢复后需要重新配置密钥和授权。

### 已有 Compose 安装的一次性升级

新安装会自动配置恢复所需权限。旧数据库首次升级到此版本时，在项目目录执行一次：

```bash
python3 deploy/run.py up -d --wait mysql
python3 deploy/run.py exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot' < deploy/mysql-init.sql
```

这只授权本应用创建 `gulunote_restore_` 开头的恢复数据库，不会删除现有数据。

### Docker Compose：创建备份

保持数据库运行，只停止应用，再运行一次备份命令：

```bash
python3 deploy/run.py stop app

python3 deploy/run.py run --rm --no-deps app \
  python -m app.supervisor.backup backup \
  "/data/backups/gulunote-$(date +%Y%m%d-%H%M%S).zip"

python3 deploy/run.py up -d app
```

命令成功后会打印备份路径。容器中的 `/data/backups/` 对应宿主机的 `$GULUNOTE_DATA_ROOT/backups/`。建议另外保存一份到其他磁盘。

### Docker Compose：从备份恢复

**恢复会替换当前知识库。先另做一份当前备份，再确认要恢复的文件。** 以下命令中的文件名改成自己的备份文件名，文件应放在数据目录的 `backups/` 下。

恢复会先建立独立的恢复库，再切换到校验通过的数据。完成前面的一次性授权后，直接使用应用账号执行即可。

```bash
python3 deploy/run.py stop app

python3 deploy/run.py run --rm --no-deps app \
  python -m app.supervisor.backup restore \
  /data/backups/gulunote-20261027-120000.zip --replace-existing
```

看到恢复成功的输出后，再启动应用：

```bash
python3 deploy/run.py up -d app
```

如果恢复失败，保留输出、原数据和 `runtime/` 内的记录，不要直接删除维护标记或数据库。支持本版及本轮登记的旧版备份升级恢复；未登记的结构版本会拒绝导入，不能保证任意历史版本都兼容。

### 手动安装：创建备份或恢复

先停止应用，再加载 `.env`：

```bash
bash scripts/stop.sh --mode native
set -a
source .env
set +a
export PYTHONPATH="$PWD/backend"

.venv/bin/python -m app.supervisor.backup backup \
  "$GULUNOTE_DATA_ROOT/backups/gulunote-$(date +%Y%m%d-%H%M%S).zip"
```

恢复需要同一 MySQL 服务上的管理账号，它必须能创建数据库，并向原应用账号授予新库权限。下面的账号、密码和文件名替换成自己的值：

```bash
export GULUNOTE_RESTORE_DB_URL='mysql+pymysql://恢复账号:密码@127.0.0.1:3306/gulunote?charset=utf8mb4'

.venv/bin/python -m app.supervisor.backup restore \
  "$GULUNOTE_DATA_ROOT/backups/gulunote-20261027-120000.zip" --replace-existing

unset GULUNOTE_RESTORE_DB_URL
```

备份或恢复成功后，执行 `bash scripts/start.sh --mode native` 重新启动。

## 用手机或另一台电脑访问（可选）

使用 `bash scripts/start.sh --mode compose` 启动时，会自动探测宿主机局域网 IPv4 地址并生成端口映射。无需准备证书或修改允许来源列表。原生启动同样自动探测本机地址。

1. 在电脑本机的 **设置与数据 → 连接与访问** 中点击“启用局域网访问”。
2. 等待显示“已开启”，复制页面列出的地址，例如 **http://192.168.1.20:8000**。
3. 手机或其他电脑连接同一局域网后，直接打开该地址。
4. 点击“关闭局域网访问”会停止局域网业务进程，包括已有流式连接；本机 **http://127.0.0.1:8000** 仍可使用。重启默认关闭局域网访问。

开启后，该网络内的设备可读写笔记。账号配置、备份恢复和访问开关仍只允许本机操作。HTTP 适用于用户明确允许的可信局域网。Windows 使用安装配置的 HTTP 端口（新安装优先 8000，端口占用时以界面显示为准）；本轮原生 Windows 防火墙与真手机检查尚未执行。

Compose 内部的管理端口为 8001，仅发布到宿主机回环地址；局域网业务端口为 8000，仅发布到自动探测的局域网地址。两者不按可伪造的 Host 或转发头判定管理权限。生成配置位于 `build/deploy/lan.generated.json`，不包含账号密钥。更换 Wi-Fi 或本机 IP 后，重新运行启动命令以刷新地址映射。系统已有防火墙规则仍由操作系统控制。

## 更新项目

更新前，先按上文保存完整备份。拿到新的后端和前端源码后，重新构建并启动。

Docker Compose：

```bash
bash scripts/stop.sh --mode compose
bash scripts/bootstrap.sh --mode compose
bash scripts/start.sh --mode compose
```

手动安装：

```bash
bash scripts/stop.sh --mode native
bash scripts/bootstrap.sh --mode native
bash scripts/start.sh --mode native
```

保持 `.env` 和数据目录不变，不要删除数据库卷。升级后建议新建一篇笔记、搜索它，再检查已有附件和 PDF 导出。完整历史版本的升级组合尚未全部验证，重要资料升级前应保留可恢复副本。

## 常见问题

| 现象 | 先检查什么 |
| --- | --- |
| 无法打开网页 | 检查服务是否运行，访问 `http://127.0.0.1:8000`，再执行对应方式的 `doctor.sh`。Compose 可查看 `logs --tail=100 app mysql migrate`。 |
| Docker 提示无权限或连接不上 | 先确保当前用户能成功执行 `docker info`，并确认 Docker 服务已经启动。 |
| 数据目录提示 `Permission denied` | Compose 默认用户是 UID/GID 1000，检查数据目录归属；应用与 Codex 服务需使用相同 UID。仅对确认属于本项目的新数据目录，可以用 `sudo chown 1000:1000 /你的数据目录` 修正，不要递归修改整个项目或其他数据。 |
| 数据库连接失败 | 核对数据库是否运行、账号密码和地址；已有 Compose 数据库不要只改 `.env` 密码。 |
| PDF 导出失败 | Compose 查看应用日志；手动安装检查 Playwright 浏览器和系统依赖是否安装。 |
| AI 无法使用 | 先在本机设置中单独测试连接；Codex 还需检查授权服务、账号授权和模型选择。 |
| 提示已有运行实例 | 同一数据目录只能启动一个实例。先正常停止旧实例，不要删除锁文件来绕过检查。 |
| 提示维护尚未完成 | 保留数据与 `runtime/` 记录，检查上一次备份恢复的输出，不要直接删除维护标记。 |

应用日志保存在数据目录的 `logs/` 下。后端接口文档位于 **http://127.0.0.1:8000/docs**。

## 目录说明

```text
GuLuNote/
├── front/           浏览器页面、素材和前端构建
├── backend/         后端、后台任务和数据库迁移
├── deploy/          Docker 配置和 .env 模板
├── scripts/         安装、启动、停止和验收脚本
├── tests/           测试代码与样本
├── contracts/       接口定义
└── docs/            需求、设计、验收报告和历史归档
```

运行数据放在 `.env` 指定的位置，不能放进 `front/src` 或临时构建目录。`docs/archive/` 中的资料是开发历史，运行系统不需要读取这些文档。

## 当前限制

- 核心笔记流程已完成本机验证，回归包含笔记、目录、搜索、待办、AI 和备份恢复；真实外部模型仍需使用自己的账号验收。新增 AI 流程主要使用本机模拟答案验证，不能代替真实模型质量验收。当前仍按个人本机试用版交付。
- 网页完整备份恢复入口尚未实现，使用本 README 的命令行流程。
- API 和 Codex Agent 已实现，官方浏览器登录发起与取消、设备授权发起与取消已真实验证；个人账号完整授权、真实模型回答质量、额度和令牌过期场景仍待实测。
- 真手机、第二台主机恢复、干净 Ubuntu 安装和长期运行尚未完成全面验收。
- 普通 Markdown 和应用导出包可用；复杂导入的部分链接处理、旧演示数据自动迁移仍不完善。需要迁移旧浏览器演示数据时，先从原界面导出，再导入当前系统。

本轮记录：[系统迭代验收报告](docs/design/2026-10-30-workflow-review/迭代验收报告.md)。`docs/` 不随 Git 分发；源码中保留长期回归测试，运行不依赖报告。

历史记录：[整体功能验收](docs/acceptance/2026-10-23/report.md)、[AI 接入验收](docs/acceptance/2026-10-26-ai-agent/report.md)、[测试复核命令](docs/acceptance/2026-10-26-ai-agent/reproduce.md)。归档中的报告反映当时状态，当前使用方法以本 README 为准。


## 0.4.0 使用体验修复（2026-11-25）

- 笔记标题旁直接收藏或取消收藏，列表显示收藏标记。
- 富文本使用整篇连续编辑和统一工具栏，支持撤销、标题、列表、链接、代码与表格；特殊 Markdown 保留原文，引用在光标处插入。
- 周视图每个事项只有一个位置，支持按天新增和拖动改期，截止日期独立保留；桌面七天横排、手机纵向日程。
- AI 对话列表支持鼠标拖动、方向键调整和宽度记忆；服务管理采用列表、详情和独立添加窗口。
- 目录页和子目录菜单提供批量导入、目录 ZIP 导出；笔记“导出与更多”提供 Markdown / 附件包、PDF。设置只保留整库备份恢复。
- 局域网使用同一外部 HTTP 端口，无证书前置配置。启动脚本自动生成地址映射，网页开关控制独立业务进程。

验证包含 235 项后端测试、81 项前端测试，六组既有浏览器回归、新增功能浏览器验收、两账号真实 AI 问答与引用、HTTP 局域网开关与既有流式连接关闭。当前 Ubuntu 环境跳过 5 项原生 Windows 检查；真实手机软键盘及原生 Windows 安装包本轮未验收。本记录描述实际覆盖范围，不承诺模型生成内容绝对正确。
