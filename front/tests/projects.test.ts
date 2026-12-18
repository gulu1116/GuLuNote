import { expect, it } from "vitest";
import { matches, progress, type Board } from "../src/projects/model";

it("主任务按 ID 汇总，引用和退出任务不重复计数", () => {
  const b = {
    projects: [{ id: "sub", parent_id: "p" }],
    links: ["a", "b", "c", "d", "e", "f"].map((target_id, i) => ({
      owner_id: i > 3 ? "sub" : "p",
      kind: "task",
      target_id,
      role: i === 3 ? "reference" : "member",
    })),
    tasks: ["a", "b", "c", "d", "e", "f"].map((id, i) => ({
      id,
      status: i === 1 ? "Doing" : "Done",
      cancelled_at: i === 2 ? "x" : null,
    })),
  } as unknown as Board;
  expect(progress(b, "p").label).toBe("1 / 2");
  expect(progress(b, "p", true).label).toBe("3 / 4");
});
it("解除显式关联保留来自项目的命中理由", () => {
  const b = {
    projects: [{ id: "p", title: "课程" }],
    links: [
      { owner_id: "a", kind: "note", target_id: "n" },
      { owner_id: "a", kind: "project", target_id: "p" },
      { owner_id: "p", kind: "note", target_id: "n" },
    ],
  } as Board;
  const rows = matches(b, "a", "note");
  expect(rows.size).toBe(1);
  expect(rows.get("n")?.reasons).toEqual(["直接关联", "来自 课程"]);
  b.links.shift();
  expect(matches(b, "a", "note").get("n")?.reasons).toEqual(["来自 课程"]);
});
