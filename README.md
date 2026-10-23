# GuLuNote 开发候选版

本项目已完成一轮深度审查与修复，覆盖真实前后端、离线草稿、后台任务、附件、导入导出、恢复与依赖安全。最近一轮验证与剩余限制见 [2026-10-23 审查记录](docs/archive/2026-10-23_01-development-history/docs/stages/review-20261023/review.json) 和 [问题与功能边界](docs/archive/2026-10-23_01-development-history/docs/known-issues.md)；P0～P8报告保留历史状态，不能代替当前验收，也不能据局部通过宣称全部初版需求完成。

## 目录与前端补丁

- `backend/`：FastAPI业务、worker/supervisor及Alembic迁移。
- `tests/`、`scripts/`：回归、性能/浏览器验收和启动脚本。
- `contracts/openapi.json`：当前接口；可在运行服务的 `/docs` 查看。
- `frontend-patches/integration.patch`：相对上传前端的累计最小范围补丁，不包含完整前端。
- [docs/archive/](docs/archive/README.md)：按日期与序号保存需求设计、阶段报告、已修复问题和验收证据；后续开发过程文档也统一归档到这里。
- `docs/archive/2026-10-23_01-development-history/history.bundle`：原交付的Git历史快照。

先将原上传压缩包中的 `front/` 放到本项目根目录，然后应用补丁（只应用一次）：

```bash
git apply --check --directory=front frontend-patches/integration.patch
git apply --directory=front frontend-patches/integration.patch
cd front
npm ci
npm run typecheck
npm test
npm run build
cd ..
```

使用Node 22与npm；当前依赖以 `front/package-lock.json` 和 `requirements.lock` 为准，审查环境见本轮验收记录。默认真实API，原演示只用于显式 `VITE_DATA_MODE=demo` 测试。旧演示IndexedDB不删除，但尚无把其中用户数据迁入后端的自动向导；先通过旧界面导出。新缓存数据库为 `gulunote-server-v1` v2。

## 原生安装与运行（Linux）

准备Python 3.12、Node/npm、MySQL 8.4.6和Chromium运行依赖。MySQL启用 `ngram_token_size=2`、`innodb_ft_enable_stopword=OFF`。为应用建立独立utf8mb4数据库和仅该库读写/迁移权限的账号；不要使用业务生产库或提交凭据。

```sql
CREATE DATABASE gulunote CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER 'gulunote'@'localhost' IDENTIFIED BY 'REPLACE_WITH_YOUR_PASSWORD';
GRANT ALL PRIVILEGES ON gulunote.* TO 'gulunote'@'localhost';
```

复制 `deploy/native.env.example` 为 `.env` 并填写URL。URL中密码的特殊字符需百分号编码；`.env`由shell读取，复杂值用单引号包裹。`GULUNOTE_DATA_ROOT`推荐绝对路径，保护该目录权限，备份密钥另行保管。首次联网准备：

```bash
./scripts/bootstrap.sh --mode native
# 若Linux缺浏览器系统库，按Playwright提示安装系统依赖：
.venv/bin/python -m playwright install-deps chromium
./scripts/doctor.sh
./scripts/start.sh --mode native
```

打开 `http://127.0.0.1:8000`。另一终端执行 `./scripts/stop.sh --mode native`。日常启动不会重新下载安装依赖；停止不会删除数据。启动器持有实例锁，启动本机API和worker。可用 `GULUNOTE_PYTHON` 指定已安装依赖的解释器。自定义端口时同时更新 `GULUNOTE_ORIGINS` 与 `GULUNOTE_RENDER_ORIGIN`。

MySQL须自行启动并持久运行。首次运行由迁移脚本创建四分区及基础设置；不要用 `metadata.create_all` 代替迁移。升级前停止服务、备份，再执行 `.venv/bin/python scripts/migrate.py`；当前尚未完成所有历史版本升级矩阵。

## Compose安装与运行

复制 `deploy/compose.env.example` 为根目录 `.env`，填写独立密码和绝对 `GULUNOTE_DATA_ROOT`。构建会在Node容器中编译已应用补丁的前端，再安装Python依赖和PDF渲染所需的Chromium headless shell，无需预先生成 `front/dist`。数据库密码通过独立环境变量组装URL，避免特殊字符破坏连接字符串。

```bash
./scripts/bootstrap.sh --mode compose
./scripts/start.sh --mode compose
./scripts/doctor.sh --mode compose
./scripts/stop.sh --mode compose
```

Compose含MySQL、一次性迁移、supervisor应用容器；本机8000端口只绑定127.0.0.1。8443映射只在LAN listener启用后提供业务连接。普通停止保留卷，切勿用 `down -v` 作为修复手段。同一数据目录不得同时运行原生和Compose。应用和迁移容器默认使用UID/GID 1000；数据目录需允许该身份读写。其他UID的宿主机请显式设置Compose的 `user` 或调整测试目录归属，不要对整个项目放宽权限。

## LAN与HTTPS

原生和Compose均使用独立TLS监听进程。设置服务器证书/私钥路径 `GULUNOTE_TLS_CERT`、`GULUNOTE_TLS_KEY`，把实际LAN IP/主机名加入 `GULUNOTE_HOSTS` 和 `https://地址:8443` 加入 `GULUNOTE_ORIGINS`，重启本机服务后由本机管理接口 `POST /api/v1/runtime/lan` 启停。证书SAN须包含该地址且手机必须信任。Compose证书可放在受保护data目录并用容器内 `/data/...` 路径。

LAN入口不提供密钥配置管理接口。当前应用面向可信个人局域网，无多用户账户认证，请勿公开到互联网。真手机HTTPS、软键盘和关闭活动SSE连接尚未验收。

## 数据、AI与恢复

原交付的 [操作说明](docs/archive/2026-10-23_01-development-history/docs/operations.md) 已归档，内容反映当时版本；当前运行方式以本 README 为准。完整恢复需停服务。日常应用账号保持当前库权限，可用 `GULUNOTE_RESTORE_DB_URL` 指定同一MySQL服务上的专用恢复账号；该账号须能CREATE DATABASE及向原应用账号授予新库权限。恢复会先核验新库，再切换活动指针；中断后由supervisor按journal核验或回退。代码不会执行备份中的SQL。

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

从原交付bundle恢复Git：`git clone docs/archive/2026-10-23_01-development-history/history.bundle GuLuNote-history`。原交付版本索引见 [DELIVERY.json](docs/archive/2026-10-23_01-development-history/DELIVERY.json)，阶段提交见 [P8 提交记录](docs/archive/2026-10-23_01-development-history/docs/stages/P8/commits.json)。不得将候选版的局部通过改写为整个初版验收通过。

本轮完整浏览器回归（仅独立测试库）：

```bash
PYTHONPATH=backend .venv/bin/python scripts/acceptance_environment.py scripts/system_acceptance.py
```

重新生成或核验累计补丁时，必须保存一份未应用补丁的原始 `front`，不能把当前目录当作基线：

```bash
python3 scripts/frontend_patch.py --baseline /path/to/original/front
python3 scripts/frontend_patch.py --baseline /path/to/original/front --check
```

归档中的 `DELIVERY.json` 与 `history.bundle` 保留原交付快照；修复后的代码以当前 Git 提交为准，验证范围见归档的审查记录。归档按 `YYYY-MM-DD_序号-主题/` 命名，文件原路径、大小和 SHA-256 记录在批次 `INDEX.json` 中。
