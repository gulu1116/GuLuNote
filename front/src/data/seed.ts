import { type LibraryData, defaultPreferences, today } from "./types";
const time = (hours: number) =>
  new Date(Date.now() - hours * 3600000).toISOString();
const bodies = [
  `# 让知识慢慢长成自己的样子

从记录到连接，再到理解。
知识库不必完美，但应当容得下每一次新的想法。

## 先把内容放下来

- 记录值得再想一遍的问题
- 保留可以回到原文的引用
- 给尚未归类的想法留一个位置

## 让界面退后一点

> 风景可以留在窗外，文字应当清楚地留在纸上。

玻璃出现在外围，正文依然有稳定的底色。`,
  `# 关于检索与引用的一些思考\n\n好的回答应该能够回到原文。把检索的范围、来源和依据交还给使用者。\n\n普通搜索使用标题和正文关键词，也可按附件文件名查找。AI 问答由用户主动发起，不会自动修改笔记。`,
  `# 秋日散步记\n\n光从树叶之间落下来，风没有说什么，心里却慢慢安静了。`,
  `# Markdown 编辑器的保存边界\n\n把浏览器中的草稿、正式保存和手动历史分开，才能清楚地知道文字在哪里。\n\n停止输入 3 秒后自动保存当前正文；主动手动保存时留下一个可以恢复的版本。\n\n只有服务端确认提交成功，才显示“已保存到本地服务”。浏览器中的草稿不等于服务端保存。\n\n参考：[知识管理](note:note-1)`,
  `# 读书时留下的几个问题\n\n不急着得到答案，先把值得反复想的问题留下来。`,
  `# 一个还没整理的想法\n\n先记录下来，之后再决定放在哪里。`,
];
export function seed(): LibraryData {
  return {
    preferences: { ...defaultPreferences },
    assets: [],
    versions: [],
    folders: [
      { id: "f-work", name: "GuLuNote", section: "work", parentId: null },
      { id: "f-ui", name: "界面与交互", section: "work", parentId: "f-work" },
      { id: "f-tech", name: "技术笔记", section: "work", parentId: null },
      { id: "f-project", name: "项目资料", section: "work", parentId: null },
      { id: "f-knowledge", name: "知识管理", section: "study", parentId: null },
      { id: "f-reading", name: "阅读", section: "study", parentId: null },
      { id: "f-life", name: "随记", section: "life", parentId: null },
    ],
    notes: bodies.map((body, i) => ({
      id: `note-${i + 1}`,
      title: body.split("\n")[0].slice(2),
      body,
      section: (["study", "work", "life", "work", "study", "inbox"] as const)[
        i
      ],
      folderId: [
        "f-knowledge",
        "f-work",
        "f-life",
        "f-tech",
        "f-reading",
        null,
      ][i],
      tags: [["方法", "设计", "日常", "开发", "阅读", "灵感"][i]],
      pinned: i === 0 || i === 2,
      favorite: false,
      createdAt: time(100),
      updatedAt: time([0, 2, 24, 25, 72, 96][i]),
      revision: 1,
    })),
    tasks: [
      {
        id: "t-1",
        title: "细读一篇设计笔记",
        description: "阅读",
        period: "day",
        date: today(),
        due: "",
        noteId: "note-1",
        done: false,
      },
      {
        id: "t-2",
        title: "梳理编辑器交互",
        description: "GuLuNote",
        period: "day",
        date: today(),
        due: "",
        noteId: "note-4",
        done: false,
      },
      {
        id: "t-3",
        title: "整理阅读清单",
        description: "",
        period: "none",
        date: "",
        due: "",
        noteId: "",
        done: false,
      },
      {
        id: "t-4",
        title: "完成知识库的第一版",
        description: "",
        period: "year",
        date: today().slice(0, 4) + "-01-01",
        due: "",
        noteId: "",
        done: false,
      },
    ],
  };
}
