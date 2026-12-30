import type { Note } from "../data/types";

export function folderRoute(section: string, id: string) {
  return `/sections/${section}/folders/${id}`;
}

export function sectionRoute(section: string, id = "root") {
  return section === "inbox" && id === "root" ? "/inbox" : folderRoute(section, id);
}

export function noteFolderRoute(note: Pick<Note, "section" | "folderId">) {
  return folderRoute(note.section, note.folderId || "root");
}

const exact: Record<string, string> = {
  "/captures": "日记录与速记",
  "/templates": "模板",
  "/reports": "报表与复盘",
  "/home": "工作台",
  "/library": "全部笔记",
  "/inbox": "我的知识库",
  "/knowledge": "知识与回顾",
  "/organize": "整理笔记",
  "/archive": "旧归档资料",
  "/trash": "回收站",
};
const sections = [
  ["/tools", "效率工具"],
  ["/projects", "项目与领域"],
  ["/resources", "剪藏与资料"],
  ["/sections/", "我的知识库"],
  ["/notes/", "笔记"],
  ["/search", "搜索"],
  ["/planner", "计划与待办"],
  ["/assistant", "AI 问答"],
  ["/activity", "后台任务"],
  ["/settings", "设置与数据"],
];
export function routeLabel(path: string) {
  return (
    exact[path] ||
    sections.find(([prefix]) => path.startsWith(prefix))?.[1] ||
    "GuLuNote"
  );
}
