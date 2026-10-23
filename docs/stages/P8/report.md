# P8 集成验收与当前交付

**结论：交付全部已实现代码；初版整体未完成，未正式放行。** 用户要求无论开发完成度如何都交付，当前缺口详见 `docs/known-issues.md`，原需求109个A/X/N/补充验收条目的完整状态见 `docs/acceptance-matrix.md`。其中9条列明范围通过，17条阻塞，83条完整断言未执行；不能把局部测试成功写成全部验收通过。

代码候选提交：`26b0bf0d2aa5cde71a8bf28b1e17c198f35efa04`。之后的文档提交不改变已测业务代码。精确依赖、构建hash、迁移头见candidate.json；各阶段提交见commits.json。

| 验收范围 | 实际结果及证据 |
| --- | --- |
| 后端API/真实MySQL/规则 | 20项通过，1项依赖弃用警告；backend-tests.txt。含事务幂等、旧序号/epoch、目录防环/8层目录、历史、资产引用、搜索/日期、同步、导出/恢复 |
| 前端 | TypeScript检查、43项测试与生产构建通过；frontend-tests.txt、frontend-build.txt。30项原文测试并非30项浏览器编辑流程 |
| 真实浏览器 | Chromium131页面→API→MySQL保存、断网编辑刷新、重连落库、PDF生成、390×844视口通过；P5/browser.json。真手机未验证 |
| 模拟AI | Mock通过真实任务/DB；HTTP MockTransport验证成功、401、429、503、错误格式、超时及最多3次重试。未调用真实服务，不证明模型答案质量 |
| 千篇性能 | 1000篇×5000字，每项30次；打开API P95 4.86ms，单条命中搜索89.12ms，广泛命中搜索152.73ms，全部请求成功；performance.json。仅热API测试，不含浏览器/网络 |
| 原生运行 | 新schema迁移、启动/停止/重启、重复实例拒绝、同源写入、异源拒绝、数据/epoch保留及doctor通过；native.json |
| 安装 | 新venv按requirements.lock安装、安装项目wheel、pip check通过；dependency-install.txt。不是干净Ubuntu整机验收 |
| 备份恢复 | 同机新MySQL schema恢复保留笔记ID/CRLF、更新epoch通过；test_transfer.py。异机、断电和自动回退未验证 |
| 代码质量/交付 | Ruff通过；shell语法检查通过；补丁应用到原上传前端后18个改动文件字节一致，patch-check.json |

本阶段修复：全库逐篇请求改50篇批量快照；列表查询避免读正文，搜索路径复用；本机Origin默认值；停止流程不依赖PID命名空间；uint64边界；待办配置时区；保存失败阻止旧稿导出；链接转换保护代码字面量；未完成的Codex/网页备份入口明确禁用。

当前未完成实现包括Codex隔离授权、完整会话追问、导出资产pin、导入补偿和可恢复批次、恢复崩溃自动回退、资产GC与跨笔记复制、完整增量缓存同步及部分查询/页面流程。Compose、真手机HTTPS、真实API和异机恢复缺环境验证；这些均保留为开放项，不用模拟结论覆盖。

交付含非前端源码、迁移、依赖、配置示例、测试、部署/启动脚本、OpenAPI、运行说明、详细问题文档、阶段报告、前端累计补丁和完整Git bundle。不含完整前端、node_modules、运行数据或密钥。后续按known-issues.md逐项关闭后重新形成候选，不建议直接用于不可丢失的正式知识库。
