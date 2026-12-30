import { idSet } from "./group-by";
import type { AIContext, Answer, Evidence } from "../data/types";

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
  const taskIds = ids("task");
  const explicit = params.has("task") || params.has("project");
  return {
    scope: explicit
      ? "objects"
      : params.has("notes") || params.has("collection")
        ? "selected"
        : "all",
    selected: ids("notes"),
    taskIds,
    projectIds: ids("project"),
    includeTasks: taskIds.length > 0,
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

export function readAnswer(row: any, mock = row.result_json.mock): Answer {
  return {
    context: row.context_summary,
    requestId: row.id,
    sessionId: row.session_id,
    text: row.result_json.answer,
    mock,
    agentSteps: row.result_json.agent_steps?.length,
    evidence: answerSources(row),
  };
}

export function answerSources(row: any): Evidence[] {
  if (!row.evidence?.length) return [];
  const cited = row.result_json.citations || [];
  // Skip the index for short replies. Keep string membership for non-array values.
  const ids =
    row.evidence.length > 16 && Array.isArray(cited) ? new Set(cited) : null;
  return row.evidence
    .filter((e: any) =>
      ids ? ids.has(e.evidence_id) : cited.includes(e.evidence_id),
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

// Keep code, Markdown links and ordinary identifiers intact. The original reply
// stays in history, including the inline references produced by older models.
export function answerPresentation(text: string, evidence: Evidence[]) {
  const ids = idSet(evidence);
  if (!ids.size) return { text };
  const cleaned =
    text
      .replace(
        /(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`)|[\[【（(]\s*(?:来源[：:]?\s*)?(E\d+[^\]】）)\n]*)[\]】）)](?![(:\[])/g,
        (match, code, group: string) => {
          if (code) return match;
          const refs = group.match(/E\d+/g) ?? [];
          if (!refs.every((id) => ids.has(id))) return match;
          // Preserve ordinary expressions such as (E1 + E2) and [E1 说明].
          const list = /^E\d+(?:[、,，;；\s~～–—-]+E\d+)*\s*$/.test(group);
          const annotatedRange =
            refs.length > 1 && /E\d+\s*[~～–—-]\s*E\d+/.test(group);
          return list || annotatedRange ? "" : match;
        },
      )
      .trim() || text;

  // Fold long inventories of matching source suffixes, never rewrite their values.
  const suffixes = new Set(
    evidence.flatMap((e) => e.title?.match(/[-_]([0-9a-f]{5,})$/i)?.[1] ?? []),
  );
  if (suffixes.size >= 3) {
    const lines = cleaned.split("\n");
    const first = lines.findIndex(
      (line) =>
        (line.match(/[a-f0-9]{5,}/gi) ?? []).filter((word) =>
          suffixes.has(word),
        ).length >= 3,
    );
    if (first > 0) {
      const lead = lines.slice(0, first).join("\n").trim();
      if (lead)
        return { text: cleaned, lead, details: lines.slice(first).join("\n") };
    }
  }
  return { text: cleaned };
}
