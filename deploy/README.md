# Linux 部署与维护

日常使用推荐 Docker Compose，首次部署见 [项目 README](../README.md#linuxdocker-compose-部署)。本文介绍手动部署、完整备份和更新。

以下命令在项目根目录执行。配置保存在 `.env`，已有部署沿用原文件中的数据库密码和数据位置。

## 手动部署

### 准备运行环境

安装 Python 3.12（含 venv）、Node.js 22 和 MySQL 8.4.6。MySQL 的服务器配置中需要以下两项，保存后重启该数据库服务：

```ini
[mysqld]
ngram_token_size=2
innodb_ft_enable_stopword=OFF
```

用管理员账号连接 MySQL，创建应用库及账号。把 `CHANGE_ME` 替换为随机密码：

```sql
CREATE DATABASE gulunote CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
CREATE USER 'gulunote'@'localhost' IDENTIFIED BY 'CHANGE_ME';
GRANT ALL PRIVILEGES ON gulunote.* TO 'gulunote'@'localhost';
GRANT ALL PRIVILEGES ON `gulunote\_restore\_%`.* TO 'gulunote'@'localhost';
```

最后一项供完整恢复创建新的数据代际使用。已有库只需核对这些配置与权限。

### 配置项目

首次部署时复制模板：

```bash
cp deploy/native.env.example .env
```

打开 `.env`，填写 `GULUNOTE_DB_URL` 中的数据库账号密码，以及 `GULUNOTE_DATA_ROOT` 的绝对路径。其他项保留模板值。使用字母和数字组成的随机密码可以直接放入连接地址；特殊字符需要做 URL 编码。

创建数据目录，并将 `.env` 的权限设为 `600`。

### 安装与启动

安装项目依赖、构建页面并初始化数据库：

```bash
bash scripts/bootstrap.sh --mode native
```

为 PDF 渲染安装浏览器所需的系统库：

```bash
.venv/bin/python -m playwright install-deps chromium
```

启动服务后，浏览器打开 `http://127.0.0.1:8000/`：

```bash
bash scripts/start.sh --mode native
```

该终端会保留运行日志。另开终端可执行 `bash scripts/doctor.sh --mode native` 查看状态，或执行 `bash scripts/stop.sh --mode native` 停止应用。MySQL 独立运行。

### 原生方式使用 Codex

API 服务直接在网页中配置。Codex 另需两个专用目录：一个保存授权，一个放置本机通信文件。在 `.env` 中增加下面三项，把示例路径改成自己的目录：

```dotenv
GULUNOTE_CODEX_AUTH=/home/你的用户名/.local/share/gulunote-codex/auth
GULUNOTE_CODEX_IPC=/home/你的用户名/.local/share/gulunote-codex/ipc
GULUNOTE_CODEX_SOCKET=/home/你的用户名/.local/share/gulunote-codex/ipc/bridge.sock
```

创建 `auth` 和 `ipc` 目录，允许运行应用的用户读写。默认容器用户为 UID/GID `1000:1000`；使用其他身份时，在 `.env` 设置对应的 `GULUNOTE_RUN_UID` 和 `GULUNOTE_RUN_GID`。

启动配套服务，再重新启动原生应用：

```bash
docker compose --env-file .env -f deploy/codex-native.yaml up -d --build
```

Compose 整体部署已经包含这一服务，无需单独准备。

## 备份与恢复

备份前等待网页保存完成，并同步浏览器中待提交的草稿。完整备份用于换机或恢复整个知识库，包含数据库记录和正式附件；AI 账号在恢复后重新连接。

### Compose：创建备份

先停止应用，数据库保持运行：

```bash
python3 deploy/run.py stop app
```

创建备份，下面的文件名可以自行修改：

```bash
python3 deploy/run.py run --rm --no-deps app python -m app.supervisor.backup backup /data/backups/gulunote-backup.zip
```

完成后重新启动应用：

```bash
python3 deploy/run.py up -d app
```

备份位于 `.env` 所指定数据目录的 `backups/` 中，可另存一份到其他磁盘。

### Compose：恢复备份

恢复会替换当前知识库。先备份当前数据，再把要恢复的 ZIP 放到数据目录的 `backups/` 下。

停止应用：

```bash
python3 deploy/run.py stop app
```

指定备份文件并确认恢复：

```bash
python3 deploy/run.py run --rm --no-deps app python -m app.supervisor.backup restore /data/backups/gulunote-backup.zip --replace-existing
```

恢复完成后运行 `python3 deploy/run.py up -d app`，刷新网页核对内容。

新部署会自动配置恢复权限。较早的部署若提示缺少创建恢复库的权限，可执行一次现有授权脚本：

```bash
python3 deploy/run.py exec -T mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot' < deploy/mysql-init.sql
```

### 手动部署：备份与恢复

先运行 `bash scripts/stop.sh --mode native`，再在当前终端加载配置：

```bash
set -a
source .env
set +a
export PYTHONPATH="$PWD/backend"
```

创建备份：

```bash
.venv/bin/python -m app.supervisor.backup backup "$GULUNOTE_DATA_ROOT/backups/gulunote-backup.zip"
```

需要恢复时，使用下面的命令替换当前知识库：

```bash
.venv/bin/python -m app.supervisor.backup restore "$GULUNOTE_DATA_ROOT/backups/gulunote-backup.zip" --replace-existing
```

完成后运行 `bash scripts/start.sh --mode native`。恢复权限采用上文的 `gulunote_restore_` 数据库授权；维护进度和错误保存在数据目录的 `runtime/` 与 `logs/`。

## 更新版本

先创建完整备份，再停止应用，更新源码后重新构建并启动。保留 `.env`、数据库卷和数据目录。

| 步骤 | Compose | 手动部署 |
| --- | --- | --- |
| 停止 | `bash scripts/stop.sh --mode compose` | `bash scripts/stop.sh --mode native` |
| 构建 | `bash scripts/bootstrap.sh --mode compose` | `bash scripts/bootstrap.sh --mode native` |
| 启动 | `bash scripts/start.sh --mode compose` | `bash scripts/start.sh --mode native` |

Compose 的数据库保存在 `mysql-data` 卷中，Codex 授权使用独立卷。日常停止使用 `stop.sh`，这些数据会保留。

## 部署中的各个服务

| 服务 | 作用 |
| --- | --- |
| `mysql` | 保存笔记、目录、待办、历史及任务记录 |
| `migrate` | 启动前更新数据库结构，完成后退出 |
| `app` | 提供网页、本机 API 和后台任务 |
| `codex` | 管理 Codex 授权并运行问答请求 |
| `lan-network` | Linux Compose 中配合访问开关维护当前网卡、子网和应用端口 |

Compose 本机入口为 `127.0.0.1:8000`，局域网入口使用启动时发现的 IP。换网络或 IP 后重新执行启动命令，应用会生成新的端口映射。

查看状态使用 `bash scripts/doctor.sh --mode compose`，查看应用日志使用 `python3 deploy/run.py logs --tail=100 app`。手动部署的日志位于数据目录的 `logs/` 下。
