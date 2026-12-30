import { expect, it } from "vitest";
import {
  excerpt,
  taskFilter,
  taskWeekDay,
  taskOverdue,
  displayPlanLabel,
  relativeTime,
} from "../src/lib/domain";
import { planDate, weekDates } from "../src/lib/plan-date";
import { reportBuckets } from "../src/lib/report-periods";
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
  expect(taskFilter("day", "2026-10-28")(task)).toBe(true);
  expect(task.period).toBe("week");
  expect(taskFilter("long", "2026-10-28")(task)).toBe(false);
});
it("逾期由日期计算，完成后不再属于逾期", () => {
  expect(taskOverdue(task, "2026-10-29")).toBe(true);
  expect(taskFilter("overdue", "2026-10-29")(task)).toBe(true);
  expect(taskOverdue({ ...task, done: true }, "2026-10-29")).toBe(false);
  const missed = { ...task, due: "", period: "day" as const, date: "2026-10-27" };
  expect(taskOverdue(missed, "2026-10-28")).toBe(false);
  expect(taskFilter("missed", "2026-10-28", "2026-10-28")(missed)).toBe(true);
});
it("周、月、年的导航跨边界保持清楚的范围", () => {
  const start = planDate("week", "2026-12-31");
  expect(reportBuckets(start, planDate("day", start, 6), 1).list[0].title).toBe(
    "2026-12-28 至 2027-01-03",
  );
  expect(displayPlanLabel("week", "2026-12-31")).toBe("2026年12月28日 至 2027年1月3日");
  expect(planDate("month", "2026-01-31", 1)).toBe("2026-02-01");
  expect(planDate("year", "2026-10-28", 1)).toBe("2027-01-01");
});
it("日程和相对时间沿用本地日期，包括闰日和无效值", () => {
  expect(displayPlanLabel("day", "2024-02-29")).toBe("2024年2月29日");
  expect(displayPlanLabel("month", "2024-02-29")).toBe("2024年2月");
  expect(displayPlanLabel("year", "2024-02-29")).toBe("2024年");
  expect(displayPlanLabel("day", "2026-02-29")).toBe("日期无效");
  expect(displayPlanLabel("none", "2026-02-28")).toBe("未安排");
  expect(relativeTime("2004-02-29T12:00:00")).toBe("2月29日");
  expect(relativeTime("bad date")).toBe(new Date(NaN).toLocaleDateString("zh-CN"));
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

it("only a deadline still appears on its day, week, month and year", () => {
  const due = { ...task, period: "none" as const, date: "", due: "2027-01-01" };
  for (const view of ["day", "week", "month", "year"])
    expect(taskFilter(view, "2027-01-01", "2027-01-01")(due)).toBe(true);
  expect(taskFilter("week", "2027-01-04", "2027-01-04")(due)).toBe(false);
  expect(taskFilter("day", "2027-01-02", "2027-01-02")(due)).toBe(false);
  expect(taskFilter("today", "2027-01-02", "2027-01-02")(due)).toBe(true);
  expect(
    taskFilter("today", "2027-01-02", "2027-01-02")({ ...due, done: true }),
  ).toBe(false);
});
it("the week view includes different scheduled and due days, but not adjacent weeks", () => {
  const scheduled = {
    ...task,
    period: "day" as const,
    date: "2026-12-28",
    due: "2027-01-03",
  };
  expect(taskFilter("day", "2026-12-28", "")(scheduled)).toBe(true);
  expect(taskFilter("day", "2027-01-03", "")(scheduled)).toBe(true);
  expect(taskFilter("day", "2026-12-29", "")(scheduled)).toBe(false);
  expect(taskFilter("week", "2027-01-04", "")(scheduled)).toBe(false);
  expect(planDate("day", "2024-02-28", 1)).toBe("2024-02-29");
  expect(planDate("day", "2023-02-28", 1)).toBe("2023-03-01");
  expect(planDate("day", "2026-03-08", 1)).toBe("2026-03-09");
  expect(planDate("day", "2026-02-30", 1)).toBe("");
});

it("只对有效库日做周期对齐，保留世纪闰年和四位年份边界", () => {
  for (const day of [
    "1900-02-29", "2024-00-01", "2024-13-03", "2024-03-00", "2024-04-31", "2024-1-1",
  ]) expect(planDate("year", day)).toBe("");
  expect(planDate("year", "2000-02-29", 1)).toBe("2001-01-01");
  expect(planDate("month", "0099-12-31", 1)).toBe("0100-01-01");
  expect(planDate("month", "2024-03-31", -1)).toBe("2024-02-01");
  expect(planDate("day", "0000-01-01", -1)).toBe("");
  expect(planDate("year", "9999-12-31", 1)).toBe("");
});

it("week placement is unique and planned date wins over deadline", () => {
  const t = {
    ...task,
    period: "day" as const,
    date: "2026-10-27",
    due: "2026-10-30",
  };
  const week = weekDates("2026-10-26");
  expect(taskWeekDay(t, week)).toBe("2026-10-27");
  expect(taskWeekDay({ ...t, date: "2026-10-20" }, week)).toBe(
    "2026-10-30",
  );
  expect(taskWeekDay({ ...task, due: "" }, week)).toBeNull();
  expect(
    taskWeekDay({ ...t, date: "2026-12-31", due: "2027-01-02" }, weekDates("2026-12-30")),
  ).toBe("2026-12-31");
});

it("日记摘要优先显示手写内容，截断的速记链接也不显示内部编号", () => {
  const day = "## [快速捕捉](#day-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee)\n\n";
  const tag = "[速记](#capture-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee)";
  expect(excerpt(day + tag + "\n\n开会记录")).toBe("开会记录");
  expect(excerpt(day + tag.slice(0, 20))).toBe("速记");
  expect(excerpt("写下速记和计划")).toBe("写下速记和计划");
  // 列表和待办去掉标记，行与行之间留空格；表格只取单元格文字。
  expect(excerpt("## 议题\n\n1. 发布节奏\n2. 界面走查\n- [ ] 准备材料")).toBe(
    "发布节奏 界面走查 准备材料",
  );
  expect(excerpt("| 项目 | 预算 |\n| --- | --- |\n| 房租 | 5000 |")).toBe(
    "项目 预算 房租 5000",
  );
});
