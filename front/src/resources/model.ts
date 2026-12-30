import type { Collection } from "../data/collections";
import { linkedProjects, type Item, type ProjectLink } from "../projects/model";

export type Entry = Item & {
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
  links: ProjectLink[];
  views: (Entry & { filters: Filter })[];
  groups: Entry[];
  stars: { kind: string; target_id: string; group_id: string | null }[];
  collections: Pick<Collection, "id" | "name" | "filters_json">[];
};
export function starIndex(stars: Snapshot["stars"]) {
  // A missing record and an ungrouped favorite have different write commands.
  const byTarget = new Map<string, (typeof stars)[number]>();
  const key = (kind: string, id: string) => kind + ":" + id;
  for (const star of stars) {
    const target = key(star.kind, star.target_id);
    if (!byTarget.has(target)) byTarget.set(target, star);
  }
  return (kind: string, id: string) => byTarget.get(key(kind, id));
}

export type Controls = {
  data: Snapshot;
  star: ReturnType<typeof starIndex>;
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
  if (!project && !area) return () => true;
  const owners = area ? linkedProjects(data, area, "area") : undefined;
  const inProject = new Set<string>();
  const inArea = new Set<string>();
  for (const link of data.links) {
    if (link.kind !== kind) continue;
    if (link.owner_type === "project") {
      if (link.owner_id === project) inProject.add(link.target_id);
      if (owners?.has(link.owner_id)) inArea.add(link.target_id);
    } else if (link.owner_type === "area" && link.owner_id === area)
      inArea.add(link.target_id);
  }
  return ({ id }: Entry) =>
    (!project || inProject.has(id)) && (!area || inArea.has(id));
}
