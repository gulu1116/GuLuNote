import { planDate, planPeriods } from "./plan-date";
import { findById, groupBy, indexById } from "./group-by";
import { localFacts, occupies } from "./task-time";
import {
  type Folder,
  type LibraryData,
  type Note,
  type Task,
  type Section,
  sectionNames,
  today,
} from "../data/types";

// Once published, a snapshot's index is read-only, including across overlapping pages.
const catalogs = new WeakMap<Note[], Map<string, Note>>();
export function notesById(notes: Note[]): ReadonlyMap<string, Note> {
  let index = catalogs.get(notes);
  if (!index) {
    index = indexById(notes);
    catalogs.set(notes, index);
  }
  return index;
}

export function mergeNotePage(
  notes: Note[],
  headers: readonly Note[],
  isCached: (note: Note) => boolean,
) {
  const previous = catalogs.get(notes);
  let merged = previous ?? indexById(notes);
  for (const header of headers) {
    const old = merged.get(header.id);
    if (old && BigInt(old.revision) >= BigInt(header.revision)) continue;
    if (merged === previous) merged = new Map(previous);
    merged.set(header.id, { ...header, cached: isCached(header) });
  }
  const result = [...merged.values()];
  catalogs.set(result, merged);
  return result;
}

// A sync patch needs last-match lookups, not a full catalog on every read.
export function noteLookup(
  notes: Note[],
  ids: ReadonlySet<string>,
): Pick<ReadonlyMap<string, Note>, "get" | "has"> {
  if (ids.size >= notes.length) return notesById(notes);
  return catalogs.get(notes) ??
    indexById(ids.size ? notes.filter((n) => ids.has(n.id)) : []);
}

// The shell, editor and panels repeatedly ask for the same note. Index a
// collection for batches only. Overlap still uses the first row for display.
const selected = new WeakMap<Note[], number>();
export function findNote(
  notes: Note[] | undefined,
  id: string | null | undefined,
  mode?: "batch",
) {
  if (!notes || id == null) return;
  const catalog = mode ? notesById(notes) : catalogs.get(notes);
  if (catalog?.size === notes.length) return catalog.get(id);
  const hit = catalog ? undefined : notes[selected.get(notes) ?? -1];
  if (hit?.id === id) return hit;
  let index = 0;
  while (index < notes.length && notes[index].id !== id) index++;
  if (!catalog && index < notes.length) selected.set(notes, index);
  return notes[index];
}

// Each pass consumes child lists so overlapping roots never expand the same branch twice.
function branches(folders: Folder[]) {
  const children = groupBy(folders, (f) => f.parentId);
  return (roots: Set<string>) => {
    for (const id of roots) {
      const branch = id && children.get(id);
      if (!branch) continue;
      for (const child of branch) roots.add(child.id);
      children.delete(id);
    }
    return roots;
  };
}

export function descendants(folders: Folder[], root: string | string[]) {
  const ids = new Set(Array.isArray(root) ? root : [root]);
  return ids.size ? branches(folders)(ids) : ids;
}

// One synchronous page. Keep change order across roots and listing order within a root.
export function movedBodies({ folders, notes }: LibraryData, affected: Set<string>) {
  let pending = notes;
  const expand = branches(folders);
  return (root: string) => {
    if (!pending.length) return;
    const tree = expand(new Set([root]));
    pending = pending.filter((note) => {
      if (!note.folderId || note.bodyLoaded === false) return false;
      if (!tree.has(note.folderId)) return true;
      affected.add(note.id);
      return false;
    });
  };
}

export function newNote(
  id: string,
  section: Section,
  folderId: string | null,
  { title = "未命名笔记", body = "", at }: {
    title?: string;
    body?: string;
    at?: string;
  } = {},
): Note {
  return {
    id,
    title,
    body,
    section,
    folderId,
    tags: [],
    pinned: false,
    favorite: false,
    revision: 1,
    createdAt: at ?? new Date().toISOString(),
    updatedAt: at ?? new Date().toISOString(),
  };
}

export function notesInScope(
  notes: Note[],
  folders: Folder[],
  scope: string | string[],
  includeArchived = false,
) {
  const ids = Array.isArray(scope)
    ? new Set(scope)
    : scope === "all" ? undefined : descendants(folders, scope);
  return notes.filter((n) =>
    (includeArchived || !n.archivedAt) &&
    (!ids || (Array.isArray(scope)
      ? ids.has(n.id)
      : scope === n.section || scope === n.id || (!!n.folderId && ids.has(n.folderId)))),
  );
}

export function addAncestors(
  folders: Folder[],
  id: string | null,
  seen = new Set<string>(),
) {
  let item = findById(folders, id);
  while (item && !seen.has(item.id)) {
    seen.add(item.id);
    item = findById(folders, item.parentId);
  }
  return seen;
}

export function folderPath(
  folders: Folder[],
  id: string | null,
  section: Section,
) {
  const names: string[] = [];
  const seen = new Set<string>();
  let f = findById(folders, id);
  while (f && !seen.has(f.id)) {
    names.push(f.name);
    seen.add(f.id);
    f = findById(folders, f.parentId);
  }
  return [sectionNames[section], ...names.reverse()].join(" / ");
}
export const compareNames = new Intl.Collator("zh").compare;

