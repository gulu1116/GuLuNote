# Codex 官方账号和笔记知识库 Agent 使用说明

日期：2026-10-26。当前工作区的前端已更新，可以直接构建；不需要重新应用历史 `integration.patch`。

## 选择一种接入方式

**API 接入**：在本机打开“设置”，新建模型配置，选择 API，填写 Chat Completions 兼容服务的 HTTPS 地址、模型和密钥。勾选“笔记知识库 Agent”，保存后测试连接。在知识库助手中选择该配置和笔记范围，再提问。现有配置保留原来的直接问答方式，需要 Agent 时再编辑开启。

Agent 会按需要搜索关键词、读取相关笔记，再给出引用。它使用普通 Chat Completions 请求传递 JSON 动作，不要求供应商另行提供工具调用接口，也不接入任意远程 Agent 服务。模型需要能稳定遵循 JSON 指令；格式不合要求会明确报错。

**Codex 官方账号**：先启动下面的配套服务。在本机设置中新建 Codex 配置并保存，点击“使用官方账号授权”，打开界面提供的 OpenAI 官方页面并输入设备码。若官方要求启用设备授权，请按官方提示在账号安全设置中开启。授权完成后，点击“查看可用模型”，在“编辑”中填入所选模型，再测试连接。授权成功与模型调用成功是两项独立检查。

授权只在 OpenAI 官方页面完成。GuLuNote 不收集密码，不要求粘贴浏览器 Cookie，也不导入电脑上日常使用的 Codex 登录文件。设备码不要转发给他人。局域网入口不能管理授权或密钥。

## 启动 Codex 配套服务

Compose 方式使用更新后的 `deploy/compose.yaml`。首次升级需要重新构建；常规启动方式保持原样：

```bash
./scripts/bootstrap.sh --mode compose
./scripts/start.sh --mode compose
```

独立 `codex` 容器通过私有 Unix 套接字服务应用，不开放 TCP 端口。它只挂载专用授权卷和通信卷，不挂载笔记、附件、数据库或宿主机 Codex 目录。应用与该容器默认使用 UID 1000；自行调整用户身份时，两者 UID 必须一致。首次构建需能下载官方 npm 包。

原生后端也通过 Docker 运行这个配套服务：

```bash
# 与应用一样读取项目 .env；使用同一 GULUNOTE_DATA_ROOT。
bash scripts/start_codex.sh
./scripts/start.sh --mode native
```

授权文件保存在 `<GULUNOTE_DATA_ROOT>/secrets/codex/`，通信套接字在 `runtime/codex/`。停止原生应用不会自动停止配套容器；可执行 `docker stop gulunote-codex-native-codex-1`，再次运行启动脚本即可恢复。不要删除授权目录或卷作为常规重启方法。仅使用 API 接入不需要启动这个配套服务。

## 使用边界与维护

- 每次 Agent 请求最多 8 轮、8 篇来源、24,000 字符的工具结果。单次读取最多 6,000 字符；界面会展示查阅步骤数量。资料较长或问题较大时，缩小范围、补充关键词后重试。
- Agent 只能读本次范围内的笔记标题和正文，不执行命令，不读取本机文件、附件内文或网页。目录、标签仅给出建议，采用建议仍需主动确认。回答质量仍需结合来源判断。
- 取消请求、来源被删改、范围失效或模型配置变化后，后续工具和请求会停止；已发送给外部服务的内容无法收回。长请求可能超过界面的等候时间，可在后台任务中查看状态。
- 点击“退出本应用的 Codex 账号”只退出本应用的专用账号。删除配置会取消相关任务，并排队清理授权；如果服务暂时不可用，请在后台任务中检查清理结果，恢复服务后重试。
- 授权按知识库、恢复后的世代和配置分别保存。完整恢复后需要重新授权；应用备份不包含 API 密钥或 Codex 授权文件。旧授权目录不会混入新知识库。
- 官方程序固定为 `codex-cli 0.163.0`。本实现依赖的 app-server 接口官方仍标注为实验性质；升级版本前必须重跑协议、授权和工具隔离测试，不能直接改成自动跟随最新版。

本次已真实验证官方设备授权的发起和取消，但没有完成个人账号授权，也没有用真实外部模型回答。真实套餐权限、额度、令牌过期和模型回答质量仍需在具备条件时验收。相关官方说明：[app-server](https://learn.chatgpt.com/docs/app-server)、[认证](https://learn.chatgpt.com/docs/auth)、[配置](https://learn.chatgpt.com/docs/config-file/config-reference)。

## 前端差异交付

继续遵循 ADR-001，Git 中交付增量补丁，不重复纳入完整前端。对于当前工作区，直接构建即可。对于从原始上传版本重新装配的副本，先按 [上一轮装配步骤](../2026-10-23/reproduce.md) 得到 2026-10-23 基线，再在该前端目录执行：

```bash
git apply /绝对路径/docs/acceptance/2026-10-26-ai-agent/frontend-agent.patch
npm ci
npm run typecheck
npm test
npm run build
```

新补丁实际应用后，99 个文件与本次工作区校验值一致，见 [校验表](frontend-sha256.json) 和 [补丁验证](evidence/frontend-patch.json)。本次没有改背景图、依赖版本或原有演示数据。
