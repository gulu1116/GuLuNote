# 使用、数据与维护

## 日常使用

笔记沿用原界面，自动保存约3秒；手动保存保留快照，自动保存不生成历史。状态提示“已保存在此浏览器”仅表示本地草稿/队列，不等于服务端成功。待同步可重试或导出本机稿。原文保存保留CRLF；复杂富文本扩展以原前端支持范围为限。

后端断开时只编辑已有缓存笔记；新建笔记/附件需要服务可达。删除后旧队列不能重建笔记；恢复数据库会更换epoch，旧草稿需取出后核对，不自动覆盖新库。多标签页发送有租约；完整quota/事务abort故障尚未验收。

普通附件默认5MiB，可在设置改上限；原文件保持二进制，缩略图另存。下载强制附件而非执行HTML。跨笔记引用资产被拒绝，自动复制尚未实现。永久删除不可撤销，旧版本保护其引用资产；当前无24小时GC，需注意存储增长。

搜索是本地关键词，不调用AI；实际使用全范围字面匹配。首页/搜索部分展示沿用前端装配，服务端附件名检索、完整高亮和统计待补。长库仍整体缓存笔记和历史，批量接口减少请求但不是按需加载架构。

## AI配置

在本机设置添加API服务，选定provider后发起分析/问答。密钥保存为受保护文件，不写入浏览器状态或备份。仅支持明确的Chat Completions JSON适配；需要模型返回约定JSON对象。不支持所有厂商专有协议。取消后不得自动恢复付费请求；重启后外部任务需要确认。

Mock是显式模式，只验证流程与权限范围，不代表真实模型质量。SSE为等待/终态通知而非逐token。Codex CLI在环境中可用，但没有可靠的工具禁用与canary证明，因此返回 `CODEX_ISOLATION_UNVERIFIED`。不复用开发工具凭据，不把“已安装”当作“已接入”。

## 导入导出

编辑器Markdown和PDF导出菜单先保存当前内容；失败会阻止导出。Markdown当前返回带manifest的便携ZIP，非裸.md。导出文件由任务生成，通过 `/api/v1/transfers/{id}/download` 下载。PDF依赖本机浏览器和打印页；外部网络资源被阻断。

导入接口支持UTF-8 Markdown，以及当前格式便携ZIP。ZIP通过 `/imports/prepare` 预览，再用token调用 `/imports/{id}/commit`，同名选择跳过/重命名。输入上限64MiB；不同笔记复制独立资产。源码内联链接会转换，引用式/复杂转义语法仍保留原值，不保证离开系统后全部有效。尚无完整通用文件夹向导或可恢复批次。

## 备份与恢复

必须先停止supervisor，不得边写边复制data目录冒充一致备份。加载自己的 `.env` 后执行（可在受控终端用 `set -a; source .env; set +a`）：

```bash
./scripts/stop.sh
.venv/bin/python -m app.supervisor.backup backup /absolute/backup.zip
# 在独立测试实例先验证，恢复会替换活动知识库：
.venv/bin/python -m app.supervisor.backup restore /absolute/backup.zip --replace-existing
./scripts/doctor.sh
./scripts/start.sh
```

备份登记正式表、原附件、大小和SHA256；不含API凭据、浏览器草稿、缩略图/临时输出等可再建内容。包内database.sql仅供审计；恢复仅使用结构化数据和预定义表字段，禁止执行包内SQL。迁移版本不匹配会拒绝。

恢复创建新schema、复制新附件根、检查关系/摘要，再原子更新 `data/runtime/active.json`。笔记ID保留、epoch更新；清除旧回执和游标，待处理外部任务需重新确认，导出文件失效。旧schema和附件仍保留，不能随手删除。数据加密/备份传输保密由使用者自己的环境管理。

恢复若进程被杀，维护标记会保留并阻止写入。**自动崩溃回滚尚未实现，不要直接删维护标记继续运行**。停服务，保留所有现场，检查restore journal中的old/new和数据库内容；只有核对目标generation与epoch一致后才由维护人员选择原子恢复旧指针或完成新库切换。当前版本不支持无人值守灾难恢复。

恢复账号需要CREATE DATABASE及新schema权限；日常账号不必拥有。恢复到另一台Ubuntu、磁盘满/断电与切换前后故障注入未验证，是正式发布阻塞。

## 兼容与限制

Python3.12/Linux/flock，MySQL8.4.6；不使用SQLite替代。当前Alembic head为6f8bae938482，API路径v1，portable/backup格式由manifest区分，浏览器库v2。模型配置恢复后须重新填密钥。所有正式数据登记通过SQLAlchemy metadata；新增表必须纳入迁移及恢复完整性检查。

本次不提供上游素材/前端的再授权声明；保留原来源约束和依赖各自许可证。运行数据、凭据、完整前端、node_modules和数据库二进制均不在交付包中。
