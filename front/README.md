# GuLuNote 前端交付

**最终视觉依据：`GuLuNote_最终界面设计_完整交付包.zip`。技术与需求 v1.0 仅补充功能边界。**

本目录是 React + TypeScript + Vite 前端工程，已接入根目录的 FastAPI/MySQL 后端，默认使用真实同源 API。完整系统安装、运行、备份和验证请按根目录 [README](../README.md)；单独启动静态服务不能替代后端。

## 1. 立即打开

需要单独体验原浏览器演示时，先显式构建演示版：

```bash
cd GuLuNote/front
VITE_DATA_MODE=demo npm run build
python3 scripts/serve.py
```

浏览器打开 **http://127.0.0.1:4173/**。停止服务使用 `Ctrl+C`。请通过 HTTP 地址访问，不能双击 `index.html` 使用 `file://` 打开。

同一局域网手机查看界面时：

```bash
python3 scripts/serve.py --host 0.0.0.0 --port 4173
```

手机访问电脑实际局域网 IP 的 4173 端口。此处显式构建的演示版各设备分别保存数据。真实跨设备访问需使用根目录运行说明的 HTTPS LAN 入口；离线壳需要 localhost 或可信 HTTPS。

## 2. 开发与重新构建

建议 Node.js 22.12+ 或 24，使用 npm。依赖版本以 `package-lock.json` 为准。

```bash
cd GuLuNote/front
npm ci
npm run dev
```

开发地址：http://localhost:4173/ 。已有服务占用端口时先停止前一个进程。

```bash
npm run typecheck
npm test
npm run verify:assets
npm run build
```

`npm run build` 生成 `dist/` 及离线应用壳；`npm run preview` 可预览构建结果。正式静态服务应将页面路由回退到 `index.html`，资产缺失则返回 404；已附 Nginx 配置和仅用于前端的 Dockerfile。

## 3. 已实现的前端

- **最终外观**：原始横向书法字稿、山月、朱印、四张背景、字体、SVG 图标；透明度 28% 默认；无背景模糊；纸面、浅色与夜读；取消/应用外观；本机外观记忆。
- **主页点击题词**：11 词原样、按序循环、默认留白、单次 1800ms、连点替换、边界测量、减少动态、模态/切页/失焦清理。没有定时自动换词。
- **页面**：工作台、工作/学习/生活目录、待整理、笔记编辑、搜索、计划、AI 助手、六组设置、后台任务页面；URL、前进后退、手机底部导航。
- **浏览器演示数据操作**：笔记创建/编辑/置顶/收藏/移动/删除，目录树增改移删，标签，任务新增/编辑/改期/完成，关键词筛选与排序。计数由实际演示数据计算，日期使用浏览器当前时区。
- **编辑器**：CodeMirror 6，默认源码；Markdown、GFM、公式、Mermaid 预览，足够宽时分栏；Tiptap 辅助编辑简单段落/标题，复杂语法保留源码卡片。
- **本机保存**：IndexedDB，输入后草稿保留、3 秒自动保存；手动保存才生成版本，历史预览与恢复。浏览器保存失败时保留编辑缓冲和导出入口。
- **文件与引用**：选择文件、在源码编辑器中粘贴/拖入图片、本机附件保存/下载/插入，稳定笔记/附件链接、引用入口与反向引用列表。普通附件默认 5 MiB，图片单独处理。
- **数据操作**：Markdown 导入、单篇 Markdown/含附件 ZIP 导出、浏览器打印 PDF、浏览器数据备份及预检恢复。
- **AI 前端**：范围选择、问题输入、取消、来源卡片与段落弹窗、分析确认与标签建议。默认明确标记 Mock，使用真实演示笔记作为检索依据，不冒充模型回答。

## 4. 数据与接口边界

默认使用真实 API；只有显式 `VITE_DATA_MODE=demo` 才使用原演示库。演示与真实缓存分库，切换不会删除原数据。本机草稿与待同步队列持久化到 IndexedDB，不能清除站点数据代替修复同步问题。

设置中可查看 AI 与连接界面，但 **API Key、Codex 授权、真实上传、MySQL、跨设备同步、完整服务端备份与后台作业需要后端**。浏览器模式不会显示“已连接服务端”或“模型调用成功”。

`src/data/server.ts` 实现真实 API、幂等保存、增量失效同步、上传会话、后台导出与 AI 请求。原 [后端对接边界](../docs/archive/2026-10-23_01-development-history/front/docs/后端对接边界.md) 记录前端初始交付状态；当前接口以根目录 `contracts/openapi.json` 为准，剩余限制见 [问题与功能边界](../docs/archive/2026-10-23_01-development-history/docs/known-issues.md)。

## 5. 目录说明

| 目录/文件 | 内容 |
| --- | --- |
| `src/components/` | 布局、主题、题词、模态、编辑器、预览与附属面板 |
| `src/pages/` | 全部功能页面 |
| `src/data/` | 类型、演示数据、IndexedDB、HTTP 适配、数据状态 |
| `src/hooks/appearance.tsx` | 独立外观状态与非法配置回退 |
| `src/lib/` | 目录/搜索/时间规则、备份、导出、图标 |
| `src/styles/design.css` | 最终交付包 CSS，只调整资产引用路径 |
| `src/styles/application.css` | 可操作控件、错误状态与无障碍补充 |
| `public/assets/` | 交付包完整原始资产与字体许可 |
| `design-spec/source-assets.json` | 资产校验脚本使用的原始资产哈希 |
| `../docs/archive/` | 历史设计规范、前端交付说明与验收记录 |
| `dist/` | 已构建、可直接静态服务的版本 |
| `scripts/` | 静态启动、离线壳生成、原始资产校验 |
| `tests/` | 目录、保存、恢复、检索、原文及持久化规则验证 |

阅读 [设计对应与验收.md](../docs/archive/2026-10-23_01-development-history/front/docs/设计对应与验收.md) 查看原始交付的来源对应、实际验证和未覆盖的设备/服务范围。开发过程文档统一保存到根目录 `docs/archive/`，按日期与序号建立归档批次。

## 6. 设计资产说明

书法、背景、图标、字体均来自用户提供的最终交付包，没有替换为在线图库或外部字体。照片来源与授权边界沿用原交付说明；字体许可保存在 `public/assets/fonts/`。`source-assets.json` 用 SHA-256 校验 35 个原始资产文件。正文导出不包含背景、书法或题词装饰。
