# 如何复核这轮结果

当前工作区的前端已经应用修复，可以直接构建。不要在这个前端上重复应用补丁。

## 代码与前端交付

后端、部署配置和测试在 Git 中；前端继续遵循 `docs/stages/P0/decisions.md` 的 ADR-001：保留原前端，使用差异补丁交付，没有把完整前端重新纳入 Git。

从原始上传前端重新装配时，在独立的前端副本中依次应用：

1. 已归档的 `docs/archive/frontend-patches/integration.patch`。
2. 本目录的 `frontend-01-draft-safety.patch`。
3. 本目录的 `frontend-02-acceptance-fixes.patch`。
4. 本目录的 `frontend-03-reading-details.patch`。
5. 将 Git 中跟踪的 6 个前端文件覆盖到对应位置：素材清单、4 张高清背景及 `scripts/generate-sw.mjs`。这些文件单独由 Git 交付，避免重复修改补丁。

示例命令为 `git apply /绝对路径/frontend-01-draft-safety.patch`，运行目录是独立前端副本。完整顺序已实际应用验证，97 个文件与当前工作区逐字节一致，见 [完整补丁链记录](evidence/full-patch-chain.json) 和 [最终文件校验表](frontend-sha256.json)。原归档补丁没有修改。仅克隆当前 Git 并不能获得完整前端，仍需原始前端或当前完整工作区。

## 测试条件

使用 Python 3.12.8、Node 22、MySQL 8.4.6；数据库启用 `ngram_token_size=2`，测试账号能够创建独立测试 schema。Python 依赖来自 `requirements.lock`，前端来自 `front/package-lock.json`。本轮使用 Docker 开发容器，没有修改系统全局配置。

设置好独立测试数据库连接和数据目录后，可执行以下命令。连接密码只放环境或受保护的配置文件，不写入报告。

```bash
# 必须是独立测试库；测试会清理该库的数据。
export GULUNOTE_MODE=test
export PYTHONPATH=backend
# GULUNOTE_DB_URL 指向 gulunote_test 开头的专用数据库。
# GULUNOTE_DATA_ROOT 指向包含 test 路径段的专用目录。

python scripts/migrate.py
python -m pytest -q
python -m ruff check --no-cache backend tests scripts

cd front
npm ci
npm run typecheck
npm test
npm run build
cd ..

python scripts/acceptance_environment.py scripts/system_acceptance.py
python scripts/acceptance_environment.py scripts/browser_scale_restore.py
python scripts/acceptance_environment.py scripts/native_acceptance.py
```

三个浏览器/启动脚本分别使用 8000/8443、8012、8011 端口。不要同时运行会占用相同端口的脚本，也不要让 pytest 和另一套验收共用一个 schema。本轮使用额外的小包装脚本把数据根放到 `/tmp` 挂载目录，并为每套验收创建独立 schema；脱敏包装脚本保存在 `evidence/harness/`。测试服务结束后停止，合成数据库保留供检查。

## Compose 复核

本轮使用独立项目名 `gulunote-final-acceptance`，发布到本机 18011/18443，数据放在独立临时目录。配置结构见 `deploy/compose.yaml`，镜像由实际源码构建；没有借用其他业务容器或正式数据库。

```bash
docker compose --env-file "$ACCEPTANCE_ENV" -p gulunote-final-acceptance \
  -f deploy/compose.yaml -f "$ACCEPTANCE_OVERRIDE" build
docker compose --env-file "$ACCEPTANCE_ENV" -p gulunote-final-acceptance \
  -f deploy/compose.yaml -f "$ACCEPTANCE_OVERRIDE" up -d
python3 scripts/compose_acceptance.py \
  --env-file "$ACCEPTANCE_ENV" --override "$ACCEPTANCE_OVERRIDE" \
  --evidence "$ACCEPTANCE_EVIDENCE"
```

`ACCEPTANCE_ENV` 包含独立测试密码、可写数据目录、允许的主机和来源；override 将应用的端口替换为 `127.0.0.1:18011:8000`、`127.0.0.1:18443:8443`。脚本会创建合成笔记、待办、历史、图片，导出 PDF，并重启本测试应用验证数据仍在。不要对正式库运行，也不要用 `down -v` 清理需要保留的卷。

## 如何阅读证据

`evidence/commands.jsonl` 记录包装脚本执行的命令、时间、耗时和退出码。前端和宿主机 Compose 命令的独立日志也保存在同目录，由 `evidence/final-verification.json` 汇总。失败日志保留，用 [问题清单](issues.md) 判断属于产品问题还是测试脚本问题。

后端和浏览器验收用真实 MySQL、文件系统和本机服务，但数据均为合成资料。前端单元测试使用模拟 IndexedDB/fetch；AI 使用 Mock 或受控 HTTP transport；故障注入、时间前移、视口和 CSS 缩放均有单独标识。任何一类都不能自动替代真实外部模型、实体手机或第二台 Ubuntu。
