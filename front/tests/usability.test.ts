import { expect, it } from "vitest";
import {
  taskInView,
  taskOverdue,
  planLabel,
  shiftPlanDate,
} from "../src/lib/domain";
import type { Task } from "../src/data/types";
import {
  providerReady,
  providerStatus,
  type Provider,
} from "../src/lib/providers";
const task: Task = {
  id: "t",
  title: "周目标",
  description: "",
  period: "week",
  date: "2026-10-26",
  due: "2026-10-28",
  done: false,
  noteId: "",
};
it("今日到期的周期目标可在对应日期看到，不改变安排周期", () => {
  expect(taskInView(task, "day", "2026-10-28")).toBe(true);
  expect(task.period).toBe("week");
  expect(taskInView(task, "long", "2026-10-28")).toBe(false);
});
it("逾期由日期计算，完成后不再属于逾期", () => {
  expect(taskOverdue(task, "2026-10-29")).toBe(true);
  expect(taskInView(task, "overdue", "2026-10-29")).toBe(true);
  expect(taskOverdue({ ...task, done: true }, "2026-10-29")).toBe(false);
  expect(
    taskOverdue(
      { ...task, due: "", period: "day", date: "2026-10-27" },
      "2026-10-28",
    ),
  ).toBe(true);
});
it("周、月、年的导航跨边界保持清楚的范围", () => {
  expect(planLabel("week", "2026-12-31")).toBe("2026-12-28 至 2027-01-03");
  expect(shiftPlanDate("month", "2026-01-31", 1)).toBe("2026-02-01");
  expect(shiftPlanDate("year", "2026-10-28", 1)).toBe("2027-01-01");
});
it("连接通过仍不能冒充知识库能力已通过，配置改变后应重新验证", () => {
  const provider: Provider = {
    id: "p",
    revision: "1",
    display_name: "服务",
    kind: "codex",
    endpoint: "",
    model: "model",
    key_configured: false,
    verified: true,
    parameters_json: { agent_mode: true },
  };
  expect(providerReady(provider)).toBe(false);
  expect(providerStatus(provider)).toBe("待测试知识库能力");
  expect(providerReady({ ...provider, agent_verified: true })).toBe(true);
  expect(
    providerReady({ ...provider, agent_verified: true, verified: false }),
  ).toBe(false);
  expect(
    providerReady({ ...provider, parameters_json: { agent_mode: false } }),
  ).toBe(true);
});
