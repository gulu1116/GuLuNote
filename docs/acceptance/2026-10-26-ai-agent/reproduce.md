# 测试复核说明

本轮使用本机 Docker 环境中的 Python 3.12.8、Node 22、MySQL 8.4.6 和 Chromium。只使用合成笔记及独立数据库，不使用正式知识库。后端依赖与前端锁文件保持原版本；Codex 固定为官方 npm 包 0.163.0。

数据库测试会清理数据，必须使用独立的 `gulunote_test...` 库、包含 `test` 路径段的数据根和 `GULUNOTE_MODE=test`。先完成迁移，再启动测试；不要让 pytest 与浏览器验收共用数据库。

```bash
export PYTHONPATH=backend
# 另行提供专用测试数据库 URL、数据根和 test 模式，不将密码写进报告。
python scripts/migrate.py
GULUNOTE_CODEX_TEST_BINARY=/路径/官方0.163.0/codex pytest -q
ruff check --no-cache backend scripts tests
python scripts/contracts.py

cd front
npm run typecheck
npm test
npm run build
cd ..

# 每个命令使用独立 schema；环境包装脚本也会执行迁移。
python scripts/acceptance_environment.py scripts/agent_acceptance.py
python scripts/acceptance_environment.py scripts/system_acceptance.py
```

`test_codex_protocol.py` 中有 5 个测试运行真实官方二进制、连接本机合成 Responses 服务。若未设置 `GULUNOTE_CODEX_TEST_BINARY`，这 5 项会明确跳过。本轮设置了路径，实际执行了这些测试；账号与回答仍是模拟。浏览器 Agent 验收使用 8014 端口，原系统浏览器验收使用 8000/8443。

本轮额外包装脚本在 `/tmp` 挂载目录中准备专用环境、逐项保留退出码和耗时，记录见 [commands.jsonl](evidence/commands.jsonl)。前端及 Compose 日志由宿主机重定向保存；汇总见 [final-verification.json](evidence/final-verification.json)。

## 实际部署复核

Compose 使用独立项目 `gulunote-agent-acceptance`、本机 18011/18443 端口和临时数据根。测试密码放在权限为 0600 的临时 env 文件中，未收录到证据。override 仅替换应用的端口映射。

```bash
docker compose --env-file "$ACCEPTANCE_ENV" -p gulunote-agent-acceptance \
  -f deploy/compose.yaml -f "$ACCEPTANCE_OVERRIDE" up -d --build
python3 scripts/compose_acceptance.py --project gulunote-agent-acceptance \
  --env-file "$ACCEPTANCE_ENV" --override "$ACCEPTANCE_OVERRIDE" \
  --evidence "$ACCEPTANCE_EVIDENCE"
```

此脚本会创建笔记、待办、历史、图片并导出 PDF，重启测试应用后检查数据仍在。原生配套服务另以专用临时数据根执行 `bash scripts/start_codex.sh`，实际通过 Unix 套接字读取官方程序账号状态。挂载范围、只读根目录、套接字权限和不对外开放端口的检查见 [隔离记录](evidence/isolation-native.json)。

[official-device-check.py](evidence/harness/official-device-check.py) 只供上述独立测试栈使用，地址固定为 18011。它会真实访问官方服务，发起设备授权后立即取消，再退出并删除测试配置，等待授权清理完成；不会批准登录，不会调用真实模型，也不输出设备码。失败记录与修复后的结果均保留。

## 如何看待失败和告警

- `01-ai-regression.txt` 的 2 个初始化错误来自测试早于迁移完成；等待迁移后 `01b` 通过。
- `05-codex-protocol.txt` 的 4 个断言失败来自测试把探测字符串自己写进伪造工具参数；去掉夹具中的字符串后 `05b` 通过。真实隔离用例继续检查文件内容不变、探测内容未进入模型输入。
- `19-agent-browser-final.txt` 是并发修复后模拟账号夹具没有同步新控制接口；更新夹具并使用真实控制顺序逻辑后，`19b` 和后续浏览器复核通过。
- `20-official-device.txt` 发现真实取消通知会覆盖“已取消”状态。产品代码已修复，增加迟到通知回归，`20b` 真实官方服务复测通过。
- 后端有一条测试客户端依赖弃用提示，前端构建有已有的较大分包提示；两者不影响本轮测试和构建完成，没有将其隐去。

真实个人账号完成授权、真实模型问答、套餐额度及令牌过期没有条件验证。也没有实体手机、第二台主机或正式生产部署验证。不要将模拟测试或本机容器结果写成这些项目已通过。
