# GuLuNote 开发过程文档归档

需求讨论、设计方案、开发计划、阶段报告、已修复问题、历史操作说明和验收证据统一保存在本目录。当前安装与运行方式见项目根目录 [README](../../README.md)。历史文档中的功能状态、路径和命令反映其形成时的版本。

每批使用 `YYYY-MM-DD_序号-主题/` 命名，日期为归档日期，同日序号从 `01` 递增。新增资料建立后续批次；历史原文和证据保留不改写。各处现有 `README.md` 保留在原位置，必要时更新归档入口。

| 归档日期与序号 | 内容 | 文件索引与校验 |
| --- | --- | --- |
| [2026-10-23 / 01](2026-10-23_01-development-history/README.md) | 需求与界面设计、开发计划、P0～P8报告、深度审查修复记录、前端交付文档和原交付快照 | [INDEX.json](2026-10-23_01-development-history/INDEX.json) · [归档验证](2026-10-23_01-development-history/archive-check.json) |

常用入口：[问题与剩余功能边界](2026-10-23_01-development-history/docs/known-issues.md)、[深度审查记录](2026-10-23_01-development-history/docs/stages/review-20261023/review.json)、[需求验收矩阵](2026-10-23_01-development-history/docs/acceptance-matrix.md)、[阶段历史](2026-10-23_01-development-history/docs/stages/)。

归档保留文件原有的版本控制边界：原已跟踪的报告随 Git 重命名提交；原未跟踪的需求、设计交付包、PDF、素材及 bundle 保留为本地原件，清单标记 `tracked_before: false`。复制整个项目或交付资料时需一并保存这些本地归档，单独克隆 Git 不包含它们。前端目录移出的历史资料同时反映在累计补丁中。
