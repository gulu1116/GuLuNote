# 前端适配补丁

integration.patch相对用户上传的原front目录生成，包含18个新增或修改文件；不包含完整前端或素材。按根README的git apply步骤使用，不要对已应用过补丁的目录重复应用。

修改范围：真实数据repository/IndexedDB队列、连接与草稿状态、搜索/AI接口、编辑器导出、打印页、少量路由/ID适配、必要类型与测试；保留原布局、素材和编辑器。新server.ts用50篇批量接口装配原LibraryData，后端默认真实模式。

原演示数据继续保留，测试显式demo；不自动迁移旧演示中用户输入。Codex和网页完整备份目前禁用且解释原因，CLI备份可用。前端未修复问题逐条列在docs/known-issues.md的FE01～FE16，不代表这18个文件已完成全部UI验收。

原包应用检查已执行，并逐文件与当前前端字节比较通过，证据为docs/stages/P8/patch-check.json。不要将前端累计patch当成后端源码；后端在backend目录完整交付。
