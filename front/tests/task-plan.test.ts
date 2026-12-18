import { expect, it } from "vitest";
import { taskPlan } from "../src/components/task-plan";

it("今天速加跟随笔记库日期，支持手动覆盖和明确取消", () => {
  const plan = (date: string | null) =>
    taskPlan("today", "2026-12-31", "2027-01-01", date);
  expect(plan(null)).toEqual({ period: "day", date: "2027-01-01" });
  expect(plan("")).toEqual({ period: "none", date: "" });
  expect(plan("2027-01-02")).toEqual({ period: "day", date: "2027-01-02" });
});
it("周期视图归一到周期起点，全部与未安排没有隐含日期", () => {
  const plan = (view: string) =>
    taskPlan(view, "2027-01-01", "2026-12-30", null);
  expect(plan("day")).toEqual({ period: "day", date: "2027-01-01" });
  expect(plan("week")).toEqual({ period: "week", date: "2026-12-28" });
  expect(plan("all")).toEqual({ period: "none", date: "" });
  expect(plan("long")).toEqual({ period: "none", date: "" });
});
