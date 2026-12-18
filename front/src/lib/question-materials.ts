import type { AIContext, Evidence } from "../data/types";

export type MaterialKind = "note" | "task" | "project";
export type Choice = { id: string; kind: MaterialKind };
export const materialNames = {
  note: "笔记",
  task: "任务",
  project: "项目",
  pdf: "PDF",
  occasion: "倒数与纪念",
  habit: "习惯",
  focus: "专注",
  clip: "剪藏",
  outcome: "成果",
  area: "领域",
};

// 可用数是本次匹配的候选数，不能解释成全库数量。
export function globalCoverage(context: Partial<AIContext>) {
  const { today, timezone, range_start, range_end } = context;
  const range =
    range_start && range_end
      ? range_start === range_end
        ? range_start
        : range_start + " 至 " + range_end
      : "";
  const counts = [
    ["待办", context.tasks_read, context.tasks_available],
    ["项目", context.projects_read, context.projects_available],
    ["笔记", context.notes_read, context.notes_available],
    ["其他", context.extras_read, undefined],
  ] as const;
  const read = counts.flatMap(([name, n, total]) =>
    n === undefined
      ? []
      : [name + " " + n + (total === undefined ? "" : " / " + total)],
  );
  const omitted = counts.flatMap(([name, n, total]) =>
    total !== undefined && n !== undefined && n < total ? [name] : [],
  );
  return [
    [range, today && "今天 " + today, timezone].filter(Boolean).join(" · "),
    read.length ? "读取范围（已读 / 匹配） · " + read.join(" · ") : "",
    omitted.length ? omitted.join("、") + "仅包含部分匹配结果。" : "",
  ].filter(Boolean);
}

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
