# 前端累计适配补丁

`integration.patch` 相对原上传front目录生成，保留原布局、素材和编辑器，包含真实API接入及本轮深度审查修复。当前工作目录的front已应用，不能再次应用。

在另一个未修改的原始front上，从项目根目录执行一次：

```bash
git apply --check --directory=front frontend-patches/integration.patch
git apply --directory=front frontend-patches/integration.patch
cd front
npm ci
npm run typecheck
npm test
npm run build
```

默认真实API。旧演示只在显式 `VITE_DATA_MODE=demo` 构建时启用；旧浏览器数据不自动删除或迁移。完整系统按根README运行。

本轮修复涵盖持久草稿与增量同步、后台状态刷新、过期会话重试、真实导出下载、ZIP预检导入、服务商管理、分析确认与追问、计划周期边界、打印样式及依赖安全补丁。原始资产不变。

维护时保留原始front的独立副本；生成脚本不再修改基线，也不依赖旧机器上的压缩包绝对路径：

```bash
python3 scripts/frontend_patch.py --baseline /path/to/original/front
python3 scripts/frontend_patch.py --baseline /path/to/original/front --check
```

脚本先生成累计补丁，再从新复制的原始基线验证应用并逐文件核对。上轮验收摘要见 [补丁核验记录](../docs/archive/2026-10-23_01-development-history/docs/stages/review-20261023/patch-check.json)；已修复与未完成边界见 [问题记录](../docs/archive/2026-10-23_01-development-history/docs/known-issues.md)。本次文档归档后的补丁核验见 [归档验证记录](../docs/archive/2026-10-23_01-development-history/archive-check.json)。
