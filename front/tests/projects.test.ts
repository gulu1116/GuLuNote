import { expect, it } from "vitest";
import {
  matches,
  progress,
  projectTasks,
  summary,
  type Board,
} from "../src/projects/model";

it("子项目循环仍按行动原顺序汇总，直接引用保留各来源顺序", () => {
  const projects = [
    { id: "p", parent_id: "sub", title: "原项目" },
    { id: "sub", parent_id: "p", title: "子项目" },
    { id: "leaf", parent_id: "sub", title: "归档项目", status: "Done" },
  ];
  const tasks = [
    { id: "third", status: "Done" },
    { id: "second", status: "Todo" },
    { id: "promoted", promoted_project_id: "p" },
    { id: "cancelled", cancelled_at: "x" },
    { id: "deleted", trashed_at: "x" },
    { id: "first", status: "Done" },
  ];
  function edge(owner_id: string, target_id: string, role = "member") {
    return { owner_id, target_id, kind: "task", role };
  }
  const direct = edge("area", "first", "reference");
  const b = {
    projects,
    tasks,
    links: [
      edge("sub", "first"),
      direct,
      edge("p", "first"),
      edge("p", "second", "reference"),
      edge("sub", "second"),
      edge("leaf", "third"),
      edge("sub", "deleted"),
      edge("p", "cancelled"),
      edge("leaf", "promoted"),
      { owner_id: "area", target_id: "p", kind: "project" },
      { owner_id: "area", target_id: "sub", kind: "project" },
    ],
  } as Board;
  expect(progress(b, "p").all).toEqual([tasks[5]]);
  expect(progress(b, "p", true)).toEqual({
    all: [tasks[0], tasks[1], tasks[5]],
    done: 2,
    label: "2 / 3",
  });
  expect(progress(b, "area").label).toBe("无可计任务");
  const groups = projectTasks(b);
  for (const p of [...projects, { id: "area" }, { id: "empty" }])
    expect(summary(groups.get(p.id))).toEqual(progress(b, p.id));
  const sources = matches(b, "area", "task");
  expect(sources.get("first")).toEqual({
    reasons: ["来自 子项目", "仅引用", "来自 原项目"],
    direct,
  });
  expect(sources.get("first")?.direct).toBe(direct);
  expect([...sources.keys()]).toEqual([
    "first",
    "second",
    "deleted",
    "cancelled",
  ]);
  b.links.splice(1, 1);
  expect(matches(b, "area", "task").get("first")?.direct).toBeUndefined();
});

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
