# GuLuNote 开发候选版

这是基于上传前端和00～09/P0～P8文档实施的可运行开发候选版，**尚未达到原计划全部放行条件**。已实现的本地笔记系统经过真实MySQL、API和浏览器测试；AI外部接入、真手机、Compose、恢复故障等结论见 `docs/stages/P8/report.md` 和 `docs/acceptance-matrix.md`。请先用独立测试资料验证。

## 目录与前端补丁

- `backend/`：FastAPI业务、worker/supervisor及Alembic迁移。
- `tests/`、`scripts/`：回归、性能/浏览器验收和启动脚本。
- `contracts/openapi.json`：当前接口；可在运行服务的 `/docs` 查看。
- `frontend-patches/integration.patch`：相对上传前端的累计最小范围补丁，不包含完整前端。
- `docs/stages/`：P0～P8报告和证据；`docs/sources/`：输入需求基线。
- `history.bundle`（交付压缩包顶层）：完整Git历史。

先将原上传压缩包中的 `front/` 放到本项目根目录，然后应用补丁（只应用一次）：

```bash
cd front
git apply --check ../frontend-patches/integration.patch
git apply ../frontend-patches/integration.patch
npm ci
npm run typecheck
npm test
npm run build
cd ..
```

使用Node 22与npm；当前环境精确版本见 `docs/stages/P8/candidate.json`。默认真实API，原演示只用于显式 `VITE_DATA_MODE=demo` 测试。旧演示IndexedDB不删除，但尚无把其中用户数据迁入后端的自动向导；先通过旧界面导出。新缓存数据库为 `gulunote-server-v1` v2。

## 原生安装与运行（Linux）

准备Python 3.12、Node/npm、MySQL 8.4.6和Chromium运行依赖。MySQL启用 `ngram_token_size=2`、`innodb_ft_enable_stopword=OFF`。为应用建立独立utf8mb4数据库和仅该库读写/迁移权限的账号；不要使用业务生产库或提交凭据。

```sql
CREATE DATABASE gulunote CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER 'gulunote'@'localhost' IDENTIFIED BY 'REPLACE_WITH_YOUR_PASSWORD';
GRANT ALL PRIVILEGES ON gulunote.* TO 'gulunote'@'localhost';
```

复制 `.env.example` 为 `.env` 并填写URL。URL中密码的特殊字符需百分号编码；`.env`由shell读取，复杂值用单引号包裹。`GULUNOTE_DATA_ROOT`推荐绝对路径，保护该目录权限，备份密钥另行保管。首次联网准备：

```bash
./scripts/bootstrap.sh --mode native
# 若Linux缺浏览器系统库，按Playwright提示安装系统依赖：
.venv/bin/python -m playwright install-deps chromium
./scripts/doctor.sh
./scripts/start.sh --mode native
```

打开 `http://127.0.0.1:8000`。另一终端执行 `./scripts/stop.sh --mode native`。日常启动不会重新下载安装依赖；停止不会删除数据。启动器持有实例锁，启动本机API和worker。可用 `GULUNOTE_PYTHON` 指定已安装依赖的解释器。自定义端口时同时更新 `GULUNOTE_ORIGINS` 与 `GULUNOTE_RENDER_ORIGIN`。

MySQL须自行启动并持久运行。首次运行由迁移脚本创建四分区及基础设置；不要用 `metadata.create_all` 代替迁移。升级前停止服务、备份，再执行 `.venv/bin/python scripts/migrate.py`；当前尚未完成所有历史版本升级矩阵。

## Compose候选配置（未运行验证）

本环境无Docker，以下配置未经实际容器验收，不能替代原生测试。先补入并构建前端，在 `.env` 额外设置 `MYSQL_PASSWORD`、`MYSQL_ROOT_PASSWORD`（推荐随机十六进制密码，避免URL转义问题）。设置绝对 `GULUNOTE_DATA_ROOT`。

```bash
./scripts/bootstrap.sh --mode compose
./scripts/start.sh --mode compose
./scripts/doctor.sh --mode compose
./scripts/stop.sh --mode compose
```

Compose含MySQL、一次性迁移、supervisor应用容器；本机8000端口只绑定127.0.0.1。8443映射只在LAN listener启用后提供业务连接。普通停止保留卷，切勿用 `down -v` 作为修复手段。同一数据目录不得同时运行原生和Compose。容器目前以镜像默认用户运行，UID/卷权限仍需目标机确认。

## LAN与HTTPS

原生和Compose均使用独立TLS监听进程。设置服务器证书/私钥路径 `GULUNOTE_TLS_CERT`、`GULUNOTE_TLS_KEY`，把实际LAN IP/主机名加入 `GULUNOTE_HOSTS` 和 `https://地址:8443` 加入 `GULUNOTE_ORIGINS`，重启本机服务后由本机管理接口 `POST /api/v1/runtime/lan` 启停。证书SAN须包含该地址且手机必须信任。Compose证书可放在受保护data目录并用容器内 `/data/...` 路径。

LAN入口不提供密钥配置管理接口。当前应用面向可信个人局域网，无多用户账户认证，请勿公开到互联网。真手机HTTPS、软键盘和关闭活动SSE连接尚未验收。

## 数据、AI与恢复

使用说明和数据操作见 `docs/operations.md`。完整恢复需停服务并使用具备CREATE DATABASE权限的专用恢复账号；不建议把该权限授予日常应用账号。代码不会执行备份中的SQL。

AI默认无配置，不会在打开/保存时自动调用。可配置Chat Completions兼容HTTPS服务；只经Mock/模拟HTTP验收。Codex尚未完成官方授权与工具隔离，实现明确拒绝调用，不能配置成已可用。

## 测试与继续维护

后端测试会清理指定测试库！仅使用独立 `gulunote_test...` schema、路径包含独立 `test` 段的data根和 `GULUNOTE_MODE=test`。先运行迁移，再执行：

```bash
PYTHONPATH=backend .venv/bin/pytest -q
.venv/bin/ruff check backend scripts tests
PYTHONPATH=backend .venv/bin/python scripts/contracts.py
# 独立临时schema中运行；账号须有CREATE DATABASE权限
PYTHONPATH=backend .venv/bin/python scripts/acceptance_environment.py scripts/native_acceptance.py
PYTHONPATH=backend .venv/bin/python scripts/acceptance_environment.py scripts/browser_acceptance.py
PYTHONPATH=backend .venv/bin/python scripts/acceptance_environment.py scripts/performance.py
```

验收脚本只用合成资料。数据库和证据会保留供检查；运行前确认环境变量，不要用正式库测试。浏览器验收需要已构建front、Chromium和可用8000端口。性能脚本每项30次，API计时不代表浏览器端到端。

从bundle恢复Git：`git clone history.bundle GuLuNote-history`。交付版本索引见顶层 `DELIVERY.json`，阶段提交见 `docs/stages/P8/commits.json`。不得将候选版的局部通过改写为整个初版验收通过。
