import type { Proof } from "../captures/client";
import { groupBy } from "../lib/group-by";
export type Item = { id: string; title: string };
export type Task = Item & {
  status: string;
  trashed_at?: string;
  cancelled_at?: string;
  promoted_project_id?: string;
  due_date?: string;
};
export type Project = Item & {
  status: string;
  parent_id?: string;
  start_date?: string;
  end_date?: string;
  description: string;
  next_step: string;
  revision: number;
  origin?: { task_id: string };
  milestones: (Item & { done: boolean; date: string })[];
};
export type Kind = "project" | "task" | "note" | "clip" | "delivery" | "card";
type Edge = {
  owner_type: string;
  owner_id: string;
  kind: Kind;
  target_id: string;
  role: string;
};
export type Board = {
  proof: Proof;
  today: string;
  enabled: boolean;
  areas: Project[];
  projects: Project[];
  tasks: Task[];
  notes: Item[];
  clips: Item[];
  cards: Item[];
  deliveries: Item[];
  links: Edge[];
  relations: { task_id: string; kind: string; target_id: string }[];
  task?: Task & {
    description: string;
    note_ids: string[];
    start_at?: string;
    end_at?: string;
  };
  fields: (Item & { kind: string; type: string })[];
  values: {
    field_id: string;
    target_id: string;
    value: string | boolean | number | null;
  }[];
};
export type Run = (
  data: object,
  done?: (result: { id: string; target_id?: string }) => void,
) => void;
export const states: Record<string, string> = {
  Doing: "进行中",
  Todo: "待处理",
  Paused: "暂停",
  Done: "已完成",
  Cancelled: "已取消",
  Archived: "已归档",
};
export const labels: Record<Kind, string> = {
  task: "行动",
  project: "项目",
  note: "笔记",
  clip: "剪藏",
  delivery: "成果",
  card: "接续卡",
};
export const active = (t: Task) =>
  !t.trashed_at && !t.cancelled_at && !t.promoted_project_id;
export const open = (p: Project) =>
  !["Done", "Cancelled", "Archived"].includes(p.status);
export const href = (kind: Kind, id: string) =>
  ({
    task: "/projects/tasks/",
    project: "/projects/",
    note: "/notes/",
    clip: "/resources/clips/",
    delivery: "/resources/outcomes/",
    card: "/knowledge?card=",
  })[kind] + id;
const member = (link: Edge) => link.kind === "task" && link.role === "member";

// Index all cards together, retaining task order even if link order differs.
export function projectTasks(board: Board) {
  const links = groupBy(board.links.filter(member), (l) => l.target_id);
  const tasks = new Map<string, Task[]>();
  for (const task of board.tasks) {
    const owners = links.get(task.id);
    if (!owners || !active(task)) continue;
    for (const { owner_id } of owners) {
      const group = tasks.get(owner_id);
      if (!group) tasks.set(owner_id, [task]);
      else if (group.at(-1) !== task) group.push(task);
    }
  }
  return tasks;
}

export function summary(all: Task[] = []) {
  let done = 0;
  for (const t of all) if (t.status === "Done") done++;
  return {
    all,
    done,
    label: all.length ? done + " / " + all.length : "无可计任务",
  };
}
export function progress(board: Board, id: string, recursive = false) {
  const owners = recursive ? new Set([id]) : null;
  if (owners) {
    const children = groupBy(board.projects, (p) => p.parent_id);
    for (const owner of owners)
      for (const child of children.get(owner) ?? []) owners.add(child.id);
  }
  const ids = new Set<string>();
  for (const l of board.links)
    if ((l.owner_id === id || owners?.has(l.owner_id)) && member(l))
      ids.add(l.target_id);
  return summary(board.tasks.filter((t) => ids.has(t.id) && active(t)));
}

export function matches(board: Board, id: string, kind: Kind) {
  const linked = new Set<string>();
  for (const link of board.links)
    if (link.owner_id === id && link.kind === "project")
      linked.add(link.target_id);
  const owners = new Map<string, string>();
  if (linked.size)
    for (const p of board.projects)
      if (linked.has(p.id)) owners.set(p.id, p.title);
  const result = new Map<string, { reasons: string[]; direct?: Edge }>();
  for (const link of board.links) {
    if (
      link.kind !== kind ||
      !(link.owner_id === id || owners.has(link.owner_id))
    )
      continue;
    const row = result.get(link.target_id) ?? {
      reasons: [],
      direct: undefined,
    };
    if (link.owner_id === id) row.direct = link;
    row.reasons.push(
      link.owner_id === id
        ? link.role === "reference"
          ? "仅引用"
          : "直接关联"
        : "来自 " + owners.get(link.owner_id),
    );
    result.set(link.target_id, row);
  }
  return result;
}
