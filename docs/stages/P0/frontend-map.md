# 前端现状与适配

| 入口 | 当前实现 | 后续 |
|---|---|---|
| src/data/repository.ts | 默认 demo；idb 保存整库，API 分支字段不符合契约 | 保留 Command 和组件 props，适配明确 HTTP 命令 |
| pages/Editor.tsx | CodeMirror、3 秒自动保存、300ms 草稿、序列检查 | 持久 outbox、跨标签页、epoch、精确确认 |
| components/RichEditor.tsx | 段落/标题块编辑、复杂源码卡片 | 支持简单列表/引用、保留原文范围 |
| components/MarkdownView.tsx | GFM、KaTeX、Mermaid、本地资源 | HTML 白名单、脚注/目录/高亮、PDF 就绪信号 |
| components/EditorPanels.tsx | 历史/附件本地数据，AI API 只提交不取结果 | 接真实任务、引用、分析应用 |
| pages/Library.tsx | 目录、元数据、删除，操作本地整库 | 后端预览确认、revision、防环 |
| pages/Search.tsx | 浏览器扫描，名称/正文匹配 | 服务端检索/范围/游标 |
| pages/Planner.tsx | 本地任务，跨月周筛选不正确 | 服务端日期规则 |
| pages/Settings.tsx | 演示备份与部分配置入口 | 管理服务、真实备份恢复 |
| pages/Assistant.tsx | mock 关键词原文，API /ai/ask 未实现 | Provider 选择、问题/事件/引用 |
| scripts/generate-sw.mjs | 本地壳，升级立即删除旧缓存 | 保留旧标签页资源，API network-only |

前端源码可复用，未验证 UI 流程不标通过。
