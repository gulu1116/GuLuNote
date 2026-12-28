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

维护目标需要独立预分配，权限由部署者按实际库名核对。启动不会代建试恢复库。

### 配置项目

首次部署时复制模板：

```bash
cp deploy/native.env.example .env
```

打开 `.env`，填写 `GULUNOTE_DB_URL` 中的数据库账号密码，以及 `GULUNOTE_DATA_ROOT` 的绝对路径。其他项保留模板值。使用字母和数字组成的随机密码可以直接放入连接地址；特殊字符需要做 URL 编码。

创建数据目录，并将 `.env` 的权限设为 `600`。

### 安装与启动

仅首次在空库和空数据根安装依赖、构建页面并初始化。已有数据请先看[更新版本](#更新版本)。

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

API 服务直接在网页中配置。使用 Codex 时，在项目根目录运行 `bash scripts/start_codex.sh`。默认使用当前用户的 UID 和 GID，在数据目录的 `secrets/codex` 保存授权，在 `runtime/codex` 放置本机通信文件。

需要自定义时，在 `.env` 中指定两个专用目录。已有目录应仅允许服务用户访问。如果配置了 `GULUNOTE_CODEX_SOCKET`，它必须指向通信目录下的 `bridge.sock`。

```dotenv
GULUNOTE_CODEX_AUTH=/home/你的用户名/.local/share/gulunote-codex/auth
GULUNOTE_CODEX_IPC=/home/你的用户名/.local/share/gulunote-codex/ipc
GULUNOTE_CODEX_SOCKET=/home/你的用户名/.local/share/gulunote-codex/ipc/bridge.sock
```

修改目录后重新运行启动脚本，并重启原生应用。若直接使用 Compose 命令，请先创建 `auth` 和 `ipc` 目录，允许运行应用的用户读写。直接使用 Compose 的默认容器用户为 UID/GID `1000:1000`，使用其他身份时在 `.env` 设置对应的 `GULUNOTE_RUN_UID` 和 `GULUNOTE_RUN_GID`。

手动启动配套服务的命令如下。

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

备份完成后记录程序来源、库 ID、世代、迁移头和包的 SHA-256。仅做日常备份且确认原套件仍有效时，可用原构建重启。升级或恢复期间保持停机。

### 原生备份

先用 `bash scripts/stop.sh --mode native` 停应用，核实 MySQL 单独运行。在原版源码根执行，使用该版的 .venv、安装元数据和配置，指定一个从未使用的文件名。保留子 shell 的括号，避免旧路径和环境变量留在当前终端。先核对原版号与备份来源，缺匹配环境就停止。

```bash
(
  set -e
  set -a
  source .env
  set +a
  export PYTHONPATH="$PWD/backend"
  "$PWD/.venv/bin/python" - <<'PYTHON'
import app, sys
from importlib.metadata import version
from pathlib import Path
root = Path.cwd()
print(sys.executable, app.__file__, app.__version__, version("gulunote-system"))
if (Path(sys.prefix) != root / ".venv" or
    Path(app.__file__).resolve() != root / "backend/app/__init__.py" or
    app.__version__ != version("gulunote-system")):
    raise SystemExit("原版程序和安装信息不匹配")
PYTHON
  "$PWD/.venv/bin/python" -m app.supervisor.backup backup "$GULUNOTE_DATA_ROOT/backups/gulunote-backup.zip"
)
```

## 更新版本

1. 先同步或取出所有浏览器草稿。记录未联系上的设备。停止用户入口、后台作业和自动重启，保持原库、原件目录、原构建、配置和上次好包。用原版执行上面的备份。保全包和拟恢复的输入包分开存放。备份不含浏览器草稿。
2. 在独立目录准备候选程序。核对来源、安装版本、实际迁移目录和数据库账户。首次 bootstrap 传 `--initialize-empty`，仅空库可初始化。已有库用下表校验。核验或启动遇到旧结构、维护中或身份不符就停止。裸 wheel 安装若在 Python 库目录寻找 backend/migrations，先停止该构建的部署。仅在源码目录执行 alembic heads 通过不足以证明安装包可迁移。
3. 用匹配原版本校验包清单、表计数和原件摘要，并在独立空库、独立原件根试装，逐项比对原 ID、正文、历史、任务边和文件字节。旧 0.4.1 没有独立试恢复 CLI。缺匹配程序、可信试装方式或核验不一致时，保留原件并停止。
4. 用候选在静止点执行只读预览。核对 program、schema、target_program、target_revision、库和代、active、空间、差异、权限失效项及保全路径。版本相同仍要核结构。以下示例只做核验和预览，不启动业务。

原生方式先进入配套的 0.8.8 候选根目录，核对该目录的 .env 指向预期的停机库和数据根。下面的 Bash 函数使用候选自己的 .venv 和绝对路径。源码方式须先按安装步骤做 editable 安装。独立 wheel 安装将 CANDIDATE_LAYOUT 改成 wheel，并保留配套的 scripts。每次动作都在隔离解释器中核对实际导入位置及版本，身份不符立即停止。诊断输出走标准错误，预览 JSON 留在标准输出。

```bash
CANDIDATE=$(pwd -P)
CANDIDATE_LAYOUT=editable
candidate() (
  set -e
  cd "$CANDIDATE" || exit 1
  set -a
  source "$CANDIDATE/.env" || exit 1
  set +a
  unset PYTHONPATH PYTHONHOME
  python_bin="$CANDIDATE/.venv/bin/python"
  "$python_bin" -I - "$CANDIDATE" "$CANDIDATE_LAYOUT" <<'PYTHON' || exit 1
import app, sys, sysconfig
from importlib.metadata import version
from pathlib import Path
root = Path(sys.argv[1])
expected = {"editable": root / "backend", "wheel": Path(sysconfig.get_path("purelib"))}[sys.argv[2]]
installed = version("gulunote-system")
print(sys.executable, app.__file__, app.__version__, installed, file=sys.stderr)
if (Path(sys.prefix) != root / ".venv" or
    Path(app.__file__).resolve() != (expected / "app/__init__.py").resolve() or
    app.__version__ != installed or installed != "0.8.8"):
    raise SystemExit("候选程序和安装信息不匹配")
PYTHON
  "$python_bin" -I "$@"
)
```

| 操作 | 原生（已定义上述函数） | Compose（MySQL 已在运行） |
|---|---|---|
| 校验 | `candidate "$CANDIDATE/scripts/migrate.py" --verify` | `python3 deploy/run.py run --rm --no-deps migrate python scripts/migrate.py --verify` |
| 当前库升级预览 | `candidate -m app.supervisor.backup upgrade` | `python3 deploy/run.py run --rm --no-deps app python -m app.supervisor.backup upgrade` |
| 指定包恢复预览 | `candidate -m app.supervisor.backup restore "$INPUT_PACKAGE"` | `python3 deploy/run.py run --rm --no-deps app python -m app.supervisor.backup restore /data/backups/input.zip` |

原生恢复前将 INPUT_PACKAGE 设为已核验输入包的绝对路径。不要在父终端沿用旧环境变量。

**确认会进入切换流程。** 仅在单独核准后，原预览命令才可附加 `--preview-id`、`--confirm`（同次预览的 confirmation）、`--candidate` 和 `--trial`（两个不同的预分配空库，均与源隔离）。试库装保全副本，候选库装目标。通过后会更新活动指针，verified 仍停写。不能用该命令单独试装。输入或静止点变化须重做预览。失败时保留 runtime、backups 和各库，核对日志再决定是否执行 `recover`。仅原操作证据完整且处在可恢复的 building 检查点时才可用原参数加 `--resume`。结构变换中断需新空目标。指针、日志、首写或构建证据不明时禁止自动回切、放写或直接重启。

### 隔离 Compose 试恢复脚本

仅用于同一候选构建的专用合成环境。先准备断网、无真实凭据的独立 Compose 项目，项目名以 gulunote- 开头且含 acceptance。MySQL 已运行，应用及作业已停。app 镜像须包含匹配的 scripts 和可定位的迁移目录。设置 GULUNOTE_MODE=test，容器内数据根含独立 test 路径段，源库与预分配空试库名都以 gulunote_test_ 开头。源中须有笔记、任务和原件。仅给专用账户这两个库所需的权限。

```bash
args=(--env-file "$TEST_ENV" --override "$TEST_OVERRIDE" --project gulunote-acceptance-local
      --evidence "$TEST_EVIDENCE" --trial "$EMPTY_TRIAL")
python3 scripts/compose_backup_acceptance.py "${args[@]}"
# 人工核对 preview 文件中的 源库、试库、report、保全包位置与实测摘要后，再带回同次的两项值
python3 scripts/compose_backup_acceptance.py "${args[@]}" --preview-id "$PREVIEW_ID" --confirm "$CONFIRMATION"
```

两轮 JSON 中的路径均相对本次数据根。按 source_database 和 source_originals 核实实际源库及原件根（有活动指针时可能与初始配置不同）。首轮后打开 preservation_path 指向的 `backups/<trial>.zip`，用 sha256sum 核对 sha256 及 report.package，并用配套版本验包。trial_originals 指向 `backups/<preview_id>/originals`，首轮仅规划位置，第二轮成功后按该路径回读原件并再次核包。planned_cutover_recovery 和 report.recovery 的 `backups/<preview_id>/before.zip` 仅为正式切换计划，试装不生成该文件。

首轮创建专用备份并预览。第二轮仅装入空试库和独立原件目录，核对全量主键与行摘要、目录结构、原件、版本及活动指针。trial_verified 只表明试装可回读。脚本不授予权限、不切换或启动应用。保留试库和证据，下一轮使用新库名。

## 部署中的各个服务

| 服务 | 作用 |
| --- | --- |
| `mysql` | 保存笔记、目录、待办、历史及任务记录 |
| `migrate` | 启动前校验库和活动套件，完成后退出 |
| `app` | 提供网页、本机 API 和后台任务 |
| `codex` | 管理 Codex 授权并运行问答请求 |
| `lan-network` | Linux Compose 中配合访问开关维护当前网卡、子网和应用端口 |

Compose 本机入口为 `127.0.0.1:8000`，局域网入口使用启动时发现的 IP。换网络或 IP 后重新执行启动命令，应用会生成新的端口映射。

查看状态使用 `bash scripts/doctor.sh --mode compose`，查看应用日志使用 `python3 deploy/run.py logs --tail=100 app`。手动部署的日志位于数据目录的 `logs/` 下。