// The section tree searches "path / title"; the question picker searches "title path".
export function noteTree(
  { folders, notes }: Pick<LibraryData, "folders" | "notes">,
  query: string,
  { section, hidden, includeArchived }: {
    section?: Section;
    hidden?: ReadonlySet<string>;
    includeArchived?: boolean;
  },
) {
  const search = query.trim().toLocaleLowerCase();
  const visible = new Set<string>();
  const populated = new Set<string>();
  const candidates = section ? folders.filter((f) => f.section === section) : folders;
  const paths = new Map<string, string>();
  function path(id: string | null, area: Section) {
    if (id === null) return sectionNames[area];
    const key = section ? id : area + ":" + id;
    const cached = paths.get(key);
    if (cached !== undefined) return cached;
    const result = folderPath(folders, id, area);
    paths.set(key, result);
    return result;
  }
  const notePath = (n: Note) => `${path(n.folderId, n.section)} / ${n.title}`;
  for (const f of candidates) {
    if (f.parentId) populated.add(f.parentId);
    if (search && path(f.id, f.section).toLocaleLowerCase().includes(search))
      addAncestors(folders, f.id, visible);
  }
  const matches = notes.filter((n) => {
    if (section && n.section !== section) return false;
    // Hidden and archived children still count for the collapse/expand controls.
    if (n.folderId) populated.add(n.folderId);
    if (!includeArchived && n.archivedAt) return false;
    if (!search) return !hidden?.has(n.id);
    const label = section ? notePath(n) : `${n.title} ${path(n.folderId, n.section)}`;
    if (!label.toLocaleLowerCase().includes(search)) return false;
    addAncestors(folders, n.folderId, visible);
    return true;
  });
  const shown = search || hidden?.size
    ? candidates.filter((f) => search ? visible.has(f.id) : !hidden?.has(f.id))
    : candidates;
  return {
    search, populated, path, notePath, matches, shown,
    notesByParent: groupBy(matches, (n) => n.folderId),
    foldersByParent: groupBy(shown, (f) => f.parentId),
  };
}

// A missing row can also mean that a peer deleted it while the dialog was open.
export function checkFolderSave(exists: boolean, create = false) {
  if (create ? exists : !exists) throw Error("目录已变化，请重新打开");
}

export function validateFolder(folders: Folder[], folder: Folder) {
  if (!folder.name.trim()) throw Error("请输入目录名称");
  if (folder.parentId) {
    const parent = findById(folders, folder.parentId);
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
function plainLine(line: string) {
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
const dayStyle = { month: "long", day: "numeric" } as const;
const monthDay = new Intl.DateTimeFormat("zh-CN", { ...dayStyle, timeZone: "UTC" });
const fullDate = new Intl.DateTimeFormat("zh-CN", {
  ...dayStyle,
  year: "numeric",
  timeZone: "UTC",
});

// Reuse the formatters even if the device changes zones while this tab is open.
function localDay(date: Date) {
  return new Date(0).setUTCFullYear(date.getFullYear(), date.getMonth(), date.getDate());
}

export function relativeTime(value: string) {
  const now = Date.now();
  const date = new Date(value);
  const d = (now - date.getTime()) / 3600000;
  if (d < 0.017) return "刚刚";
  if (d < 1) return `${Math.floor(d * 60)} 分钟前`;
  if (d < 24) return `${Math.floor(d)} 小时前`;
  if (d < 48) return "昨天";
  const day = localDay(date);
  return Number.isNaN(day)
    ? date.toLocaleDateString("zh-CN", dayStyle)
    : monthDay.format(day);
}
export function searchNotes(notes: Note[], q: string) {
  const words = q.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  if (!words.length) return [...notes];
  const matches: { note: Note; score: number }[] = [];
  for (const note of notes) {
    const title = note.title.toLocaleLowerCase();
    const body = note.body.toLocaleLowerCase();
    let score = 0;
    for (const word of words) {
      const points = (title.includes(word) ? 5 : 0) + (body.includes(word) ? 1 : 0);
      if (!points) {
        score = 0;
        break;
      }
      score += points;
    }
    if (score) matches.push({ note, score });
  }
  return matches.sort((a, b) => b.score - a.score).map((m) => m.note);
}
// 同一列表共用日期边界。当前时间仍在各任务判断到期时读取。
export function taskFilter(view: string, base = today(), current = today()) {
  const rank = planPeriods.indexOf(view);
  const start = planDate(view, base);
  const end = planDate(view, base, 1);
  return (t: Task) => {
    if (t.trashedAt || t.cancelledAt) return false;
    if (view === "all") return true;
    if (view === "today") return !!localFacts(t, current).group;
    if (view === "missed") return localFacts(t, current).missed;
    if (view === "overdue") return taskOverdue(t, base);
    if (view === "long") return localFacts(t, current).unplanned;
    if (rank < 0) return false;
    if (occupies(t, start, end)) return true;
    const taskRank = planPeriods.indexOf(t.period);
    if (!t.date || taskRank < 0 || taskRank > rank) return false;
    return t.date < end && start < planDate(t.period, t.date, 1);
  };
}
export function taskOverdue(t: Task, base: string) {
  return localFacts(t, base).group === "overdue";
}
/** 面向用户的日期文案，避免把数据库的 ISO 日期直接显示在中文界面。 */
export function displayPlanLabel(kind: string, value: string) {
  if (!value || kind === "none") return "未安排";
  const start = planDate(kind, value);
  const date = new Date(`${start}T12:00:00`);
  if (Number.isNaN(date.getTime())) return "日期无效";
  if (kind === "month") return `${date.getFullYear()}年${date.getMonth() + 1}月`;
  if (kind === "year") return `${start.slice(0, 4)}年`;
  const first = fullDate.format(localDay(date));
  if (kind === "day") return first;
  const end = new Date(`${planDate("day", start, 6)}T12:00:00`);
  return `${first} 至 ${fullDate.format(localDay(end))}`;
}

// A task has one position per week. Its deadline remains independent metadata.
export function taskWeekDay(task: Task, days: readonly string[]): string | null {
  const inside = (day: string) => !!day && day >= days[0] && day <= days[6];
  if (task.period === "day" && inside(task.date)) return task.date;
  return inside(task.due) ? task.due : null;
}
