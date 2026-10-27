# 审查依据与复核记录

本文件供需要核查细节的人使用。问题、影响和建议请先看[问题清单](README.md)。

## 检查对象与结果边界

日期：2026-10-27，时区 Asia/Shanghai。应用基线是 `main` 的 `b5cb970`，通过当前本机 Docker 中的 Chromium 查看 `http://127.0.0.1:8000`。

| 检查 | 实际结果 | 能说明什么 |
| --- | --- | --- |
| 前端文件核对 | 99 个文件与前一轮校验表一致 | 审查的是当前交付的前端，不是另一套设计预览。 |
| 运行容器与本地前端构建产物核对 | 158 个文件一致 | 浏览器打开的构建产物与本地 `front/dist` 一致。 |
| 本机真实页面 | 38 个状态，未提交 API 写入，没有捕获到页面 JavaScript 异常 | 页面能够打开；不代表其中的操作设计合理。 |
| 合成资料与合成 AI 回复 | 15 个状态；未调用真实模型 | 可以复现当前前端的状态和显示问题，不能证明真实后台、授权或模型已通过验收。 |
| 当前服务 | 检查后继续运行 | 本轮没有为审查而重启或重建用户服务。 |
| 既有文件 | 单独校验开始前受 Git 跟踪文件的内容及缺失状态 | 原有整理文档的改动继续保留，不随审查提交。 |

核对文件：[前端一致性](evidence/frontend-check.json)、[服务状态](evidence/services.txt)、[既有文件保留记录](evidence/worktree-preservation.json)。

真实页面检查使用新的浏览器上下文，不读取日常浏览器的登录状态。采集前确认笔记、任务、服务配置均为空；脚本如果发现已有内容会停止自动截图，避免将个人资料写入报告。所有业务写请求被中止，最终记录中没有触发写请求。

合成检查把 `/api/` 请求全部截获，返回脚本内的虚构资料。两次 AI 提问均由浏览器拦截返回，没有到达应用后端或外部模型。截图右下角标明“合成资料”。脚本中没有账号密码、真实 API Key 或个人笔记。

没有进行真实账号同意授权、真实模型调用、模型回答质量、系统显示缩放、其他浏览器、真手机和长期使用测试。未改变测试代码，也没有重跑与文档审查无关的全量后端回归。

## 桌面布局实测

以下值来自页面完成加载和字体、图片就绪后的测量。所有尺寸单位为 CSS 像素。

| 浏览器可用区域 | 首页文档高度 | 空计划页文档高度 | 应用外框宽度 |
| --- | ---: | ---: | ---: |
| 1024×640 | 808 | 932 | 1024 |
| 1280×720 | 832 | 944 | 1280 |
| 1366×768 | 832 | 944 | 1366 |
| 1440×900 | 928 | 944 | 1440 |
| 1920×1080 | 1108 | 1108 | 1660 |
| 2560×1440 | 1468 | 1468 | 1660 |

这批空页面没有测到整页横向溢出，因此报告没有把“所有桌面尺寸都横向撑破”写成事实。已经确认的是：内容很少时仍有固定高度造成的纵向滚动；低高度窗口中导航超出首屏；大屏外框被限制。文章很长时正常出现滚动，不属于同一个问题。

在 1366×768 首页，主题区为 270 像素高，笔记与事项区域从约 418 像素开始。侧栏高度计算没有包括上方约 28 像素的同步操作区，导致其底部超出可视区。1024×640 时还受到 660 像素最小高度的限制。

原始数据：[live-results.json](evidence/live/live-results.json)。其中 `pages` 记录页面尺寸、组件边界和表单焦点；`checks` 记录新建目录草稿、日期标题和未配置服务时的发送状态。

## 已复现的连续操作问题

| 场景 | 复核操作 | 观察到的实际结果 |
| --- | --- | --- |
| 分栏随窗口变化 | 宽窗口切分栏，再缩至 1024×640 | 顶部仍选中“分栏”，源码区域 `display: none`，只剩预览。窄窗口直接点分栏则切为 `read`。 |
| 目录层级 | 父目录仅有子目录，笔记放在子目录中 | 父目录内容区显示“还没有笔记”；目录树没有展开、折叠控件。 |
| 首页全部笔记 | 样例分别放在工作、学习，点击首页“查看全部” | 跳到 `/sections/work/folders/root`。 |
| 任务日期与逾期 | 放入今天、昨天未完成、周计划今天到期、未安排已到期四条事项 | 今天主列表只出现今天日计划；右侧包含周计划和未安排项，没有明确的到期区分。 |
| 任务搜索 | 输入没有任何匹配的搜索词 | 主列表为空，右侧长期栏仍保留原事项。 |
| 长期范围 | 点击“长期” | 主列表只列未定日期；右侧同时列周计划与未定日期。 |
| 快速添加任务 | 打开新增事项，填标题后按 Enter | 表单仍打开，没有完成快速添加。没有因此提交真实任务。 |
| 搜索返回 | 选择工作范围、按修改时间排序，打开结果再后退 | 范围恢复为全部，排序恢复为相关度。 |
| 搜索摘要 | 合成服务返回包含“下一步”的笔记 | UI 摘要取正文第一段，没有出现正文后面的命中词。这里只验证结果展示。 |
| AI 失败后显示 | 第一问返回成功，第二问返回失败 | 页面显示第二问标题，同时保留第一问答案。 |
| AI 切换服务 | 有答案时把选择器从 API 切为 Codex | 旧答案仍显示，没有生成时服务的单独标识。 |
| AI 返回页面 | 从助手进入设置，再回助手 | 先前问题和回答不再显示；输入框为空。 |
| AI 目录范围显示 | 选择学习分区内的“研究资料”目录 | 显示成“范围：工作 / 研究资料”。未据此认定实际发送范围也发生错误。 |

