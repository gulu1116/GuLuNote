import type { Collection } from "../data/collections";
import { libraryScope } from "../data/session";
export type Entry = {
  id: string;
  title: string;
  revision: number;
  status?: string;
  note_type?: string;
  is_favorite?: boolean;
  plan_start?: string;
  due_date?: string;
  end_utc?: string;
};
export type Clip = Entry & {
  media: string;
  tags: string[];
  author: string;
  url: string;
  progress: string;
  created_at: string;
  published?: string;
  archived: boolean;
  derived: string[];
  asset_id?: string;
  note_id?: string;
};
type Outcome = Entry & {
  kind: string;
  task_id?: string;
  project_id?: string;
  asset_ids: string[];
  version_note: string;
  delivered: string;
  is_primary: boolean;
  note_id?: string;
  note_revision?: number;
};
export type FileEntry = Entry & {
  references: string[];
  bytes: number;
  mime: string;
  sha256: string;
  owner_note_id: string;
};
export type Kind = "note" | "task" | "project" | "clip" | "area";
export type Filter = {
  kind: Kind;
  project: string;
  area: string;
  collection: string;
  layout: string;
  status: string;
  query: string;
};
export type Snapshot = {
  enabled: { projects: boolean; clips: boolean; views: boolean };
  notes: Entry[];
  tasks: Entry[];
  projects: Entry[];
  areas: Entry[];
  clips: Clip[];
  outcomes: Outcome[];
  files: FileEntry[];
  links: {
    owner_type: string;
    owner_id: string;
    kind: string;
    target_id: string;
  }[];
  views: (Entry & { filters: Filter })[];
  groups: Entry[];
  stars: { kind: string; target_id: string; group_id: string | null }[];
  collections: Pick<Collection, "id" | "name" | "filters_json">[];
};
export type Controls = {
  data: Snapshot;
  save: (path: string, fields: object) => Promise<any>;
  busy: boolean;
  refresh: () => Promise<void>;
};
export const kinds = {
  note: "笔记",
  task: "任务",
  project: "项目",
  area: "领域",
  clip: "剪藏",
};
export const href = (kind: string, id: string) =>
  ({
    note: "/notes/",
    task: "/planner?task=",
    project: "/projects/",
    area: "/projects/areas/",
    clip: "/resources/clips/",
    view: "/resources/views/",
  })[kind] + id;
export function scope(
  data: Snapshot,
  kind: string,
  project: string,
  area: string,
) {
  const includes = (type: string, id: string, target: string, key: string) =>
    data.links.some(
      (l) =>
        l.owner_type === type &&
        l.owner_id === id &&
        l.kind === target &&
        l.target_id === key,
    );
  const inArea = data.projects.filter((p) =>
    includes("area", area, "project", p.id),
  );
  return (item: Entry) =>
    (!project || includes("project", project, kind, item.id)) &&
    (!area ||
      includes("area", area, kind, item.id) ||
      inArea.some((p) => includes("project", p.id, kind, item.id)));
}
export function historyKey() {
  return "gulunote.opened." + libraryScope();
}
export function noteHistory(): string[] {
  try {
    const ids = JSON.parse(localStorage.getItem(historyKey()) || "[]");
    return Array.isArray(ids) ? ids : [];
  } catch {
    return [];
  }
}
export function rememberNote(id: string) {
  try {
    if (localStorage.getItem(historyKey() + ".paused") !== "yes")
      localStorage.setItem(
        historyKey(),
        JSON.stringify(
          [id, ...noteHistory().filter((i) => i !== id)].slice(0, 60),
        ),
      );
  } catch {
    /* optional */
  }
}
