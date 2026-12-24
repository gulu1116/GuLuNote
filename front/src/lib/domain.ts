import { localFacts, occupies } from "./task-time";
import {
  type Folder,
  type Note,
  type Task,
  type Section,
  sectionNames,
  today,
} from "../data/types";
export function descendants(folders: Folder[], id: string): Set<string> {
  const out = new Set([id]);
  let changed = true;
  while (changed) {
    changed = false;
    for (const f of folders)
      if (f.parentId && out.has(f.parentId) && !out.has(f.id)) {
        out.add(f.id);
        changed = true;
      }
  }
  return out;
}
export function notesInScope(
  notes: Note[],
  folders: Folder[],
  scope: string | string[],
  includeArchived = false,
) {
  const ids = Array.isArray(scope)
    ? new Set(scope)
    : descendants(folders, scope);
  return notes
    .filter((n) => includeArchived || !n.archivedAt)
    .filter((n) =>
      Array.isArray(scope)
        ? ids.has(n.id)
        : scope === "all" ||
          scope === n.section ||
          scope === n.id ||
          (!!n.folderId && ids.has(n.folderId)),
    );
}
export function folderPath(
  folders: Folder[],
  id: string | null,
  section: Section,
) {
  const names: string[] = [];
  const seen = new Set<string>();
  let f = folders.find((x) => x.id === id);
  while (f && !seen.has(f.id)) {
    names.unshift(f.name);
    seen.add(f.id);
    f = folders.find((x) => x.id === f!.parentId);
  }
  return [sectionNames[section], ...names].join(" / ");
}
export function validateFolder(folders: Folder[], folder: Folder) {
  if (!folder.name.trim()) throw Error("请输入目录名称");
  if (folder.parentId) {
    const parent = folders.find((f) => f.id === folder.parentId);
    if (!parent) throw Error("目标目录不存在");
    if (parent.section !== folder.section) throw Error("目标目录与分区不一致");
    if (descendants(folders, folder.id).has(folder.parentId))
      throw Error("不能将目录移入自身或它的下级目录");
  }
  if (
    folders.some(
      (f) =>
        f.id !== folder.id &&
        f.parentId === folder.parentId &&
        f.section === folder.section &&
        f.name === folder.name.trim(),
    )
  )
    throw Error("此位置已有同名目录，请使用其他名称");
}
// Hide generated Markdown anchors even if a server excerpt ends mid-ID.
export function previewText(body: string) {
  return body.replace(
    /\[([^\]\n]+)\]\(#(?:day|capture|summary|end|task|period)-[a-z0-9-]+(?:\)|$)/gi,
    "$1",
  );
}
// 单行 Markdown 转成预览文字：去掉引用、列表、待办与强调标记，保留链接文字。
export function plainLine(line: string) {
  return line
    .trim()
    .replace(/^(?:>\s?)+/, "")
    .replace(/^#{1,6}\s+/, "")
    .replace(/^(?:[-*+]|\d+[.)])\s+/, "")
    .replace(/^\[[ xX]\]\s*/, "")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/\*\*|__|~~|[*`]/g, "")
    .trim();
}
// 多行文字合成一行，行与行之间保留空格，避免“发布节奏2. 界面走查”这类粘连。
export function plainText(markdown: string) {
  return markdown
    .split(/\r\n?|\n/)
    .map(plainLine)
    .filter(Boolean)
    .join(" ");
}
export function excerpt(body: string) {
  // A list response may stop halfway through a managed diary marker.
  let hasCapture = false;
  const text = previewText(
    body
      .replace(/^## \[快速捕捉\]\(#day-[a-f0-9-]+(?:\)|$)/gm, "")
      .replace(/^\[速记\]\(#capture-[a-f0-9-]+(?:\)|$)/gm, () => {
        hasCapture = true;
        return "";
      }),
  )
    .trimStart()
    .replace(/^#[^\n]*\n+/, "");
  // 取开头几段正文：跳过标题、代码块、公式和分隔线，表格只取单元格文字，凑够一行预览即可。
  const parts: string[] = [];
  let fenced = false,
    length = 0;
  for (const raw of text.split(/\r\n?|\n/)) {
    const line = raw.trim();
    if (/^(```|~~~)/.test(line)) {
      fenced = !fenced;
      continue;
    }
    if (
      fenced ||
      /^#{1,6}\s/.test(line) ||
      line.startsWith("$$") ||
      /^([-*_])(\s*\1){2,}$/.test(line) ||
      (line.startsWith("|") && /^[\s:|-]+$/.test(line))
    )
      continue;
    const clean = line.startsWith("|")
      ? line.split("|").map(plainLine).filter(Boolean).join(" ")
      : plainLine(line);
    if (!clean) continue;
    parts.push(clean);
    length += clean.length;
    if (length >= 160) break;
  }
  return parts.join(" ") || (hasCapture ? "速记" : "");
}
export function relativeTime(value: string) {
  const d = (Date.now() - new Date(value).getTime()) / 3600000;
  if (d < 0.017) return "刚刚";
  if (d < 1) return `${Math.floor(d * 60)} 分钟前`;
  if (d < 24) return `${Math.floor(d)} 小时前`;
  if (d < 48) return "昨天";
  return new Date(value).toLocaleDateString("zh-CN", {
    month: "long",
    day: "numeric",
  });
}
export function searchNotes(notes: Note[], q: string) {
  const words = q.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  return notes
    .map((n) => ({
      note: n,
      score: words.reduce(
        (s, w) =>
          s +
          (n.title.toLocaleLowerCase().includes(w) ? 5 : 0) +
          (n.body.toLocaleLowerCase().includes(w) ? 1 : 0),
        0,
      ),
    }))
    .filter(
      (x) =>
        words.length === 0 ||
        words.every((w) =>
          (x.note.title + "\n" + x.note.body).toLocaleLowerCase().includes(w),
        ),
    )
    .sort((a, b) => b.score - a.score)
    .map((x) => x.note);
}
export function taskInView(
  t: Task,
  view: string,
  base = today(),
  current = today(),
) {
  if (t.trashedAt || t.cancelledAt) return false;
  if (view === "all") return true;
  if (view === "today") return !!localFacts(t, current).group;
  if (view === "missed") return localFacts(t, current).missed;
  if (view === "overdue") return taskOverdue(t, base);
  if (view === "long") return localFacts(t, current).unplanned;
  const rank: Record<string, number> = { day: 0, week: 1, month: 2, year: 3 };
  if (!(view in rank)) return false;
  const start = normalizePlanDate(view, base);
  const end = shiftPlanDate(view, base, 1);
  if (occupies(t, start, end)) return true;
  if (!t.date || !(t.period in rank) || rank[t.period] > rank[view])
    return false;
  return t.date < end && start < shiftPlanDate(t.period, t.date, 1);
}
export function normalizePlanDate(kind: string, value: string) {
  if (
    !["day", "week", "month", "year"].includes(kind) ||
    !/^\d{4}-\d{2}-\d{2}$/.test(value)
  )
    return "";
  // Calendar dates are not instants. UTC arithmetic avoids DST/browser-zone shifts.
  const date = new Date(value + "T12:00:00Z");
  if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== value)
    return "";
  if (kind === "week")
    date.setUTCDate(date.getUTCDate() - ((date.getUTCDay() + 6) % 7));
  if (kind === "month" || kind === "year") date.setUTCDate(1);
  if (kind === "year") date.setUTCMonth(0);
  return date.toISOString().slice(0, 10);
}
export const taskPeriod = (t: Task) =>
  t.period === "none"
    ? "未定日期"
    : { day: "日计划", week: "周计划", month: "月计划", year: "年度计划" }[
        t.period
      ];

