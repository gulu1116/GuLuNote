import { expect, it } from "vitest";
import {
  answerSources,
  globalCoverage,
  exactScope,
  initialMaterials,
} from "../src/lib/question-materials";

it("opens only the requested materials with an editable prompt", () => {
  const view = initialMaterials(new URLSearchParams("project=p&task=t&q=进度"));
  expect(view.scope).toBe("objects");
  expect(view.question).toBe("进度");
  expect(exactScope(view.selected, view.taskIds, view.projectIds)).toEqual({
    kind: "selected_objects",
    note_ids: [],
    include_tasks: true,
    task_ids: ["t"],
    project_ids: ["p"],
  });
  expect(
    initialMaterials(new URLSearchParams("notes=n1,n2&notes=n2")).selected,
  ).toEqual(["n1", "n2"]);
  expect(initialMaterials(new URLSearchParams("task=")).scope).toBe("objects");
  expect(initialMaterials(new URLSearchParams("collection=c")).scope).toBe(
    "selected",
  );
});

it("maps only cited sources and marks unavailable sources", () => {
  const result = answerSources({
    evidence: ["note", "task", "project"].map((source_kind, i) => ({
      source_kind,
      source_id: String(i),
      evidence_id: "E" + i,
      state: i === 1 ? "unavailable" : "active",
      path_json: [],
    })),
    result_json: { citations: ["E1", "E2"] },
  });
  expect(result).toHaveLength(2);
  expect(result[0]).toMatchObject({ taskId: "1", unavailable: true });
  expect(result[1]).toMatchObject({ projectId: "2", unavailable: false });
});

it("实际覆盖突出未读取的部分并标明库时区，完整结果不误报截断", () => {
  const value = {
    today: "2026-12-18",
    timezone: "Asia/Shanghai",
    range_start: "2026-12-14",
    range_end: "2026-12-20",
    tasks_read: 80,
    tasks_available: 81,
    notes_read: 0,
    notes_available: 0,
    projects_read: 1,
    projects_available: 1,
    extras_read: 2,
  };
  const summary = globalCoverage(value).join(" ");
  expect(summary).toContain("2026-12-14 至 2026-12-20");
  expect(summary).toContain("Asia/Shanghai");
  expect(summary).toContain("待办 80 / 81");
  expect(summary).toContain("待办仅包含部分匹配结果");
  expect(globalCoverage({ ...value, tasks_read: 81 }).join(" ")).not.toContain(
    "部分",
  );
});
