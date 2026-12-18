import type { Proof } from "../captures/client";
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
export type Edge = {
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
export function progress(board: Board, id: string, recursive = false) {
  const owners = new Set([id]);
  if (recursive)
    for (const owner of owners)
      for (const p of board.projects)
        if (p.parent_id === owner) owners.add(p.id);
  const ids = new Set(
    board.links
      .filter(
        (l) =>
          owners.has(l.owner_id) && l.kind === "task" && l.role === "member",
      )
      .map((l) => l.target_id),
  );
  const all = board.tasks.filter((t) => ids.has(t.id) && active(t));
  const done = all.filter((t) => t.status === "Done").length;
  return {
    all,
    done,
    label: all.length ? done + " / " + all.length : "无可计任务",
  };
}
export function matches(board: Board, id: string, kind: Kind) {
  const owners = new Map(
    board.projects
      .filter((p) =>
        board.links.some(
          (l) =>
            l.owner_id === id && l.kind === "project" && l.target_id === p.id,
        ),
      )
      .map((p) => [p.id, p.title]),
  );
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
