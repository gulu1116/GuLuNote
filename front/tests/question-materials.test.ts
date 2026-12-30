import { expect, it } from "vitest";
import {
  answerSources,
  readAnswer,
  answerPresentation,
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

it("maps large answers in evidence order and keeps repeated rows and raw mock flags", () => {
  const evidence = Array.from({ length: 40 }, (_, i) => ({
    evidence_id: "E" + (i % 20),
    title: String(i),
    path_json: [],
  }));
  const row = {
    evidence,
    id: "r",
    session_id: "s",
    result_json: { answer: "ok", citations: ["E10", "E1", "E1"], agent_steps: [{}] },
  };
  const live = readAnswer(row);
  expect(live.evidence.map((e) => e.title)).toEqual(["1", "10", "21", "30"]);
  expect(live.mock).toBeUndefined();
  expect(readAnswer(row, false)).toEqual({ ...live, mock: false });
  expect(live).toMatchObject({ requestId: "r", sessionId: "s", text: "ok", agentSteps: 1 });
  expect(answerSources({})).toEqual([]);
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

const sources = ["a328e", "68ddb", "112cf"].map((suffix, i) => ({
  id: "E" + (i + 1),
  title: "测试-" + suffix,
  revision: "1",
  quote: "",
  noteId: "",
  path: "",
}));

it("把历史回答里的来源编号留在依据面板，不遮住正文", () => {
  const reply = "已完成。[E1、E2]有待复核。【E2】继续跟进。（来源：E1—E3）";
  expect(answerPresentation(reply, sources).text).toBe(
    "已完成。有待复核。继续跟进。",
  );
  expect(answerPresentation("摘要[E1—E3及对应行动]", sources).text).toBe(
    "摘要",
  );
});

it("不误删链接、代码、公式、陌生编号或真实标识", () => {
  const original =
    "编号 JF-8316、[E4]、[E1 说明]、(E1 + E2) 和 [E1](https://example.org) `[E1]`\n```\n[E2]\n```";
  expect(answerPresentation(original + "\n[E1, E2]", sources).text).toBe(
    original,
  );
  expect(answerPresentation("无引用 [E1]", []).text).toBe("无引用 [E1]");
});

it("只折叠密集的来源后缀清单，复制时仍能取得完整内容", () => {
  const list = "已归档：a328e、68ddb、112cf。";
  const result = answerPresentation("结论\n\n" + list + "[E1—E3]", sources);
  expect(result.lead).toBe("结论");
  expect(result.details).toBe(list);
  expect(result.text).toBe("结论\n\n" + list);
  expect(
    answerPresentation("结论\n未关联的数字 12345、67890、12345", sources)
      .details,
  ).toBeUndefined();
});