export function taskOverdue(t: Task, base = today()) {
  return localFacts(t, base).group === "overdue";
}
export function shiftPlanDate(kind: string, value: string, delta: number) {
  const normalized = normalizePlanDate(kind, value);
  if (!normalized) return "";
  const d = new Date(normalized + "T12:00:00Z");
  if (kind === "month") d.setUTCMonth(d.getUTCMonth() + delta);
  else if (kind === "year") d.setUTCFullYear(d.getUTCFullYear() + delta);
  else d.setUTCDate(d.getUTCDate() + (kind === "week" ? 7 : 1) * delta);
  const result = d.toISOString().slice(0, 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(result) ? result : "";
}
export function planLabel(kind: string, value: string) {
  if (!value || kind === "none") return "未安排";
  const start = normalizePlanDate(kind, value);
  if (Number.isNaN(new Date(`${start}T12:00:00`).getTime())) return "日期无效";
  if (kind === "day") return start;
  if (kind === "month") return start.slice(0, 7).replace("-", "年") + "月";
  if (kind === "year") return start.slice(0, 4) + "年";
  const end = shiftPlanDate("day", start, 6);
  return start + " 至 " + end;
}

/** 面向用户的日期文案，避免把数据库的 ISO 日期直接显示在中文界面。 */
export function displayPlanLabel(kind: string, value: string) {
  if (!value || kind === "none") return "未安排";
  const start = normalizePlanDate(kind, value);
  if (Number.isNaN(new Date(`${start}T12:00:00`).getTime())) return "日期无效";
  const format = (date: string, withYear = true) =>
    new Intl.DateTimeFormat("zh-CN", {
      ...(withYear ? { year: "numeric" as const } : {}),
      month: "long",
      day: "numeric",
    }).format(new Date(`${date}T12:00:00`));
  if (kind === "day") return format(start);
  if (kind === "month") {
    const date = new Date(`${start}T12:00:00`);
    return `${date.getFullYear()}年${date.getMonth() + 1}月`;
  }
  if (kind === "year") return `${start.slice(0, 4)}年`;
  const end = shiftPlanDate("day", start, 6);
  return `${format(start)} 至 ${format(end)}`;
}

// A task has one position per week. Its deadline remains independent metadata.
export function taskWeekDay(task: Task, date: string): string | null {
  const start = normalizePlanDate("week", date),
    end = shiftPlanDate("day", start, 6);
  const inside = (day: string) => !!day && day >= start && day <= end;
  if (task.period === "day" && inside(task.date)) return task.date;
  return inside(task.due) ? task.due : null;
}
