import type { Evidence } from "../data/types";

export type MaterialKind = "note" | "task" | "project";
export type Choice = { id: string; kind: MaterialKind };
export const materialNames = { note: "笔记", task: "任务", project: "项目" };

export function initialMaterials(params: URLSearchParams) {
  const ids = (key: string) => [
    ...new Set(
      params
        .getAll(key)
        .flatMap((v) => v.split(","))
        .filter(Boolean),
    ),
  ];
  const explicit = params.has("task") || params.has("project");
  return {
    scope: explicit
      ? "objects"
      : params.has("notes") || params.has("collection")
        ? "selected"
        : "all",
    selected: ids("notes"),
    taskIds: ids("task"),
    projectIds: ids("project"),
    includeTasks: ids("task").length > 0,
    collectionId: explicit ? undefined : params.get("collection") || undefined,
    question: params.get("q")?.slice(0, 8000),
  };
}

export function exactScope(
  notes: string[],
  tasks: string[] = [],
  projects: string[] = [],
) {
  return {
    kind: "selected_objects",
    note_ids: [...notes].sort(),
    ...(tasks.length
      ? { include_tasks: true, task_ids: [...tasks].sort() }
      : {}),
    ...(projects.length ? { project_ids: [...projects].sort() } : {}),
  };
}

export function answerSources(row: any): Evidence[] {
  return (row.evidence || [])
    .filter((e: any) =>
      (row.result_json.citations || []).includes(e.evidence_id),
    )
    .map((e: any) => ({
      id: e.evidence_id,
      noteId: e.note_id || "",
      sourceKind: e.source_kind,
      metadata: e.metadata_json || undefined,
      assetId: e.source_kind === "pdf" ? e.source_id : undefined,
      taskId: e.source_kind === "task" ? e.source_id : undefined,
      projectId: e.source_kind === "project" ? e.source_id : undefined,
      page: e.source_kind === "pdf" ? Number(e.anchor) : undefined,
      title: e.title,
      path: e.path_json.join(" / "),
      quote: e.excerpt,
      revision: e.source_revision,
      unavailable: !!e.state && e.state !== "active",
    }));
}