原始数据：[simulated-results.json](evidence/simulated/simulated-results.json)。该文件记录的是**问题被成功复现**，不是“产品功能全部通过”。

## 问题与代码位置

以下前端路径均相对于项目的 `front/src/`，行号对应本次审查基线。部分问题由多个组件共同造成，列出的是最直接的位置。

| 编号 | 主要位置 | 证据类型 |
| --- | --- | --- |
| UX01 | `styles/design.css:98`、`:135`、`:1896`；`data/context.tsx:123` | 真实尺寸测量、代码 |
| UX02 | `styles/design.css:98`、`:1921`；`components/AppShell.tsx:139` | 真实尺寸测量、代码、布局建议 |
| UX03 | `styles/application.css` 中 1100 像素媒体规则；`pages/Editor.tsx:252`、`:303` | 合成资料下的真实前端交互、代码 |
| UX04 | `styles/design.css:297`、`:1900`；`components/HomeHero.tsx` | 真实页面、空间分配判断 |
| UX05 | `styles/design.css:77`、`:106`、`:2141` | 真实页面、视觉取舍 |
| UX06 | `hooks/appearance.tsx:9`；`components/AppearanceDialog.tsx:47`；`components/AppShell.tsx:227` | 真实设置入口、代码、视觉取舍 |
| UX07 | `data/context.tsx:123`；`components/ServerSettings.tsx:80`；`components/CodexAccount.tsx:95` | 真实页面、合成配置展示、代码 |
| UX08 | `pages/Library.tsx:216`、`:305`、`:462` | 真实表单 |
| UX09 | `pages/Library.tsx:368` | 合成目录树、代码 |
| UX10 | `pages/Library.tsx:21`、`:216`、`:382` | 代码、目录操作审查 |
| UX11 | `pages/Library.tsx:353`、`:479` | 合成父目录、代码 |
| UX12 | `pages/Editor.tsx:330`；`components/AppShell.tsx:63` | 合成编辑页面、代码；未在真库创建笔记 |
| UX13 | `pages/Library.tsx:119`、`:203` | 代码、表单设计审查 |
| UX14 | `pages/Home.tsx:21`、`:75`、`:197` | 合成资料点击导航、真实空库、代码 |
| UX15 | `pages/Search.tsx:32`、`:52`、`:136` | 合成搜索返回、代码 |
| UX16 | `pages/Search.tsx:248`；`lib/domain.ts:57` | 合成搜索结果、代码 |
| UX17 | `pages/Planner.tsx:14`、`:96` | 真实表单、合成资料键盘检查 |
| UX18 | `pages/Planner.tsx:123`、`:164`；`lib/domain.ts:118` | 代码、日期交互判断 |
| UX19 | `pages/Planner.tsx:192`、`:246`、`:263` | 真实日期切换、代码 |
| UX20 | `lib/domain.ts:98`；`pages/Planner.tsx:299`；`pages/Home.tsx:16` | 合成时间样例、代码 |
| UX21 | `pages/Planner.tsx:207`、`:333`；`lib/domain.ts:100` | 合成搜索和长期视图、代码 |
| UX22 | `pages/Planner.tsx:263`、`:325` | 代码、列表组织判断 |
| UX23 | `components/ServerAI.tsx:7`；`pages/Assistant.tsx:86`、`:177`；`data/server.ts:852` | 真实空状态；发送后的报错路径由代码确认 |
| UX24 | `backend/app/codex_bridge/protocol.py:212`；`components/CodexAccount.tsx:78` | 代码、官方文档；未登录真实账号 |
| UX25 | `components/ServerSettings.tsx:163`、`:210`、`:244`；`components/CodexAccount.tsx:120` | 代码、配置流程审查 |
| UX26 | `components/ServerSettings.tsx:178`；`backend/app/modules/ai/provider.py:62` | 真实空表单、代码 |
| UX27 | `components/ServerAI.tsx:39`；`components/ServerSettings.tsx:77`、`:96` | 代码、合成配置展示、既有验收边界 |
| UX28 | `pages/Assistant.tsx:36`、`:123` | 两轮合成回答、代码 |
| UX29 | `pages/Assistant.tsx:14`、`:24`；`data/server.ts:927` | 合成页面往返、代码、原需求 |
| UX30 | `components/ServerAI.tsx:30`；`pages/Assistant.tsx:70`、`:125` | 合成切换服务、代码 |
| UX31 | `pages/Assistant.tsx:127` | 合成 Markdown 回答、代码 |
| UX32 | `pages/Assistant.tsx:28`、`:239`、`:254` | 代码、合成范围选择 |
| UX33 | `pages/Assistant.tsx:154`；`components/ServerSettings.tsx:96`；`data/server.ts:857` | 代码、等待和恢复流程审查 |
| UX34 | `components/ServerAI.tsx:58`；`components/EditorPanels.tsx:444` | 代码；未发起真实分析调用 |
| UX35 | `pages/Settings.tsx:26`、`:102`；`styles/design.css:2184` | 真实弹窗、合成配置列表 |
| UX36 | `components/Primitives.tsx:155`、`:194`；各表单组件本地状态 | 真实焦点与 Escape 草稿检查、代码 |
| UX37 | `components/AppShell.tsx:295`；`pages/Settings.tsx:479` | 导航和任务页面代码审查；未创建真实后台任务 |
| UX38 | `pages/Settings.tsx:412` | 真实设置入口、代码、既有已知限制 |
| UX39 | `pages/Editor.tsx:72`、`:352`；`pages/Settings.tsx:114` | 保存文案与代码审查；本轮未测试持久化 |
| UX40 | `pages/Editor.tsx:268`、`:536`、`:571` | 代码；本轮未给真实笔记插入内容 |

