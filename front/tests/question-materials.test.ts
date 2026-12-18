import { expect, it } from "vitest";
import {
  answerSources,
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