## 文档取舍依据

- [初版产品需求](../../archive/2026-10-23_01-development-history/docs/智能笔记软件_初版产品需求文档_v1.0.md)：规定默认 Markdown、版本保存、计划与截止日期、AI 会话保留及初版排除项。
- [v1.0 技术与界面设计](../../GuLuNote_Final_Design/智能笔记技术与界面设计_v1.0/技术与界面设计文档_v1.0.md)：第 24—27 节有原位重命名、清楚的路径入口、日期列表和分组设置等参考。它是设计建议，不能把所有细节都当成 PRD 强制项。
- [后续设计包](../../GuLuNote_Final_Design/README.md)、[页面与状态说明](../../GuLuNote_Final_Design/spec/页面与状态.md)：说明玻璃主题、固定参考尺寸、AI 未配置提示和弹窗用法，且明确样例不等于真实产品。
- [AI 验收报告](../../acceptance/2026-10-26-ai-agent/report.md)：明确区分真实官方程序/授权发起、模拟模型联调和没有完成的真实账号完整验收。本轮不扩大其结论。
- 2026-10-27 本次用户反馈：要求首先审查使用合理性，考虑纸面回退，重视目录、待办与 AI。故本轮没有执行重新设计或代码回退。

外部参考全部为产品官方资料，访问日期 2026-10-27；链接及对应原则在[主清单](README.md)中。没有把第三方评论、论坛偏好或其他应用所有高级功能当作必须实现的标准。

## 实际使用的复核命令

在当前已运行的环境执行。脚本使用容器已有的 Playwright 和 Chromium，不额外安装依赖。

```bash
cd /home/gulu/study/GuLuNote

# 查看服务；不重启、不重建
docker compose --env-file .env -f deploy/compose.yaml ps

# 真实页面只读检查；发现个人资料时脚本会主动停止截图
docker compose --env-file .env -f deploy/compose.yaml exec -T app \
  python - /tmp/gulunote-ux-audit-live \
  < docs/reviews/2026-10-27-usability/evidence/capture_live.py

# 所有 API 响应在独立浏览器中模拟，不写实际数据库
docker compose --env-file .env -f deploy/compose.yaml exec -T app \
  python - /tmp/gulunote-ux-audit-simulated \
  < docs/reviews/2026-10-27-usability/evidence/capture_simulated.py

# 导出截图与 JSON。首次使用时先创建目录
mkdir -p docs/reviews/2026-10-27-usability/evidence/live
mkdir -p docs/reviews/2026-10-27-usability/evidence/simulated
docker cp gulunote-app-1:/tmp/gulunote-ux-audit-live/. \
  docs/reviews/2026-10-27-usability/evidence/live/
docker cp gulunote-app-1:/tmp/gulunote-ux-audit-simulated/. \
  docs/reviews/2026-10-27-usability/evidence/simulated/
```

采集脚本调试时遇到过控件名称匹配过严、范围控件与对话框同名，以及过早测量加载占位区的问题。已分别调整定位方式和等待条件后重新采集。它们属于审查脚本问题，没有记成产品缺陷。最终结果以本目录保存的 JSON 与截图为准。

本轮交付范围仅为 `docs/reviews/2026-10-27-usability/` 中的问题清单、说明和证据。没有在这次审查里修复清单中的产品问题；是否达到交付条件的结论仍为“需要整改”。
